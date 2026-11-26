import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from generate import compressor, parse_loop, body_tokens, expand


class RepeatTests(unittest.TestCase):
    def test_one_pass_suffix_is_plain_text(self):
        a = 'c4 e4 g4 12345 12345'
        b = 'd4 f4 a4 54321 54321'
        frames = (a, b, a)
        packed = compressor()(frames)
        self.assertNotIn('{', packed)
        self.assertEqual(packed, ' '.join(frames))

    def test_real_repeats_expand_identically_and_have_no_single_pass_paths(self):
        frames = ('c4 12 12', 'd4 12 12') * 20 + ('c4 12 12',)
        packed = compressor()(frames)
        tree = parse_loop(body_tokens(packed))
        self.assertEqual(list(expand(tree)), body_tokens(' '.join(frames)))
        self.assertGreaterEqual(len(' '.join(frames)) - len(packed), 12)
        def check(nodes, depth=0):
            for node in nodes:
                if isinstance(node, tuple):
                    count, body = node
                    self.assertGreaterEqual(count, 2)
                    self.assertLess(depth, 2)
                    if ';' in body:
                        self.assertGreaterEqual(count, 3)
                    check(body, depth + 1)
        check(tree)


if __name__ == '__main__':
    unittest.main()
