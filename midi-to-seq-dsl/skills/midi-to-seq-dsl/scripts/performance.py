"""Read note events and annotations without rewriting the input file."""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from fractions import Fraction
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from convert import Note, TimeMap, mido


@dataclass(frozen=True)
class Sequence:
    key: str
    name: str
    notes: list[Note]
    drum: int | None = None
    program: int = 0


@dataclass
class Performance:
    credits: dict[str, str]
    lyrics: list[tuple[str, str]]
    sequences: list[Sequence]
    clock: TimeMap
    end_tick: int
    warnings: list[str]
    meters: list[tuple[int, int, int]]
    written_measure_lengths: list[Fraction] | None = None
    pickup_length: Fraction | None = None

    def seconds(self, tick: int | Fraction) -> Fraction:
        return self.clock.beat(tick) * self.clock.base_tempo / 1_000_000


    def measure_starts(self) -> list[Fraction]:
        if self.written_measure_lengths:
            tick = Fraction(0)
            starts = []
            for length in self.written_measure_lengths:
                starts.append(tick)
                tick += length * 4 * self.clock.ppq
            return starts
        # A meter event is an explicit boundary. Ordinary MIDI without one
        # starts on a 4/4 downbeat.
        starts = []
        for index, (tick, numerator, denominator) in enumerate(self.meters):
            end = self.meters[index + 1][0] if index + 1 < len(self.meters) else self.end_tick
            position = Fraction(tick)
            length = Fraction(4 * numerator * self.clock.ppq, denominator)
            if length <= 0:
                raise ValueError("MIDI has a nonpositive measure length.")
            if position == 0 and self.pickup_length:
                starts.append(position)
                position = self.pickup_length * 4 * self.clock.ppq
            while position < end:
                starts.append(position)
                position += length
        return starts


def text(value: str | None) -> str:
    return " ".join((value or "").replace("\x00", "").split())


