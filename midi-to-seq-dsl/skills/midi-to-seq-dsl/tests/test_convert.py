import sys
import tempfile
import unittest
from pathlib import Path
from fractions import Fraction
from zipfile import ZipFile

import mido

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from convert import extract_midi, extract_mxl, prepare_events, allocate_voices, make_dsl, TimeMap, quantize, numeric, compact_dsl, expand_loops, verify_output


def synth(path, *, overlap=False, tempo=False, signature=False):
    midi = mido.MidiFile(ticks_per_beat=480)
    t1 = mido.MidiTrack()
    midi.tracks.append(t1)
    t1.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))
    if signature:
        t1.append(mido.MetaMessage("time_signature", numerator=3, denominator=4, time=0))
    t1.append(mido.Message("note_on", note=60, velocity=90, channel=0, time=0))
    t1.append(mido.Message("note_on", note=64, velocity=80, channel=0, time=0))
    if overlap:
        t1.append(mido.Message("note_on", note=67, velocity=60, channel=0, time=240))
        t1.append(mido.Message("note_off", note=60, velocity=0, channel=0, time=240))
        t1.append(mido.Message("note_off", note=64, velocity=0, channel=0, time=0))
        t1.append(mido.Message("note_off", note=67, velocity=0, channel=0, time=240))
    else:
        t1.append(mido.Message("note_off", note=60, velocity=0, channel=0, time=480))
        t1.append(mido.Message("note_off", note=64, velocity=0, channel=0, time=0))
    if tempo:
        t1.append(mido.MetaMessage("set_tempo", tempo=1000000, time=0))
        t1.append(mido.Message("note_on", note=72, velocity=90, channel=0, time=0))
        t1.append(mido.Message("note_off", note=72, velocity=0, channel=0, time=480))
    midi.save(path)


class MidiDslTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "test.mid"

    def tearDown(self):
        self.tmp.cleanup()

    def test_quarter_note_and_chord(self):
        synth(self.path)
        data = extract_midi(self.path)
        dsl, stats = make_dsl(data, mode="precise", input_name=self.path.name)
        self.assertIn("c4 e4 4", dsl)
        self.assertEqual(stats["note_count"], 2)
        self.assertEqual(stats["play_events"], 1)
        self.assertEqual(stats["sequence_count"], 1)

    def test_overlap_stays_in_one_sequence(self):
        synth(self.path, overlap=True)
        data = extract_midi(self.path)
        dsl, stats = make_dsl(data)
        self.assertEqual(stats["sequence_count"], 1)
        self.assertIn("c4 e4 4 2", dsl)
        self.assertIn("g4 4", dsl)
        self.assertLess(verify_output(dsl, data, mode="precise", grid_den=16, middle_c=4), 1e-7)

    def test_tempo_map_flattens_changes(self):
        synth(self.path, tempo=True)
        data = extract_midi(self.path)
        self.assertEqual(data.time_map.beat(480), Fraction(1))
        self.assertEqual(data.time_map.beat(960), Fraction(3))
        dsl, stats = make_dsl(data)
        self.assertIn("c5 8", dsl)
        self.assertEqual(stats["tempo_changes"], 1)

    def test_time_signature_comments(self):
        synth(self.path, signature=True)
        data = extract_midi(self.path)
        dsl, stats = make_dsl(data)
        self.assertIn("$ 001마디 (3/4)", dsl)
        self.assertEqual(stats["measure_count"], 1)

    def test_grid_rounding(self):
        self.assertEqual(quantize(Fraction(49, 100), Fraction(1, 4)), Fraction(1, 2))
        self.assertEqual(numeric(Fraction(48, 5)), "9.6")

    def test_rest_denominator(self):
        synth(self.path)
        data = extract_midi(self.path)
        self.assertEqual(data.time_map.beat(240), Fraction(1, 2))

    def test_player_timing_and_exact_repetition(self):
        synth(self.path)
        data = extract_midi(self.path)
        dsl, _ = make_dsl(data, measures=False)
        self.assertIn("c4 e4 4", dsl)
        self.assertLess(verify_output(dsl, data, mode="precise", grid_den=16, middle_c=4), 1e-7)
        compact, loops = compact_dsl("- Seq 1\n*bpm120\nc4 4 4\nd4 4 4\nc4 4 4\nd4 4\n")
        self.assertEqual(loops, 0)
        self.assertNotIn("{", compact)
        self.assertNotIn("#", compact)
        self.assertEqual(expand_loops(compact), expand_loops("- Seq 1\n*bpm120\nc4 4 4\nd4 4 4\nc4 4 4\nd4 4\n"))

    def test_sine_timbre_preserves_individual_velocity(self):
        synth(self.path)
        data = extract_midi(self.path)
        dsl, _ = make_dsl(data, measures=False, with_velocity=True)
        self.assertIn("~sin1", dsl)
        self.assertIn("c4/90 e4/80 4", dsl)
        self.assertLess(verify_output(dsl, data, mode="precise", grid_den=16,
                                      middle_c=4, with_velocity=True), 1e-7)

    def test_mxl_directly_reads_voices_chords_ties_and_tempo(self):
        mxl = self.path.with_suffix(".mxl")
        container = '<container><rootfiles><rootfile full-path="score.musicxml"/></rootfiles></container>'
        score = '''<score-partwise><part id="P1">
          <measure number="1"><attributes><divisions>12</divisions>
          <time><beats>4</beats><beat-type>4</beat-type></time></attributes>
          <sound tempo="120" dynamics="80"/>
          <note><pitch><step>C</step><octave>4</octave></pitch><duration>12</duration>
          <voice>1</voice><tie type="start"/></note>
          <note><chord/><pitch><step>E</step><octave>4</octave></pitch>
          <duration>12</duration><voice>1</voice></note>
          <backup><duration>12</duration></backup>
          <note><pitch><step>G</step><octave>3</octave></pitch><duration>12</duration>
          <voice>2</voice></note></measure>
          <measure number="2"><sound tempo="60"/>
          <note><pitch><step>C</step><octave>4</octave></pitch><duration>12</duration>
          <voice>1</voice><tie type="stop"/></note></measure>
          </part></score-partwise>'''
        with ZipFile(mxl, "w") as archive:
            archive.writestr("META-INF/container.xml", container)
            archive.writestr("score.musicxml", score)
        data = extract_mxl(mxl)
        dsl, stats = make_dsl(data, measures=False, with_velocity=True)
        self.assertEqual(stats["note_count"], 3)
        self.assertEqual(stats["sequence_count"], 1)
        self.assertEqual(stats["tempo_changes"], 1)
        self.assertIn("c4/80", dsl)
        self.assertLess(verify_output(dsl, data, mode="precise", grid_den=16,
                                      middle_c=4, with_velocity=True), 1e-7)


if __name__ == "__main__":
    unittest.main()
