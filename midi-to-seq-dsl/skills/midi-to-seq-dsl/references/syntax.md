# Wave Player syntax used by MIDI conversion

Source of truth: `rokaf-wave-player/original.html`, `MusicMaker.createMusic`.

```text
- Seq 1
~sin1:1 +sin1.002:0.18 +sin2.003:0.32 +sin3.009:0.13 +sin4.018:0.07 +sin5.03:0.035
!a3 !d500 !s10 !r180 *bpm120
c4/80 e4/110 4 g4/95 2 2 d4/90 4
{3 c4 4 4 d4 4 4 # e4 4 4}
```

- At `*bpm120`, 4 player units equal one quarter note, 2 an eighth note, and 1 a sixteenth note. Values may be positive decimals. They are durations, not denominators.
- Pitches followed by a numeric token start together at the current channel time and receive that duration. The note command does **not** advance channel time. Thus `c4 4 g4 2 2` starts C and G together, then advances two units. A numeric token with no pending pitches advances time. Repeating a previous length with `0` is supported by the player, but generated code uses explicit lengths to avoid state ambiguity.
- One `Seq` can represent notes of different lengths starting together or overlapping at different times. Group equal-start/equal-end notes into a chord; write separate note-length commands for different end times, followed by the delay to the next onset. Multiple commands may be on one line.
- `{N A B}` repeats its body N times. `#` inside a loop skips the rest of the **current** loop body when one iteration remains. Thus `{2 A # B}` expands to `A B A`; `{3 A # B}` expands to `A B A B A`. `#2` skips the suffix when two iterations remain. Nested loops are supported. Only compress complete onset frames, preserving their delay tokens.
- `$` begins a comment; comments do not affect playback. `- Seq N` starts an independent channel, and channels share time zero. The sine-wave blend and ADSR are score code inside the single HTML player. `c4/80` encodes per-note MIDI velocity. `MIDI 60` maps to `c4` by default.
- MIDI tempo changes are flattened into real time at one output BPM. `--mode readable` quantizes onsets and releases and is therefore lossy. Pedal, pitch bend, program changes, and percussion timbres are not generally representable.
- `.mxl` input is read directly as MusicXML: `backup`/`forward` position voices, `chord` shares an onset, and `tie` segments become one sustained note. Tempo and `sound dynamics` are applied at their score positions. MXL grace notes without a playback duration receive a short 1/8-beat approximation. MXL dynamics are sparse and do not reconstruct per-note MIDI velocity.

- Compression policy: do not emit `{1 ...}` or a partial loop whose suffix executes only once (such as `{2 A # B}`). Require at least 12 characters and 10% saved; keep every note and delay unchanged. Choose the smallest positive integer tempo multiplier needed for ordinary notes to meet the actual editor grid; scale BPM and all times together. Tuplets may divide the default four cells with fractional lengths and must not force integer scaling.
