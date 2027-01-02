import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cfip_schedule as schedule


class Schedule(unittest.TestCase):
    def test_single_windows_owner(self):
        day = 20000*schedule.DAY-28800
        cost = 0
        for hour in range(24):
            tick = day+hour*3600+2400
            due = [dict(ip="104.17.1.2", task_id=f"l2:{tick//1800}:104.17.1.2", reason="test", expires=0)]
            result = schedule.queues(tick, "104.17.1.1", due, cost, 0)["choices"]["windows"]
            self.assertIsNone(schedule.windows_task(tick-1))
            self.assertIsNone(schedule.windows_task(tick+300))
            if hour in (0, 2, 7, 10, 13, 16, 19):
                self.assertEqual(result["proposed"]["calibration_layout"], schedule.PAIR)
            elif hour in (6, 9, 12, 15, 18, 21):
                self.assertEqual(result["proposed"]["reason"], "test")
            else:
                self.assertIsNone(result["proposed"])
                continue
            cost += result["proposed"]["cost"]
        self.assertEqual(cost, 760*1024**2)
        self.assertLess(cost, schedule.SHADOW_LIMIT)

    def test_pair_and_abba_share_task_but_not_cost(self):
        now = 20000*86400-28800+18*3600+600
        inputs = dict(now=now, active="104.17.1.1", due=[], last_start=0,
                      reserved=schedule.SHADOW_LIMIT-schedule.GROUP)
        layouts = schedule.dispatch_replay(inputs)
        abba, pair = (layouts[k]["dispatch"] for k in (schedule.ABBA, schedule.PAIR))
        self.assertEqual(abba["choices"]["sidecar"]["skip"], "budget")
        proposal = pair["choices"]["sidecar"]["proposed"]
        old = abba["queues"]["calibrate"][0]
        self.assertEqual(old["task_id"], proposal["task_id"])
        self.assertEqual((old["cost"], proposal["cost"]), (83886080, 41943040))
        self.assertEqual(proposal["calibration_layout"], schedule.PAIR)
        self.assertFalse(pair["apply"])
        for field in (dict(reserved=inputs["reserved"]+1), dict(busy=True), dict(last_start=now-1799)):
            result = schedule.queues(**dict(inputs, **field), calibration_layout=schedule.PAIR)
            self.assertIsNone(result["choices"]["sidecar"]["proposed"])
        with self.assertRaises(ValueError):
            schedule.queues(**inputs, calibration_layout="unknown")

    def test_replay_accounts_for_pairs_not_attempts(self):
        for candidate in (None, "104.17.1.2"):
            for layout, factor in ((schedule.PAIR, 1), (schedule.ABBA, 2)):
                result = schedule.coverage_replay(20000*86400, "104.17.1.1", candidate,
                                                  calibration_layout=layout)
                hours = result["calibration_hours"]
                self.assertTrue({6, 12, 18}.issubset(hours))
                self.assertEqual(result["max_pairs"], factor*len(hours))
                self.assertEqual(result["planned_bytes"],
                                 (result["max_pairs"]+2*result["tests"])*schedule.GROUP)
                self.assertLessEqual(result["planned_bytes"], schedule.SHADOW_LIMIT)
                self.assertFalse(result["apply"])

    def test_full_transport_deadline(self):
        now = 20000*86400+2*3600+600
        for field in ("expires", "inventory_expires"):
            for left in (301, 350, 351):
                row = dict(ip="104.17.1.1", expires=now+900, inventory_expires=now+900)
                row[field] = now+left
                replay = schedule.plan(now, [row], 0, 0, "sidecar")
                self.assertEqual(bool(replay["jobs"]), left > 350)

    def test_sync_guard_and_later_calibration_budget(self):
        day = 20000*86400-28800
        for hour, minute in ((4, 10), (4, 40)):
            now = day+hour*3600+minute*60
            row = dict(ip="104.17.1.2", expires=now+1200, inventory_expires=now+86400)
            result = schedule.plan(now, [row], 0, 0, "sidecar")
            self.assertEqual(result["gaps"][0]["reason"], "no_slot")
        for candidate in (None, "104.17.1.2"):
            result = schedule.coverage_replay(day, "104.17.1.1", candidate)
            self.assertTrue(result["simulated"])
            self.assertFalse(result["apply"])
            self.assertEqual(result["ticks"], 48)
            self.assertTrue({6, 12, 18}.issubset(result["calibration_hours"]))
            self.assertLessEqual(sum(h < 6 for h in result["calibration_hours"]), 3)
            self.assertNotIn(4, result["calibration_hours"])
            self.assertLessEqual(result["planned_bytes"], schedule.SHADOW_LIMIT)
            self.assertEqual(result["tests"] > 0, candidate is not None)

    def test_earlier_inventory_deadline(self):
        now = 20000*86400+2*3600
        a = dict(ip="104.17.1.1", expires=now+3600, inventory_expires=now+86400)
        b = dict(ip="104.17.1.2", expires=now+3900, inventory_expires=now+1200)
        result = schedule.plan(now, [a, b], 0, 0, "sidecar")
        self.assertEqual([(j["ip"], j["start"]-now) for j in result["jobs"]],
                         [(b["ip"], 600), (a["ip"], 2400)])

    def test_midnight_cooldown_and_cadence(self):
        now = 20000*86400+16*3600-60
        row = dict(ip="104.17.1.1", expires=now+1800, inventory_expires=now+86400)
        for mode, last, reason in (("windows", 0, "no_slot"), ("sidecar", now, "no_slot"),
                                   ("sidecar", 0, "next_day")):
            result = schedule.plan(now, [row], schedule.LIMIT, last, mode)
            self.assertEqual(result["gaps"][0]["reason"], reason)
            self.assertEqual(result["planned_bytes"], 0)

    def test_read_budget(self):
        now = 1797473757
        self.assertEqual(schedule.ledger(b"1797473757 167772160\n", now), 167772160)
        self.assertEqual(schedule.ledger(b"1797473757 167772160\n", now+86400), 0)
        for raw in (b"", b"1797473757 0\n\n", b"1797473758 0\n", b"1797473757 1073741825\n"):
            with self.assertRaises(ValueError):
                schedule.ledger(raw, now)

    def test_renewal(self):
        now = 20000*86400+2*3600  # 10:00 Beijing
        row = dict(ip="104.17.1.1", expires=now+2*3600+2400, inventory_expires=now+86400)
        self.assertFalse(schedule.plan(now, [row], 0, now, "windows")["jobs"])
        plan = schedule.plan(now, [row], 0, now, "sidecar")
        self.assertEqual(plan["planned_bytes"], 41943040)
        self.assertEqual(schedule.plan(now, [row], schedule.LIMIT-41943039, now, "sidecar")["jobs"], [])
        self.assertEqual(plan["jobs"][0]["start"], now+6000)
        self.assertFalse(plan["apply"])
        other = dict(row, ip="104.17.1.2")
        third = dict(row, ip="104.17.1.3")
        crowded = schedule.plan(now, [row, other, third], 0, now, "sidecar")
        self.assertEqual([job["start"] for job in crowded["jobs"]], [now+6000, now+7800])
        self.assertEqual(len(crowded["gaps"]), 1)
        self.assertEqual(schedule.plan(now, [row], schedule.LIMIT, now, "sidecar")["gaps"][0]["reason"],
                         "budget")
        self.assertFalse(schedule.plan(now, [dict(row, inventory_expires=now+6000)],
                                       0, now, "sidecar")["jobs"])
        with self.assertRaises(ValueError):
            schedule.plan(now, [row, row], 0, now, "sidecar")
        with self.assertRaises(ValueError):
            schedule.plan(now, [row], -1, now, "sidecar")
        late = now+13*3600
        tomorrow = dict(row, expires=late+7200)
        self.assertEqual(schedule.plan(late, [tomorrow], 0, late, "sidecar")["gaps"][0]["reason"],
                         "next_day")


if __name__ == "__main__":
    unittest.main()
