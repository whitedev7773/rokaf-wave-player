#!/usr/bin/env python3
"""Generate compact scores for ROKAF Wave Player and verify their note schedule."""
from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import defaultdict
from fractions import Fraction
from functools import lru_cache
import json
import os
from math import gcd, lcm
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile
import textwrap
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from convert import NAMES
from performance import load_performance, text
from presets import preset_for, half_frequency


LIMIT = 15
MEASURE_GROUP_SIZE = 4
SAMPLE_RATE = 44100
TOLERANCE = 0.0005  # 0.5 ms absolute onset/release bound for readable time tokens
CREDITS = {"title": "곡", "composer": "작곡", "lyricist": "작사", "transcriber": "채보"}
PITCH = re.compile(r"([a-g]#?)([0-9]*)")
NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?")
TEMPO = re.compile(r"\*(bpm)?([0-9]+(?:\.[0-9]+)?)")
SENTENCE = re.compile(r"""(?:(?<!\b[A-Z])(?<!\bMr)(?<!\bMs)(?<!\bDr)[.!?…]+[”’"')]*\s+|[。！？]+[」』”’]*\s*)""")


def lyric_lines(value: str, width: int = 88) -> list[str]:
    if "\n" in value:
        return [line for paragraph in value.splitlines() for line in lyric_lines(paragraph, width)]
    sentences = []
    start = 0
    for match in SENTENCE.finditer(value):
        sentences.append(value[start:match.end()].strip())
        start = match.end()
    sentences.append(value[start:].strip())
    return [line for sentence in sentences if sentence
            for line in textwrap.wrap(sentence, width=width, break_long_words=False,
                                      break_on_hyphens=False)]


