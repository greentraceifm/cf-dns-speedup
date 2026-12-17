import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cfip_dispatch_audit as audit
from cfip_dispatch_audit import inv, schedule


class DispatchAudit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.day = 20000*schedule.DAY-28800
        self.tick = self.day+24000
        self.task = f"l2:{self.tick//1800}:104.17.1.2"
        self.env = {"executor": audit.rotation.executor_digest()}
        self.item = dict(start=self.tick+10, end=self.tick+90, task_id=self.task, mode="isolated",
                         level="L2", status="isolated_complete", environment=self.env,
                         observed=2*schedule.GROUP, reserved=2*schedule.GROUP)

    def capture(self, seconds=30, reserved=0):
        sampled = self.tick-seconds
        due = [dict(task_id=self.task, reason="test", ip="104.17.1.2", expires=0)]
        choices = schedule.queues(self.tick, "104.17.1.1", due, reserved, 0,
                                  calibration_layout=schedule.PAIR)["choices"]
        base = dict(tick=sampled, sha256="a"*64, runtime="MATCH", apply=False, projected=False)
        projected = dict(base, tick=self.tick, projected=True, sampled_at=sampled, choices=choices,
                         reserved_bytes=reserved, selection="same_task", input_sha256="b"*64)
        cal = dict(environment=inv.digest(inv.encode(self.env)))
        return audit.capture(dict(apply=False, sidecar_audit=base, half_hour_projection=projected,
                                  reserved_bytes=reserved, qualification=dict(current_calibration=cal)),
                             sampled+1, self.root)

    def test_immutable(self):
        report = self.capture()
        self.assertEqual(self.capture(20), report)
        with self.assertRaises(ValueError):
            self.capture(10, 1)
        path, = self.root.glob("*.json")
        self.assertNotIn(b"104.17.", path.read_bytes())
        path.write_bytes(path.read_bytes().replace(b"b"*64, b"c"*64))
        with self.assertRaises(ValueError):
            self.capture()

    def test_clock_and_rollover(self):
        for seconds in (1, 1801):
            with self.assertRaises(ValueError):
                self.capture(seconds)
        with patch.object(audit.dynamic, "snapshot", return_value={"queue": []}):
            for seconds, expected in ((0, 600), (600, 2400), (2399, 2400), (85199, 85200), (85200, None)):
                result = audit.dynamic.common_tick([], {"auto": "104.17.1.1"}, [],
                                                   self.day+seconds, 0, half_hour=True)
                self.assertEqual(result and result["now"]-self.day, expected)

    def test_execution(self):
        report = self.capture()
        now = self.tick+1200
        for changes, expected in (({}, "matched_execution"), ({"start": self.tick+60}, "off_tick"),
                                  ({"start": self.tick-1}, "off_tick"), ({"task_id": "other"}, "different_task"),
                                  ({"status": "rejected"}, "incomplete"), ({"observed": 123}, "drift"),
                                  ({"reserved": 0}, "drift"), ({"level": "NONE"}, "drift"),
                                  ({"environment": dict(self.env, version=2)}, "drift")):
            self.assertEqual(audit.outcome(report, [dict(self.item, **changes)], now), expected)
        for rows in ([self.item]*2, [dict(self.item, end=now+1)]):
            with self.assertRaises(ValueError):
                audit.outcome(report, rows, now)
        self.assertEqual(audit.outcome(report, [], self.tick-1), "pending")
        self.assertEqual(audit.outcome(report, [], now-1), "pending")
        self.assertEqual(audit.outcome(report, [], now), "missing")
        self.assertEqual(audit.outcome(report, [], self.tick+7*schedule.DAY), "expired")
        with patch.object(audit.rotation.qualification, "history", return_value=[self.item]):
            self.assertEqual(audit.summary(self.root, now),
                             dict(counts={"matched_execution": 1}, apply=False, migration_authorized=False))

    def test_idle_and_disagreement(self):
        report = self.capture()
        for selection in ("different", "both_idle"):
            row = dict(report, windows=None, windows_skip="budget", selection=selection)
            if selection == "both_idle":
                row.update(sidecar=None, sidecar_skip="budget")
            self.assertEqual(audit.outcome(row, [], self.tick+1200), "no_common_task")
            with self.assertRaises(ValueError):
                audit.outcome(dict(row, selection="same_task"), [], self.tick)


if __name__ == "__main__":
    unittest.main()
