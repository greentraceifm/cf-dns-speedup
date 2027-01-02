from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cfip_rotation_watch as watch
from test_cfip_qualification import ENV, fixture

ROT = watch.rotation
PIN = ROT.inv.digest(ROT.inv.encode(ENV))
TICK = watch.LAST_TICK - 86400
REAL_HISTORY = ROT.previous_runs


class Invocations(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.journal = self.home / "invocations"
        self.state = self.home / "rotation"
        self.state.mkdir()
        for obj, attr, value in ((ROT, "HOME", self.home), (watch.time, "time", TICK),
                                 (ROT, "run", dict(status="skip", reason="no_due_candidate")),
                                 (ROT, "previous_runs", [])):
            mock = patch.object(obj, attr, new=value) if attr == "HOME" else patch.object(obj, attr, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_no_early_late_or_after_horizon_downloads(self):
        for now in (TICK-1, TICK+300, TICK+3600, watch.LAST_TICK+10800, watch.LAST_TICK+86400):
            watch.time.time.return_value = now
            self.assertEqual(watch.run_once(self.home, PIN)["status"], "skip")
        self.assertFalse(self.journal.exists())
        ROT.run.assert_not_called()
        watch.time.time.return_value = watch.LAST_TICK+299
        watch.run_once(self.home, PIN)
        ROT.run.assert_called_once_with(True, scheduled=PIN)

    def test_terminal_and_duplicate(self):
        hours = sorted(ROT.schedule.CANDIDATE_HOURS + ROT.schedule.CALIBRATION_HOURS)
        for hour, code in zip(hours, sorted(watch.SKIPS)):
            tick = TICK-(21-hour)*3600
            watch.time.time.return_value = tick
            ROT.run.return_value = dict(status="skip", reason=code)
            self.assertEqual(watch.run_once(self.home, PIN)["reason"], code)
            self.assertEqual(watch.read_day(self.home, tick)[-1]["reason"], code)
            with self.assertRaises(ValueError):
                watch.run_once(self.home, PIN)
        self.assertEqual(ROT.run.call_count, len(watch.SKIPS))

    def test_concurrent_invocations_start_only_once(self):
        def invoke(_):
            try:
                return watch.run_once(self.home, PIN)["status"]
            except (ValueError, FileExistsError):
                return "duplicate"
        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(invoke, range(4)))
        self.assertCountEqual(outcomes, ["skip"] + ["duplicate"]*3)
        ROT.run.assert_called_once()

    def test_interruption_cannot_be_retried(self):
        ROT.run.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            watch.run_once(self.home, PIN)
        rows = watch.read_day(self.home, TICK)
        self.assertEqual(rows[-1]["status"], "no_terminal_record")
        self.assertEqual(rows[-2]["status"], "no_invocation_record")
        with self.assertRaises(FileExistsError):
            watch.run_once(self.home, PIN)
        ROT.run.assert_called_once()

    def test_previous_day_interruption_blocks_new_window(self):
        ROT.run.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            watch.run_once(self.home, PIN)
        midnight = TICK+3*3600
        watch.time.time.return_value = midnight
        self.assertEqual(watch.run_once(self.home, PIN)["reason"], "prior_unresolved")
        self.assertEqual(watch.read_day(self.home, midnight)[0]["status"], "blocked")
        ROT.run.assert_called_once()

    def test_orphan_terminal_blocks_even_across_midnight(self):
        self.assertEqual(watch.run_once(self.home, PIN)["status"], "skip")
        (self.journal / f"start-{TICK}.json").unlink()
        with self.assertRaises(ValueError):
            watch.read_day(self.home, TICK)
        watch.time.time.return_value = TICK+10800
        self.assertEqual(watch.run_once(self.home, PIN)["reason"], "prior_unresolved")
        ROT.run.assert_called_once()

    def test_unpaired_or_aliased_terminal_name_is_not_ignored(self):
        self.journal.mkdir()
        for name in (f"end-{TICK+10800}.json", f"end-0{TICK}.json", "end-invalid.json"):
            with self.subTest(name=name):
                path = self.journal / name
                ROT.inv.save(path, {})
                with self.assertRaises(ValueError):
                    watch.prior_unresolved(self.journal, self.state, TICK, TICK)
                path.unlink()
        ROT.run.assert_not_called()

    def test_self_consistent_receipts_from_other_environment_are_rejected(self):
        def invoke(*args, **kwargs):
            intent, result = fixture(TICK)
            result["environment"]["profile"] = "a"*64
            ROT.inv.save(self.state/f"attempt-{TICK//1800}.json", intent)
            ROT.inv.save(self.state/f"result-{TICK//1800}.json", result)
            ROT.qualification.publish(self.state, intent, result)
            return result
        ROT.run.side_effect = invoke
        self.assertEqual(watch.run_once(self.home, PIN)["reason"], "inconsistent_outcome")
        self.assertEqual(watch.read_day(self.home, TICK)[-1]["status"], "blocked")

    def test_preflight_and_error_redaction(self):
        for err, expected in ((ROT.PreflightError("layout_unverified"), "layout_unverified"),
                              (ROT.PreflightError("private"), "preflight"),
                              (OSError("private"), "execution")):
            with self.subTest(reason=expected), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                (home / "rotation").mkdir()
                with patch.object(ROT, "HOME", home):
                    ROT.run.side_effect = err
                    self.assertEqual(watch.run_once(home, PIN)["status"], "blocked")
                    self.assertEqual(watch.read_day(home, TICK)[-1]["reason"], expected)
                for path in (home / "invocations").iterdir():
                    self.assertNotIn("private", path.read_text("utf8"))

    def test_unresolved_history(self):
        ROT.previous_runs.return_value = [{"status": "unconfirmed"}]
        self.assertEqual(watch.run_once(self.home, PIN)["reason"], "prior_unresolved")
        ROT.run.assert_not_called()

    def test_transient_preflight_rechecks_only_next_window(self):
        for index, code in enumerate(sorted(watch.TRANSIENT)):
            tick = TICK-(3-index)*3*3600
            watch.time.time.return_value = tick
            ROT.run.side_effect = ROT.PreflightError(code)
            self.assertEqual(watch.run_once(self.home, PIN)["reason"], code)
            self.assertFalse(watch.read_day(self.home, tick)[-1]["requires_review"])
            with self.assertRaisesRegex(ValueError, "existing terminal"):
                watch.run_once(self.home, PIN)
        ROT.run.side_effect = None
        watch.time.time.return_value = TICK
        self.assertEqual(watch.run_once(self.home, PIN)["status"], "skip")
        self.assertEqual(ROT.run.call_count, len(watch.TRANSIENT)+1)

    def test_preflight_with_side_effects_and_pin_changes_stop(self):
        ROT.run.side_effect = ROT.PreflightError("snapshot_transport")
        watch.run_once(self.home, PIN)
        self.assertTrue(watch.prior_unresolved(self.journal, self.state, TICK+10800, TICK+10800, "1"*64))
        ROT.inv.save(self.state/f"attempt-{TICK//1800}.json", {})
        self.assertTrue(watch.read_day(self.home, TICK)[-1]["requires_review"])
        watch.time.time.return_value = TICK+10800
        self.assertEqual(watch.run_once(self.home, PIN)["reason"], "prior_unresolved")
        ROT.run.assert_called_once()

    def test_reparse_point_and_record_aliases(self):
        original = Path.lstat
        def reparse(path):
            info = original(path)
            if path == self.state:
                return type("Junction", (), dict(st_mode=info.st_mode, st_file_attributes=0x400))
            return info
        with patch.object(Path, "lstat", reparse), self.assertRaises(ValueError):
            watch.run_once(self.home, PIN)
        self.assertFalse(self.journal.exists())
        self.journal.mkdir()
        for path in (self.journal / f"Start-{TICK}.json", self.journal / f"end-{TICK}.JSON"):
            ROT.inv.save(path, {})
            with self.assertRaises(ValueError):
                watch.read_day(self.home, TICK)
            path.unlink()
        for name in ("AtTempt-10.json", "result-10.json", "attempt-010.json", "qualification-v1-10.JSON"):
            path = self.state / name
            ROT.inv.save(path, {})
            with self.assertRaises(ValueError):
                watch.check_record_paths(self.state)
            path.unlink()
        ROT.run.assert_not_called()

    def test_failure_codes_from_executor(self):
        for rc, http, size, expected in ((28, 0, 0, "curl_timeout"), (56, 0, 0, "curl_failed"),
                                        (0, 404, 12, "http_status"), (0, 200, 33, "byte_count"),
                                        (0, 200, 20971520, "body_digest")):
            with self.subTest(code=expected):
                raw = (f"RETEST_RESERVED=83886080\nleg=1 mode=isolated_fixed_incumbent transfer=rejected "
                       f"rc={rc} http={http:03d} bytes={size} file_bytes={size} elapsed=1.000000 \nDRILL_RC=1\n")
                result = dict(start=TICK, mode="isolated")
                ROT.record_response(result, raw.encode(), TICK+5)
                self.assertEqual(result["reason"], expected)
                self.assertTrue(watch.resolved(result))
                for bad in (dict(reason="curl_error"), dict(reason="body_size"), dict(drill_rc=90),
                            dict(reserved_bytes=0), dict(complete_legs=False), dict(observed_bytes=-1),
                        dict(failed_leg=True), dict(failed_leg=2), dict(role="candidate"),
                        dict(observed_legs=0), dict(received=size+1), dict(complete_legs=1),
                            dict(status="cleanup_failed"), dict(status="transport_unknown"), dict(end=TICK-1)):
                    self.assertFalse(watch.resolved(dict(result, **bad)))

    def timeout_then_candidate(self):
        intent, base = fixture(TICK)
        result = {k: base[k] for k in ("start", "ip", "incumbent", "mode", "executor", "source",
                                        "task_id", "observer_version", "renewal", "cycle", "production_samples")}
        result["task_reason"] = "test"
        raw = (b"RETEST_RESERVED=83886080\nPRIVATE_OPENS=1 0 0\n"
               b"leg=1 mode=isolated_fixed_incumbent transfer=rejected rc=28 http=200 "
               b"bytes=8906443 file_bytes=8906443 elapsed=35.000867 tls_ready_s=1.805910 "
               b"ttfb_s=2.425250 after_tls_s=0.619340 response_s=32.575617 response_MiBps=0.261\n"
               b"INCUMBENT_FAILED=1\nPRIVATE_OPENS=2 0 0\n"
               b"leg=2 mode=isolated_fixed_candidate transfer=complete rc=0 http=200 "
               b"bytes=20971520 file_bytes=20971520 elapsed=15.102537 tls_ready_s=1.102612 "
               b"ttfb_s=1.629865 after_tls_s=0.527253 response_s=13.472672 response_MiBps=1.484\n"
               b"DRILL_RC=1\n")
        ROT.record_response(result, raw, TICK+75)
        return intent, result

    def test_timeout_then_candidate_keeps_debit_and_clears_both_history_checks(self):
        intent, result = self.timeout_then_candidate()
        def invoke(*args, **kwargs):
            ROT.inv.save(self.state/f"attempt-{TICK//1800}.json", intent)
            ROT.inv.save(self.state/f"result-{TICK//1800}.json", result)
            ROT.qualification.publish(self.state, intent, result)
            watch.time.time.return_value = result["end"]
            return result
        ROT.run.side_effect = invoke
        self.assertEqual(watch.run_once(self.home, PIN)["status"], "transfer_failed")
        with self.assertRaises(ValueError):
            watch.run_once(self.home, PIN)
        ROT.run.side_effect = None
        ROT.previous_runs.side_effect = REAL_HISTORY
        watch.time.time.return_value = TICK+10800
        with patch.object(watch, "resolved", return_value=False):
            self.assertEqual(watch.run_once(self.home, PIN)["reason"], "prior_unresolved")
        before = {p: p.read_bytes() for p in self.home.glob("*/*.json")}
        watch.time.time.return_value = TICK+18000
        with patch.object(ROT, "executor_digest", return_value=ENV["executor"]):
            self.assertEqual(watch.run_once(self.home, PIN)["reason"], "no_due_candidate")
        self.assertEqual(ROT.run.call_count, 2)
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        receipt = watch.load(self.state/f"qualification-v1-{TICK//1800}.json")
        self.assertEqual((receipt["level"], receipt["reserved"], receipt["observed"], receipt["reason"]),
                         ("NONE", 83886080, 29877963, "curl_timeout"))

    def test_timeout_then_candidate_requires_consistent_terminal(self):
        _, row = self.timeout_then_candidate()
        self.assertTrue(watch.resolved(row))
        first, second = row["transfer_phases"]
        for change in (dict(drill_rc=90), dict(status="cleanup_failed"), dict(reservation_seen=False),
                       dict(reserved_bytes=41943040), dict(renewal=True), dict(mode="calibration"),
                       dict(observer_version=True), dict(production_samples=1), dict(samples=[]),
                       dict(complete_legs=1), dict(failed_leg=True), dict(role="candidate"),
                       dict(http=503), dict(curl_rc=0), dict(reason="curl_failed"), dict(seconds=34.0),
                       dict(received=8906442), dict(file_bytes=0), dict(observed_bytes=29877962),
                       dict(observed_legs=3), dict(private_opens=[]), dict(private_opens=[{}, {}]),
                       dict(transfer_phases=[first]), dict(transfer_phases=[second, first]),
                       dict(transfer_phases=[dict(first, received=0), second]),
                       dict(transfer_phases=[first, dict(second, role="incumbent")]),
                       dict(transfer_phases=[first, dict(second, transfer="rejected")]),
                       dict(transfer_phases=[first, dict(second, received=1)])):
            with self.subTest(change=change):
                self.assertFalse(watch.resolved(dict(row, **change)))

    def counter_stop(self, count=3):
        intent, base = fixture(TICK)
        result = {k: base[k] for k in ("start", "ip", "incumbent", "mode", "executor", "source",
                                         "task_id", "observer_version", "renewal", "cycle", "production_samples")}
        result["task_reason"] = "test"
        lines = ["RETEST_RESERVED=83886080"]
        for i, role in enumerate(ROT.ORDER[:count], 1):
            lines += [f"PRIVATE_OPENS={i} 1 0",
                      f"leg={i} mode=isolated_fixed_{role} transfer=complete rc=0 http=200 "
                      "bytes=20971520 file_bytes=20971520 elapsed=6.000000 tls_ready_s=0.500000 "
                      "ttfb_s=1.000000 after_tls_s=0.500000 response_s=5.000000 response_MiBps=4.000"]
            if i != count:
                lines.append(f"sample={i}")
        lines += ["CAL_BYTE_REJECT=counter_read frames=4", "calibration byte attribution rejected", "DRILL_RC=1"]
        ROT.record_response(result, "\n".join(lines).encode(), TICK+40)
        return intent, result

    def test_isolated_counter_stop_remains_failed_but_not_pending(self):
        intent, result = self.counter_stop()
        def invoke(*args, **kwargs):
            ROT.inv.save(self.state/f"attempt-{TICK//1800}.json", intent)
            ROT.inv.save(self.state/f"result-{TICK//1800}.json", result)
            ROT.qualification.publish(self.state, intent, result)
            watch.time.time.return_value = result["end"]
            return result
        ROT.run.side_effect = invoke
        self.assertEqual(watch.run_once(self.home, PIN)["status"], "rejected")
        self.assertFalse(watch.read_day(self.home, TICK+40)[-1]["requires_review"])
        receipt = watch.load(self.state/f"qualification-v1-{TICK//1800}.json")
        self.assertEqual((receipt["level"], receipt["reserved"], receipt["observed"]),
                         ("NONE", 83886080, 62914560))
        with self.assertRaises(ValueError):
            watch.run_once(self.home, PIN)
        watch.time.time.return_value = TICK+10800
        ROT.run.side_effect = None
        ROT.previous_runs.side_effect = REAL_HISTORY
        with patch.object(ROT, "executor_digest", return_value=ENV["executor"]):
            self.assertEqual(watch.run_once(self.home, PIN)["reason"], "no_due_candidate")
        self.assertEqual(ROT.run.call_count, 2)

    def test_counter_stop_cannot_clear_other_or_inconsistent_failures(self):
        for count in range(1, 5):
            _, row = self.counter_stop(count)
            self.assertTrue(watch.resolved(row))
            phases = row["transfer_phases"]
            for bad in (dict(renewal=True), dict(observer_version=True), dict(drill_rc=90),
                        dict(byte_frames=1), dict(byte_frames=True), dict(byte_issue="pair"),
                        dict(reason="invalid_receipt"), dict(status="cleanup_failed"),
                        dict(task_reason="renew"), dict(samples=[]), dict(aborted_leg=count),
                        dict(observed_bytes=count*20971520-1), dict(complete_legs=count),
                        dict(reserved_bytes=41943040), dict(private_opens=[]),
                        dict(transfer_phases=phases[:-1]), dict(production_samples=1),
                        dict(transfer_phases=[dict(phases[0], role="candidate"), *phases[1:]])):
                with self.subTest(count=count, bad=bad):
                    self.assertFalse(watch.resolved(dict(row, **bad)))

    def test_failed_transfer_counts_prior_full_legs(self):
        result = dict(start=TICK, mode="isolated", status="transfer_failed", end=TICK+45, drill_rc=1,
                      reason="curl_timeout", failed_leg=2, role="candidate", received=77, complete_legs=1,
                      reserved_bytes=83886080, reservation_seen=True, observed_bytes=20971520+77,
                      observed_legs=2, response_sha256="a"*64)
        self.assertTrue(watch.resolved(result))
        self.assertFalse(watch.resolved(dict(result, observed_bytes=77)))
        self.assertFalse(watch.resolved(dict(result, observed_bytes=20971520+78)))

    def add_history(self, stamp, *, legacy=False, status=None):
        intent, result = fixture(stamp)
        if legacy:
            intent = {k: intent[k] for k in ("cycle", "ip", "script", "slots", "source", "start", "mode")}
            result = dict(intent, incumbent=result["incumbent"], task_id=result["task_id"], task_reason="test",
                          end=stamp+40, status="rejected", production_samples=0, reason="invalid_receipt",
                          response_sha256="a"*64, drill_rc=0, complete_legs=4, reservation_seen=True)
        if status:
            result.update(status=status)
        ROT.inv.save(self.state/f"attempt-{stamp//1800}.json", intent)
        ROT.inv.save(self.state/f"result-{stamp//1800}.json", result)
        if not legacy:
            ROT.qualification.publish(self.state, intent, result)
        return intent, result

    def history_blocked(self, pin=PIN):
        with patch.object(ROT, "executor_digest", return_value=ENV["executor"]):
            return watch.rotation_unresolved(self.state, REAL_HISTORY(self.state, TICK), TICK, pin)

    def test_legacy_requires_later_verified_full_cleanup(self):
        intent, result = self.add_history(TICK-7200, legacy=True)
        self.assertTrue(self.history_blocked())
        self.assertFalse(watch.legacy_terminal(intent, dict(result, task_id="changed")))
        self.assertFalse(watch.legacy_terminal(intent, dict(result, drill_rc=None)))
        self.assertFalse(watch.legacy_terminal(intent, dict(result, status="cleanup_failed")))
        self.assertFalse(watch.legacy_terminal(intent, dict(result, incumbent=intent["ip"])))
        self.assertFalse(watch.legacy_terminal(intent, dict(result, mode="calibration")))
        self.assertFalse(watch.legacy_terminal(intent, dict(result, script="0"*64)))
        self.assertFalse(watch.legacy_terminal(intent, dict(result, status="isolated_complete", complete_legs=2)))
        self.assertFalse(watch.legacy_terminal(intent, dict(result, status="busy", reservation_seen=False, drill_rc=1)))
        self.add_history(TICK-3600)
        contents = {p: p.read_bytes() for p in self.state.iterdir()}
        self.assertFalse(self.history_blocked())
        self.assertTrue(self.history_blocked("a"*64))
        with patch.object(ROT, "executor_digest", return_value="b"*64):
            self.assertTrue(watch.rotation_unresolved(self.state, REAL_HISTORY(self.state, TICK), TICK, PIN))
        self.assertEqual(contents, {p: p.read_bytes() for p in self.state.iterdir()})
        self.add_history(TICK-1800, legacy=True)
        self.assertTrue(self.history_blocked())

    def test_legacy_exit_code_absent_only_in_earliest_schema(self):
        intent, result = self.add_history(TICK-7200, legacy=True)
        del intent["mode"]
        for k in ("drill_rc", "reason", "task_id", "task_reason", "reservation_seen"):
            del result[k]
        self.assertTrue(watch.legacy_terminal(intent, result))
        self.assertFalse(watch.legacy_terminal(intent, dict(result, status="transport_unknown")))
        self.assertFalse(watch.legacy_terminal(intent, dict(result, response_sha256="invalid")))
        self.assertFalse(watch.legacy_terminal(dict(intent, mode="isolated"), result))

    def test_clean_run_cannot_supersede_v1_failure_or_unconfirmed_intent(self):
        self.add_history(TICK-7200, status="rejected")
        self.add_history(TICK-3600)
        self.assertTrue(self.history_blocked())
        self.assertTrue(watch.rotation_unresolved(self.state, [{"status": "unconfirmed"}], TICK, PIN))
        for status in ("cleanup_failed", "transport_unknown"):
            self.assertTrue(watch.rotation_unresolved(self.state, [{"status": status}], TICK, PIN))

    def test_outcome_end_must_be_within_invocation(self):
        self.add_history(TICK)
        start = dict(tick=TICK, task="candidate", started=TICK, environment_sha256=PIN)
        with self.assertRaises(ValueError):
            watch.checked_outcome(self.state, start, TICK+39)
        self.assertEqual(watch.checked_outcome(self.state, start, TICK+40)["end"], TICK+40)

    def test_slow_history_cannot_enter_late_window(self):
        watch.time.time.side_effect = [TICK+10800, TICK+11100, TICK+11101]
        self.assertEqual(watch.run_once(self.home, PIN)["reason"], "off_tick")
        ROT.run.assert_not_called()

    def test_clean_previous_day_terminal_allows_new_window(self):
        self.assertEqual(watch.run_once(self.home, PIN)["status"], "skip")
        watch.time.time.return_value = TICK+10800
        self.assertEqual(watch.run_once(self.home, PIN)["status"], "skip")
        self.assertEqual(ROT.run.call_count, 2)

    def test_previous_day_blocked_terminal_blocks_new_window(self):
        ROT.run.side_effect = ROT.PreflightError("layout_unverified")
        self.assertEqual(watch.run_once(self.home, PIN)["status"], "blocked")
        ROT.run.side_effect = None
        watch.time.time.return_value = TICK+10800
        self.assertEqual(watch.run_once(self.home, PIN)["reason"], "prior_unresolved")
        ROT.run.assert_called_once()

    def test_previous_day_corrupt_terminal_blocks_new_window(self):
        self.assertEqual(watch.run_once(self.home, PIN)["status"], "skip")
        path = self.journal / f"end-{TICK}.json"
        original = path.read_bytes()
        final = watch.load(path)
        for bad in (b"[]", b"{}\n",
                    ROT.inv.encode(dict(final, tick=True)) + b"\n",
                    ROT.inv.encode(dict(final, intent_present=True)) + b"\n",
                    ROT.inv.encode(dict(final, ended=TICK-1)) + b"\n"):
            path.write_bytes(bad)
            with self.assertRaises(ValueError):
                watch.prior_unresolved(self.journal, self.state, TICK+10800, TICK+10800)
        path.write_bytes(original)
        self.assertFalse(watch.prior_unresolved(self.journal, self.state, TICK+10800, TICK+10800))
        path.write_bytes(b"{}\n")
        watch.time.time.return_value = TICK+10800
        self.assertEqual(watch.run_once(self.home, PIN)["reason"], "prior_unresolved")
        ROT.run.assert_called_once()

    def test_terminal_link_and_tamper(self):
        tick = TICK-7200
        watch.time.time.return_value = tick
        def invoke(*args, **kwargs):
            intent, result = fixture(tick, calibration=True)
            intent["calibration_layout"] = result["calibration_layout"] = ROT.schedule.PAIR
            result.update(reserved_bytes=41943040, observed_bytes=41943040, observed_legs=2,
                          complete_legs=2, samples=result["samples"][:2])
            ROT.inv.save(self.state/f"attempt-{tick//1800}.json", intent)
            ROT.inv.save(self.state/f"result-{tick//1800}.json", result)
            ROT.qualification.publish(self.state, intent, result)
            watch.time.time.return_value = result["end"]
            return result

        ROT.run.side_effect = invoke
        final = watch.run_once(self.home, PIN)
        self.assertEqual(final["reason"], "rotation_receipt")
        self.assertNotIn("task_id", str(final))
        self.assertEqual(watch.read_day(self.home, tick+40)[-1]["task"], "calibrate")
        (self.journal/f"end-{tick}.json").write_bytes(ROT.inv.encode(dict(final, reason="private")) + b"\n")
        with self.assertRaises(ValueError):
            watch.read_day(self.home, tick+40)

    def test_broken_history_and_orphan_records(self):
        ROT.previous_runs.side_effect = ValueError("private")
        self.assertEqual(watch.run_once(self.home, PIN)["reason"], "history")
        ROT.previous_runs.side_effect = None
        tick = TICK+10800
        watch.time.time.return_value = tick
        ROT.inv.save(self.state/f"result-{tick//1800}.json", {})
        self.assertEqual(watch.run_once(self.home, PIN)["reason"], "prior_unresolved")
        ROT.run.assert_not_called()

    def test_backward_clock_cannot_start_an_earlier_slot(self):
        watch.run_once(self.home, PIN)
        watch.time.time.return_value = TICK-7200
        self.assertEqual(watch.run_once(self.home, PIN)["reason"], "prior_unresolved")
        ROT.run.assert_called_once()

    def test_missing_or_changed_receipts(self):
        def invoke(*args, **kwargs):
            intent, result = fixture(TICK)
            ROT.inv.save(self.state/f"attempt-{TICK//1800}.json", intent)
            ROT.inv.save(self.state/f"result-{TICK//1800}.json", result)
            return result
        ROT.run.side_effect = invoke
        self.assertEqual(watch.run_once(self.home, PIN)["reason"], "inconsistent_outcome")
        self.assertEqual(watch.read_day(self.home, TICK)[-1]["status"], "blocked")

    def test_corrupt_start_and_duplicate_fields(self):
        watch.run_once(self.home, PIN)
        path = self.journal/f"start-{TICK}.json"
        original = path.read_bytes()
        for bad in (b"[]", b'{"tick":0,'+original[1:], b"{}"):
            path.write_bytes(bad)
            with self.assertRaises(ValueError):
                watch.read_day(self.home, TICK)

    def test_rechecks_saved_status_and_rejects_replaced_ledger(self):
        def invoke(*args, **kwargs):
            intent, result = fixture(TICK)
            ROT.inv.save(self.state/f"attempt-{TICK//1800}.json", intent)
            ROT.inv.save(self.state/f"result-{TICK//1800}.json", result)
            ROT.qualification.publish(self.state, intent, result)
            watch.time.time.return_value = result["end"]
            return dict(result, shadow_after={"private": True})
        ROT.run.side_effect = invoke
        self.assertEqual(watch.run_once(self.home, PIN)["status"], "isolated_complete")
        self.assertEqual(watch.read_day(self.home, TICK+40)[-1]["status"], "isolated_complete")
        (self.state/f"qualification-v1-{TICK//1800}.json").write_bytes(b"{}\n")
        with self.assertRaises(ValueError):
            watch.read_day(self.home, TICK+40)
        watch.time.time.return_value = TICK+10800
        self.assertEqual(watch.run_once(self.home, PIN)["reason"], "prior_unresolved")
        ROT.run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
