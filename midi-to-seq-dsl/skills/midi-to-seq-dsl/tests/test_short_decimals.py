import sys
import unittest
from fractions import Fraction
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from convert import Note, TimeMap
from performance import Performance, Sequence
from generate import build, decode, body_tokens, NUMBER


class ShortDecimalTests(unittest.TestCase):
    def run_score(self, notes, ppq=480):
        credits = dict(title='tuplet', composer='unknown', lyricist='unknown', transcriber='unknown')
        seq = Sequence('piano', 'Piano', notes)
        p = Performance(credits, [], [seq], TimeMap(ppq, [(0, 500001)]), max(n.end for n in notes), [], [(0, 4, 4)])
        score, report = build(p, credits, [], [seq])
        body = score.split('- Seq 1\n')[1]
        actual, _ = decode(body, 0)
        return p, body, report, actual

    def test_long_triplet_run_has_short_tokens_without_accumulated_drift(self):
        notes = [Note(i * 160, (i + 1) * 160, 60, 0, 100) for i in range(960)]
        p, body, report, actual = self.run_score(notes)
        self.assertEqual(len(actual), len(notes))
        self.assertLess(report['max_note_timing_error_seconds'], 0.0005)
        self.assertLess(abs(float(actual[-1][2] - p.seconds(notes[-1].end))), 0.000001)
        self.assertTrue(all(len(t.partition('.')[2]) <= 3 for t in body_tokens(body) if NUMBER.fullmatch(t)))

    def test_precision_increases_instead_of_erasing_short_notes(self):
        notes = [Note(0, 1, 60, 0, 100), Note(1, 2, 62, 0, 100)]
        p, body, report, actual = self.run_score(notes, ppq=9600)
        self.assertEqual(len(actual), 2)
        self.assertGreater(actual[1][1], actual[0][1])
        self.assertTrue(all(e > b for _, b, e in actual))
        self.assertLess(report['max_note_timing_error_seconds'], 0.0005)
        self.assertTrue(any(len(t.partition('.')[2]) > 3 for t in body_tokens(body) if NUMBER.fullmatch(t)))


if __name__ == '__main__':
    unittest.main()
