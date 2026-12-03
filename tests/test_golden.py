"""Accuracy guard (Priority A) as a unittest: decisions must equal those recorded from the ORIGINAL code (tests/golden/baseline.json)."""
import unittest

import golden_test
from helpers import reset_globals


class Golden(unittest.TestCase):
    def test_recognition_decisions_identical_to_original_code(self):
        reset_globals()
        diffs, base = golden_test.compare()
        self.assertEqual(diffs, [], "recognition behaviour changed:\n" + "\n".join(diffs[:20]))
        self.assertEqual(len(base["steps"]), 24)


if __name__ == "__main__":
    unittest.main()
