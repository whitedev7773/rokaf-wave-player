import os
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from convert import Note, TimeMap
from performance import Performance, Sequence
from generate import build, decode


class TempoMultiplierTests(unittest.TestCase):
    def test_integer_multipliers_preserve_real_time_and_short_tuplets(self):
        credits = dict(title='scaled', composer='unknown', lyricist='unknown', transcriber='unknown')
        notes = [Note(0, 60, 60, 0, 100), Note(60, 120, 62, 0, 100), Note(160, 320, 64, 0, 100)]
        seq = Sequence('piano', 'Piano', notes)
        p = Performance(credits, [], [seq], TimeMap(480, [(0, 500001)]), 320, [], [(0, 4, 4)])
        player = Path(os.environ['ROKAF_TEST_HTML']) if 'ROKAF_TEST_HTML' in os.environ else None
        for k in (2, 3, 4):
            with self.subTest(multiplier=k):
                score, report = build(p, credits, [], [seq], player, tempo_multiplier=k)
                bpm = float(report['tempo_command'][4:])
                self.assertAlmostEqual(bpm / k, 60_000_000 / 500001, places=4)
                self.assertEqual(report['tempo_multiplier'], k)
                self.assertLess(report['max_note_timing_error_seconds'], 0.0005)
                if player:
                    self.assertLess(report['player_max_note_timing_error_seconds'], 0.0005)
                actual, _ = decode(score.split('- Seq 1\n')[1], 0)
                self.assertEqual(len(actual), 3)
                self.assertLess(abs(float(actual[0][2] - p.seconds(60))), 0.0005)
                self.assertLess(abs(float(actual[-1][2] - p.seconds(320))), 0.0005)
        with self.assertRaises(ValueError):
            build(p, credits, [], [seq], tempo_multiplier=0)


if __name__ == '__main__':
    unittest.main()
