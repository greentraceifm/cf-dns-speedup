import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from test_cfip_qualification import ENV, IP, OLD, SLOTS, fixture
import cfip_qualification as q
import cfip_retest_plan as plan
import cfip_schedule as schedule

DAY = 20000*86400-28800


class Plan(unittest.TestCase):
    def setUp(self):
        self.row = dict(ip=IP, expires=DAY+86400, rank=1, minimum=4, days=1)
        self.start = DAY-3600
        self.seed = q.receipt(*fixture(self.start))

    def replay(self, **changes):
        inputs = dict(now=DAY, slots=SLOTS, retained=[self.row], records=[self.seed], current=ENV, reserved=0)
        return plan.replay(**dict(inputs, **changes))

    def test_cross_day_needs_full_group_and_six_hours(self):
        result = self.replay()
        jobs = [j for j in result["jobs"] if j["ip"] == IP]
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual((job["reason"], job["cost"]), ("cross_day", 2*schedule.GROUP))
        self.assertGreaterEqual(job["start"]-self.start, 21600)
        self.assertFalse(schedule.protected_time(job["start"]))
        self.assertFalse(result["apply"])
        self.assertEqual(result["production_samples"], 0)

    def test_defer_without_spending_tomorrows_budget(self):
        now = DAY+22*3600
        result = self.replay(now=now, records=[q.receipt(*fixture(now-350))],
                             retained=[dict(self.row, expires=now+86400)])
        self.assertEqual(result["cross_day_gaps"][IP], "next_day")
        self.assertFalse(result["jobs"])
        row = dict(self.row, expires=DAY+5*3600+schedule.FINISH)
        self.assertEqual(self.replay(retained=[row])["cross_day_gaps"][IP], "inventory_deadline")

    def test_interrupted_chain(self):
        failure = dict(self.seed, level="NONE", status="rejected", start=DAY-1200, end=DAY-1000)
        for broken in (failure, dict(failure, untested=True, reason="calibration_environment"),
                       dict(failure, environment=dict(ENV, binary="a"*64))):
            self.assertFalse(self.replay(records=[self.seed, broken])["cross_day_due"])
        self.assertIn(IP, self.replay(records=[self.seed, dict(failure, untested=True)])["cross_day_due"])
        with self.assertRaises(ValueError):
            self.replay(records=[self.seed, self.seed])

    def test_one_budget_all_queues(self):
        row = dict(self.row, days=2)
        now = DAY+12*3600
        records = [q.receipt(*fixture(now-18500))]
        reserve = 240*1024**2
        others = [dict(row, rank=i, ip=f"104.17.4.{i}") for i in range(2, 26)]
        result = self.replay(now=now, retained=[row]+others, records=records, reserved=reserve)
        jobs = result["jobs"]
        self.assertEqual({j["reason"] for j in jobs}, {"calibrate", "renew", "test"})
        self.assertEqual([j["start"] for j in jobs if j["reason"] == "calibrate"],
                         [DAY+h*3600+2400 for h in (13, 16, 19)])
        self.assertEqual(len(jobs), len({j["start"]//1800 for j in jobs}))
        self.assertEqual(sum(j["cost"] for j in jobs)+reserve, result["combined_bytes"])
        self.assertLessEqual(result["combined_bytes"], schedule.SHADOW_LIMIT)
        for invalid in ([dict(row, ip=OLD)], [row, row], [dict(row, expires=DAY)]):
            with self.assertRaises(ValueError):
                self.replay(retained=invalid)
        for opts in (dict(busy=True), dict(reserved=schedule.SHADOW_LIMIT)):
            self.assertFalse(self.replay(**opts)["jobs"])

    def test_executor_change_keeps_last_tick_and_debits(self):
        rows = [self.seed, q.receipt(*fixture(DAY-300, calibration=True))]
        report = self.replay(records=rows, series_start=2, reserved=schedule.GROUP)
        self.assertFalse(report["cross_day_due"])
        self.assertEqual(report["reserved_bytes"], schedule.GROUP)
        self.assertGreaterEqual(report["jobs"][0]["start"], DAY-300+1800)
        self.assertEqual(report["skipped"]["cooldown"], 1)
        for invalid in (True, 1.0, -1, 3):
            with self.assertRaises(ValueError):
                self.replay(records=rows, series_start=invalid)

    def test_calibration_without_candidates(self):
        result = self.replay(retained=[], records=[])
        self.assertEqual([j["ip"] for j in result["jobs"]], [OLD]*7)

    def test_morning_saturation_preserves_peak(self):
        rows = [dict(self.row, rank=i, ip=f"104.17.4.{i}") for i in range(1, 25)]
        result = self.replay(now=DAY+7*3600+1200, retained=rows, records=[], reserved=240*1024**2)
        self.assertEqual([j["start"] for j in result["jobs"] if j["reason"] == "calibrate"],
                         [DAY+h*3600+2400 for h in (7, 10, 13, 16, 19)])
        self.assertEqual(result["combined_bytes"], 760*1024**2)


if __name__ == "__main__":
    unittest.main()
