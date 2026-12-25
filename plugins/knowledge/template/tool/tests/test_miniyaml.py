"""The subset parser agrees with PyYAML on everything it accepts, and refuses what it does not know."""
import datetime
import os
import random
import unittest

from helpers import OWN, SETTINGS

from kblib.common import Problem
from kblib.miniyaml import dump_scalar, parse

try:
    import yaml
except ImportError:
    yaml = None


class Subset(unittest.TestCase):
    def test_values(self):
        self.assertEqual({"a": [1, "b c", "d,e", True], "m": {"in": [{"x": 1, "to": ["z"]}, "w"]}, "s": "it's # not", "e": []}, parse(
            "# top\na: [1, b c, 'd,e', true] # end\nm:\n  in:\n    - x: 1\n      to:\n        - z\n    - w\ns: 'it''s # not'\ne: []\n"))
        self.assertEqual({}, parse("\n# nothing\n"))

    def test_refusals(self):
        for source in ("a: &x 1", "a: *x", "a: |\n  t", "a: >\n  t", "a: {b: 1}", "a: !!str 1", "a:\tb", "a: 1\na: 2", "a: b: c", "a:", "a: yes", "a: 012",
                       "a: 1_000", "a: 12:30", "a: 1.5", "a: ~", "a: null", "a: \"x", "a: [1, [2]]", "a: [1,,2]", "- a\nb: 1", "a: 1\n   b: 2", "a: 'x' y",
                       "---\na: 1", "a: 1e3", "a: True", "a: @x", "a: %x", "just text", "a: [1, 2", "a: 1\r", "yes: 1", "n: 1"):
            with self.subTest(source):
                self.assertRaises(Problem, parse, source)

    @unittest.skipIf(yaml is None, "PyYAML is not installed (CI installs it)")
    def test_agrees_with_pyyaml(self):
        def plain(value):
            return value.isoformat() if isinstance(value, datetime.date) else [plain(v) for v in value] if isinstance(value, list) else (
                {k: plain(v) for k, v in value.items()} if isinstance(value, dict) else value)
        self.assertEqual(plain(yaml.safe_load(SETTINGS)), parse(SETTINGS))
        seeded, accepted = random.Random(7), 0
        parts = ["a", "b: ", "- ", "  ", " ", "'", '"', "''", "#", " #", ":", ",", "[", "]", "1", "0", "9", "yes", "x y", "\n", "\n  ", "\n- ", "k: ", "\\", "@",
                 "|", ".", "-", "+", "e", "2026-12-21", "é", "~", "?", "? ", "!", "%", "=", "<<: ", "_", "0x"]
        for _ in range(60000):
            source = "k: " * seeded.randint(0, 1) + "".join(seeded.choice(parts) for _ in range(seeded.randint(1, 9)))
            try:
                mine = parse(source)
            except Problem:
                continue
            accepted += 1
            try:
                theirs = plain(yaml.safe_load(source))
            except yaml.YAMLError as error:
                self.fail("accepted what PyYAML refuses: %r (%s)" % (source, error))
            self.assertEqual({} if theirs is None else theirs, mine, repr(source))
        self.assertGreater(accepted, 1000)

    def test_a_written_value_reads_back(self):
        for value in ("plain", "with: colon", "#566", "app#566", "a #b", "yes", "012", "Đối soát \"x\" 'y'", "", " lead", "trail ", "1.5", "-", "a,b", "[x]", "2026-12-21",
                      "x\ny", "true", "12:30", "back\\slash"):
            with self.subTest(value):
                self.assertEqual({"k": value}, parse("k: " + dump_scalar(value)))
                self.assertEqual({"k": [value, 5, True]}, parse("k: " + dump_scalar([value, 5, True])))
                if yaml:
                    read = yaml.safe_load("k: " + dump_scalar(value))["k"]
                    self.assertEqual(value, read.isoformat() if isinstance(read, datetime.date) else read)


class Settings(unittest.TestCase):
    def test_the_real_file_loads(self):
        from kblib import config
        self.assertTrue(os.path.exists(os.path.join(OWN, config.load(OWN)["scanner"]["config"])))


if __name__ == "__main__":
    unittest.main()
