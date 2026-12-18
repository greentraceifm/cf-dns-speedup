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
