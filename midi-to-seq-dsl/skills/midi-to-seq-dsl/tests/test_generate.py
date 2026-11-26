import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from convert import mido
from generate import body_tokens, compressor, decode, lyric_lines, main
from performance import load_performance


class ScoreTests(unittest.TestCase):
    def test_nested_repeats_and_lyrics(self):
        notes = ("c4 12", "12") * 8
        commands = (notes + ("e4 12", "12")) * 6
        packed = compressor()(commands)
        self.assertIn("{6 {8", packed)
        self.assertEqual(decode(packed, 0), decode(" ".join(commands), 0))
        self.assertEqual(lyric_lines("Hello world. Come with me! 안녕。다시 만나."),
                         ["Hello world.", "Come with me!", "안녕。", "다시 만나."])

    def test_piano_sustain_drum_choices_and_drafts(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            midi_file = directory / "quartet.mid"
            midi = mido.MidiFile(ticks_per_beat=480)
            for channel, pitch in ((0, 60), (0, 0), (9, 35)):
                track = midi.add_track("Piano" if channel == 0 else "Drums")
                if pitch == 60:
                    track.append(mido.Message("control_change", channel=0, control=64, value=127))
                pitches = [pitch] if channel == 0 else range(35, 51)
                for key in pitches:
                    track.append(mido.Message("note_on", channel=channel, note=key, velocity=100))
                for i, key in enumerate(pitches):
                    track.append(mido.Message("note_off", channel=channel, note=key,
                                              time=480 if i == 0 else 0))
                if pitch == 60:
                    track.append(mido.MetaMessage("set_tempo", tempo=750000))
                    track.append(mido.Message("control_change", channel=0, control=64, value=0, time=480))
                    track.append(mido.MetaMessage("end_of_track", time=120))
            midi.save(midi_file)
            original = midi_file.read_bytes()
            result = load_performance(midi_file)
            self.assertEqual([seq.key for seq in result.sequences[:2]], ["t1c1", "t2c1"])
            self.assertEqual([seq.notes[0].end for seq in result.sequences[:2]], [960, 960])
            self.assertEqual([seq.drum for seq in result.sequences[2:]], list(range(35, 51)))

            def run(*args):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    status = main([str(midi_file), *args])
                return status, json.loads(out.getvalue()) if status == 0 else err.getvalue()

            options = ["--player", os.environ["ROKAF_TEST_HTML"]] if "ROKAF_TEST_HTML" in os.environ else []
            self.assertIn("No note lyrics", run()[1])
            self.assertIn("More than 15", run("--lyrics", "omit")[1])
            draft = directory / "draft.txt"
            status, report = run("-o", str(draft), "--use-defaults", *options)
            self.assertEqual(status, 0, report)
            self.assertTrue(report["draft"])
            self.assertTrue(report["defaults_used"])
            self.assertEqual(report["omitted_sequences"], [])
            self.assertEqual(report["sequence_count"], 18)
            status, report = run("--lyrics", "omit", *options, "--keep-drums",
                                 *(f"d{p}" for p in range(35, 48)))
            self.assertEqual(status, 0, report)
            self.assertFalse(report["draft"])
            self.assertEqual(report["sequence_count"], 15)
            self.assertEqual(report["omitted_sequences"], ["d48", "d49", "d50"])
            self.assertTrue(report["silent_tail_generated"])
            output = midi_file.with_suffix(".txt")
            self.assertEqual(Path(report["output"]), output)
            self.assertTrue(output.read_text(encoding="utf-8").startswith("$ quartet\n"))
            legacy = directory / "legacy.seq"
            status, legacy_report = run("-o", str(legacy), "--lyrics", "omit", *options,
                                        "--keep-drums", *(f"d{p}" for p in range(35, 48)))
            self.assertEqual(status, 0, legacy_report)
            self.assertEqual(legacy.read_bytes(), output.read_bytes())
            self.assertEqual(midi_file.read_bytes(), original)


    def test_integer_timing_with_tempo_changes_and_four_measure_groups(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "meters.mid"
            midi = mido.MidiFile(ticks_per_beat=480)
            track = midi.add_track("Piano")
            until_bar = 0
            for i in range(10):
                length = (3 if i < 5 else 5) * 480
                if i in (0, 5):
                    track.append(mido.MetaMessage("time_signature", numerator=length // 480,
                                                   time=until_bar))
                    track.append(mido.MetaMessage("set_tempo", tempo=500001 if i == 0 else 600007))
                    until_bar = 0
                track.append(mido.Message("note_on", note=60 + i, velocity=100, time=until_bar))
                track.append(mido.Message("note_off", note=60 + i, time=401))
                until_bar = length - 401
            track.append(mido.MetaMessage("end_of_track", time=until_bar))
            midi.save(path)
            options = ["--player", os.environ["ROKAF_TEST_HTML"]] if "ROKAF_TEST_HTML" in os.environ else []
            log = io.StringIO()
            with contextlib.redirect_stdout(log):
                self.assertEqual(main([str(path), "--use-defaults", "--group-measures", *options]), 0)
            report = json.loads(log.getvalue())
            self.assertLess(report["max_note_timing_error_seconds"], 0.0005)
            self.assertEqual(report["measure_group_size"], 4)
            self.assertTrue(report["tempo_command"].startswith("*bpm"))
            output = path.with_suffix(".txt").read_text("utf-8")
            self.assertEqual([line for line in output.splitlines() if line.endswith("마디")],
                             ["$ 1-4마디", "$ 5-8마디", "$ 9-10마디"])
            body = output.split("- Seq 1\n", 1)[1]
            self.assertTrue(all(float(token) >= 0 for token in body_tokens(body) if token[0].isdigit()))


if __name__ == "__main__":
    unittest.main()
