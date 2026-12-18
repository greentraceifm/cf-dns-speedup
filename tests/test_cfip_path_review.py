import copy
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cfip_path_review as path
from test_cfip_qualification import ENV, NOW, SLOTS, fixture
import test_cfip_qualification as samples

PIN = path.fingerprint(ENV)


class WindowCapacity(unittest.TestCase):
    day = date(2026, 12, 18)
    start = int(datetime.fromisoformat("2026-12-18T00:00:00+08:00").timestamp())

    def test_beijing_day_ceiling_and_deadline(self):
        result = path.windows_capacity(self.start+10*3600, self.day+timedelta(days=2), [], 20, 6*path.schedule.GROUP)
        self.assertEqual([d["additional_pairs_at_most"] for d in result["daily"]], [4, 7, 7])
        self.assertEqual(result["additional_pairs_at_most"], 18)
        self.assertEqual(result["minimum_shortfall"], 2)
        self.assertFalse(result["apply"] or result["production_samples"])
        self.assertTrue(result["simulated"])
        for after in (self.start+21*3600+2700, self.start+path.schedule.DAY):
            result = path.windows_capacity(after, self.day, [], 20, 0)
            self.assertEqual(result["additional_pairs_at_most"], 0)
            self.assertEqual(result["minimum_shortfall"], 20)
        self.assertEqual(result["today_windows_without_intent"], [])

    def test_intent_late_and_cooldown(self):
        tick = self.start+2400
        for now, attempts, count, absent in (
                (tick+299, [], 7, False), (tick+300, [], 6, True),
                (tick+20, [dict(start=tick)], 6, False),
                (tick+300, [dict(start=tick)], 6, False),
                (tick, [dict(start=tick-1500)], 6, False)):
            result = path.windows_capacity(now, self.day, attempts, 1, 0)
            self.assertEqual(result["additional_pairs_at_most"], count)
            self.assertEqual(result["minimum_shortfall"], 0)
            self.assertEqual(result["today_windows_without_intent"],
                             [dict(hour=0, task="calibrate")] if absent else [])
        result = path.windows_capacity(self.start+7*3600, self.day, [], 20, 0)
        self.assertEqual(result["today_windows_without_intent"][-1], dict(hour=6, task="candidate"))

    def test_budget_and_next_day(self):
        limit = path.schedule.SHADOW_LIMIT
        for used, left in ((limit-path.schedule.GROUP, 1), (limit-path.schedule.GROUP+1, 0),
                           (limit, 0), (path.schedule.LIMIT, 0)):
            result = path.windows_capacity(self.start, self.day+timedelta(days=1), [], 20, used)
            self.assertEqual(result["additional_pairs_at_most"], left+7)
            self.assertEqual(result["daily"][0]["remaining"], 7)

    def test_schedule_revision_excludes_earlier_ticks_but_keeps_history(self):
        tick = self.start+6*3600+2400
        attempts = [dict(start=tick+45, mode="isolated"), dict(start=self.start+1589)]
        now = self.start+11*3600
        snapshot = path.windows_capacity(now, self.day, attempts, 20, 0)
        self.assertEqual(snapshot["today_elapsed"][0]["status"], "cooldown_entire_window")
        revised = path.windows_capacity(now, self.day, attempts, 20, 0, since=self.start+12450)
        self.assertEqual([(r["hour"], r["status"]) for r in revised["today_elapsed"]],
                         [(6, "in_window_intent"), (7, "unexplained"), (9, "unexplained"), (10, "unexplained")])
        self.assertFalse(revised["scheduler_wake_verified"])
        self.assertEqual([r["hour"] for r in revised["today_windows_without_intent"]], [7, 9, 10])
        self.assertEqual(revised["daily"], snapshot["daily"])
        previous = [dict(start=tick-1500)]
        replay = path.windows_capacity(tick+300, self.day, previous, 20, 0, since=tick)
        self.assertEqual(replay["today_elapsed"][0]["status"], "cooldown_entire_window")
        previous[0]["start"] -= 1
        replay = path.windows_capacity(tick+300, self.day, previous, 20, 0, since=tick)
        self.assertEqual(replay["today_elapsed"][0]["status"], "unexplained")

    def test_off_window_and_other_mode_do_not_certify_wakeup(self):
        tick = self.start+2400
        for delta, mode, status in ((-1, "calibration", "other_in_interval"),
                                    (300, "calibration", "other_in_interval"),
                                    (0, "isolated", "mode_unverified"),
                                    (299, "calibration", "in_window_intent")):
            result = path.windows_capacity(tick+300, self.day, [dict(start=tick+delta, mode=mode)], 20, 0)
            self.assertEqual(result["today_elapsed"], [dict(hour=0, task="calibrate", status=status)])
            self.assertFalse(result["scheduler_wake_verified"])
        for bad in (True, 0, tick+1, 1.5):
            with self.assertRaises(ValueError):
                path.windows_capacity(tick, self.day, [], 20, 0, since=bad)
        with self.assertRaisesRegex(ValueError, "missing Windows horizon"):
            path.audit(PIN, windows_since=tick)

    def test_reject_invalid_windows(self):
        settings = dict(now=self.start, through=self.day, attempts=[], missing=20, reserved=0)
        self.assertEqual(len(path.windows_capacity(**dict(settings, through=self.day+timedelta(days=6)))["daily"]), 7)
        for bad in (dict(now=True), dict(missing=True), dict(missing=21), dict(reserved=0.0),
                    dict(reserved=-1), dict(reserved=path.schedule.LIMIT+1),
                    dict(through=self.day+timedelta(days=7)), dict(through=datetime(2026, 12, 18)),
                    dict(attempts=[dict(start=True)]), dict(attempts=[dict(start=self.start+1)]),
                    dict(attempts=[dict(start=self.start)]*2)):
            with self.assertRaises(ValueError):
                path.windows_capacity(**dict(settings, **bad))


