import contextlib
import importlib.util
import io
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("supply", ROOT / "tools/replay-midrange-supply.py")
supply = importlib.util.module_from_spec(spec)
spec.loader.exec_module(supply)


class MidrangeReplay(unittest.TestCase):
    def test_five_complete_cycles(self):
        cycles = supply.read_cycles(ROOT / "tests/fixtures/midrange-sidecar-20261208-12.tsv")
        self.assertEqual([12] * 5, [len(rows) for rows in cycles.values()])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            supply.replay(cycles)
        self.assertIn("extra_unique=45 extra_consecutive=0 extra_with_verified_full_download=0", output.getvalue())
        self.assertEqual(output.getvalue().count("formal=rank_model"), 4)
        self.assertEqual(output.getvalue().count("formal=observed"), 1)
        self.assertIn("extra_seen_anywhere_next_day=0", output.getvalue())


if __name__ == "__main__":
    unittest.main()