def midi_text(value: str) -> str:
    try:
        return value.encode("latin1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return value


def read_midi(path: Path, staff_labels: list[tuple[str, bool]] | None = None) -> Performance:
    midi = mido.MidiFile(path)
    if midi.type == 2 or midi.ticks_per_beat <= 0:
        raise ValueError("Independent MIDI patterns and SMPTE divisions need separate playback timelines.")
    events = []
    tempos = []
    meter_changes = {0: (4, 4)}
    ports = defaultdict(int)
    lyrics = defaultdict(list)
    credits = {}
    end_tick = 0
    unsupported = set()
    for index, track in enumerate(midi.tracks):
        tick = 0
        for order, message in enumerate(track):
            tick += message.time
            if message.type == "set_tempo":
                tempos.append((tick, index, order, message.tempo))
            elif message.type == "time_signature":
                meter_changes[tick] = message.numerator, message.denominator
            elif message.type == "midi_port":
                ports[index] = message.port
            elif message.type == "lyrics":
                lyrics[index].append((tick, "single", midi_text(message.text)))
            elif message.type == "text":
                pair = re.fullmatch(
                    r"\s*(title|composer|lyricist|transcriber)\s*[:=]\s*(.+)",
                    midi_text(message.text), re.IGNORECASE,
                )
                if pair:
                    credits.setdefault(pair[1].lower(), text(pair[2]))
            elif message.type in {"note_on", "note_off", "control_change", "program_change",
                                  "pitchwheel", "polytouch", "aftertouch", "sysex"}:
                events.append((tick, index, order, ports[index], message))
        end_tick = max(end_tick, tick)
    if staff_labels is None and len(midi.tracks) > 1 and not any(
        msg.type in {"note_on", "note_off"} for msg in midi.tracks[0]
    ):
        if name := text(midi_text(midi.tracks[0].name)):
            credits.setdefault("title", name)

    programs = defaultdict(int)
    active = defaultdict(deque)
    held = defaultdict(list)
    sustained = set()
    tracks = defaultdict(list)
    zero_length = []
    warnings = []

    def close(note, tick):
        start, track, channel, pitch, velocity, program = note
        if tick == start:
            zero_length.append((track, channel, pitch, start))
            return
        tracks[(track, channel, program)].append(Note(start, tick, pitch, channel, velocity))

    def release(note, channel, tick):
        if channel in sustained:
            held[channel].append(note)
        else:
            close(note, tick)

    def pedal_up(channel, tick):
        sustained.discard(channel)
        for note in held.pop(channel, []):
            close(note, tick)

    for tick, index, _, port, msg in sorted(events, key=lambda item: item[:3]):
        if msg.type == "sysex":
            unsupported.add("SysEx")
            continue
        channel = port, msg.channel
        if msg.type == "program_change":
            programs[channel] = msg.program
            continue
        if msg.type == "control_change":
            if msg.control == 64:
                if msg.value >= 64:
                    sustained.add(channel)
                else:
                    pedal_up(channel, tick)
            elif msg.control in {120, 123}:
                if msg.control == 120:
                    pedal_up(channel, tick)
                for key, keys in active.items():
                    if key[:2] == channel:
                        while keys:
                            release(keys.popleft(), channel, tick)
            elif msg.control == 121:
                pedal_up(channel, tick)
            elif msg.value or msg.control not in {91, 93}:
                unsupported.add(f"CC{msg.control}")
            continue
        if msg.type not in {"note_on", "note_off"}:
            unsupported.add(msg.type)
            continue
        keys = active[(*channel, msg.note)]
        if msg.type == "note_on" and msg.velocity:
            keys.append((tick, index, msg.channel, msg.note, msg.velocity, programs[channel]))
            continue
        if not keys:
            warnings.append(f"Track {index + 1}, MIDI {msg.note}, tick {tick}: unmatched note-off.")
            continue
        note = next((note for note in keys if note[1] == index), keys[0])
        keys.remove(note)
        release(note, channel, tick)
    for channel in list(held):
        pedal_up(channel, end_tick)
        warnings.append("Sustain still active at the end was released at the MIDI end tick.")
    for keys in active.values():
        if keys:
            start, track, _, pitch, _, _ = keys[0]
            raise ValueError(f"Track {track + 1}, MIDI {pitch}, tick {start}: missing note-off.")
    if zero_length:
        sounding = {(track, channel, note.pitch, note.start)
                    for (track, channel, _), notes in tracks.items() for note in notes}
        for key in zero_length:
            if key not in sounding:
                track, _, pitch, start = key
                raise ValueError(f"Track {track + 1}, MIDI {pitch}, tick {start}: standalone zero-length note.")
        warnings.append(f"Ignored {len(zero_length)} zero-duration retriggers with an identical sounding onset.")
    if any(tempo == 0 for _, _, _, tempo in tempos):
        raise ValueError("A MIDI tempo value cannot be zero.")
    if unsupported:
        warnings.append("Playback timbre or controller details omitted: " + ", ".join(sorted(unsupported)) + ".")

    staff_offset = 0
    if staff_labels is not None:
        first_is_conductor = not any(index == 0 for index, _, _ in tracks)
        if len(midi.tracks) == len(staff_labels) + 1 and first_is_conductor:
            staff_offset = 1
        elif len(midi.tracks) != len(staff_labels):
            raise ValueError(
                f"MuseScore rendered {len(midi.tracks)} MIDI tracks for {len(staff_labels)} staves. "
                "Export MIDI with separate staff tracks or supply a compatible MuseScore version."
            )
    groups = []
    drums = defaultdict(list)
    counts = defaultdict(int)
    for track, channel, _ in tracks:
        counts[track, channel] += 1
    for (track, channel, program), notes in sorted(tracks.items()):
        name = text(midi_text(midi.tracks[track].name)) or f"Track {track + 1}, channel {channel + 1}"
        staff_drums = False
        if staff_labels is not None:
            name, staff_drums = staff_labels[track - staff_offset]
        if channel == 9 or staff_drums:
            for note in notes:
                drums[note.pitch].append(note)
        else:
            key = f"t{track + 1}c{channel + 1}"
            if counts[track, channel] > 1:
                key += f"p{program}"
            groups.append(Sequence(key, name, notes, program=program))
    for pitch, notes in sorted(drums.items()):
        groups.append(Sequence(f"d{pitch}", f"Drum · MIDI {pitch}", notes, pitch))
    warnings.append("Note velocities are not reproduced; instrument patches are approximated by synthesized presets.")
    if drums:
        warnings.append("Drums use synthesized presets. MIDI kit samples, choke groups and per-kit sounds are not copied.")
    if len(set(ports.values())) > 1 or any(ports.values()):
        warnings.append("MIDI ports were used for sustain and note pairing. Output uses one Wave Player mixer.")
    clock = TimeMap(midi.ticks_per_beat, [(tick, tempo) for tick, _, _, tempo in sorted(tempos)])
    verses = [(f"Track {index + 1}", syllables(sorted(items, key=lambda item: item[0]))) for index, items in sorted(lyrics.items())]
    meters = [(tick, *signature) for tick, signature in sorted(meter_changes.items())]
    return Performance(credits, verses, groups, clock, end_tick, list(dict.fromkeys(warnings)), meters)


def xml_text(el: ET.Element | None) -> str:
    return text("".join(el.itertext())) if el is not None else ""


def syllables(items):
    result = ""
    open_word = False
    for _, kind, value in items:
        value = " ".join(value.replace("\x00", "").split())
        if not value:
            continue
        if result and not open_word and kind not in {"middle", "end"} and value[0] not in ",.;:!?，。！？":
            result += " "
        result += value
        open_word = kind in {"begin", "middle"}
    return result


def native_measure_lengths(score: ET.Element):
    measures = score.findall("./Staff[1]/Measure")
    nominal = Fraction(1)
    lengths = []
    pickup = None
    for measure in measures:
        if measure.find("multiMeasureRest") is not None:
            continue
        meter = measure.find("./voice/TimeSig")
        if meter is None:
            meter = measure.find("TimeSig")
        if meter is not None:
            nominal = Fraction(int(meter.findtext("sigN", "4")), int(meter.findtext("sigD", "4")))
        length = Fraction(measure.get("len", str(nominal)))
        if length <= 0:
            raise ValueError("MuseScore has a nonpositive measure length.")
        if not lengths and length < nominal:
            pickup = length
        lengths.append(length)
    has_jumps = any(node.tag in {"startRepeat", "endRepeat", "Jump", "Volta"} or
                    (node.tag == "Spanner" and node.get("type") == "Volta") for node in score.iter())
    return (None if has_jumps else lengths), pickup


def read_mscz(path: Path):
    with ZipFile(path) as archive:
        container = ET.fromstring(archive.read("META-INF/container.xml"))
        rootfile = next((node.get("full-path") for node in container.findall(".//{*}rootfile")
                         if (node.get("full-path") or "").lower().endswith(".mscx")), None)
        if rootfile is None:
            raise ValueError("MSCZ container does not identify a native MSCX score.")
        root = ET.fromstring(archive.read(rootfile))
    score = root.find("Score")
    if score is None:
        raise ValueError("MSCZ has no main score.")
    meta = {node.get("name", "").casefold(): xml_text(node) for node in score.findall("metaTag")}
    by_style = {xml_text(node.find("style")).casefold(): xml_text(node.find("text"))
                for node in score.findall("./Staff/VBox/Text")}
    credits = {
        "title": meta.get("worktitle") or meta.get("movementtitle") or by_style.get("title", ""),
        "composer": meta.get("composer") or by_style.get("composer", ""),
        "lyricist": meta.get("lyricist") or meta.get("poet") or by_style.get("lyricist", ""),
        "transcriber": meta.get("transcriber") or by_style.get("transcriber", ""),
    }
    labels = {}
    for part in score.findall("Part"):
        staves = part.findall("Staff")
        instrument = part.find("Instrument")
        names = ([part.findtext("trackName")] + ([instrument.get("id"), instrument.findtext("instrumentId"),
                  instrument.findtext("longName")] if instrument is not None else []))
        name = next((text(value) for value in names if text(value)), "Staff")
        piano = len(staves) == 2 and any("piano" in text(value).casefold() for value in names)
        drums = instrument is not None and (
            instrument.findtext("useDrumset") == "1" or instrument.find("Drum") is not None
        )
        for index, staff in enumerate(staves):
            subgroup = staff.find("StaffType")
            staff_drums = drums or (subgroup is not None and subgroup.get("group") == "percussion")
            label = name
            if piano:
                label += " RH" if index == 0 else " LH"
            elif len(staves) > 1:
                label += f" {index + 1}"
            labels[staff.get("id")] = label, staff_drums
    staves = score.findall("Staff")
    lyric_parts = defaultdict(list)
    for staff in staves:
        staff_id = staff.get("id")
        for measure_no, measure in enumerate(staff.findall("Measure")):
            voices = measure.findall("voice") or [measure]
            for voice_no, voice in enumerate(voices):
                for lyric in voice.findall(".//Lyrics"):
                    value = xml_text(lyric.find("text"))
                    if value:
                        verse = int(lyric.findtext("no", "0"))
                        key = (staff_id, voice_no + 1, verse + 1)
                        lyric_parts[key].append((measure_no, lyric.findtext("syllabic", "single"), value))
    lyric_lines = []
    seen = set()
    for (staff_id, voice, verse), items in lyric_parts.items():
        value = syllables(items)
        if value and (verse, value) not in seen:
            label = labels.get(staff_id, (f"Staff {staff_id}", False))[0]
            lyric_lines.append((f"{label}, verse {verse}" + (f", voice {voice}" if voice > 1 else ""), value))
            seen.add((verse, value))
    staff_labels = [labels.get(staff.get("id"), (f"Staff {i + 1}", False))
                    for i, staff in enumerate(staves)]
    measures, pickup = native_measure_lengths(score)
    return credits, lyric_lines, staff_labels, measures, pickup


def find_musescore(explicit: str | None) -> str:
    if explicit:
        executable = shutil.which(explicit) or (str(Path(explicit).resolve()) if Path(explicit).is_file() else "")
        if not executable:
            raise ValueError(f"MuseScore executable not found: {explicit}")
        return executable
    for name in ("musescore4", "mscore4", "MuseScore4", "MuseScore3", "musescore3", "mscore3", "mscore", "musescore"):
        if executable := shutil.which(name):
            return executable
    candidates = [
        "/Applications/MuseScore 4.app/Contents/MacOS/mscore",
        "/Applications/MuseScore Studio.app/Contents/MacOS/mscore",
        "/Applications/MuseScore 3.app/Contents/MacOS/mscore",
    ]
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        if directory := os.environ.get(variable):
            candidates.extend(str(Path(directory) / path) for path in (
                "MuseScore Studio 4/bin/MuseScore4.exe", "MuseScore 4/bin/MuseScore4.exe",
                "MuseScore 3/bin/MuseScore3.exe",
            ))
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    raise ValueError("MuseScore is required to render MSCZ playback. Set --musescore to the matching executable.")


def load_performance(path: Path, musescore: str | None = None) -> Performance:
    suffix = path.suffix.lower()
    if suffix in {".mid", ".midi"}:
        return read_midi(path)
    if suffix != ".mscz":
        raise ValueError("Expected an MSCZ or Standard MIDI file.")
    credits, lyrics, labels, measures, pickup = read_mscz(path)
    exe = find_musescore(musescore)
    with TemporaryDirectory(prefix="wave-score-") as directory:
        exported = Path(directory) / "playback.mid"
        config = Path(directory) / "config"
        config.mkdir()
        env = os.environ.copy()
        if os.name == "posix" and sys.platform.startswith("linux") and not (
            env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")
        ):
            env.setdefault("QT_QPA_PLATFORM", "offscreen")
        result = subprocess.run(
            [exe, "-c", str(config), "-o", str(exported), str(path.resolve())],
            capture_output=True, text=True, errors="replace", timeout=180, env=env,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if result.returncode or not exported.is_file():
            raise ValueError("MuseScore MIDI export failed. Check score version and --musescore. "
                             + (result.stderr or result.stdout).strip()[-500:])
        performance = read_midi(exported, labels)
    performance.credits.update({key: value for key, value in credits.items() if value})
    performance.lyrics = lyrics
    performance.written_measure_lengths = measures
    performance.pickup_length = pickup
    return performance
