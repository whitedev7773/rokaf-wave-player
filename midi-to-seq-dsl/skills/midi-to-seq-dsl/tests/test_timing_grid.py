import sys
import unittest
from fractions import Fraction
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from convert import Note, TimeMap
from performance import Performance, Sequence
from generate import build, body_tokens, NUMBER


class GridTests(unittest.TestCase):
    def performance(self, notes):
        credits = dict(title='grid', composer='unknown', lyricist='unknown', transcriber='unknown')
        seq = Sequence('piano', 'piano', notes)
        return Performance(credits, [], [seq], TimeMap(480, [(0, 500001)]), max(n.end for n in notes), [], [(0, 4, 4)])

    def test_triplets_use_fractional_lengths_without_inflating_bpm(self):
        p = self.performance([Note(0, 80, 60, 0, 100), Note(80, 160, 62, 0, 100), Note(120, 240, 64, 0, 100)])
        score, report = build(p, p.credits, [], p.sequences)
        self.assertLess(report['max_note_timing_error_seconds'], 0.0005)
        self.assertAlmostEqual(float(report['tempo_command'][4:]), 120, places=2)
        lengths = [Fraction(t) for t in body_tokens(score.split('- Seq 1\n')[1]) if NUMBER.fullmatch(t)]
        self.assertTrue(any(t.denominator != 1 for t in lengths))
        self.assertLessEqual(max(lengths), 2)

    def test_sparse_music_stays_near_original_bpm(self):
        p = self.performance([Note(0, 480, 60, 0, 100), Note(480, 960, 64, 0, 100)])
        score, report = build(p, p.credits, [], p.sequences)
        self.assertAlmostEqual(float(report['tempo_command'][4:]), 120, places=2)
        self.assertLess(report['max_note_timing_error_seconds'], 0.0005)


if __name__ == '__main__':
    unittest.main()
