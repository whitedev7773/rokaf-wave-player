import tempfile
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from convert import mido
from performance import load_performance
from presets import preset_for, half_frequency

class PresetTests(unittest.TestCase):
    def test_program_change_keeps_onset_patch_and_note_pairing(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "patches.mid"
            midi = mido.MidiFile()
            t = midi.add_track()
            t.extend([mido.Message("note_on", note=60, velocity=80),
                      mido.Message("program_change", program=32, time=120),
                      mido.Message("note_on", note=48, velocity=80),
                      mido.Message("note_off", note=60, time=120),
                      mido.Message("note_off", note=48, time=120)])
            midi.save(path)
            seqs = load_performance(path).sequences
            self.assertEqual([s.program for s in seqs], [0, 32])
            self.assertEqual([(s.notes[0].start, s.notes[0].end) for s in seqs], [(0, 240), (120, 360)])
            self.assertNotEqual(preset_for(0), preset_for(32))
    def test_drum_categories_and_low_note_compensation(self):
        sounds = [preset_for(0, d) for d in (36, 38, 42, 46)]
        self.assertEqual(len(set(sounds)), 4)
        self.assertIn("~sin0.5:0.7", half_frequency(preset_for(0)))
        self.assertIn("+sin1:0.2", half_frequency(preset_for(0)))
