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

    def test_partial_group_gets_a_full_retest_before_discovery(self):
        # A 21:17 observation is due after 02:17. 02:40 is reserved for
        # calibration; 03:10 is the last free tick before inventory expiry.
        now = DAY+160*60
        start = DAY-163*60
        intent, result = fixture(start)
        result.update(status="candidate_only", samples=result["samples"][1:3],
                      complete_legs=3, observed_bytes=3*20971520+100,
                      incumbent_failure=dict(role="incumbent", failed_leg=4, received=100,
                                             file_bytes=100, curl_rc=28, http=200, reason="curl_timeout"))
        partial = q.receipt(intent, result)
        row = dict(self.row, expires=DAY+236*60, rank=5)
        other = dict(row, rank=1, ip="104.17.4.7")
        for prior in (partial, q.receipt(*fixture(start, renewal=True))):
            replay = self.replay(now=now, retained=[other, row], records=[prior])
            self.assertEqual([(j["start"], j["reason"], j["cost"]) for j in replay["jobs"] if j["ip"] == IP],
                             [(DAY+190*60, "test", 2*schedule.GROUP)])
            self.assertFalse(replay["cross_day_due"] or replay["apply"] or replay["production_samples"])
            self.assertEqual(replay["jobs"][0]["reason"], "calibrate")

    def test_partial_retest_window_and_guards(self):
        tick = DAY+190*60
        row = dict(self.row, expires=DAY+236*60)
        for remaining, eligible in ((schedule.WINDOW+1, False), (schedule.WINDOW, True),
                                    (schedule.FINISH+1, True), (schedule.FINISH, False)):
            prior = q.receipt(*fixture(tick+remaining-q.TTL, renewal=True))
            def jobs(**opts):
                args = dict(now=tick, retained=[row], records=[prior])
                return [j for j in self.replay(**dict(args, **opts))["jobs"] if j["ip"] == IP]
            with self.subTest(remaining=remaining):
                self.assertEqual(bool(jobs()), eligible)
                self.assertFalse(jobs(records=[dict(prior, floor=1.99)]))
                self.assertFalse(jobs(retained=[dict(row, expires=tick+schedule.FINISH)]))
                self.assertFalse(jobs(reserved=schedule.SHADOW_LIMIT-schedule.GROUP))
                self.assertFalse(jobs(busy=True))

    def test_defer_without_spending_tomorrows_budget(self):
        now = DAY+22*3600
        result = self.replay(now=now, records=[q.receipt(*fixture(now-350))],
                             retained=[dict(self.row, expires=now+86400)])
        self.assertEqual(result["cross_day_gaps"][IP], "next_day")
        self.assertFalse(result["jobs"])
        row = dict(self.row, expires=DAY+5*3600+schedule.FINISH)
        self.assertEqual(self.replay(retained=[row])["cross_day_gaps"][IP], "inventory_deadline")

    def test_protected_retest_cannot_suppress_the_last_renewal(self):
        now = DAY+190*60
        seed = q.receipt(*fixture(now-19800))
        for extra in (0, 1, 5400, 5401):
            with self.subTest(extra=extra):
                row = dict(self.row, expires=seed["expires"]+schedule.FINISH+extra)
                r = self.replay(now=now, records=[seed], retained=[row], reserved=2*schedule.GROUP)
                jobs = [(j["start"], j["reason"], j["cost"]) for j in r["jobs"] if j["ip"] == IP]
                if extra == 5401:
                    self.assertEqual(jobs, [(DAY+310*60, "cross_day", 2*schedule.GROUP)])
                    self.assertNotIn(IP, r["cross_day_gaps"])
                else:
                    self.assertEqual(jobs, [(now, "renew", schedule.GROUP)])
                    self.assertEqual(r["cross_day_gaps"][IP], "renewal_only" if extra else "inventory_deadline")

    def test_fallback_preserves_budget_and_future_calibration(self):
        now = DAY+190*60
        seed = q.receipt(*fixture(now-19800))
        row = dict(self.row, expires=DAY+345*60)
        for groups, expected in ((5, ["cross_day"]), (6, ["renew"]), (7, [])):
            r = self.replay(now=now, records=[seed], retained=[row], reserved=groups*schedule.GROUP)
            self.assertEqual([j["reason"] for j in r["jobs"] if j["ip"] == IP], expected)
            self.assertEqual(sum(j["reason"] == "calibrate" for j in r["jobs"]), 5)
            self.assertLessEqual(r["combined_bytes"], schedule.SHADOW_LIMIT)
            self.assertFalse(r["apply"] or r["production_samples"])
        self.assertFalse(self.replay(now=now, records=[seed], retained=[row], busy=True)["jobs"])

    def test_next_day_requires_an_actual_slot_but_never_spends_a_future_budget(self):
        now = DAY+23*3600+2400
        for delay, extra, defer in ((0, 0, True), (1, 0, False), (1, 1, True)):
            # Missing 00:10 by a second leaves 01:10, since 00:40 is a calibration.
            seed = q.receipt(*fixture(now-19800+delay))
            row = dict(self.row, expires=DAY+schedule.DAY+4200+schedule.FINISH+extra)
            r = self.replay(now=now, records=[seed], retained=[row])
            self.assertEqual(r["cross_day_gaps"][IP], "next_day" if defer else "renewal_only")
            self.assertEqual(r["combined_bytes"], 0 if defer else schedule.GROUP)
            self.assertTrue(all(j["start"] == now and j["reason"] == "renew" for j in r["jobs"]))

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