def finite_decimal(value: Fraction) -> str | None:
    """Give the exact shortest plain decimal, if it terminates."""
    denominator = value.denominator
    twos = fives = 0
    while denominator % 2 == 0:
        denominator //= 2
        twos += 1
    while denominator % 5 == 0:
        denominator //= 5
        fives += 1
    if denominator != 1:
        return None
    precision = max(twos, fives)
    if not precision:
        return str(value.numerator)
    base = 10 ** precision
    whole, fraction = divmod(value.numerator * base // value.denominator, base)
    return f"{whole}.{fraction:0{precision}d}".rstrip("0")


def duration(value: Fraction, unit: Fraction) -> str:
    units = value / unit
    if units <= 0:
        raise ValueError("Duration must be positive.")
    exact = finite_decimal(units)
    if exact is not None:
        return exact
    from decimal import Decimal, localcontext
    with localcontext() as ctx:
        ctx.prec = 50
        token = format(Decimal(units.numerator) / Decimal(units.denominator), ".12f").rstrip("0").rstrip(".")
    if Fraction(token) <= 0:
        raise ValueError("Duration rounded to zero.")
    return token


def pitch_code(pitch: int, shift: int) -> str:
    octave, step = divmod(pitch + shift - 12, 12)
    return f"{NAMES[step]}{octave or ''}"


def escapes(frames: tuple[str, ...], i: int, size: int, count: int) -> list[int]:
    """Lengths matching a prefix of a loop after its full passes."""
    start = i + count * size
    stop = min(size - 1, len(frames) - start)
    same = 0
    while same < stop and frames[i + same] == frames[start + same]:
        same += 1
    # The longest match consumes every reusable frame and pays the same separator cost.
    return [same] if same else []


def compressor():
    @lru_cache(maxsize=2048)
    def pack(frames: tuple[str, ...], depth: int = 0) -> str:
        out = []
        i = 0
        locations = defaultdict(list)
        lengths = [0]
        for position, frame in enumerate(frames):
            locations[frame].append(position)
            lengths.append(lengths[-1] + len(frame) + 1)
        while i < len(frames):
            best = (0, 1, frames[i])
            same = locations[frames[i]]
            limit = min(len(frames) - 1, i + 64)
            nearby = same[bisect_right(same, i):bisect_right(same, limit)]
            farther = same[bisect_right(same, limit):bisect_right(same, (len(frames) + i) // 2)]
            # Repeated larger phrases are worth checking as well as short figures.
            for after in nearby + (farther[:16] + farther[-16:] if len(farther) > 32 else farther):
                size = after - i
                body = frames[i:after]
                count = 1
                while frames[i + count * size:i + (count + 1) * size] == body:
                    count += 1
                raw = lengths[i + count * size] - lengths[i]
                if count >= 2 and raw > best[0]:
                    inner = pack(body, depth + 1) if size > 1 and depth < 1 else " ".join(body)
                    encoded = f"{{{count} {inner} }}"
                    gain = raw - 1 - len(encoded)
                    if gain >= 12 and gain >= raw * 0.1 and gain > best[0]:
                        best = gain, size * count, encoded
                for prefix in (escapes(frames, i, size, count) if count >= 2 else []):
                    end = i + count * size + prefix
                    left = pack(body[:prefix], depth + 1) if depth < 1 else " ".join(body[:prefix])
                    right = pack(body[prefix:], depth + 1) if depth < 1 else " ".join(body[prefix:])
                    encoded = f"{{{count + 1} {left} ; {right} }}"
                    gain = lengths[end] - lengths[i] - 1 - len(encoded)
                    if gain >= 12 and gain >= (lengths[end] - lengths[i] - 1) * 0.1 and gain > best[0]:
                        best = gain, size * count + prefix, encoded
            out.append(best[2])
            i += best[1]
        return " ".join(out)
    return pack


def tempo_decimal_places(token: str) -> int:
    return len(token.partition(".")[2])


def timing_options(positions: list[Fraction], original_bpm: Fraction | None = None) -> dict[Fraction, str]:
    denominator = lcm(*(value.denominator for value in positions))
    numerator = gcd(*(value.numerator * (denominator // value.denominator) for value in positions))
    quantum = Fraction(numerator, denominator)

    # At *bpmB, one player unit is 15/B seconds. Choosing B from the
    # common time denominator guarantees integer times even for triplets.
    integer_bpm_unit = Fraction(gcd(quantum.numerator, 15), quantum.denominator)
    candidates = {}
    ratio = original_bpm * quantum / 15 if original_bpm else Fraction(1)
    whole, remainder = divmod(ratio.numerator, ratio.denominator)
    nearest_multiplier = max(1, whole + (2 * remainder > ratio.denominator))
    near_original_unit = 15 / original_bpm if original_bpm else quantum / nearest_multiplier
    for unit in dict.fromkeys((near_original_unit, quantum, integer_bpm_unit, quantum / 2, quantum / 4,
                               Fraction(1, 10), Fraction(1, 8), Fraction(1, 1000))):
        if unit != near_original_unit and (quantum / unit).denominator != 1:
            continue
        if unit == Fraction(1, 10):
            candidates[unit] = ""
            continue
        # A fractional BPM must not force microsecond-sized integer notes.
        # Up to twelve decimal places bound accumulated drift; decode/player checks
        # still enforce TOLERANCE against the unrounded source timeline.
        bpm_value = 15 / unit
        from decimal import Decimal, localcontext
        with localcontext() as ctx:
            ctx.prec = 50
            value_decimal = Decimal(bpm_value.numerator) / Decimal(bpm_value.denominator)
            bpm_text = format(value_decimal, ".12f").rstrip("0").rstrip(".")
            for places in range(13):
                token = format(value_decimal, f".{places}f")
                if "." in token:
                    token = token.rstrip("0").rstrip(".")
                if Fraction(token) <= 0:
                    continue
                drift = max(positions) * abs((15 / Fraction(token)) / unit - 1)
                if drift <= Fraction(1, 800_000_000):
                    bpm_text = token
                    break
        tokens = ["*bpm" + bpm_text]
        if (ms := finite_decimal(unit * 1000)) is not None:
            tokens.append("*" + ms)
        if (bpm := finite_decimal(15 / unit)) is not None:
            tokens.append("*bpm" + bpm)
        if tokens:
            candidates[unit] = min(tokens, key=lambda token: (not token.startswith("*bpm"), len(token)))
    return candidates


def measure_groups(performance, starts):
    return [(performance.seconds(starts[i]), f"$ {i + 1}-{min(i + MEASURE_GROUP_SIZE, len(starts))}마디")
            for i in range(0, len(starts), MEASURE_GROUP_SIZE)]


def body_tokens(body):
    return [token for line in body.splitlines() for token in line.partition("$")[0].split()]


def make_channel(performance, sequence, tail_start, tail_end, pack, clocks, groups):
    notes = [(note.pitch, performance.seconds(note.start), performance.seconds(note.end))
             for note in sequence.notes]
    onsets = defaultdict(lambda: defaultdict(list))
    for pitch, start, end in notes:
        if end - start < Fraction(1, SAMPLE_RATE):
            raise ValueError(f"{sequence.key}: note duration is shorter than one Wave Player sample.")
        onsets[start][end - start].append(pitch)
    shift = 12 if sequence.drum is None and min(p[0] for p in notes) < 12 else 0
    if sequence.drum is not None and sequence.drum < 12:
        shift = 12
    waveform = preset_for(sequence.program, sequence.drum)
    if shift:
        waveform = half_frequency(waveform)
    if sequence.drum is not None:
        waveform += " !0.708"  # approximately -3 dB, then verify in the actual mixer
    starts = sorted(onsets)
    all_positions = [Fraction(0), *starts]
    if any(0 < b - a < Fraction(1, 1_000_000) for a, b in zip(all_positions, all_positions[1:])):
        raise ValueError(f"{sequence.key}: Wave Player reuses the previous duration for delays below one microsecond.")
    if tail_end is not None:
        starts = sorted(set(starts) | {tail_start})
    candidates = {}
    boundaries = [start for start, _ in groups]
    for unit, clock in clocks.items():
        # Round absolute boundaries, not each delay. Tuplet errors therefore
        # alternate/cancel instead of accumulating throughout the score.
        source_starts = sorted({start for _, start, _ in notes})
        for places in range(3, 7):
            factor = 10 ** places
            def snap(value):
                return Fraction(round(value / unit * factor), factor) * unit
            if (len({snap(t) for t in source_starts}) == len(source_starts)
                    and all(snap(e) - snap(b) >= Fraction(1, SAMPLE_RATE) for _, b, e in notes)
                    and max(abs(snap(t) - t) for _, b, e in notes for t in (b, e)) < Fraction(1, 2500)):
                break
        else:
            raise ValueError(f"{sequence.key}: readable time tokens cannot preserve note boundaries within 0.5 ms.")
        rounded_onsets = defaultdict(lambda: defaultdict(list))
        for pitch, begin, end in notes:
            rounded_onsets[snap(begin)][snap(end) - snap(begin)].append(pitch)
        starts = sorted(rounded_onsets)
        tail_begin = snap(tail_start) if tail_end is not None else None
        tail_stop = snap(tail_end) if tail_end is not None else None
        if tail_end is not None:
            if tail_stop <= tail_begin:
                raise ValueError("Readable rounding collapsed the final silent tail.")
            starts = sorted(set(starts) | {tail_begin})
        for zeros in (False, True):
            previous = None
            timings = {}

            def emit(value):
                nonlocal previous
                code = timings.get(value)
                if code is None:
                    code = timings[value] = duration(value, unit)
                use_zero = zeros and code == previous and len(code) > 1
                previous = code
                return "0" if use_zero else code

            frames = defaultdict(list)
            initial = []
            if waveform:
                initial.append(waveform)
            if clock:
                initial.append(clock)
            if starts[0] > 0:
                initial.append(emit(starts[0]))
            for i, start in enumerate(starts):
                group = bisect_right(boundaries, start) - 1 if groups else 0
                chunk = frames[group]
                for length, pitches in sorted(rounded_onsets[start].items()):
                    chord = " ".join(pitch_code(pitch, shift) for pitch in sorted(pitches))
                    chunk.append(chord + " " + emit(length))
                if start == tail_begin and tail_end is not None:
                    chunk.append("!0 c4 " + emit(tail_stop - tail_begin))
                if i + 1 < len(starts):
                    chunk.append(emit(starts[i + 1] - start))
            if groups:
                raw_lines = [" ".join(initial)] if initial else []
                pack_lines = raw_lines.copy()
                for group, chunk in frames.items():
                    raw_lines += [groups[group][1], " ".join(chunk)]
                    pack_lines += [groups[group][1], pack(tuple(chunk))]
                uncompressed = "\n".join(raw_lines)
                encoded = "\n".join(pack_lines)
            else:
                chunk = frames[0]
                uncompressed = " ".join(initial + chunk)
                encoded = " ".join(initial + [pack(tuple(chunk))])
            best = candidates.get(unit)
            if best is None or len(encoded) < len(best[0]):
                candidates[unit] = encoded, uncompressed, notes, shift, tail_start, tail_end
    return candidates


def parse_loop(tokens):
    root = []
    stack = [root]
    for token in tokens:
        if token.startswith("{"):
            if not re.fullmatch(r"\{[1-9][0-9]*", token):
                raise ValueError(f"Invalid loop: {token}")
            body = []
            stack[-1].append((int(token[1:]), body))
            stack.append(body)
        elif token == "}":
            if len(stack) < 2:
                raise ValueError("Unexpected loop close.")
            stack.pop()
        elif token == ";" and len(stack) == 1:
            raise ValueError("Loop exit outside a loop.")
        else:
            stack[-1].append(token)
    if len(stack) != 1:
        raise ValueError("Unclosed loop.")
    return root


def expand(nodes, passes=1):
    for remaining in range(passes, 0, -1):
        for item in nodes:
            if item == ";":
                if remaining == 1:
                    break
            elif isinstance(item, tuple):
                count, body = item
                yield from expand(body, count)
            else:
                yield item


def decode(body: str, shift: int):
    clock = Fraction(0)
    prior = None
    unit = Fraction(1, 10)
    pending = []
    notes = []
    silence = []
    muted = False
    for token in expand(parse_loop(body_tokens(body))):
        if match := PITCH.fullmatch(token):
            pending.append(NAMES.index(match[1]) + 12 * (int(match[2] or "0") + 1))
        elif NUMBER.fullmatch(token):
            value = Fraction(token) * unit
            if not value:
                if prior is None:
                    raise ValueError("Zero duration has no predecessor.")
                value = prior
            prior = value
            if pending:
                if muted:
                    silence.extend((pitch, clock, clock + value) for pitch in pending)
                else:
                    notes.extend((pitch - shift, clock, clock + value) for pitch in pending)
                pending = []
            else:
                clock += value
        elif re.fullmatch(r"[~+](?:sin|tri|saw|sqr|noise)(?:[0-9.]+)?(?::[0-9.]+)?|![adsr][0-9.]+|![0-9.]+", token) or TEMPO.fullmatch(token):
            if pending:
                raise ValueError("Control command within a chord.")
            if tempo := TEMPO.fullmatch(token):
                value = Fraction(tempo[2])
                if value <= 0:
                    raise ValueError("Invalid tempo.")
                unit = 15 / value if tempo[1] else value / 1000
            if token == "!0":
                muted = True
        else:
            raise ValueError(f"Unsupported token in generated score: {token}")
    if pending:
        raise ValueError("Chord missing its duration.")
    return notes, silence


def compare(actual, expected):
    actual, expected = sorted(actual), sorted(expected)
    if len(actual) != len(expected):
        raise ValueError(f"Different note counts: {len(actual)} versus {len(expected)}.")
    worst = 0.0
    for (pitch, start, end), (p, s, e) in zip(actual, expected):
        if pitch != p:
            raise ValueError(f"Pitch mismatch: {pitch} versus {p}.")
        worst = max(worst, abs(float(start - s)), abs(float(end - e)))
    if worst > TOLERANCE:
        raise ValueError(f"Timing mismatch: {worst:.9g} seconds.")
    return worst


def verify_player(player, score, channels):
    node = shutil.which("node")
    if not node:
        raise ValueError("Node.js is required when using --player.")
    script = Path(__file__).with_name("check-player.cjs")
    proc = subprocess.run([node, str(script), str(player)], input=score, encoding="utf-8",
                          capture_output=True, timeout=60)
    if proc.returncode:
        raise ValueError("Wave Player parser check failed: " + (proc.stderr or proc.stdout).strip())
    observed = json.loads(proc.stdout)
    if len(observed) != len(channels):
        raise ValueError("Wave Player parsed a different number of sequences.")
    error = 0.0
    for got, (_, _, notes, shift, tail_start, tail_end) in zip(observed, channels):
        normal = [(scale + 12 - shift, start, end) for scale, start, end, volume in got if volume]
        silent = [(scale + 12, start, end) for scale, start, end, volume in got if not volume]
        error = max(error, compare(normal, notes),
                    compare(silent, [(60, tail_start, tail_end)] if tail_end is not None else []))
    return error


def selected_sequences(sequences, keep_drums):
    if keep_drums is None:
        return sequences
    requested = set(keep_drums)
    available = {seq.key for seq in sequences if seq.drum is not None}
    if invalid := requested - available:
        raise ValueError("Unknown drum sequence IDs: " + ", ".join(sorted(invalid)))
    return [seq for seq in sequences if seq.drum is None or seq.key in requested]


def build(performance, credits, lyrics, sequences, player=None, *, group_measures=False, tempo_multiplier=1):
    if not isinstance(tempo_multiplier, int) or isinstance(tempo_multiplier, bool) or tempo_multiplier < 1:
        raise ValueError("Tempo multiplier must be a positive integer.")
    if not sequences:
        raise ValueError("There are no selected playable notes.")
    total = performance.seconds(performance.end_tick)
    last_release = max(performance.seconds(note.end) for seq in sequences for note in seq.notes)
    tail_end = total if total - last_release >= Fraction(1, SAMPLE_RATE) else None
    pack = compressor()
    error = 0.0
    original_chars = 0
    header = [f"$ {credits['title']}"] + [
        f"$ {CREDITS[key]} {credits[key]}" for key in ("composer", "lyricist", "transcriber")
    ]
    for label, verse in lyrics:
        if len(lyrics) > 1:
            header.append(f"$ {label}")
        header.extend(f"$ {line}" for line in lyric_lines(verse))
    ticks = {tick for seq in sequences for note in seq.notes for tick in (note.start, note.end)}
    positions = [performance.seconds(tick) for tick in ticks]
    if tail_end is not None:
        positions.append(tail_end)
    original_bpm = Fraction(60_000_000, performance.clock.base_tempo)
    representation_bpm = original_bpm * tempo_multiplier
    clocks = timing_options(positions, representation_bpm)
    bar_starts = performance.measure_starts() if group_measures else []
    groups = measure_groups(performance, bar_starts)
    choices = [
        make_channel(performance, seq, last_release, tail_end if i == len(sequences) else None,
                     pack, clocks, groups)
        for i, seq in enumerate(sequences, 1)
    ]
    unit = min(clocks, key=lambda candidate: (
        abs(15 / candidate - representation_bpm),
        -candidate,  # tie: smallest exact positive integer durations
        sum(len(choice[candidate][0]) for choice in choices),
    ))
    channels = [choice[unit] for choice in choices]
    output = list(header)
    for i, (seq, channel) in enumerate(zip(sequences, channels), 1):
        encoded, raw, expected, shift, start, end = channel
        if list(expand(parse_loop(body_tokens(encoded)))) != body_tokens(raw):
            raise ValueError(f"Compression changed the tokens for {seq.key}.")
        notes, silent = decode(encoded, shift)
        error = max(error, compare(notes, expected),
                    compare(silent, [(60, start, end)] if end is not None else []))
        heading = f"- Seq {i}"
        output += [heading, encoded]
        original_chars += len(heading) + len(raw) + 2
    score = "\n".join(output) + "\n"
    return score, {
        "max_note_timing_error_seconds": error,
        "player_max_note_timing_error_seconds": verify_player(player, score, channels) if player else None,
        "input_end_seconds": float(total),
        "shared_unit_ms": float(unit * 1000),
        "tempo_command": clocks[unit] or "*100",
        "source_bpm": float(original_bpm),
        "tempo_multiplier": tempo_multiplier,
        "measure_group_size": MEASURE_GROUP_SIZE if group_measures else None,
        "silent_tail_generated": tail_end is not None,
        "readable_time_decimal_places": "3 by default; up to 6 only when needed",
        "timing_tolerance_seconds": TOLERANCE,
        "drum_default_gain": 0.708,
        "uncompressed_characters": original_chars + sum(len(line) + 1 for line in header),
        "characters": len(score),
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("input", type=Path)
    cli.add_argument("-o", "--output", type=Path, help="Output path (default: input name with .txt).")
    cli.add_argument("--inspect", action="store_true", help="Print metadata, lyrics and candidate sequence IDs.")
    cli.add_argument("--musescore", help="MuseScore executable name or absolute path.")
    cli.add_argument("--player", type=Path, help="Local ROKAF HTML for actual MusicMaker parser validation.")
    for key in CREDITS:
        cli.add_argument("--" + key)
    cli.add_argument("--lyrics", choices=("include", "omit"), default="include")
    cli.add_argument("--lyrics-file", type=Path, help="UTF-8 lines with approved sentence boundaries.")
    cli.add_argument("--keep-drums", nargs="*", metavar="ID", help="Keep these drum IDs after an explicit selection.")
    cli.add_argument("--allow-overflow", action="store_true", help="Emit an over-limit draft.")
    cli.add_argument("--group-measures", action="store_true", help="Label blocks of four measures.")
    cli.add_argument("--tempo-multiplier", type=int, default=1,
                     help="Positive integer BPM/time-unit scale chosen from the source's regular-note grid.")
    cli.add_argument("--use-defaults", action="store_true",
                     help="Continue without missing lyrics and keep all unspecified drum sequences.")
    cli.add_argument("--overwrite", action="store_true")
    args = cli.parse_args(argv)
    try:
        performance = load_performance(args.input, args.musescore)
        credits = {key: text(getattr(args, key)) or performance.credits.get(key) or
                   (args.input.stem if key == "title" else "미상") for key in CREDITS}
        credits["title"] = text(credits["title"])
        lyrics = [(label, value) for label, value in performance.lyrics if value]
        if args.lyrics_file:
            lines = args.lyrics_file.read_text(encoding="utf-8-sig").splitlines()
            approved = [text(line) for line in lines if text(line)]
            lyrics = [("", "\n".join(approved))] if approved else []
        sequences = selected_sequences(performance.sequences, args.keep_drums)
        limits = {"sequence_count": len(sequences), "limit": LIMIT, "over_limit": len(sequences) > LIMIT,
                  "sequences": [{"id": seq.key, "name": seq.name, "drum_note": seq.drum, "program": seq.program if seq.drum is None else None,
                                 "notes": len(seq.notes)} for seq in sequences]}
        report = {"credits": credits, "lyrics_available": bool(lyrics),
                  "lyrics": [{"part": label, "text": value} for label, value in lyrics],
                  **limits, "warnings": list(performance.warnings)}
        if not args.inspect:
            if not lyrics and args.lyrics != "omit" and not args.use_defaults:
                raise ValueError("No note lyrics found. Use --lyrics omit or proceed with --use-defaults.")
            if limits["over_limit"] and not (args.allow_overflow or args.use_defaults):
                raise ValueError("More than 15 sequences. Inspect drum IDs and ask which to keep, or emit an overflow draft.")
            output = args.output or args.input.with_suffix(".txt")
            if output.resolve() == args.input.resolve() or output.suffix.lower() not in {".txt", ".seq"}:
                raise ValueError("Output must be a separate .txt or .seq file.")
            if output.exists() and not args.overwrite:
                raise ValueError(f"Output already exists: {output}")
            score, result = build(performance, credits, lyrics if args.lyrics == "include" else [],
                                  sequences, args.player, group_measures=args.group_measures,
                                  tempo_multiplier=args.tempo_multiplier)
            output.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=output.parent, suffix=".tmp", delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(score.encode("utf-8"))
            try:
                if args.overwrite:
                    temporary.replace(output)
                else:
                    # Publish only if the destination was not created while converting.
                    os.link(temporary, output)
            finally:
                temporary.unlink(missing_ok=True)
            report.update(result, output=str(output.resolve()), draft=limits["over_limit"],
                          defaults_used=args.use_defaults,
                          omitted_sequences=[seq.key for seq in performance.sequences if seq not in sequences])
        print(json.dumps(report, ensure_ascii=False))
        return 0
    except (BadZipFile, ParseError, ValueError, KeyError, OSError, EOFError, subprocess.TimeoutExpired) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