class DeviceHooks(unittest.TestCase):
    def test_read_only_counts_never_authorize(self):
        with patch.object(path.rotation.source, "_read_bytes") as read:
            for data, status in ((b"ABSENT\n", "UNAVAILABLE"), (b"[0,0]\n", "MISSING_HOOK"),
                                 (b"[1,0]\n", "MISSING_HOOK"), (b"[1,2]\n", "PRESENT_UNVERIFIED")):
                read.return_value = data
                result = path.device_hooks()
                self.assertEqual(result["status"], status)
                self.assertFalse(result["egress_verified"] or result["request_binding_verified"]
                                 or result["production_samples"])
            self.assertIn(b"nft -j list chains", read.call_args.kwargs["payload"])
            for data in (b"", b"[0]", b"[0,1,2]", b"[-1,0]", b"[1,true]", b"[0,0.0]",
                         b"[0,4294967296]", b"{}", b"[0,0]\n[1,1]"):
                read.return_value = data
                with self.assertRaises(ValueError):
                    path.device_hooks()

    @unittest.skipUnless(sys.platform == "linux", "Linux CI requires jq")
    def test_real_chain_filter(self):
        def run(chains):
            return subprocess.run(["jq", "-ces", path.HOOK_FILTER],
                                  input=json.dumps(dict(nftables=chains)).encode(),
                                  capture_output=True, timeout=5)

        header = {"metainfo": {"version": "test"}}
        sent = {"chain": {"family": "netdev", "hook": "egress"}}
        received = {"chain": {"family": "netdev", "hook": "ingress"}}
        ignored = [{"chain": {"family": "inet", "hook": "ingress"}}, {"chain": {"family": "netdev"}}]
        for rows, expected in (([header]+ignored, b"[0,0]\n"), ([header, received, sent, sent]+ignored, b"[1,2]\n")):
            result = run(rows)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, expected)
        for rows in ([], {}, [None], [{"metainfo": None}], [{"rule": {}}], [{"chain": {}}],
                     [dict(header, **sent)], [{"chain": {"family": "netdev", "hook": 1}}]):
            self.assertNotEqual(run(rows).returncode, 0)


