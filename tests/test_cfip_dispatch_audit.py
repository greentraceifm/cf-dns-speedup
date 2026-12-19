import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cfip_dispatch_audit as audit
import cfip_dispatch_evidence as evidence
import cfip_dispatch_replay as replay
import cfip_dispatch_trial as trial
import cfip_quiet_audit as quiet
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

    def test_sleep_requires_a_full_window_and_never_overrides_evidence(self):
        row = dict(status="no_invocation_record", receipt_present=False)
        tick = self.tick
        windows = [(tick, tick+300)]
        self.assertEqual(evidence.coverage(row, tick, tick+300, windows), "sleep_covered")
        self.assertEqual(evidence.coverage(row, tick, tick+299, []), "window_open")
        for partial in ([], [(tick+.1, tick+300)], [(tick, tick+299.9)]):
            self.assertEqual(evidence.coverage(row, tick, tick+300, partial), "unknown_gap")
        for changed, expected in ((dict(receipt_present=True), "unlinked_receipt"),
                                  (dict(status="no_terminal_record"), "missing_terminal"),
                                  (dict(status="blocked", requires_review=True), "review_required"),
                                  (dict(status="rejected", requires_review=False,
                                        receipt_present=True, intent_present=True), "rejected")):
            self.assertEqual(evidence.coverage(dict(row, **changed), tick, tick+300, windows), expected)

    def test_system_power_records_validate_source_time_and_uniqueness(self):
        event = (b'<Event xmlns="urn:example"><System><Provider Name="Microsoft-Windows-Power-Troubleshooter"/>'
                 b'<EventID>1</EventID><Channel>System</Channel></System><EventData>'
                 b'<Data Name="SleepTime">2026-12-18T22:40:00.0000001Z</Data>'
                 b'<Data Name="WakeTime">2026-12-18T22:45:00.0000000Z</Data></EventData></Event>')
        tick = int(evidence.datetime(2026, 12, 19, 6, 40, tzinfo=evidence.watch.BEIJING).timestamp())

        def parse(item):
            return evidence.sleep_windows(b"<Events>"+item+b"</Events>", tick+300)

        self.assertGreater(parse(event)[0][0], tick)
        self.assertEqual(parse(event.replace(b"1Z", b"0Z")), [(tick, tick+300)])
        for bad in (event*2, event.replace(b"System</", b"Other</"), event.replace(b"45:", b"46:"),
                    event.replace(b"WakeTime", b"SleepTime"), event.replace(b"0Z", b"0")):
            with self.assertRaises(ValueError):
                parse(bad)

    def test_coverage_across_beijing_midnight_uses_current_ledger_and_cutoff(self):
        home = self.root
        (home / "rotation").mkdir()
        (home / "dispatch-audit").mkdir()
        now = self.day+2400
        with patch.object(audit.rotation, "HOME", home), \
                patch.object(audit.rotation.qualification, "history", return_value=[]) as history, \
                patch.object(evidence, "windows_power", return_value=[]):
            result = evidence.report(home, now, days=2, since=now-4*3600, power=True)
            history.assert_called_once_with(home / "rotation", now)
            previous, current = result["rows"]
            self.assertNotEqual(previous["date"], current["date"])
            self.assertEqual((previous["hour"], current["hour"]), (21, 0))
            self.assertEqual(result["coverage"], {"unknown_gap": 1, "window_open": 1})
            self.assertFalse(result["scheduler_wake_verified"] or result["migration_authorized"])
            for invalid in (dict(days=8), dict(days=True), dict(since=now+1)):
                with self.assertRaises(ValueError):
                    evidence.report(home, now, **invalid)

    def test_daily_evidence_needs_a_matching_invocation(self):
        home = self.root
        self.root = home / "dispatch-audit"
        (home / "rotation").mkdir()
        journal = home / "invocations"
        journal.mkdir()
        forecast = self.capture()
        now = self.tick + 1200
        with patch.object(audit.rotation, "HOME", home), \
                patch.object(audit.dynamic, "audit", side_effect=AssertionError), \
                patch.object(audit.rotation.qualification, "history", return_value=[]) as history:
            result = evidence.report(home, now)
            self.assertEqual(result["counts"], {"no_projection": 2, "missing": 1})
            self.assertEqual(result["rows"][-1]["status"], "no_invocation_record")
            self.assertFalse(result["apply"] or result["production_samples"] or result["migration_authorized"])
            history.return_value = [self.item]
            self.assertEqual(evidence.report(home, now)["rows"][-1]["comparison"], "unconfirmed_invocation")
            start = dict(schema=evidence.watch.SCHEMA, tick=self.tick, started=self.tick + 2,
                         task="candidate", environment_sha256=forecast["environment"])
            inv.save(journal / f"start-{self.tick}.json", start)
            row = evidence.report(home, now)["rows"][-1]
            self.assertEqual((row["status"], row["comparison"]), ("no_terminal_record", "unconfirmed_invocation"))
            inv.save(journal / f"end-{self.tick}.json",
                     dict(start, ended=now, status="isolated_complete", reason="rotation_receipt", intent_present=True))
            with patch.object(evidence.watch, "checked_outcome", return_value=self.item):
                row = evidence.report(home, now)["rows"][-1]
                self.assertEqual((row["comparison"], row["call_delay_s"], row["intent_delay_s"]),
                                 ("matched_execution", 2, 10))
                self.assertEqual(row["reserved_bytes"], row["observed_bytes"])
                self.assertNotIn("104.17.", json.dumps(row))
                self.assertEqual((row["timing"], row["start_to_intent_s"]), ("first_minute", 8))
                for delay in (60, 61, 299):
                    history.return_value = [dict(self.item, start=self.tick+delay, end=self.tick+delay+90)]
                    row = evidence.report(home, now)["rows"][-1]
                    self.assertEqual((row["comparison"], row["timing"], row["start_to_intent_s"]),
                                     ("off_tick", "late_intent", delay-2))
                history.return_value = [dict(self.item, status="private")]
                with self.assertRaisesRegex(ValueError, "unknown receipt status"):
                    evidence.report(home, now)
                history.return_value = [self.item]*2
                with self.assertRaises(ValueError):
                    evidence.report(home, now)
                for value in (True, "private", -1, self.item["reserved"]+1):
                    history.return_value = [dict(self.item, status="rejected", observed=value)]
                    with self.assertRaises(ValueError):
                        evidence.report(home, now)

    def test_timing_distinguishes_start_latency_without_crediting_unlinked_intents(self):
        linked = dict(status="rejected", receipt_status="rejected", intent_present=True,
                      requires_review=False, call_delay_s=59, intent_delay_s=59)
        self.assertEqual(evidence.timing(linked), "first_minute")
        for change, expected in (
                (dict(call_delay_s=60, intent_delay_s=299), "late_start"),
                (dict(intent_delay_s=60), "late_intent"),
                (dict(intent_delay_s=300), "outside_call_window"),
                (dict(intent_delay_s=-1), "outside_call_window"),
                (dict(requires_review=True), "unverified_timing"),
                (dict(receipt_status="busy"), "unverified_timing")):
            self.assertEqual(evidence.timing(dict(linked, **change)), expected)
        for row, expected in (({}, "no_start"), (dict(intent_delay_s=10), "orphan_intent"),
                              (dict(status="skip", call_delay_s=9), "no_intent"),
                              (dict(status="no_terminal_record", call_delay_s=5), "start_only"),
                              (dict(status="no_terminal_record", call_delay_s=5, intent_delay_s=7),
                               "unverified_timing")):
            self.assertEqual(evidence.timing(row), expected)
        with self.assertRaisesRegex(ValueError, "predates"):
            evidence.timing(dict(linked, intent_delay_s=58))

    def test_joint_policy_requires_identical_inputs_and_own_version(self):
        code = Path(schedule.__file__).read_bytes()
        policy = Path(replay.__file__).read_bytes()
        old = dict(self.capture(), planner=inv.digest(code))
        strict = dict(old, policy="strict_shared", planner=inv.digest(code+b"\0"+policy))
        pin = old["environment"]
        self.assertEqual(evidence.joint_choice(old, strict, pin), "same_task")
        for item, reason in ((None, "missing_projection"), (dict(strict, inputs="d"*64), "different_inputs"),
                             (dict(strict, selection="different"), "no_common_task"),
                             (dict(strict, planner=old["planner"]), "version_drift"),
                             (dict(strict, environment="e"*64), "version_drift"),
                             (dict(strict, executor="e"*64), "version_drift")):
            self.assertEqual(evidence.joint_choice(old, item, pin), reason)
        for key, value in (("windows", None), ("windows_skip", "budget"), ("tick", self.tick+1800),
                           ("reserved", 1)):
            with self.assertRaisesRegex(ValueError, "conflicting Windows"):
                evidence.joint_choice(old, dict(strict, **{key: value}), pin)

    def test_joint_counts_one_invocation_not_two_predictions(self):
        home = self.root
        for name in ("rotation", "invocations", "dispatch-audit", "dispatch-strict-shared"):
            (home / name).mkdir()
        code = Path(schedule.__file__).read_bytes()
        old = dict(self.capture(), planner=inv.digest(code))
        strict = dict(old, policy="strict_shared", planner=inv.digest(code+b"\0"+Path(replay.__file__).read_bytes()))
        for name, item in (("dispatch-audit", old), ("dispatch-strict-shared", strict)):
            inv.save(home/name/f"projection-{self.tick}.json", dict(projection=item, sha256=inv.digest(inv.encode(item))))
        start = dict(schema=evidence.watch.SCHEMA, tick=self.tick, started=self.tick+2,
                     task="candidate", environment_sha256=old["environment"])
        now = self.tick+1200
        with patch.object(audit.rotation, "HOME", home), \
                patch.object(audit.rotation.qualification, "history", return_value=[self.item]), \
                patch.object(evidence.watch, "checked_outcome", return_value=self.item):
            def read(pin=old["environment"]):
                return evidence.report(home, now, since=self.tick, joint_pin=pin)

            self.assertEqual(read()["counts"], {"unconfirmed_invocation": 1})
            inv.save(home/"invocations"/f"start-{self.tick}.json", start)
            inv.save(home/"invocations"/f"end-{self.tick}.json",
                     dict(start, ended=now, status="isolated_complete", reason="rotation_receipt", intent_present=True))
            result = read()
            self.assertEqual((result["policy"], result["counts"]), ("joint", {"matched_execution": 1}))
            self.assertEqual(len(result["rows"]), 1)
            self.assertEqual(result["rows"][0]["reserved_bytes"], 2*schedule.GROUP)
            self.assertFalse(result["apply"] or result["production_samples"] or result["migration_authorized"])
            self.assertEqual(read("0"*64)["counts"], {"version_drift": 1})
            self.assertNotIn(self.task, json.dumps(result))

    def test_synthetic_day_never_credits_a_real_execution(self):
        with patch.object(audit.dynamic, "audit", side_effect=AssertionError), \
                patch.object(audit.rotation.qualification, "history", side_effect=AssertionError), \
                patch.object(inv, "save", side_effect=AssertionError):
            result = replay.report(self.day)
            self.assertEqual(result, replay.report(self.day+schedule.DAY-1))
        self.assertTrue(result["simulated"])
        self.assertFalse(result["apply"] or result["migration_authorized"] or result["production_samples"])
        for variants in result["scenarios"].values():
            for stats in variants.values():
                self.assertEqual(stats["planned_bytes"], schedule.GROUP*(
                    len(stats["calibrate"])+2*stats["test"]+stats["renew"]))
                self.assertLessEqual(stats["planned_bytes"], schedule.SHADOW_LIMIT)
                self.assertFalse(any(schedule.protected_time(self.day+minute*60)
                                     for minute in stats["calibrate"]))
        trials = result["scenarios"]["test"]
        self.assertEqual([trials[k]["shared_calibrations"] for k in
                          ("sidecar", "aligned", "shared_only", "reserved_slots")], [0, 2, 7, 7])
        self.assertEqual(trials["reserved_slots"]["shared_candidates"], 6)
        self.assertEqual(trials["reserved_slots"]["planned_bytes"], 760*1024**2)
        self.assertEqual(trials["reserved_slots"]["calibrate"], [h*60+40 for h in schedule.CALIBRATION_HOURS])
        self.assertEqual(result["scenarios"]["empty"]["reserved_slots"]["planned_bytes"], 7*schedule.GROUP)
        renewal = result["scenarios"]["renew"]
        self.assertEqual(renewal["shared_only"]["calibrate"], [])
        self.assertEqual(renewal["strict_shared"]["shared_calibrations"], 7)
        self.assertEqual(renewal["strict_shared"]["shared_candidates"], 6)
        self.assertEqual(renewal["strict_shared"]["planned_bytes"], 13*schedule.GROUP)
        self.assertEqual(renewal["reserved_slots"]["renew"], 12)
        self.assertEqual(renewal["reserved_slots"]["missed_urgent"]-renewal["sidecar"]["missed_urgent"], 7)
        with self.assertRaises(ValueError):
            replay.replay(self.day, "unknown")

    def test_replay_does_not_waive_locks_cooldown_or_budget(self):
        tick = self.day+2400
        due = [dict(ip="192.0.2.2", task_id=f"l2:{tick//1800}:192.0.2.2", reason="test", expires=0)]
        for kwargs, expected in ((dict(busy=True), "busy"), (dict(last_start=tick-1799), "cooldown"),
                                 (dict(reserved=schedule.LIMIT), "budget")):
            inputs = dict(now=tick, due=due, last_start=0, reserved=0)
            for proposal in replay.compare_tick(**(inputs | kwargs)).values():
                self.assertEqual(proposal, dict(skip=expected, proposed=None))
        for proposal in replay.compare_tick(self.day+4*3600+2400, [], 0, 0).values():
            self.assertEqual(proposal, dict(skip="protected", proposed=None))
        for hour in schedule.CALIBRATION_HOURS:
            tick = self.day+hour*3600+2400
            choices = replay.compare_tick(tick, [dict(due[0], task_id=f"l2:{tick//1800}:192.0.2.2")], 0, 0)
            self.assertEqual(choices["sidecar"]["proposed"]["reason"], "test")
            self.assertEqual(choices["reserved_slots"], choices["windows"])
        self.assertNotIn("cost", due[0])

    def test_strict_shared_independent_selection_and_budget(self):
        for hour in schedule.CALIBRATION_HOURS + schedule.CANDIDATE_HOURS:
            tick = self.day+hour*3600+2400
            due = [dict(ip="192.0.2.2", task_id=f"l2:{tick//1800}:192.0.2.2",
                        reason="renew", expires=tick+601)]
            plan = schedule.queues(tick, "192.0.2.1", due, 0, 0, calibration_layout=schedule.PAIR)
            reference = plan["choices"].pop("windows")
            self.assertEqual(replay.strict_choice(tick, plan, 0), reference)
            if hour in schedule.CALIBRATION_HOURS:
                self.assertIn("calibration_layout", reference["proposed"])
            else:
                self.assertEqual(reference["proposed"]["reason"], "renew")
        early = self.day+2400
        result = replay.compare_tick(early, [], schedule.planning_limit(early, "sidecar"), 0)
        self.assertEqual(result["strict_shared"]["skip"], "budget")
        self.assertIsNotNone(result["windows"]["proposed"])
        self.assertEqual(replay.compare_tick(early+1800, [], 0, 0)["strict_shared"]["skip"], "off_tick")

    def test_strict_cross_host_projection_is_separate_and_pinned(self):
        tick = self.day+7*3600+2400
        sampled = tick-120
        due = [dict(ip="192.0.2.2", task_id=f"l2:{tick//1800}:192.0.2.2", reason="renew", expires=tick+600)]
        inputs = dict(now=tick, active="192.0.2.1", due=due, reserved=0, last_start=0,
                      calibration_layout=schedule.PAIR)
        plan = schedule.queues(**inputs)
        def simulate(command, *, timeout, payload):
            self.assertEqual(command, trial.source.SIDECAR+"python3 -I -B -")
            raw = subprocess.check_output([sys.executable, "-I", "-B", "-"], input=payload, timeout=timeout)
            return inv.encode(dict(json.loads(raw), epoch=sampled))
        with patch.object(trial.source, "_read_bytes", side_effect=simulate):
            current = dict(inputs, now=sampled, due=[])
            base = audit.dynamic.compare_sidecar(current, schedule.queues(**current), strict_shared=True)
            shared = audit.dynamic.compare_sidecar(inputs, plan, sampled_at=sampled, strict_shared=True)
            old = audit.dynamic.compare_sidecar(inputs, plan, sampled_at=sampled)
        self.assertEqual((shared["selection"], old["selection"]), ("same_task", "different"))
        self.assertNotEqual(shared["sha256"], old["sha256"])
        self.assertEqual(plan["choices"]["sidecar"]["proposed"]["reason"], "renew")
        projection = dict(shared, sampled_at=sampled, reserved_bytes=0, input_sha256=inv.digest(inv.encode(inputs)))
        pin = inv.digest(inv.encode(self.env))
        data = dict(apply=False, half_hour_projection=projection, sidecar_audit=base, reserved_bytes=0,
                    qualification=dict(legacy=0, current_calibration=dict(environment=pin)))
        for invalid in (None, "a"*64):
            with self.assertRaises(ValueError):
                audit.capture(data, sampled, self.root, environment_pin=invalid)
        self.assertEqual(list(self.root.iterdir()), [])
        report = audit.capture(data, sampled, self.root, environment_pin=pin)
        self.assertEqual(report["sidecar"]["layout"], schedule.PAIR)
        self.assertNotIn("192.0.2.", json.dumps(report))
        with patch.object(audit.rotation.qualification, "history", return_value=[]):
            with self.assertRaises(ValueError):
                audit.summary(self.root, sampled)
            self.assertEqual(audit.summary(self.root, sampled, strict_shared=True)["counts"], {"pending": 1})
        with self.assertRaises(ValueError):
            audit.validate(dict(report, tick=trial.LAST_TICK+1800, sampled=trial.LAST_TICK+1),
                           trial.LAST_TICK+2)

    def test_frozen_day_keeps_one_attempt_per_candidate_and_debits(self):
        frames = [[self.tick+i*1800, [[2, 0], [3, 0]]] for i in range(7)]
        results = replay.simulate(frames, 0, 0)
        self.assertEqual(results["policies"]["windows"]["test"], 2)
        self.assertEqual(results["policies"]["windows"]["calibrate"], [460])
        for name, row in results["policies"].items():
            self.assertLessEqual(row["test"], 2, name)
        for reserved, last in ((schedule.SHADOW_LIMIT, 0), (0, self.tick-1799)):
            for row in replay.simulate(frames[:1], reserved, last)["policies"].values():
                self.assertEqual(row["planned_bytes"], 0)
        for invalid in ([], [frames[0], frames[2]], [[self.tick, [[2, 0], [2, 0]]]],
                        [[self.tick, [[2, self.tick+350]]]], [[self.tick, [[True, 0]]]],
                        [[self.day+85200, []], [self.day+87000, []]]):
            with self.assertRaises(ValueError):
                replay.simulate(invalid, 0, 0)

    def test_frozen_queues_redacted_across_hosts(self):
        tick = trial.LAST_TICK-1800
        rows = [{"ip": "104.17.1.10", "expires": 0}, {"ip": "104.17.1.20", "expires": tick+600}]
        with patch.object(trial.dynamic, "snapshot", side_effect=[
                dict(queue=rows), dict(queue=[dict(rows[1], expires=0), rows[0]])]):
            frames = trial.remaining(tick-30, [], {}, [])
            self.assertEqual(trial.remaining(trial.LAST_TICK, [], {}, []), [])
        self.assertEqual(frames, [[tick, [[2, 0], [3, tick+600]]], [tick+1800, [[3, 0], [2, 0]]]])

        def run(command, *, timeout, payload):
            self.assertEqual(command, trial.source.SIDECAR+"python3 -I -B -")
            self.assertNotIn(b"104.17.1.", payload)
            stdout = subprocess.check_output([sys.executable, "-I", "-B", "-"], input=payload, timeout=timeout)
            reply = json.loads(stdout)
            reply["epoch"] = tick-5
            return inv.encode(reply)+b"\n"

        with patch.object(trial.source, "_read_bytes", side_effect=run) as call, \
                patch.object(inv, "save", side_effect=AssertionError):
            report = trial.compare(tick-30, frames, schedule.GROUP, 0)
        self.assertEqual((report["runtime"], report["ticks"]), ("MATCH", 2))
        self.assertTrue(report["simulated"])
        self.assertFalse(report["apply"] or report["production_samples"] or report["migration_authorized"])
        original = json.loads(run(*call.call_args.args, **call.call_args.kwargs))
        for changes in (dict(epoch=tick), dict(epoch=tick-121), dict(modules={}),
                        dict(inputs="f"*64), dict(result=dict(original["result"], trace_sha256="a"*64))):
            raw = inv.encode(dict(original, **changes))+b"\n"
            with patch.object(trial.source, "_read_bytes", return_value=raw), self.assertRaises(ValueError):
                trial.compare(tick-30, frames, schedule.GROUP, 0)

    def test_clock_and_rollover(self):
        for seconds in (1, 1801):
            with self.assertRaises(ValueError):
                self.capture(seconds)
        with patch.object(audit.dynamic, "snapshot", return_value={"queue": []}):
            for seconds, expected in ((0, 600), (600, 2400), (2399, 2400), (85199, 85200), (85200, None)):
                result = audit.dynamic.common_tick([], {"auto": "104.17.1.1"}, [],
                                                   self.day+seconds, 0, half_hour=True)
                self.assertEqual(result and result["now"]-self.day, expected)

    def test_next_shared_tick_includes_calibration(self):
        with patch.object(audit.dynamic, "snapshot", return_value={"queue": []}):
            for hour in schedule.CALIBRATION_HOURS:
                tick = self.day+hour*3600+2400
                forecast = audit.dynamic.common_tick([], {"auto": "104.17.1.1"}, [], tick-1, 0)
                self.assertEqual(forecast["now"], tick)
                self.assertEqual(schedule.queues(**forecast)["choices"]["windows"]["proposed"]["cost"],
                                 schedule.GROUP)

    def test_passive_windows(self):
        rows = [f"{self.tick+i} 30 {int(i % 5 != 0)}".encode() for i in range(61)]
        report = quiet.summarize(b"\n".join(rows), self.tick, self.tick+61)
        self.assertEqual((report["changed_intervals"], report["longest_unchanged_intervals"]), (12, 4))
        self.assertEqual(report["production_samples"], 0)
        self.assertFalse(report["apply"])
        for bad in (rows[:-1], rows[:1]+rows, [rows[0]]+rows[:-1],
                    [rows[0], rows[1].replace(b"30 1", b"31 1")]+rows[2:]):
            with self.assertRaises(ValueError):
                quiet.summarize(b"\n".join(bad), self.tick, self.tick+61)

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
                             dict(counts={"matched_execution": 1}, selection_gaps=[],
                                  apply=False, migration_authorized=False))

    def test_selection_gaps_preserve_old_projections_and_skip_future_ticks(self):
        report = self.capture()
        self.root.joinpath(f"projection-{self.tick}.json").unlink()
        for i in range(5):
            tick = self.tick + i*1800
            due = [dict(ip="104.17.1.2", task_id=f"l2:{tick//1800}:104.17.1.2", reason="test", expires=0)]
            choices = schedule.queues(tick, "104.17.1.1", due, 0, tick-1 if i == 0 else 0,
                                      calibration_layout=schedule.PAIR)["choices"]
            row = dict(report, tick=tick, sampled=tick-10, selection="both_idle" if i == 0 else "different")
            for name, job in choices.items():
                row[name] = audit.choice(job["proposed"])
                row[name+"_skip"] = job["skip"]
            inv.save(self.root / f"projection-{tick}.json",
                     dict(projection=row, sha256=inv.digest(inv.encode(row))))
        before = {p: p.read_bytes() for p in self.root.iterdir()}
        with patch.object(audit.rotation.qualification, "history", return_value=[]):
            result = audit.summary(self.root, tick-1)
        self.assertEqual(result["counts"], {"no_common_task": 4, "pending": 1})
        self.assertEqual(result["selection_gaps"], [
            dict(reason="both_idle", windows="cooldown", sidecar="cooldown", count=1),
            dict(reason="different_layout", windows="calibrate", sidecar="test", count=1),
            dict(reason="windows_skipped", windows="off_tick", sidecar="calibrate", count=2)])
        self.assertFalse(result["migration_authorized"])
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.iterdir()})

    def test_selection_gap_identity_and_budget(self):
        report = self.capture()
        other = dict(report["sidecar"], task="d"*64)
        for job, skip, expected in ((other, None, ("different_identity", "test", "test")),
                                    (None, "budget", ("sidecar_skipped", "test", "budget"))):
            row = dict(report, sidecar=job, sidecar_skip=skip, selection="different")
            audit.validate(row, self.tick)
            self.assertEqual(audit.selection_gap(row), expected)
        with self.assertRaises(ValueError):
            audit.selection_gap(report)

    def test_idle_and_disagreement(self):
        report = self.capture()
        for selection in ("different", "both_idle"):
            row = dict(report, windows=None, windows_skip="budget", selection=selection)
            if selection == "both_idle":
                row.update(sidecar=None, sidecar_skip="budget")
            self.assertEqual(audit.outcome(row, [], self.tick+1200), "no_common_task")
            with self.assertRaises(ValueError):
                audit.outcome(dict(row, selection="same_task"), [], self.tick)

    def test_calibration_is_distinct_from_candidate(self):
        tick = self.tick + 3600
        job = schedule.queues(tick, "104.17.1.1", [], 0, 0,
                              calibration_layout=schedule.PAIR)["choices"]
        report = dict(self.capture(), tick=tick, sampled=tick-30,
                      windows=audit.choice(job["windows"]["proposed"]),
                      sidecar=audit.choice(job["sidecar"]["proposed"]))
        item = dict(self.item, start=tick+5, end=tick+65, mode="calibration",
                    status="calibration_complete", level="CAL", calibration_layout=schedule.PAIR,
                    task_id=job["windows"]["proposed"]["task_id"], reserved=schedule.GROUP,
                    observed=schedule.GROUP)
        for changes, expected in (({}, "matched_calibration"), ({"mode": "isolated"}, "different_task"),
                                  ({"level": "L2"}, "drift"), ({"calibration_layout": schedule.ABBA}, "drift"),
                                  ({"status": "busy"}, "incomplete")):
            self.assertEqual(audit.outcome(report, [dict(item, **changes)], tick+120), expected)


if __name__ == "__main__":
    unittest.main()
