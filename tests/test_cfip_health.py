import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cfip_health as h

NOW = 1800000000
SLOTS = {key: f"104.17.1.{n}" for n, key in enumerate(h.NAMES, 1)}


class Health(unittest.TestCase):
    def test_disagreement(self):
        rows = [dict(slot=k, ip=v, path="direct_head", epoch=NOW, result="ok")
                for k, v in SLOTS.items()]
        def assess():
            return h.report(SLOTS, rows, NOW, "direct_head")["action"]
        self.assertEqual(assess(), "observe")
        rows[0]["result"] = "failed"
        self.assertEqual(assess(), "verify_forwarding")
        rows[1]["result"] = "failed"
        self.assertEqual(assess(), "check_shared_upstream")
        rows[1]["ip"] = "104.17.1.11"
        self.assertEqual(assess(), "check_monitor")

    def test_failure_window(self):
        rows = [dict(epoch=NOW-d, result="failed") for d in (30, 15, 0)]
        self.assertEqual(h.health(rows, NOW), "DOWN")
        self.assertEqual(h.health(rows, NOW+121), "UNKNOWN")
        rows[0]["epoch"] -= 1
        self.assertEqual(h.health(rows, NOW), "SUSPECT")
        with self.assertRaises(ValueError):
            h.health(rows + rows, NOW)

    def test_low_and_relative(self):
        rows = [dict(epoch=NOW-d*86400, result="ok", speed=6, full=True) for d in (3, 2, 1)]
        rows += [dict(epoch=NOW-d, result="ok", speed=3, full=True) for d in (300, 0)]
        self.assertEqual(h.health(rows, NOW), "DEGRADED")
        for row in rows[-2:]:
            row["speed"] = .52
        self.assertEqual(h.health(rows, NOW), "CRITICAL")
        rows[-1]["full"] = False
        self.assertNotEqual(h.health(rows, NOW), "CRITICAL")
        rows[-1]["speed"] = float("nan")
        with self.assertRaises(ValueError):
            h.health(rows, NOW)

    def test_fixed_peer(self):
        wire = "".join(f"{NOW}|{ip}|0|{ip}|200|0.1|0.2\n" for ip in SLOTS.values())
        with patch.object(h.source, "_read_bytes", return_value=wire.replace(
                "|0|104.17.1.1|", "|0|104.17.1.9|").encode()) as read:
            self.assertEqual(h.probe(SLOTS)[0]["result"], "unknown")
            self.assertIn(b"-sI", read.call_args.kwargs["payload"])
            with self.assertRaises(ValueError):
                h.probe(dict(SLOTS, auto="127.0.0.1"))
            read.assert_called_once()


if __name__ == "__main__":
    unittest.main()
