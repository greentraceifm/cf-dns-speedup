import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cfip_rotation as rot
import cfip_calibration as cal

NOW = 1797146359
IP = "104.17.153.207"
OLD = "162.159.237.251"
SLOTS = dict(zip(rot.shadow.replay.slot_names("auto"), [OLD] + [f"104.17.2.{i}" for i in range(4)]))


def receipt():
    out = ["RETEST_RESERVED=83886080"]
    for i, role in enumerate(rot.ORDER):
        ip = IP if role == "candidate" else OLD
        out.append(f"sample={NOW+10*i} mode=isolated_fixed_{role} peer={ip}:443 local=redacted "
                   "http=200 bytes=20971520 elapsed=5.000000 MiBps=4.000 "
                   f"body_sha256={rot.shadow.BODY} byte_check=consistent byte_frames=3 edge_reply_bytes=21500000")
    return out + [f"VM36_PROFILE_DRILL=PASS auto_A_record={OLD} candidate={IP} parsed=3 malformed_rejected=1 "
                  "staged_copy_restored=byte_exact test_listeners_after=0 live_pid_unchanged=1 "
                  "production_candidate_samples=0 timing=retest_v1", "DRILL_RC=0"]


class Rotation(unittest.TestCase):
    def test_final_identity_rejection_is_bounded_and_bound_to_leg(self):
        def check(*notes, rc=1):
            lines = ["RETEST_RESERVED=83886080"]
            for i, role in enumerate(rot.ORDER[:3], 1):
                lines.append(f"leg={i} mode=isolated_fixed_{role} transfer=complete rc=0 http=200 "
                             "bytes=20971520 file_bytes=20971520 elapsed=5.000000 ok")
                if i < 3:
                    lines.append(receipt()[i])
            lines.extend([*notes, " ERROR: calibration flow identity rejected", f"DRILL_RC={rc}"])
            result = dict(mode="isolated", start=NOW)
            rot.record_response(result, "\n".join(lines).encode(), NOW+40)
            self.assertEqual(result["status"], "rejected")
            self.assertNotIn("sensitive", json.dumps(result))
            return result

        note = "FLOW_FINAL_REJECT=3 "
        for issue in ("binding", "frames", "checksum", "candidate_endpoint", "candidate_read",
                      "candidate_snapshot", "candidate_competing", "candidate_duplicate",
                      "candidate_reuse", "candidate_state", "candidate_closing"):
            result = check(note+issue)
            self.assertEqual((result["failed_leg"], result["role"], result["identity_issue"]),
                             (3, "candidate", issue))
        good = note+"candidate_closing"
        for notes in ((), (note+"sensitive",), (good, good), (good, "other"), (note+"edge",),
                      (good.replace("=3", "=2"),), (good+" sensitive",)):
            self.assertNotIn("identity_issue", check(*notes))
        self.assertNotIn("identity_issue", check(good, rc=2))

    def test_scheduled_dispatch(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(rot, "HOME", home))
        stamp = (NOW+28800)//86400*86400-28800+7*3600+2400
        env = dict.fromkeys(("passwall", "xray", "binary", "profile", "dependencies"), "b"*64)
        env["executor"] = rot.executor_digest()
        pin = rot.inv.digest(rot.inv.encode(env))
        clock = self.enterContext(patch.object(rot.time, "time", return_value=stamp-1))
        live = self.enterContext(patch.object(rot, "preflight", return_value=({"final": 0}, stamp, SLOTS)))
        self.enterContext(patch.object(rot, "current_environment", return_value=env))
        budget = self.enterContext(patch.object(rot, "read_budget", return_value=f"{stamp} 0\n".encode()))
        read = self.enterContext(patch.object(rot.source, "_read_bytes", side_effect=ValueError("timeout")))
        self.assertEqual(rot.run(True, scheduled=pin)["reason"], "off_tick")
        live.assert_not_called()
        clock.return_value = stamp
        with self.assertRaises(rot.PreflightError):
            rot.run(True, scheduled="a"*64)
        budget.assert_not_called()
        budget.return_value = f"{stamp} {rot.schedule.SHADOW_LIMIT}\n".encode()
        self.assertEqual(rot.run(True, scheduled=pin)["reason"], "budget")
        budget.return_value = f"{stamp} 0\n".encode()
        self.assertEqual(rot.run(False, scheduled=pin)["calibration_layout"], rot.schedule.PAIR)
        read.assert_not_called()
        with self.assertRaisesRegex(ValueError, "timeout"):
            rot.run(True, scheduled=pin)
        self.assertIn(b"readonly cfip_scheduled_env=", read.call_args.kwargs["payload"])
        self.assertIn(b"--calibrate-pair", read.call_args.kwargs["payload"])
        self.assertEqual(rot.run(True, scheduled=pin)["reason"], "global_cooldown")
        read.assert_called_once()
        live.return_value = ({"final": 3}, stamp, SLOTS)
        self.assertEqual(rot.run(True, scheduled=pin)["reason"], "reserve_target_met")

    def test_protected_discovery_and_sync(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (home / "inventory").mkdir()
        self.enterContext(patch.object(rot, "HOME", home))
        day = (NOW+28800)//86400*86400-28800
        cutoff = day+210*60-rot.schedule.FINISH
        self.assertFalse(rot.schedule.protected_time(cutoff-1))
        self.assertFalse(rot.schedule.protected_time(day+305*60))
        for stamp in (cutoff, day+220*60, day+275*60, day+305*60-1, day+86400-1):
            with (patch.object(rot, "preflight", return_value=({"final": 0}, stamp, SLOTS)),
                  patch.object(rot, "candidates") as inventory, patch.object(rot.inv, "save") as save):
                for calibration in (False, True):
                    self.assertEqual(rot.run(True, calibration=calibration)["reason"], "protected")
                inventory.assert_not_called()
                save.assert_not_called()
        with (patch.object(rot, "preflight", return_value=({"final": 0}, cutoff-1, SLOTS)),
              patch.object(rot.time, "time", return_value=cutoff), patch.object(rot.inv, "save") as save):
            self.assertEqual(rot.run(True, calibration=True)["reason"], "protected")
            save.assert_not_called()

    def test_renewal_receipt(self):
        original = receipt()
        lines = ["RENEW_RESERVED=41943040"]
        for i, sample in enumerate(original[2:4], 1):
            lines.extend([f"leg={i} mode=isolated_fixed_candidate transfer=complete rc=0 http=200 "
                          "bytes=20971520 file_bytes=20971520 elapsed=5.000000 ok", sample])
        lines.extend([original[-2].replace("retest_v1", "renew_v1"), original[-1]])

        def check(rows, renewal=True):
            report = dict(mode="isolated", ip=IP, incumbent=OLD, start=NOW, renewal=renewal)
            rot.record_response(report, "\n".join(rows).encode(), NOW+40)
            return report

        result = check(lines)
        self.assertEqual((result["status"], result["reserved_bytes"], result["observed_bytes"],
                          result["observed_legs"], result["apply"]), ("renewed", 41943040, 41943040, 2, False))
        for bad in (original, lines[:3]+lines[5:], lines+lines[-1:], lines[:1]+lines,
                    [original[0]]+lines[1:], [s.replace(IP, OLD) for s in lines],
                    [s.replace("frames=3", "frames=1") for s in lines], lines[:4]+lines[5:]):
            self.assertEqual(check(bad)["status"], "rejected")
        self.assertEqual(check(lines, False)["status"], "rejected")
        environment = dict.fromkeys(("passwall", "xray", "binary", "profile", "dependencies"), "a"*64)
        environment["executor"] = rot.executor_digest()
        bound = rot.wire(IP, renewal=True, environment=environment)
        self.assertIn(b" --measure-renew <<", bound)
        self.assertIn(b"readonly cfip_renew_env=", bound)
        for bad in (None, dict(environment, profile="'"), dict(environment, executor="b"*64)):
            with self.assertRaises(ValueError):
                rot.wire(IP, renewal=True, environment=bad)
        with self.assertRaises(ValueError):
            rot.wire(IP, renewal=True, calibration=True)

    def test_passive_diagnostics(self):
        report = dict(mode="calibration", calibration_layout="active_pair_v1")
        rot.record_response(report, b"EDGE_REJECT=activity\nERROR: production edge busy before reservation "
                            b"reason=window_changed\nDRILL_RC=1", NOW)
        self.assertEqual((report["status"], report["reason"], report["edge_issues"]),
                         ("busy", "window_changed", ["activity"]))
        self.assertFalse(report["reservation_seen"])
        self.assertNotIn("reserved_bytes", report)
        for detail in ("reuse", "opening", "closing", "lost", "competing", "snapshot"):
            self.assertEqual(rot.frame_counts(["EDGE_REJECT="+detail]), {"edge_issues": [detail]})
        self.assertEqual(rot.frame_counts(["EDGE_REJECT=lost", "EDGE_REJECT=raw detail"]), {})
        for reason in ("edge_change", "edge_activity"):
            lines = [f"production baseline busy before reservation reason={reason}", "DRILL_RC=1"]
            self.assertEqual(rot.window_result(lines)["reason"], reason)
        report = rot.window_result(["CAL_TRANSIENT=closing", "CAL_INVALID=owner_missing",
                                    "production baseline busy before reservation reason=frame", "DRILL_RC=1"])
        self.assertEqual(report["transient_state"], "closing")
        self.assertEqual(report["invalid_frame"], "owner_missing")
        self.assertEqual(rot.frame_counts(["CAL_INVALID=private", "CAL_TRANSIENT=other",
                                           "CAL_TRANSIENT=closing"]), {})

    def test_abort_accounting(self):
        def abort(note, rc=1, fourth=False):
            report = dict(mode="calibration")
            if fourth:
                lines = ["CALIBRATION_RESERVED=83886080"]
                for i, role in enumerate(rot.CAL_ORDER[:3], 1):
                    mode = "production_socks_1070" if role == "production" else "isolated_fixed_incumbent"
                    lines += [f"leg={i} mode={mode} transfer=complete rc=0 http=200 bytes=20971520 ", "sample=x"]
            else:
                report["calibration_layout"] = "active_pair_v1"
                lines = ["CAL_PAIR_RESERVED=41943040"]
            lines += ["FLOW_REJECT=edge_activity", "CAL_BYTE_REJECT=identity frames=2", note,
                      "ERROR: calibration byte attribution rejected"]
            if rc == 90:
                lines.append("drill cleanup incomplete")
            rot.record_response(report, "\n".join(lines+[f"DRILL_RC={rc}"]).encode(), NOW)
            return report

        note = "CAL_ABORT=1 body_min=123"
        result = abort(note)
        self.assertEqual((result["status"], result["observed_bytes"], result["reserved_bytes"],
                          result["identity_issue"]), ("rejected", 123, 41943040, "edge_activity"))
        self.assertTrue(result["observed_lower_bound"])
        self.assertEqual(abort(note, 90)["status"], "cleanup_failed")
        fourth = abort("CAL_ABORT=4 body_min=123", fourth=True)
        self.assertEqual((fourth["observed_bytes"], fourth["reserved_bytes"]), (3*20971520+123, 83886080))
        for bad in (note+"\n"+note, "CAL_ABORT=1 body_min=20971521", "CAL_ABORT=4 body_min=3"):
            self.assertEqual(abort(bad)["reason"], "invalid_abort")
        self.assertEqual(abort(note, 0)["status"], "rejected")

    def test_calibration_byte_reason(self):
        for code in ("pair", "private", "pair frames=3\nCAL_BYTE_REJECT=pair"):
            report = dict(mode="calibration")
            raw = f"CAL_BYTE_REJECT={code} frames=3\nERROR: calibration byte attribution rejected\nDRILL_RC=1"
            rot.record_response(report, raw.encode(), NOW)
            self.assertEqual(report.get("byte_issue"), "pair" if code == "pair" else None)
            self.assertEqual(report["status"], "rejected")
            self.assertNotIn("private", json.dumps(report))

    def test_counter_rejections_are_bounded_and_never_samples(self):
        for phase in ("live", "final"):
            for cause in ("missing", "duplicate", "reverse", "untracked", "format", "zero", "range",
                          "ambiguous", "timeout", "killed", "read", "secret", "read\nCAL_BYTE_REJECT=pair"):
                code = f"counter_{phase}_{cause}"
                report = dict(mode="isolated")
                raw = f"CAL_BYTE_REJECT={code} frames=0\nERROR: calibration byte attribution rejected\nDRILL_RC=1"
                rot.record_response(report, raw.encode(), NOW)
                self.assertEqual(report["status"], "rejected")
                self.assertNotIn("samples", report)
                self.assertEqual(report.get("byte_issue"), None if cause == "secret" or "\n" in cause else code)

    def test_skip_preserves_original_expiry_only(self):
        prior = dict(ip=IP, start=NOW-18000, floor=4)
        rows = [dict(ip=IP, epoch=NOW-18000)]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            entry = dict(ip=IP, start=NOW, cycle="cycle", source="inventory")
            (root / f"attempt-{NOW//1800}.json").write_text(json.dumps(entry))
            for status, reserved, expected in (("busy", False, 1), ("budget", False, 1),
                                               ("busy", True, 0), ("transfer_failed", False, 0)):
                report = dict(entry, mode="isolated", production_samples=0, status=status,
                              reservation_seen=reserved, drill_rc=1, complete_legs=0)
                (root / f"result-{NOW//1800}.json").write_text(json.dumps(report))
                attempts = [prior, *rot.previous_runs(root, NOW)]
                self.assertFalse(rot.queue(rows, attempts, NOW, dynamic=True))
                self.assertEqual(len(rot.shortlist(rows, SLOTS, attempts, NOW)["candidates"]), expected)
                self.assertFalse(rot.shortlist(rows, SLOTS, attempts, NOW+3600)["candidates"])

    def test_shortlist(self):
        addresses = [IP, OLD] + [f"104.17.1.{i}" for i in range(1, 7)]
        rows = [dict(ip=ip, epoch=NOW-60) for ip in addresses]
        attempts = [dict(ip=ip, floor=floor, start=NOW-100)
                    for ip, floor in zip(addresses, (2, 9, 3.5, 6.5, 1.99, 5, 7, 7))]
        attempts[-1]["start"] = NOW-21600
        rows[-2]["epoch"] = NOW-172800
        attempts.append(dict(ip=addresses[-3], start=NOW-1, status="transfer_failed"))
        result = rot.shortlist(rows, SLOTS, attempts, NOW)
        self.assertEqual(result["counts"], {"2": 3, "3.5": 2, "4.0": 1, "6.5": 1})
        self.assertFalse(result["apply"])
        self.assertEqual([r["minimum_MiBps"] for r in result["candidates"]], [6.5, 3.5, 2])

    def test_incumbent_failure_keeps_independent_evidence(self):
        for failed, received in ((1, 11307320), (1, 1241326), (4, 1241326)):
            base = receipt()
            lines = base[:1]
            for leg in range(1, 4 if failed == 1 else 5):
                prefix = f"leg={leg} mode=isolated_fixed_{rot.ORDER[leg-1]} transfer="
                if leg == failed:
                    lines.extend([prefix + f"rejected rc=28 http=200 bytes={received} file_bytes={received} "
                                  "elapsed=35.000726 phases=unknown", f"INCUMBENT_FAILED={failed}"])
                else:
                    lines.extend([prefix + "complete rc=0 http=200 bytes=20971520 file_bytes=20971520 "
                                  "elapsed=5.000000 phases=unknown",
                                  base[leg].replace(str(NOW+10*(leg-1)), str(NOW+40+10*(leg-1)))])
            lines.extend([base[-2].replace("retest_v1", "candidate_only_v1"), base[-1]])
            def evaluate(data):
                result = dict(incumbent=OLD, ip=IP, start=NOW, mode="isolated", production_samples=0)
                rot.record_response(result, "\n".join(data).encode(), NOW+115)
                return result
            result = evaluate(lines)
            self.assertEqual(result["status"], "candidate_only")
            self.assertEqual([s["peer"] for s in result["samples"]], [IP, IP])
            self.assertEqual(result["observed_bytes"], received + (2 if failed == 1 else 3)*20971520)
            self.assertEqual(result["reserved_bytes"], 83886080)
            self.assertFalse(result["apply"])
            for old, new in [("byte_frames=3", "byte_frames=0"), (IP, OLD),
                             ("rc=28", "rc=23"), ("candidate_only_v1", "retest_v1"),
                             ("test_listeners_after=0", "test_listeners_after=1"),
                             ("INCUMBENT_FAILED=", "UNKNOWN=")]:
                self.assertNotIn("samples", evaluate([s.replace(old, new) for s in lines]))
            self.assertEqual(evaluate(lines+["cleanup incomplete", "DRILL_RC=90"])["status"], "cleanup_failed")
            if failed == 1:
                both = lines[:3] + [lines[1].replace("leg=1", "leg=2").replace("incumbent", "candidate"),
                                    "DRILL_RC=1"]
                self.assertEqual(evaluate(both)["role"], "candidate")
                self.assertNotIn("samples", evaluate(both))

    def test_untested_preserves_global_interval(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            entry = dict(start=NOW, ip=IP, cycle="cycle", source="inventory", slots=SLOTS)
            rot.inv.save(state / f"attempt-{NOW//1800}.json", entry)
            rot.inv.save(state / f"result-{NOW//1800}.json", dict(entry, mode="isolated", production_samples=0,
                         status="transfer_failed", failed_leg=1, complete_legs=0, observed_legs=1, role="incumbent"))
            rows = [dict(ip=IP, epoch=NOW, minimum=4, formal=False)]
            attempts = rot.previous_runs(state, NOW+1800)
            self.assertFalse(rot.queue(rows, attempts, NOW+1799))
            self.assertEqual(rot.queue(rows, attempts, NOW+1800), rows)

    def test_same_ip_calibration(self):
        lines = receipt()
        lines[0] = "CALIBRATION_RESERVED=83886080"
        lines[-2] = lines[-2].replace("retest_v1", "active_calibration_v1")
        for i in (2, 3):
            lines[i] = lines[i].replace("fixed_candidate", "fixed_incumbent").replace(IP, OLD)
        for i in (1, 4):
            lines[i] = lines[i].replace(
                f"isolated_fixed_incumbent peer={OLD}:443 local=redacted",
                "production_socks_1070 peer=unknown local=unknown").replace(
                "byte_check=", f"corroborated_peer={OLD}:443 socket_delta=1 active_delta=2 "
                "passive_delta=1 matching_frames=3 continuous=1 byte_check=")
        samples = rot.parse(lines, OLD, IP, NOW, NOW+40, calibration=True)
        report = dict(mode="calibration", ip=IP, incumbent=OLD, start=NOW, executor="e"*64)
        missing = report.copy()
        rot.record_response(missing, "\n".join(lines).encode(), NOW+40)
        self.assertEqual(missing["receipt_error"], "environment")
        env = "CAL_ENV=" + " ".join(c*64 for c in "abcdf")
        wire = [lines[0]]
        for leg, line in enumerate(lines[1:5], 1):
            mode = line.split("mode=")[1].split()[0]
            elapsed = line.split("elapsed=")[1].split()[0]
            wire.append(f"leg={leg} mode={mode} transfer=complete rc=0 http=200 bytes=20971520 "
                        f"file_bytes=20971520 elapsed={elapsed} phases=unknown")
            if leg in (1, 4):
                wire.append(f"CFIP_LOOP_V1={leg} 2 1000000")
            wire.extend([f"CFIP_FLOW_V1={leg} {OLD} {samples[leg-1]['frames']} {leg:064x}", line])
        raw = "\n".join(wire + [env] + lines[-2:])
        pair = "\n".join(wire[:8] + [env] + lines[-2:]).replace(
            "CALIBRATION_RESERVED=83886080", "CAL_PAIR_RESERVED=41943040").replace(
            "active_calibration_v1", "active_pair_v1").replace(f"candidate={IP}", f"candidate={OLD}")
        for data, declared, valid in (
            (pair, True, True), (pair, False, False), (raw, True, False),
            (pair.replace("41943040", "83886080"), True, False),
            (pair.replace("continuous=1", "continuous=0"), True, False),
            (pair.replace("active_delta=2", "active_delta=3"), True, False),
            (pair.replace("CFIP_LOOP_V1=1", "CFIP_LOOP_V1=2"), True, False),
            (pair.replace("active_pair_v1", "active_calibration_v1"), True, False),
        ):
            current = dict(report, ip=OLD, observer_version=1)
            if declared:
                current["calibration_layout"] = "active_pair_v1"
            rot.record_response(current, data.encode(), NOW+40)
            self.assertEqual(current["status"], "calibration_complete" if valid else "rejected", current)
            if valid:
                self.assertEqual(current["observed_bytes"], current["reserved_bytes"])
                self.assertEqual(current["observed_legs"], 2)
        self.assertIn(b"--calibrate-pair", rot.wire(OLD, calibration=True, single_pair=True))
        for kwargs in (dict(), dict(calibration=True, window=True), dict(calibration=True, renewal=True)):
            with self.assertRaises(ValueError):
                rot.wire(OLD, single_pair=True, **kwargs)
        scoped = raw.replace("active_delta=2", "active_delta=4").replace(
            "continuous=1 ", "continuous=1 scope=conntrack_v1 ")
        for invalid in (scoped, scoped.replace("active_delta=4", "active_delta=2"),
                        raw.replace("active_delta=2", "active_delta=3"),
                        raw.replace("passive_delta=1", "passive_delta=2")):
            broken = dict(report, observer_version=1)
            rot.record_response(broken, invalid.encode(), NOW+40)
            self.assertEqual(broken["status"], "rejected")
        no_observer = dict(report)
        rot.record_response(no_observer, scoped.encode(), NOW+40)
        self.assertEqual(no_observer["status"], "rejected")
        for change in ("", "CFIP_LOOP_V1=1 1 1000000", "CFIP_LOOP_V1=2 2 1000000",
                       "CFIP_LOOP_V1=1 2 1000000\nCFIP_LOOP_V1=1 2 1000000", None):
            current = dict(report, observer_version=1)
            data = raw if change is None else raw.replace("CFIP_LOOP_V1=1 2 1000000", change)
            rot.record_response(current, data.encode(), NOW+40)
            if change is None:
                self.assertEqual(current["status"], "calibration_complete", current)
                self.assertEqual(current["samples"][-1]["loop_frames"], 2)
            else:
                self.assertEqual(current["status"], "rejected")
        success = report.copy()
        rot.record_response(success, "\n".join([env]+lines).encode(), NOW+40)
        self.assertEqual(success["status"], "calibration_complete")
        self.assertEqual(success["environment"]["profile"], "f"*64)
        self.assertEqual(success["observed_bytes"], 83886080)
        success.update(equivalence_reviewed=False, production_samples=0)
        draft = cal.review_input([success], NOW+40)
        self.assertEqual(draft["count"], 2)
        for change in (dict(environment=dict(success["environment"], binary="missing")),
                       dict(drill_rc=False), dict(observed_bytes=0), dict(reservation_seen=False),
                       dict(end=float(NOW+40)), dict(samples=[dict(samples[0], seconds=True)]+samples[1:]),
                       dict(samples=[samples[0], dict(samples[1], epoch=NOW)]+samples[2:])):
            with self.subTest(fields=list(change)), self.assertRaises(ValueError):
                cal.review_input([dict(success, **change)], NOW+40)
        self.assertEqual(cal.review_input([{"status": "skip"}, success], NOW+40), draft)
        self.assertEqual(draft["pairs"][1]["live"]["start"], NOW+30)
        self.assertEqual(cal.evaluate(draft["pairs"], success["environment"],
                                      success["environment"], NOW+40)["status"], "BLOCKED")
        with self.assertRaises(ValueError):
            cal.review_input([success, success], NOW+40)
        with self.assertRaises(ValueError):
            cal.review_input([dict(success, incumbent=IP)], NOW+40)
        rejected = report.copy()
        rot.record_response(rejected, "\n".join(lines).replace("continuous=1", "continuous=0").encode(), NOW+40)
        self.assertEqual(rejected["role"], "production")
        self.assertEqual([s["peer"] for s in samples], [OLD]*4)
        with self.assertRaises(rot.ReceiptError):
            rot.parse(lines, OLD, IP, NOW, NOW+40)
        for before, after in ((OLD, IP), ("continuous=1", "continuous=0"),
                              ("active_delta=2", "active_delta=3"), ("matching_frames=3", "matching_frames=1")):
            bad = lines.copy()
            bad[1] = bad[1].replace(before, after)
            with self.assertRaises(rot.ReceiptError):
                rot.parse(bad, OLD, IP, NOW, NOW+40, calibration=True)

    def test_competing_and_unrelated_dials(self):
        frame = "ordinary_frame invalid=0 transient=0 unexpected=1 lost=0 outbound=3 caller=1 inbound=1"
        diag = "CAL_DIALS=target:2 other:1"
        self.assertEqual(rot.frame_counts([diag, frame])["dial_counts"], dict(target=2, other=1))
        for bad in ([], [diag, diag], [diag+" private"], ["CAL_DIALS=target:1 other:2"]):
            self.assertNotIn("dial_counts", rot.frame_counts(bad+[frame]))

    def test_calibration_peer_rejection(self):
        for code in ("tcp_counts", "few_frames", "frame_ambiguous", "caller_mismatch",
                     "counters_unavailable", "scope_unverified", "private"):
            report = dict(mode="calibration")
            raw = f"CAL_PEER_REJECT={code}\nERROR: calibration production peer rejected\nDRILL_RC=1"
            rot.record_response(report, raw.encode(), NOW)
            self.assertEqual(report.get("peer_issue"), code if code != "private" else None)
            self.assertNotIn("samples", report)
            self.assertNotIn("private", json.dumps(report))

    def test_calibration_monitor_contention(self):
        script = rot.wire(IP, calibration=True)
        self.assertLess(script.index(b"flock -n 8"), script.index(b"bash -s --"))
        self.assertNotIn(b"health monitor busy", rot.wire(IP))
        report = dict(mode="calibration")
        rot.record_response(report, b"health monitor busy\nDRILL_RC=75\n", NOW)
        self.assertEqual(report["status"], "busy")
        self.assertFalse(report["reservation_seen"])
        self.assertEqual(report["reason"], "health_lock")
        for wait in ("32 20", "52 0", "53 0", "1 21", "50 4", "0 0\nCAL_WAIT=0 0", "x private"):
            result = dict(mode="calibration")
            rot.record_response(result, f"CAL_WAIT={wait}\nhealth monitor busy\nDRILL_RC=75\n".encode(), NOW)
            if wait in ("32 20", "52 0"):
                self.assertEqual(result["health_phase_s"] + result["health_lock_s"], 52)
                self.assertEqual(result["reason"], "health_lock")
            else:
                self.assertEqual(result["reason"], "invalid_monitor_wait")
                self.assertNotIn("private", json.dumps(result))
        prefix = "production baseline busy before reservation reason="
        self.assertEqual(rot.busy_reason([prefix+"tcp_change"]), "tcp_change")
        self.assertEqual(rot.busy_reason([prefix+"private"]), "busy")
        self.assertIn(b"--calibration-window", rot.wire(IP, calibration=True, window=True))
        self.assertNotIn(b"health monitor busy", rot.wire(IP, calibration=True, window=True))
        with self.assertRaises(ValueError):
            rot.wire(IP, window=True)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux shell")
    def test_bounded_monitor_wait(self):
        for release in (0, 12, 20, 21):
            script = f"""set -eu
flock() {{ [ "$waited" -ge {release} ]; }}
sleep() {{ [ "$1" = 1 ]; }}
{rot.monitor_guard().replace('/root/cfip-health/vm36-health.sh', '"$1"')}
echo ready=$waited
"""
            output = subprocess.run(["sh", "-s", "--", __file__], input=script, text=True, capture_output=True,
                                    check=True, timeout=3).stdout
            self.assertEqual(output, f"CAL_WAIT=0 {release}\nready={release}\n" if release <= 20 else
                             "CAL_WAIT=0 20\nhealth monitor busy\nDRILL_RC=75\n")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux shell")
    def test_monitor_phase_alignment(self):
        guard = rot.monitor_guard().replace("/root/cfip-health/vm36-health.sh", '"$1"').replace(
            "/tmp/cfip-health/latest", '"$2"')
        with tempfile.TemporaryDirectory() as tmp:
            latest = Path(tmp) / "latest"
            for age, after, expected in ((29, 10, 0), (30, 40, 40), (34, 36, 36), (55, 10, 10),
                                         (63, 26, 26), (63, 27, 52), (60, 53, 52), (115, 20, 0)):
                latest.write_text(f"schema=cfip.health.v1 epoch={NOW-age} path=direct_head\n")
                script = f"""set -eu
date() {{ echo $(({NOW}+phase)); }}
sleep() {{
  [ "$1" = 1 ]
  if [ "$phase" = {after-1} ]; then
      echo 'schema=cfip.health.v1 epoch={NOW-age+60} path=direct_head' >"$latest"
  fi
}}
{guard}
echo ready=$CFIP_PHASE_WAIT
"""
                out = subprocess.run(["sh", "-s", "--", __file__, latest], input=script,
                                     capture_output=True, text=True, check=True, timeout=5)
                terminal = "health monitor busy\nDRILL_RC=75\n" if expected == 52 else f"ready={expected}\n"
                self.assertEqual(out.stdout, f"CAL_WAIT={expected} 0\n"+terminal)

    def test_window_receipt(self):
        notice = "2026-12-17 09:35:00 using PassWall runtime JSON fallback: global.json"
        good = ["CAL_WINDOW=quiet reserved=0 observed=0 qualified=0", "DRILL_RC=0"]
        for lines in (good, [notice]+good):
            self.assertEqual(rot.window_result(lines)["window"], "quiet")
        for lines in ([notice, notice]+good, ["unknown"]+good, good[:-1], good+["DRILL_RC=90"]):
            with self.assertRaises(ValueError):
                rot.window_result(lines)

    def test_frame_diagnostic_redaction(self):
        frame = "ordinary_frame invalid=0 transient=1 unexpected=0 lost=0 outbound=1 caller=1 inbound=1"
        for suffix in ("", " private", "\n" + frame):
            report = dict(mode="calibration")
            raw = frame + suffix + "\nERROR: calibration production peer rejected\nDRILL_RC=1"
            rot.record_response(report, raw.encode(), NOW)
            self.assertEqual("frame_counts" in report, not suffix)
            self.assertNotIn("private", json.dumps(report))

    def test_calibration_timeout(self):
        report = dict(mode="calibration")
        raw = (b"CALIBRATION_RESERVED=83886080\nleg=1 mode=production_socks_1070 transfer=rejected "
               b"rc=28 http=200 bytes=401 file_bytes=401 elapsed=35.000000 phases=unknown\nDRILL_RC=1")
        rot.record_response(report, raw, NOW)
        self.assertEqual((report["role"], report["observed_bytes"], report["reserved_bytes"]),
                         ("production", 401, 83886080))
        self.assertNotIn("samples", report)

    def test_calibration_shared_intent(self):
        row = dict(ip=IP, epoch=NOW, minimum=4, formal=False)
        attempt = dict(ip=IP, start=NOW, mode="calibration")
        self.assertFalse(rot.queue([row], [attempt], NOW+1799))
        self.assertEqual(rot.queue([row], [attempt], NOW+1800), [row])

    def test_live_audit(self):
        snapshot = ("STABLE_LIVE_ATTEMPT=1 verified occupancy_known=1 real_header_verified_format=0 "
                    "real_path_id_valid=0 real_profile_format_valid=0 real_qualified=0 final=0 "
                    "real_stale_timestamp=14\nSTABLE_LIVE=verified\n"
                    "PAIR_LAYOUT=absent inbounds=3 vmess=1 api=false probe_ports=0\n")
        with patch.object(rot.source, "_read_bytes", return_value=snapshot.encode()) as read:
            self.assertEqual(rot.production_status()["real_stale_timestamp"], 14)
            for field in ("absent", "STABLE_LIVE=verified", "final=0"):
                read.return_value = snapshot.replace(field, "unknown").encode()
                with self.assertRaises((KeyError, ValueError)):
                    rot.production_status()
            read.return_value = snapshot.replace("final=0", "final=0 final=1").encode()
            with self.assertRaisesRegex(rot.PreflightError, "^audit_format$"):
                rot.production_status()
            read.return_value = snapshot.replace("inbounds=3", "inbounds=4").encode()
            with self.assertRaisesRegex(rot.PreflightError, "^layout_unverified$"):
                rot.preflight()
            read.return_value = ("STABLE_LIVE_ATTEMPT=1 unknown reason=api_dns\n"
                                 "STABLE_LIVE_ATTEMPT=2 unknown reason=api_dns\nSTABLE_LIVE=unknown\n"
                                 + snapshot.splitlines()[-1]).encode()
            with self.assertRaisesRegex(rot.PreflightError, "^audit_api_dns$"):
                rot.preflight()
            read.return_value = ("STABLE_LIVE_ATTEMPT=1 unknown reason=invalid_evidence\n"
                                 "STABLE_LIVE=unknown\n" + snapshot.splitlines()[-1]).encode()
            with self.assertRaisesRegex(rot.PreflightError, "^audit_invalid_evidence$"):
                rot.preflight()

    def test_preflight_stops_before_intent_and_redacts_remote_input(self):
        with (tempfile.TemporaryDirectory() as temp, patch.object(rot, "HOME", Path(temp)),
              patch.object(rot, "production_status", return_value=dict(final=0)) as live,
              patch.object(rot.source, "read_live_slots") as read, patch.object(rot, "wire") as wire):
            for msg, code in (("missing or conflicting DNS for auto2", "slot_dns_auto2"),
                              ("missing or conflicting DNS for auto2 private", "snapshot_input"),
                              ("fixed maintenance read failed or timed out", "snapshot_transport")):
                read.side_effect = ValueError(msg)
                with self.assertRaisesRegex(rot.PreflightError, "^"+code+"$"):
                    rot.run(True, calibration=True)
            live.side_effect = ValueError("private")
            with self.assertRaisesRegex(rot.PreflightError, "^audit_input$"):
                rot.run(True, calibration=True)
            self.assertFalse((rot.HOME / "rotation").exists())
            wire.assert_not_called()

    def test_transport(self):
        with patch.object(subprocess, "check_output", return_value=b"ok") as call:
            rot.source._read_bytes("date")
            self.assertNotIn("input", call.call_args.kwargs)
            rot.source._read_bytes("date", payload=b"fixed")
            self.assertNotIn("stdin", call.call_args.kwargs)
        self.assertIn(b"reserve_pair_budget() (", rot.wire(IP))
        with self.assertRaises(ValueError):
            rot.wire("127.0.0.1")

    def test_same_day_refresh(self):
        now = (NOW+28800)//86400*86400 - 28800 + 22*3600
        row = dict(ip=IP, epoch=now-28800, minimum=3.7, formal=False)
        fresh = dict(row, ip="104.21.40.230", minimum=7)
        rows = [fresh, row]
        prior = dict(ip=IP, start=now-21600, floor=3.5, status="candidate_only")
        self.assertEqual(rot.queue(rows, [prior], now), [row, fresh])
        self.assertEqual(rot.queue(rows, [prior], now+3600), rows)
        self.assertEqual(rot.queue(rows, [dict(prior, start=now-21599)], now), [fresh])
        self.assertEqual(rot.queue(rows, [dict(prior, floor=3.499)], now), rows)
        self.assertFalse(rot.shortlist(rows, SLOTS, [prior], now)["candidates"])

    def test_dynamic_completion_margin(self):
        row = dict(ip=IP, epoch=NOW)
        urgent = dict(ip=OLD, epoch=NOW-172800+600)
        prior = dict(ip=IP, start=NOW-20000, floor=4)
        second = dict(ip=OLD, start=NOW-19000, floor=4)
        self.assertEqual(rot.queue([row, urgent], [prior, second], NOW, dynamic=True), [urgent, row])
        env = dict.fromkeys(("passwall", "xray", "binary", "profile", "executor", "dependencies"), "a"*64)
        verified = dict(prior, status="isolated_complete", renewal_environment=env, renewal_parent="a"*64)
        self.assertEqual(rot.queue([row, urgent], [verified, second], NOW, dynamic=True), [row, urgent])
        for remaining, expected in [(351, [row]), (350, []), (301, []), (300, []), (50, []), (0, [row])]:
            last = dict(prior, start=NOW-21600+remaining)
            self.assertEqual(rot.queue([row], [last], NOW, dynamic=True), expected)
            self.assertEqual(rot.queue([row], [dict(verified, start=last["start"])], NOW, dynamic=True), expected)
        for remaining in (301, 350, 351):
            old = dict(row, epoch=NOW-172800+remaining)
            self.assertEqual(rot.queue([old], [], NOW, dynamic=True), [old] if remaining > 350 else [])

    def test_cross_day_rotation(self):
        row = dict(ip=IP, epoch=NOW-86400, minimum=3.7, formal=False)
        rows = [dict(row, epoch=NOW, ip=OLD, minimum=4, formal=True), row]
        attempt = dict(ip=IP, start=NOW-3600)
        self.assertEqual(rot.queue(rows, [], NOW)[0], row)
        self.assertEqual(rot.queue(rows, [attempt], NOW), rows[:1])
        day_old = dict(attempt, start=NOW-86400, floor=3.8)
        self.assertEqual(rot.queue(rows, [day_old], NOW+3600)[0], row)
        self.assertEqual(rot.queue(rows, [day_old], NOW)[0], rows[0])
        self.assertEqual(rot.queue([row], [dict(attempt, status="busy")], NOW), [row])
        self.assertFalse(rot.queue(rows, [dict(attempt, start=NOW-10)], NOW))
        self.assertFalse(rot.queue(rows, [], NOW+172801))
        with self.assertRaises(ValueError):
            rot.queue(rows, [dict(attempt, start=NOW+1)], NOW)

    def test_receipt(self):
        def parse(lines):
            return rot.parse(lines, OLD, IP, NOW, NOW+260)
        self.assertEqual(len(parse(receipt())), 4)
        for before, after in ((IP, OLD), ("200 ", "206 "), ("20971520", "1"), ("consistent", "unknown"),
                              ("4.000 ", "4.500 "), (rot.shadow.BODY, "0"*64), ("frames=3", "frames=1"),
                              ("isolated_fixed", "production"), (str(NOW+30), str(NOW+150))):
            lines = receipt()
            index = 4 if before == str(NOW+30) else 2
            lines[index] = lines[index].replace(before, after)
            with self.assertRaises(ValueError, msg=before):
                parse(lines)
        for lines in (receipt()[1:], receipt()[:-1], receipt()[:2]+receipt()[3:], receipt()[:3]+receipt()[2:]):
            with self.assertRaises(ValueError):
                parse(lines)

    def test_receipt_diagnostics(self):
        for old, new, code in [
                ("MiBps=4.000", "MiBps=4.008", "rate"),
                ("http=200", "http=206", "sample_identity_or_body"),
                ("byte_frames=3", "byte_frames=1", "byte_range"),
                ("elapsed=5.000000", "elapsed=0.000000", "leg_window"),
                ("consistent byte_frames=3 edge_reply_bytes=21500000", "unknown byte_frames=2 byte_issue=private", "byte_evidence"),
                ("consistent byte_frames=3 edge_reply_bytes=21500000", "unknown byte_frames=1 byte_issue=few_frames", "byte_few_frames")]:
            lines = receipt()
            lines[3] = lines[3].replace(old, new)
            report = dict(ip=IP, incumbent=OLD, start=NOW)
            rot.record_response(report, "\n".join(lines).encode(), NOW+60)
            self.assertEqual((report["reason"], report["receipt_error"], report["failed_leg"], report["role"]),
                             ("invalid_receipt", code, 3, "candidate"))
            self.assertNotIn("samples", report)
            self.assertNotIn("private", json.dumps(report))
        for lines, code in [(receipt()[1:], "reservation"), (receipt()[:-3]+receipt()[-2:], "sample_count"),
                            (receipt()[1:2]+receipt()[:1]+receipt()[2:], "reservation"),
                            (["DRILL_RC=1"]+receipt(), "terminal"),
                            (["VM36_PROFILE_DRILL=FAIL"]+receipt(), "terminal"),
                            (receipt()[:-2]+["DRILL_RC=0"], "terminal")]:
            report = dict(ip=IP, incumbent=OLD, start=NOW)
            rot.record_response(report, "\n".join(lines).encode(), NOW+60)
            self.assertEqual(report["receipt_error"], code)
            self.assertNotIn("failed_leg", report)

    def test_binary_change_is_an_explicit_rejection(self):
        report = {}
        rot.record_response(report, b"2026-12-30 17:13:57 ERROR: Xray differs from reviewed binary\nDRILL_RC=1\n", NOW)
        self.assertEqual((report["status"], report["reason"], report["reservation_seen"]),
                         ("rejected", "unreviewed_xray", False))
        self.assertNotIn("samples", report)

    def test_redacted_timeout(self):
        raw = (b"2026-12-13 20:53:34 using PassWall runtime JSON fallback: global.json\n"
               b"slot=auto1 resolver=1.1.1.1 attempt=1 reason=timeout\n"
               b"slot=auto1 resolver=1.1.1.1 attempt=2 reason=timeout\n"
               b"2026-12-13 20:53:45 ERROR: slot resolver failed\nDRILL_RC=1\n")
        report = {}
        rot.record_response(report, raw, NOW)
        self.assertEqual(report, dict(status="rejected", end=NOW, drill_rc=1, reservation_seen=False,
                         complete_legs=0, slot="auto1", resolver="1.1.1.1", reason="dns_timeout", attempt=2,
                         response_sha256="e58a2916e9396a549678594d1ac2bdf898d7b11b6ae8c091621bc5c839360541"))
        for data, reason in [(raw.replace(b"attempt=2", b"attempt=3"), "dns_timeout"),
                             (raw.replace(b"timeout", b"private"), "drill_failed"),
                             (b"private", "missing_terminal"), (b"\xff", "invalid_encoding"),
                             (b"private\nDRILL_RC=0\n", "invalid_receipt")]:
            report = dict(ip=IP, incumbent=OLD, start=NOW)
            rot.record_response(report, data, NOW)
            self.assertEqual(report["reason"], reason)
            self.assertNotIn("private", json.dumps(report))
            self.assertNotIn("samples", report)

    def test_transfer_diagnostics_never_earn_credit(self):
        line = ("leg=1 mode=isolated_fixed_incumbent transfer=rejected rc=28 http=200 "
                "bytes=9367700 file_bytes=9367700 elapsed=35.000000 phases=unknown")
        full = line.replace("9367700", "20971520").replace("rc=28", "rc=0")
        for diagnostic, reason in [(line, "curl_timeout"), (line.replace("rc=28", "rc=56"), "curl_failed"),
                                   (line.replace("rc=28", "rc=0"), "byte_count"), (full, "body_digest"),
                                   (full.replace("http=200", "http=503"), "http_status")]:
            report = {}
            raw = f"RETEST_RESERVED=83886080\n{diagnostic} private\nDRILL_RC=1\n".encode()
            rot.record_response(report, raw, NOW)
            self.assertEqual((report["status"], report["reason"]), ("transfer_failed", reason))
            self.assertNotIn("samples", report)
            self.assertNotIn("private", json.dumps(report))
            if reason == "curl_timeout":
                self.assertEqual((report["received"], report["seconds"]), (9367700, 35))
        for lines in ([line, line], [line.replace("incumbent", "candidate")], [line.replace("leg=1", "leg=3")]):
            self.assertEqual(rot.failed_transfer(lines, 0), {})

    def test_transfer_phases_are_diagnostic_only(self):
        first = ("leg=1 mode=isolated_fixed_incumbent transfer=complete rc=0 http=200 "
                 "bytes=20971520 file_bytes=20971520 elapsed=6.000000 tls_ready_s=0.500000 "
                 "ttfb_s=1.000000 after_tls_s=0.500000 response_s=5.000000 response_MiBps=4.000")
        last = ("leg=2 mode=isolated_fixed_candidate transfer=rejected rc=28 http=200 "
                "bytes=2097152 file_bytes=2097152 elapsed=35.000000 tls_ready_s=1.000000 "
                "ttfb_s=3.000000 after_tls_s=2.000000 response_s=32.000000 response_MiBps=0.063")

        def report(line):
            result = {}
            rot.record_response(result, f"RETEST_RESERVED=83886080\n{first}\n{line}\nDRILL_RC=1".encode(), NOW)
            self.assertEqual(result["status"], "transfer_failed")
            self.assertNotIn("samples", result)
            self.assertNotIn("private", json.dumps(result))
            return result.get("transfer_phases", [])

        phases = report(last)
        self.assertEqual([row["role"] for row in phases], ["incumbent", "candidate"])
        self.assertEqual((phases[1]["response_s"], phases[1]["received"]), (32, 2097152))
        for old, new in (("0.063", "0.064"), ("32.000000", "0.000000"), ("3.000000", "0.200000"),
                         ("after_tls_s=2", "after_tls_s=1"), ("file_bytes=2097152", "file_bytes=0"),
                         ("leg=2", "leg=1"), ("candidate", "incumbent"), ("0.063", "0.063 private")):
            self.assertFalse(any(r["leg"] == 2 for r in report(last.replace(old, new))))
        self.assertFalse(rot.transfer_phases([first]*5, rot.ORDER))
        self.assertFalse(rot.transfer_phases([first.replace("rc=0", "rc=28")], rot.ORDER))
        production = first.replace("isolated_fixed_incumbent", "production_socks_1070")
        self.assertEqual(rot.transfer_phases([production], rot.CAL_ORDER)[0]["role"], "production")

    def test_recovered_timeout_and_cleanup(self):
        lines = ["slot=auto1 resolver=1.1.1.1 attempt=1 reason=timeout"] + receipt()
        for suffix, status in [([], "isolated_complete"), (["drill cleanup incomplete", "DRILL_RC=90"],
                                                          "cleanup_failed")]:
            report = dict(ip=IP, incumbent=OLD, start=NOW)
            rot.record_response(report, "\n".join(lines+suffix).encode(), NOW+45)
            self.assertEqual(report["status"], status)
            self.assertTrue(report["reservation_seen"])
            self.assertEqual("samples" in report, not suffix)

    def test_skip_reports_supply(self):
        with (tempfile.TemporaryDirectory() as temp, patch.object(rot, "HOME", Path(temp)),
              patch.object(rot, "production_status", return_value=dict(final=0)) as live,
              patch.object(rot.source, "read_live_slots", return_value=(NOW, NOW, SLOTS)),
              patch.object(rot, "candidates", return_value=("cycle", "inventory", [])) as stock,
              patch.object(rot.source, "_read_bytes") as read,
              patch.object(rot.time, "time", return_value=NOW)):
            (rot.HOME / "inventory").mkdir()
            report = rot.run(True)
            self.assertEqual((report["reason"], report["minimum_gap"], report["target_gap"]),
                             ("empty_inventory", 10, 20))
            stock.return_value = ("cycle", "inventory", [dict(ip=IP, epoch=NOW-172799)])
            self.assertEqual(rot.run(True)["reason"], "no_due_candidate")
            live.return_value = dict(final=3)
            self.assertEqual(rot.run(True)["reason"], "reserve_target_met")
            read.assert_not_called()

    def test_record_once_even_on_failure(self):
        row = dict(ip=IP, epoch=NOW-3600, minimum=3.7, formal=False)
        with (tempfile.TemporaryDirectory() as temp, patch.object(rot, "HOME", Path(temp)),
              patch.object(rot, "production_status", return_value=dict(final=0)),
              patch.object(rot.source, "read_live_slots", return_value=(NOW, NOW, SLOTS)),
              patch.object(rot, "candidates", return_value=("cycle", "inventory", [row])),
              patch.object(rot.source, "_read_bytes", side_effect=ValueError("timeout")) as read,
              patch.object(rot.time, "time", return_value=NOW)):
            (rot.HOME / "inventory").mkdir()
            self.assertEqual(rot.run(False)["status"], "plan")
            with self.assertRaises(ValueError):
                rot.run(True)
            skipped = rot.run(True)
            self.assertEqual((skipped["status"], skipped["reason"], skipped["target_gap"]),
                             ("skip", "global_cooldown", 19))
            read.assert_called_once()
            record, = (rot.HOME / "rotation").glob("result-*.json")
            self.assertEqual(json.loads(record.read_bytes())["status"], "transport_unknown")


if __name__ == "__main__":
    unittest.main()
