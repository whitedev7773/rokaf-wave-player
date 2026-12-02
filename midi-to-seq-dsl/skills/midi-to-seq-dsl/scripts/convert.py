#!/usr/bin/env python3
"""Convert MIDI or compressed MusicXML directly to Wave Player Seq.

Dependency: mido (pip install -r requirements.txt)
Overlapping notes share one Seq: note lengths do not advance its clock.
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import defaultdict, deque
from dataclasses import dataclass
from fractions import Fraction
from heapq import heappop, heappush
from math import lcm
from pathlib import Path
from typing import Iterable
from xml.etree import ElementTree as ET
from zipfile import ZipFile
import json
import re
import sys

try:
    import mido
except ImportError:
    sys.exit("mido가 필요합니다: python -m pip install mido")

NAMES = ("c", "c#", "d", "d#", "e", "f", "f#", "g", "g#", "a", "a#", "b")
from presets import PRESETS
TIMBRE, ADSR = PRESETS["piano"].split(" !a", 1)
ADSR = "!a" + ADSR


@dataclass(frozen=True)
class Note:
    start: int
    end: int
    pitch: int
    channel: int
    velocity: int


@dataclass(frozen=True)
class Event:
    start: Fraction
    end: Fraction
    pitches: tuple[int, ...]
    velocities: tuple[int, ...] = ()


class TimeMap:
    """Return score-quarter units measured at a single fixed output tempo.

    Tick-to-time mapping integrates all MIDI set_tempo events. The returned
    quarter units follow actual seconds, so a DSL with a single *bpm value can
    preserve every note onset and release even with tempo changes.
    """
    def __init__(self, ticks_per_beat: int, tempo_changes: list[tuple[int, int]]):
        self.ppq = ticks_per_beat
        changes_by_tick = {0: 500000}
        for tick, tempo in tempo_changes:
            changes_by_tick[tick] = tempo
        self.ticks = sorted(changes_by_tick)
        self.tempos = [changes_by_tick[t] for t in self.ticks]
        self.base_tempo = self.tempos[0]
        self.cumulative_us: list[Fraction] = [Fraction(0)]
        for i in range(1, len(self.ticks)):
            dt = self.ticks[i] - self.ticks[i - 1]
            self.cumulative_us.append(
                self.cumulative_us[-1] + Fraction(dt * self.tempos[i - 1], self.ppq)
            )

    def beat(self, tick: int | Fraction) -> Fraction:
        idx = max(0, bisect_right(self.ticks, tick) - 1)
        microseconds = (self.cumulative_us[idx]
                        + Fraction((tick - self.ticks[idx]) * self.tempos[idx], self.ppq))
        return microseconds / self.base_tempo

    @property
    def bpm(self) -> float:
        return 60000000 / self.base_tempo


@dataclass
class MidiData:
    midi: mido.MidiFile
    tracks: list[list[Note]]
    time_map: TimeMap
    signatures: list[tuple[int, int, int]]
    warnings: list[str]
    end_tick: int


def extract_midi(path: Path) -> MidiData:
    midi = mido.MidiFile(str(path))
    if midi.type == 2:
        raise ValueError("MIDI type 2(독립 패턴)는 지원하지 않습니다. type 0/1 MIDI가 필요합니다.")
    if midi.ticks_per_beat <= 0:
        raise ValueError("SMPTE 타임코드 기반 MIDI는 지원하지 않습니다.")
    tempo = []
    signatures = []
    warnings = []
    all_tracks = []
    end_tick = 0
    ignored_types: set[str] = set()
    for ti, track in enumerate(midi.tracks):
        tick = 0
        active: dict[tuple[int, int], deque[tuple[int, int]]] = defaultdict(deque)
        notes = []
        for msg in track:
            tick += msg.time
            if msg.type == "set_tempo":
                tempo.append((tick, msg.tempo, ti))
            elif msg.type == "time_signature":
                signatures.append((tick, msg.numerator, msg.denominator, ti))
            elif msg.type == "note_on" and msg.velocity > 0:
                active[(msg.channel, msg.note)].append((tick, msg.velocity))
            elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
                stack = active[(msg.channel, msg.note)]
                if not stack:
                    warnings.append(f"트랙 {ti + 1}: 대응되는 note_on이 없는 note_off (tick {tick})")
                    continue
                begin, velocity = stack.popleft()
                if tick > begin:
                    notes.append(Note(begin, tick, msg.note, msg.channel, velocity))
                else:
                    warnings.append(f"트랙 {ti + 1}: 길이 0 음표 제외 (tick {tick})")
            elif msg.type == "control_change" and msg.control == 64:
                ignored_types.add("sustain pedal CC64")
            elif msg.type in {"pitchwheel", "aftertouch", "polytouch", "program_change"}:
                ignored_types.add(msg.type)
        for (channel, pitch), stack in active.items():
            if stack:
                raise ValueError(f"트랙 {ti + 1}: note_off 없는 음표 {pitch} ({len(stack)}건)")
        end_tick = max(end_tick, tick)
        all_tracks.append(notes)
    if ignored_types:
        warnings.append("DSL에서 별도 표현 불가: " + ", ".join(sorted(ignored_types)))
    if any(n.channel == 9 for tr in all_tracks for n in tr):
        warnings.append("드럼 채널 10은 음높이로 변환됩니다. 타악기 음색은 재현되지 않습니다.")
    # Tempo and time signature messages at the same tick: last one wins.
    tempo = sorted(tempo, key=lambda x: (x[0], x[2]))
    signatures = sorted(signatures, key=lambda x: (x[0], x[3]))
    sig_dict = {0: (4, 4)}
    for tick, n, d, _ in signatures:
        sig_dict[tick] = (n, d)
    return MidiData(
        midi, all_tracks,
        TimeMap(midi.ticks_per_beat, [(t, v) for t, v, _ in tempo]),
        [(tick, n, d) for tick, (n, d) in sorted(sig_dict.items())],
        warnings, end_tick,
    )


def extract_mxl(path: Path) -> MidiData:
    """Interpret a compressed MusicXML score without writing an intermediate MIDI.

    Voice backup/forward, chords, ties, tempo, and dynamics are read from the
    score itself. Grace notes receive a short pre-beat duration because this
    file does not encode a playback duration for them.
    """
    with ZipFile(path) as archive:
        container = ET.fromstring(archive.read("META-INF/container.xml"))
        rootfile = container.find(".//{*}rootfile")
        if rootfile is None:
            raise ValueError("MXL에서 MusicXML 경로를 찾지 못했습니다.")
        root = ET.fromstring(archive.read(rootfile.attrib["full-path"]))
    if root.tag.split("}")[-1] != "score-partwise":
        raise ValueError("score-partwise MusicXML만 지원합니다.")
    parts = root.findall("part")
    if not parts:
        raise ValueError("MXL에 part가 없습니다.")
    divisions_list = [int(x.text) for x in root.findall(".//divisions")]
    if not divisions_list or any(x <= 0 for x in divisions_list):
        raise ValueError("MXL의 divisions 값이 없거나 잘못되었습니다.")
    ppq = lcm(480, *divisions_list)
    if ppq > 100000:
        raise ValueError("MXL divisions가 지나치게 큽니다.")
    scale = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
    raw: list[tuple[Fraction, Fraction, int, int, str, str, set[str]]] = []
    grace: list[tuple[Fraction, int, int, str, str]] = []
    tempo: list[tuple[Fraction, int]] = []
    dynamics: list[tuple[Fraction, int]] = []
    signatures = [(0, 4, 4)]
    warnings = []
    max_tick = Fraction(0)

    for part_index, part in enumerate(parts):
        measure_start = Fraction(0)
        divisions = divisions_list[0]
        for measure in part.findall("measure"):
            cursor = Fraction(0)
            extent = Fraction(0)
            last_onset = Fraction(0)
            for item in measure:
                tag = item.tag.split("}")[-1]
                if tag == "attributes":
                    division_node = item.find("divisions")
                    if division_node is not None:
                        divisions = int(division_node.text)
                    time = item.find("time")
                    if time is not None and part_index == 0:
                        n, d = time.findtext("beats"), time.findtext("beat-type")
                        if n and d:
                            signatures.append((measure_start + cursor, int(n), int(d)))
                elif tag in {"backup", "forward"}:
                    duration = Fraction(int(item.findtext("duration")), divisions) * ppq
                    cursor += -duration if tag == "backup" else duration
                    if cursor < 0:
                        raise ValueError("MXL backup이 마디 시작 이전으로 이동합니다.")
                    extent = max(extent, cursor)
                elif tag == "note":
                    chord = item.find("chord") is not None
                    onset = last_onset if chord else cursor
                    if not chord:
                        last_onset = onset
                    duration_text = item.findtext("duration")
                    duration = Fraction(int(duration_text), divisions) * ppq if duration_text else Fraction(0)
                    if item.find("grace") is None and not chord:
                        cursor += duration
                    extent = max(extent, onset + duration, cursor)
                    pitch = item.find("pitch")
                    if pitch is None:
                        continue
                    step, octave = pitch.findtext("step"), pitch.findtext("octave")
                    if step not in scale or octave is None:
                        raise ValueError("지원하지 않는 MusicXML pitch입니다.")
                    number = (int(octave) + 1) * 12 + scale[step] + int(pitch.findtext("alter", "0"))
                    voice = item.findtext("voice", "1")
                    staff = item.findtext("staff", "1")
                    absolute = measure_start + onset
                    if item.find("grace") is not None:
                        grace.append((absolute, number, part_index, voice, staff))
                    elif duration > 0:
                        raw.append((absolute, absolute + duration, number, part_index,
                                    voice, staff, {x.attrib.get("type", "") for x in item.findall("tie")}))
                elif tag == "sound" or tag == "direction":
                    offset = Fraction(0)
                    if tag == "direction" and item.findtext("offset"):
                        offset = Fraction(item.findtext("offset")) * ppq / divisions
                    for sound in ([item] if tag == "sound" else item.findall("sound")):
                        position = measure_start + cursor + offset
                        if sound.get("tempo"):
                            from decimal import Decimal
                            microseconds = int(Decimal(60000000) / Decimal(sound.get("tempo")) + Decimal("0.5"))
                            tempo.append((position, microseconds))
                        if sound.get("dynamics"):
                            dynamics.append((position, max(0, min(127, round(float(sound.get("dynamics")))))))
                elif tag == "barline" and (item.find("repeat") is not None or item.find("ending") is not None):
                    raise ValueError("MusicXML 반복 기호는 아직 펼칠 수 없습니다.")
            measure_start += extent
        max_tick = max(max_tick, measure_start)

    dynamics.sort()
    dynamic_positions = [x[0] for x in dynamics]
    def velocity_at(position: Fraction) -> int:
        idx = bisect_right(dynamic_positions, position) - 1
        return dynamics[idx][1] if idx >= 0 else 100

    active: dict[tuple[int, str, str, int], tuple[Fraction, Fraction, int]] = {}
    tracks: list[list[Note]] = [[] for _ in parts]
    for start, end, pitch, part_index, voice, staff, ties in sorted(
            raw, key=lambda x: (x[0], x[2], x[3], x[4], x[5], x[1])):
        key = (part_index, voice, staff, pitch)
        if "stop" in ties and key in active:
            old_start, _, velocity = active.pop(key)
            start = old_start
        else:
            velocity = velocity_at(start)
        if "start" in ties:
            active[key] = (start, end, velocity)
        else:
            tracks[part_index].append(Note(start, end, pitch, 0, velocity))
    if active:
        raise ValueError(f"MXL 이음줄 종료가 없는 음표 {len(active)}개")

    # MusicXML grace notes have no fixed duration. Schedule them immediately
    # before their following beat and report this unavoidable approximation.
    for position, pitch, part_index, voice, staff in grace:
        length = Fraction(ppq, 8)
        start = max(Fraction(0), position - length)
        tracks[part_index].append(Note(start, start + length, pitch, 0, velocity_at(position)))
    if grace:
        warnings.append(f"꾸밈음 {len(grace)}개: MXL에 재생 길이가 없어 1/8박으로 배치")
    if dynamics:
        warnings.append("MXL 강약은 변화 지점만 기록되어 음별 MIDI velocity 대신 해당 지점의 dynamics를 사용")
    dummy = mido.MidiFile(ticks_per_beat=ppq)
    dummy.tracks.extend(mido.MidiTrack() for _ in parts)
    signature_map = {t: (n, d) for t, n, d in signatures}
    return MidiData(dummy, tracks, TimeMap(ppq, tempo),
                    [(t, *v) for t, v in sorted(signature_map.items())],
                    warnings, max_tick)


def quantize(beat: Fraction, grid: Fraction) -> Fraction:
    scaled = beat / grid
    # Integer nearest grid position, with .5 rounding up.
    return (scaled.numerator * 2 + scaled.denominator) // (2 * scaled.denominator) * grid


def prepare_events(notes: list[Note], tempo_map: TimeMap, mode: str, grid_den: int) -> list[Event]:
    groups: dict[tuple[Fraction, Fraction], list[tuple[int, int]]] = defaultdict(list)
    step = Fraction(4, grid_den)
    for n in notes:
        s, e = tempo_map.beat(n.start), tempo_map.beat(n.end)
        if mode == "readable":
            s, e = quantize(s, step), quantize(e, step)
            e = max(e, s + step)
        if e <= s:
            raise ValueError("양수가 아닌 음표 길이가 확인되었습니다.")
        groups[(s, e)].append((n.pitch, n.velocity))
    return sorted(
        (Event(s, e, tuple(p for p, _ in sorted(notes)),
               tuple(v for _, v in sorted(notes)))
         for (s, e), notes in groups.items()),
        key=lambda x: (x.start, x.end, x.pitches),
    )


def allocate_voices(events: list[Event]) -> list[list[Event]]:
    """Interval partition into non-overlapping sequences, never emit nonzero pull.

    This avoids the DSL's unspecified reset semantics for its inherited pull
    field, and remains correct for partially overlapping notes of all lengths.
    """
    voices: list[list[Event]] = []
    available: list[tuple[Fraction, int]] = []
    for event in events:
        if available and available[0][0] <= event.start:
            _, voice = heappop(available)
        else:
            voice = len(voices)
            voices.append([])
        voices[voice].append(event)
        heappush(available, (event.end, voice))
    return voices


def pitch_name(number: int, middle_c: int) -> str:
    return f"{NAMES[number % 12]}{number // 12 - 5 + middle_c}"


def numeric(value: Fraction, decimals: int = 12) -> str:
    """Serialize fraction to a legal non-exponent decimal DSL number."""
    if value <= 0:
        raise ValueError(f"분모 표현은 0보다 커야 합니다: {value}")
    if value.denominator == 1:
        return str(value.numerator)
    s = f"{float(value):.{decimals}f}".rstrip("0").rstrip(".")
    if not s or float(s) <= 0:
        raise ValueError("너무 짧은 길이로 0이 출력되었습니다. decimals를 늘리세요.")
    return s


def player_units(beats: Fraction, decimals: int) -> str:
    """Wave Player uses four duration units per quarter note at *bpm."""
    return numeric(Fraction(4) * beats, decimals)


def compress_commands(commands: list[str]) -> tuple[list[str], int]:
    """Compress complete onset frames; # skips a suffix on the last pass."""
    output: list[str] = []
    loops = 0
    i = 0
    while i < len(commands):
        best = None
        remaining = len(commands) - i
        for size in range(1, min(64, remaining // 2) + 1):
            block = commands[i:i + size]
            count = 1
            while commands[i + count * size:i + (count + 1) * size] == block:
                count += 1
            if count >= 2:
                old = " ".join(block * count)
                new = "{" + str(count) + " " + " ".join(block) + "}"
                gain = len(old) - len(new)
                if gain >= 12 and gain >= len(old) * 0.1 and (best is None or gain > best[0]):
                    best = (gain, size * count, new)
            # (A B)^(N-1) A  ->  {N A # B}; A/B are complete frames.
            for prefix_size in range(1, min(size, 12) + 1):
                suffix_size = size - prefix_size
                if suffix_size < 1:
                    continue
                if commands[i + count * size:i + count * size + prefix_size] != block[:prefix_size]:
                    continue
                if count < 2:
                    continue
                consumed = count * size + prefix_size
                old = " ".join(commands[i:i + consumed])
                new = "{" + str(count + 1) + " " + " ".join(block[:prefix_size]) + " # " + " ".join(block[prefix_size:]) + "}"
                gain = len(old) - len(new)
                if gain >= 12 and gain >= len(old) * 0.1 and (best is None or gain > best[0]):
                    best = (gain, consumed, new)
        if best is None:
            output.append(commands[i])
            i += 1
        else:
            _, consumed, encoded = best
            output.append(encoded)
            i += consumed
            loops += 1
    return output, loops


def compact_dsl(dsl: str) -> tuple[str, int]:
    """Compress onset frames, then pack several commands on each line."""
    lines = dsl.splitlines()
    result: list[str] = []
    commands: list[str] = []
    loops = 0

    def flush():
        nonlocal loops
        if commands:
            compact, count = compress_commands(commands)
            line = ""
            for command in compact:
                if line and len(line) + 1 + len(command) > 120:
                    result.append(line)
                    line = ""
                line = command if not line else line + " " + command
            if line:
                result.append(line)
            loops += count
            commands.clear()

    for line in lines:
        stripped = line.strip()
        if re.fullmatch(r"\$ \d{3}마디 \(\d+/\d+\)", stripped):
            continue  # measure comments split identical phrases and defeat compression
        if not stripped:
            continue
        if stripped.startswith(("$", "-", "~", "+", "!", "*")):
            flush()
            result.append(line)
        else:
            commands.append(line)
    flush()
    return "\n".join(result).rstrip() + "\n", loops


def expand_loops(dsl: str) -> list[list[str]]:
    """Expand source token streams according to Wave Player loop and # semantics."""
    sequences: list[list[str]] = []
    for raw in dsl.splitlines():
        line = raw.strip()
        if line.startswith("- Seq "):
            sequences.append([])
        elif line and not line.startswith(("$", "~", "+", "!", "*")):
            if not sequences:
                raise ValueError("Seq 밖에 연주 명령이 있습니다.")
            sequences[-1].extend(re.findall(r"\{\d+|\}|#[0-9]*|[^\s{}]+", line))

    def parse(tokens, pos=0):
        nodes = []
        while pos < len(tokens):
            token = tokens[pos]
            if token == "}":
                return nodes, pos + 1
            if token.startswith("{"):
                body, pos = parse(tokens, pos + 1)
                nodes.append((int(token[1:]), body))
            else:
                nodes.append(token)
                pos += 1
        return nodes, pos

    def render(nodes):
        output = []
        for node in nodes:
            if isinstance(node, tuple):
                count, body = node
                if count <= 0 or count > 100000:
                    raise ValueError("반복 횟수가 잘못되었습니다.")
                for left in range(count, 0, -1):
                    for item in body:
                        if isinstance(item, str) and item.startswith("#"):
                            if left <= int(item[1:] or "1"):
                                break
                        else:
                            output.extend(render([item]))
            elif not node.startswith("#"):
                output.append(node)
        return output

    return [render(parse(tokens)[0]) for tokens in sequences]


def measure_starts(data: MidiData, last_note_tick: int) -> list[tuple[Fraction, int, int]]:
    """Time-signature aware bar boundaries (time signatures on unusual ticks start new bars)."""
    result = []
    changes = data.signatures
    ppq = data.midi.ticks_per_beat
    for idx, (start, num, den) in enumerate(changes):
        next_tick = changes[idx + 1][0] if idx + 1 < len(changes) else last_note_tick + 1
        bar_length = Fraction(ppq * 4 * num, den)
        if bar_length <= 0:
            raise ValueError("잘못된 MIDI 박자표")
        t = Fraction(start)
        while t < next_tick and t <= last_note_tick:
            result.append((data.time_map.beat(t), num, den))
            t += bar_length
    return result


def make_dsl(data: MidiData, *, mode="precise", measures=True, grid_den=16, measure_group=1,
             middle_c=4, decimals=12, include_timbre=True,
             input_name="input.mid", with_velocity=False) -> tuple[str, dict]:
    if measure_group not in {1, 4}:
        raise ValueError("마디 그룹은 1 또는 4여야 합니다.")
    if grid_den <= 0:
        raise ValueError("grid_den은 양수여야 합니다.")
    nonempty_tracks = [(i + 1, notes) for i, notes in enumerate(data.tracks) if notes]
    note_count = sum(len(notes) for _, notes in nonempty_tracks)
    max_end_tick = max((n.end for _, notes in nonempty_tracks for n in notes), default=0)
    bars = measure_starts(data, max_end_tick) if measures and note_count else []
    bar_points = [b[0] for b in bars]
    from_mxl = Path(input_name).suffix.lower() == ".mxl"

    results: list[str] = [
        "$ " + Path(input_name).stem.replace("\n", " "),
        "$ Source: " + input_name.replace("\n", " "),
        "$ Mode: " + mode + (f" (1/{grid_den} grid)" if mode == "readable" else ""),
        "$ Wave Player time: *bpm120 gives 4 units per quarter note; 2 units = eighth note",
        "$ Overlap: 같은 시작 시각의 길이가 다른 음도 한 Seq에서 동시 재생",
        ("$ MusicXML dynamics are encoded as note/0..127; grace timing is approximate"
         if from_mxl and with_velocity else
         "$ MIDI velocity is encoded as note/0..127" if with_velocity else
         "$ Velocity/악기/페달/피치벤드/타악기 음색은 DSL에서 보존되지 않을 수 있음"),
        "$ Tempo changes: 원본 악보의 실제 시간을 고정 BPM 타임라인에 펼쳐서 재현",
        "$ Sound: sine harmonics and ADSR approximate a piano without external samples",
        "",
    ]
    summary = {"input": input_name, "mode": mode, "bpm": round(data.time_map.bpm, 6),
               "midi_tracks": len(data.tracks), "note_count": note_count,
               "sequence_count": 0, "play_events": 0, "measure_count": len(bars),
               "tempo_changes": max(0, len(data.time_map.ticks) - 1),
               "warnings": list(data.warnings)}
    if note_count:
        events = prepare_events([note for _, notes in nonempty_tracks for note in notes],
                                data.time_map, mode, grid_den)
        results.append("- Seq 1")
        summary["sequence_count"] = 1
        if include_timbre:
            results += [TIMBRE, ADSR]
        results += [f"*bpm{numeric(Fraction(60000000, data.time_map.base_tempo), 6)}", ""]
        cursor = Fraction(0)
        last_bar = -1

        def announce(position: Fraction):
            nonlocal last_bar
            upto = bisect_right(bar_points, position) - 1
            while last_bar < upto:
                last_bar += 1
                if measure_group == 1:
                    _, n, d = bars[last_bar]
                    results.append(f"$ {last_bar + 1:03d}마디 ({n}/{d})")
                elif last_bar % measure_group == 0:
                    group_end = min(last_bar + measure_group, len(bars))
                    results.append(f"$ {last_bar + 1}-{group_end}마디")

        onsets: dict[Fraction, list[Event]] = defaultdict(list)
        for event in events:
            onsets[event.start].append(event)
        starts = sorted(onsets)
        for index, start in enumerate(starts):
            if measures:
                announce(start)
            frame = []
            if start > cursor:
                frame.append(player_units(start - cursor, decimals))
            for event in onsets[start]:
                pitches = " ".join(
                    pitch_name(p, middle_c) + (f"/{v}" if with_velocity else "")
                    for p, v in zip(event.pitches, event.velocities))
                frame.append(f"{pitches} {player_units(event.end - event.start, decimals)}")
                summary["play_events"] += 1
            if index + 1 < len(starts):
                next_start = starts[index + 1]
                frame.append(player_units(next_start - start, decimals))
                cursor = next_start
            else:
                cursor = start
            results.append(" ".join(frame))

    if note_count == 0:
        summary["warnings"].append("음표가 없어 빈 DSL을 생성했습니다.")
    return "\n".join(results).rstrip() + "\n", summary



def verify_output(dsl: str, data: MidiData, *, mode: str, grid_den: int,
                  middle_c: int, with_velocity=False) -> float:
    """Expand repeats and compare every emitted note's timing and velocity."""
    pitch_re = re.compile(r"^([a-g])(#?)(-?\d+)(?:/(\d+))?$")
    seen: list[tuple[int, float, float, int | None]] = []
    for tokens in expand_loops(dsl):
        clock = 0.0
        current: list[tuple[int, int | None]] = []
        for token in tokens:
            match = pitch_re.fullmatch(token)
            if match:
                midi_pitch = ((int(match.group(3)) + 5 - middle_c) * 12
                              + NAMES.index(match.group(1) + match.group(2)))
                current.append((midi_pitch, int(match.group(4)) if match.group(4) else None))
            else:
                try:
                    duration = float(token) / 4.0
                except ValueError as exc:
                    raise ValueError(f"검증 실패: 잘못된 토큰 {token}") from exc
                if duration <= 0:
                    raise ValueError(f"검증 실패: 양수가 아닌 길이 {token}")
                if current:
                    seen.extend((p, clock, clock + duration, v) for p, v in current)
                    current.clear()
                else:
                    clock += duration
        if current:
            raise ValueError("검증 실패: 음표 뒤에 길이가 없습니다.")

    expected: list[tuple[int, float, float]] = []
    step = Fraction(4, grid_den)
    for notes in data.tracks:
        for note in notes:
            s, e = data.time_map.beat(note.start), data.time_map.beat(note.end)
            if mode == "readable":
                s = quantize(s, step)
                e = max(quantize(e, step), s + step)
            expected.append((note.pitch, float(s), float(e),
                             note.velocity if with_velocity else None))
    expected.sort()
    seen.sort()
    if len(expected) != len(seen):
        raise ValueError(f"변환 검증 실패: 음표 {len(expected)}개 → {len(seen)}개")
    max_error = 0.0
    for (p, s, e, v), (pp, ss, ee, vv) in zip(expected, seen):
        if p != pp or v != vv:
            raise ValueError(f"변환 검증 실패: 음높이/강약 {(p, v)} != {(pp, vv)}")
        max_error = max(max_error, abs(s - ss), abs(e - ee))
    if max_error > 1e-7:
        raise ValueError(f"변환 검증 실패: 시간차 {max_error:.8g}박")
    return max_error


def run(input_path: Path, output: Path, *, mode="precise", measures=True, measure_group=1,
        grid_den=16, middle_c=4, decimals=12, include_timbre=True,
        compact=False, with_velocity=False):
    data = extract_mxl(input_path) if input_path.suffix.lower() == ".mxl" else extract_midi(input_path)
    dsl, summary = make_dsl(data, mode=mode, measures=measures, grid_den=grid_den,
                            measure_group=measure_group,
                            middle_c=middle_c, decimals=decimals,
                            include_timbre=include_timbre, input_name=input_path.name,
                            with_velocity=with_velocity)
    if with_velocity:
        summary["warnings"] = [warning for warning in summary["warnings"]
                               if not warning.startswith("MIDI velocity")]
    summary["max_timing_error_beats"] = verify_output(
        dsl, data, mode=mode, grid_den=grid_den, middle_c=middle_c,
        with_velocity=with_velocity
    )
    if compact:
        compressed, summary["repeat_blocks"] = compact_dsl(dsl)
        if expand_loops(compressed) != expand_loops(dsl):
            raise ValueError("반복 압축 검증 실패: 명령 순서가 달라졌습니다.")
        verify_output(compressed, data, mode=mode, grid_den=grid_den,
                      middle_c=middle_c, with_velocity=with_velocity)
        summary["uncompressed_chars"] = len(dsl)
        summary["compressed_chars"] = len(compressed)
        dsl = compressed
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(dsl, encoding="utf-8")
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description="MIDI → Sequence DSL 변환")
    parser.add_argument("input", type=Path, help="입력 .mid / .midi / .mxl")
    parser.add_argument("-o", "--output", type=Path, help="저장할 .seq 경로 (기본: MIDI 옆)")
    parser.add_argument("--mode", choices=("precise", "readable"), default="precise")
    parser.add_argument("--grid", type=int, default=16, help="readable 격자: 기본 16분음표")
    parser.add_argument("--no-measures", action="store_true", help="네 마디 묶음 주석을 생략")
    parser.add_argument("--compact", action="store_true", help="반복 명령을 {N ...}로 무손실 압축")
    parser.add_argument("--with-velocity", action="store_true", help="음표마다 MIDI velocity를 /0..127로 기록")
    parser.add_argument("--middle-c", type=int, default=4, help="MIDI 60의 옥타브 (기본 C4)")
    parser.add_argument("--decimals", type=int, default=12, help="분모 값 소수점 자리수")
    parser.add_argument("--no-timbre", action="store_true", help="음색/ADSR 추정 코드를 생략")
    parser.add_argument("--json", action="store_true", help="요약을 JSON으로 출력")
    args = parser.parse_args(argv)
    if not args.input.is_file():
        parser.error(f"MIDI 파일을 찾을 수 없습니다: {args.input}")
    if args.decimals not in range(6, 16):
        parser.error("--decimals는 6~15여야 합니다")
    if args.input.suffix.lower() not in (".mid", ".midi", ".mxl"):
        parser.error(".mid, .midi 또는 .mxl 파일이 필요합니다")
    out = args.output or args.input.with_name(args.input.stem + f"_{args.mode}.seq")
    try:
        report = run(args.input, out, mode=args.mode, measures=not args.no_measures, measure_group=4,
                     grid_den=args.grid, middle_c=args.middle_c,
                     decimals=args.decimals, include_timbre=not args.no_timbre,
                     compact=args.compact, with_velocity=args.with_velocity)
    except (ValueError, OSError, EOFError) as exc:
        parser.exit(2, f"변환 실패: {exc}\n")
    report["output"] = str(out)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"저장 완료 (검증 통과): {out}\nMIDI 음표 {report['note_count']}개 → "
              f"연주 이벤트 {report['play_events']}개 / Seq {report['sequence_count']}개 / "
              f"마디 {report['measure_count']}개 / BPM {report['bpm']}")
        for warning in report["warnings"]:
            print("주의: " + warning)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