class Review(unittest.TestCase):
    def setUp(self):
        self.records, review = samples.Qualification().reviewed_fixture()
        report = path.dossier(self.records, NOW, ENV, PIN)
        self.attestation = dict(schema="cfip.path.review.v1", checks=dict.fromkeys(path.CHECKS, True),
                                evidence_sha256=report["evidence_sha256"], review=review)

    def check(self, records, envelope):
        return path.check_review(records, ENV, NOW, PIN, envelope, path.fingerprint(envelope))

    def test_independent_check_never_grants_qualification(self):
        result = self.check(self.records, self.attestation)
        self.assertEqual(result["status"], "REVIEW_ONLY")
        self.assertFalse(result["apply"] or result["production_authorized"])
        self.assertFalse(result["newer_evidence"])
        order = path.dossier(self.records, NOW, ENV, PIN)["evidence"]["by_order"]
        self.assertEqual([v["count"] for v in order.values()], [10, 10])
        with self.assertRaises(ValueError):
            path.check_review(self.records, ENV, NOW, PIN, self.attestation, "0"*64)
        for field in path.CHECKS:
            envelope = copy.deepcopy(self.attestation)
            envelope["checks"][field] = 1
            with self.assertRaises(ValueError):
                self.check(self.records, envelope)

    def test_omission_reused_flow_or_changed_receipt(self):
        rows = copy.deepcopy(self.records)
        rows[0]["samples"][0]["flow_sha256"] = rows[-1]["samples"][0]["flow_sha256"]
        with self.assertRaises(ValueError):
            self.check(rows, self.attestation)
        rows[0]["samples"][0]["flow_sha256"] = "d"*64
        with self.assertRaises(ValueError):
            self.check(rows, self.attestation)
        missed = dict(start=NOW-7200, level="NONE", status="busy", source_sha256="e"*64,
                      mode="calibration", schema=path.q.SCHEMA)
        with self.assertRaises(ValueError):
            self.check(self.records+[missed], self.attestation)

    def test_review_time_and_later_changes(self):
        for changes in (dict(approved=NOW+1), dict(expires=NOW),
                        dict(approved=self.records[-1]["end"]-1)):
            envelope = copy.deepcopy(self.attestation)
            envelope["review"].update(changes)
            with self.assertRaises(ValueError):
                self.check(self.records, envelope)
        later = path.q.receipt(*fixture(calibration=True))
        self.assertTrue(self.check(self.records+[later], self.attestation)["newer_evidence"])
        for changed in (dict(later, reason="calibration_environment"),
                        dict(later, environment=dict(ENV, binary="a"*64))):
            with self.assertRaises(ValueError):
                self.check(self.records+[changed], self.attestation)
        isolated = path.q.receipt(*fixture())
        isolated["samples"][0]["flow_sha256"] = self.records[1]["samples"][0]["flow_sha256"]
        with self.assertRaisesRegex(ValueError, "reused flow"):
            self.check(self.records+[isolated], self.attestation)

    def test_budget_partial_failure_and_unmatched_debit(self):
        group = path.schedule.GROUP
        today = dict(start=NOW, reserved=group, observed=100)
        ignored = dict(today, start=path.planner.midnight(NOW)-1)
        self.assertEqual(path.accounting([ignored, today], NOW, group*2),
                         dict(known_body_bytes=100, reserved_bytes=group*2,
                              receipt_reserved_bytes=group, other_reserved_bytes=group))
        for bad in (dict(reserved=-group), dict(reserved=True), dict(observed=group+1),
                    dict(reserved=None), dict(observed=False), dict(reserved=2*group)):
            with self.assertRaises(ValueError):
                path.accounting([dict(today, **bad)], NOW, group)

    def test_failed_attempt_identifies_executor_but_not_environment(self):
        with tempfile.TemporaryDirectory() as root:
            state = Path(root)
            rows = []
            for i, executor in enumerate((ENV["executor"], "a"*64, ENV["executor"])):
                stamp = NOW-7200+i*1800
                intent, result = fixture(stamp, calibration=True)
                intent.update(executor=executor)
                result.update(executor=executor, status="rejected", reason="calibration_byte_attribution")
                for field in ("samples", "environment"):
                    result.pop(field)
                for name, raw in (("attempt", intent), ("result", result)):
                    file = state / f"{name}-{stamp//1800}.json"
                    file.write_bytes(path.q.inv.encode(raw))
                rows.append(path.q.receipt(intent, result))
            series, audit = path.executor_series(state, rows, ENV)
            self.assertEqual(series, rows[-1:])
            self.assertEqual(audit, dict(seven_day_counts={"rejected": 3}, calibration_executors=2,
                                         current_series_counts={"rejected": 1}, without_full_environment=1))
            self.assertNotIn("environment", series[0])
            self.assertEqual(path.dossier(series, NOW, ENV, PIN)["evidence"]["metrics"]["pairs"], 0)
            file.write_bytes(path.q.inv.encode(dict(result, observed_bytes=123)))
            with self.assertRaisesRegex(ValueError, "changed attempt"):
                path.executor_series(state, rows, ENV)

    def test_other_executor_interrupts_review_even_after_switching_back(self):
        old = self.records[-1]
        change = dict(old, environment=dict(ENV, executor="a"*64))
        rows = self.records[:-1]+[change, path.q.receipt(*fixture(calibration=True))]
        current, _ = path.executor_series(Path(), rows, ENV)
        self.assertEqual(current, rows[-1:])
        with self.assertRaises(ValueError):
            self.check(current, self.attestation)
        with self.assertRaisesRegex(ValueError, "reused flow"):
            path.executor_series(Path(), rows+[old], ENV)

    def test_no_calibration_or_environment_break(self):
        changed = dict(self.records[-1], reason="calibration_environment")
        for records in ([], [path.q.receipt(*fixture())], self.records[:-1]+[changed]):
            result = path.dossier(records, NOW, ENV, PIN)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertEqual(result["evidence"]["metrics"]["missing_pairs"], 20)
        with self.assertRaises(ValueError):
            path.dossier(self.records, NOW, dict(ENV, profile="a"*64), PIN)

    def test_readback_rejects_budget_or_fingerprint_change(self):
        rot = path.rotation
        raw = f"{NOW} 0\n".encode()
        with patch.object(rot, "preflight", return_value=({"layout": "absent", "final": 0}, NOW, SLOTS)), \
                patch.object(rot, "current_environment", return_value=ENV) as environment, \
                patch.object(rot, "read_budget", return_value=raw) as budget, \
                patch.object(rot, "candidates", return_value=("test", "inventory", [])), \
                patch.object(rot.collector, "verified_history", return_value=[
                    ({"receipt": {"cycle": "test"}}, {"inventory": {}})]), \
                patch.object(rot, "previous_runs", return_value=[]), \
                patch.object(path.q, "history", return_value=[]), \
                patch.object(path.q.shadow, "pool", return_value={"retained": []}), \
                patch.object(rot.source, "read_live_slots", return_value=(None, NOW, SLOTS)), \
                patch.object(path.time, "time", return_value=NOW):
            report = path.audit(PIN)
            self.assertEqual(report["session_observer"], "UNAVAILABLE")
            self.assertIsNone(report["session_pairs"])
            self.assertEqual(report["verified_hot"], 0)
            self.assertNotIn("device_hooks", report)
            hooks = dict(ingress=1, egress=0)
            with patch.object(path, "device_hooks", return_value=hooks) as observe:
                diagnostic = path.audit(PIN, observe_hooks=True, windows_through=date(2027, 1, 15))
                self.assertEqual(observe.call_count, 2)
                self.assertEqual(diagnostic.pop("device_hooks"), hooks)
                self.assertTrue(diagnostic.pop("windows_capacity")["simulated"])
                self.assertEqual(diagnostic, report)
                observe.side_effect = [hooks, dict(hooks, egress=1)]
                with self.assertRaisesRegex(ValueError, "device hook drift"):
                    path.audit(PIN, observe_hooks=True)
            budget.side_effect = [raw, f"{NOW} 1\n".encode()]
            with self.assertRaises(ValueError):
                path.audit(PIN)
            budget.side_effect = None
            environment.side_effect = [ENV, dict(ENV, profile="a"*64)]
            with self.assertRaises(ValueError):
                path.audit(PIN)


if __name__ == "__main__":
    unittest.main()
