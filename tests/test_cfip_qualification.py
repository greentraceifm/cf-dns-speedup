import copy
import json
from pathlib import Path
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cfip_calibration as cal
import cfip_dynamic as dynamic
import cfip_qualification as q
import cfip_rotation as rot
import cfip_schedule as schedule

NOW = 1800000000
OLD = "162.159.237.251"
IP = "104.17.153.207"
SLOTS = dict(zip(("auto", "auto1", "auto2", "auto3", "auto4"),
                 (OLD, "104.17.2.1", "104.17.2.2", "104.17.2.3", "104.17.2.4")))
ENV = dict.fromkeys(("passwall", "xray", "binary", "profile", "executor", "dependencies"), "e"*64)


def fixture(stamp=NOW-50, *, renewal=False, calibration=False):
    task = f"{'cal' if calibration else 'l2'}:{stamp//1800}:{OLD if calibration else IP}"
    intent = dict(start=stamp, ip=OLD if calibration else IP, slots=SLOTS.copy(), task_id=task,
                  cycle="test", source="live_slots" if calibration else "inventory",
                  mode="calibration" if calibration else "isolated", executor="e"*64,
                  observer_version=1, script="f"*64, renewal=renewal)
    roles = rot.CAL_ORDER if calibration else rot.ORDER[1:3] if renewal else rot.ORDER
    status = "calibration_complete" if calibration else "renewed" if renewal else "isolated_complete"
    result = dict(intent, incumbent=OLD, production_samples=0, status=status,
                  response_sha256="b"*64, end=stamp+40, reservation_seen=True, drill_rc=0,
                  reserved_bytes=41943040 if renewal else 83886080, environment=ENV.copy(),
                  observed_bytes=len(roles)*20971520, observed_legs=len(roles),
                  complete_legs=len(roles), equivalence_reviewed=False)
    result["samples"] = [
        dict(epoch=stamp+10*i, role=role, peer=IP if role == "candidate" else OLD,
             seconds=5, MiBps=4, frames=3, reply_bytes=21500000, http=200, received=20971520,
             sha256=cal.BODY, flow_sha256=f"{stamp+i:064x}") for i, role in enumerate(roles)]
    for sample in result["samples"]:
        if sample["role"] == "production":
            sample.update(loop_frames=2, loop_progress_bytes=1000000)
    return intent, result


class Qualification(unittest.TestCase):
    def setUp(self):
        self.intent, self.result = fixture()
        self.retained = [dict(ip=IP, expires=NOW+86400, days=2, success=1, minimum=4)]

    def compare(self, entries, **kwargs):
        return q.compare(entries, self.retained, SLOTS, NOW, 0, **kwargs)

    def test_unknown_scope_and_coerced_terminal_cannot_qualify(self):
        for active in (True, False):
            intent, result = fixture(calibration=active)
            for name, value in (("observer_version", True), ("drill_rc", False),
                                ("production_samples", False), ("observed_legs", 4.0)):
                with self.assertRaises(ValueError):
                    q.receipt(intent, dict(result, **{name: value}))
            result["samples"][0]["tcp_scope"] = dict(method="conntrack_v1", active=3, passive=1)
            with self.assertRaises(ValueError):
                q.receipt(intent, result)

    @unittest.skipUnless(sys.platform == "linux", "requires Linux procfs")
    def test_kernel_ownership(self):
        with socket.socket() as listener, socket.socket() as caller:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            caller.connect(listener.getsockname())
            with listener.accept()[0] as inlet:
                inode = os.fstat(inlet.fileno()).st_ino
                other = os.fstat(caller.fileno()).st_ino
                def owns():
                    return subprocess.run(
                        ["bash", "-euc", 'source "$1"; cfip_owns_sockets "$2" "$3" "$4"',
                         "observer", str(rot.OBSERVER), str(os.getpid()), str(inode), str(other)],
                        timeout=5).returncode == 0
                self.assertTrue(owns())
                caller.close()
                self.assertFalse(owns())

    @unittest.skipUnless(sys.platform == "linux", "requires Linux procfs")
    def test_private_child_rejects_concurrent_socket(self):
        with socket.socket() as listener, socket.socket() as caller:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            caller.connect(listener.getsockname())
            with listener.accept()[0] as inlet:
                ids = [str(os.fstat(s.fileno()).st_ino) for s in (inlet, caller)]

                def private_pair() -> bool:
                    return subprocess.run(
                        ["bash", "-euo", "pipefail", "-c",
                         'source "$1"; drill_timeout() { timeout "$@"; }; cfip_private_sockets "$2" "$3" "$4"',
                         "observer", str(rot.OBSERVER), str(os.getpid()), *ids], timeout=6).returncode == 0

                self.assertTrue(private_pair())
                with socket.create_connection(listener.getsockname(), timeout=2) as extra:
                    self.assertFalse(private_pair())
                    extra.sendall(b"test")
                caller.close()
                self.assertFalse(private_pair())

    def test_observation_wire(self):
        stamp = self.intent["start"]
        lines = ["RETEST_RESERVED=83886080"]
        for i, row in enumerate(self.result["samples"], 1):
            mode = "isolated_fixed_"+row["role"]
            lines.extend([f"leg={i} mode={mode} transfer=complete rc=0 http=200 bytes=20971520 "
                          "file_bytes=20971520 elapsed=5.000000 phases=unknown",
                          f"CFIP_FLOW_V1={i} {row['peer']} 3 {row['flow_sha256']}",
                          f"sample={row['epoch']} mode={mode} peer={row['peer']}:443 local=redacted "
                          f"http=200 bytes=20971520 elapsed=5.000000 MiBps=4.000 body_sha256={cal.BODY} "
                          "byte_check=consistent byte_frames=3 edge_reply_bytes=21500000"])
        lines.extend(["CAL_ENV="+" ".join(["e"*64]*5),
                      f"VM36_PROFILE_DRILL=PASS auto_A_record={OLD} candidate={IP} parsed=3 malformed_rejected=1 "
                      "staged_copy_restored=byte_exact test_listeners_after=0 live_pid_unchanged=1 "
                      "production_candidate_samples=0 timing=retest_v1", "DRILL_RC=0"])
        def parse(rows):
            result = dict(self.intent, incumbent=OLD, production_samples=0)
            rot.record_response(result, "\n".join(rows).encode(), stamp+40)
            return q.receipt(self.intent, result)
        self.assertEqual(parse(lines)["level"], "L2")
        for diagnostic, expected in (("PRIVATE_OPENS=1 3 2", [dict(active=3, passive=2)]),
                                     ("PRIVATE_OPENS=2 3 2", None),
                                     ("PRIVATE_OPENS=1 3 2 private", None)):
            result = dict(self.intent, incumbent=OLD, production_samples=0)
            rot.record_response(result, "\n".join([diagnostic]+lines).encode(), stamp+40)
            self.assertEqual(result.get("private_opens"), expected)
            self.assertEqual(q.receipt(self.intent, result)["level"], "L2")
        for bad in (lines[:2]+lines[3:], lines[:1]+lines[2:], lines[:-3]+lines[-2:],
                    lines[:1]+[lines[1].replace("file_bytes=20971520", "file_bytes=1")]+lines[2:],
                    lines[:1]+[lines[1].replace("5.000000", "5.000001")]+lines[2:],
                    lines[:2]+[lines[3], lines[2]]+lines[4:], lines[:-3]+[lines[1]]+lines[-3:],
                    [s.replace("5.000000", "10.000001").replace("MiBps=4.000", "MiBps=2.000")
                     for s in lines],
                    lines[:2]+[lines[2].replace(OLD, IP)]+lines[3:]):
            self.assertEqual(parse(bad)["level"], "NONE")

    def test_redacted_identity_failure(self):
        for cause in ("owner", "reuse", "edge_activity", "socket", "process", "counter", "loopback", "unexpected"):
            raw = (f"FLOW_REJECT={cause}\nCAL_BYTE_REJECT=identity frames=1\n"
                   "ERROR: calibration byte attribution rejected\nDRILL_RC=1")
            result = dict(self.intent)
            rot.record_response(result, raw.encode(), NOW)
            self.assertEqual(result.get("identity_issue"), None if cause == "unexpected" else cause)
            self.assertEqual(result["byte_issue"], "identity")
        self.assertEqual(rot.frame_counts(["EDGE_REJECT=owner", "EDGE_REJECT=counter",
                                           "EDGE_REJECT=owner"])["edge_issues"], ["counter", "owner"])
        self.assertEqual(rot.frame_counts(["EDGE_REJECT=private"]), {})
        for code in ("duplicate", "invalid", "activity"):
            result = dict(self.intent)
            rot.record_response(result, (f"EDGE_REJECT={code}\nERROR: calibration flow identity rejected\n"
                                         "DRILL_RC=1").encode(), NOW)
            self.assertEqual(result["edge_issues"], [code])
            self.assertEqual(result["status"], "rejected")

    def test_isolated_not_real(self):
        item = q.receipt(self.intent, self.result)
        out = self.compare([item])
        self.assertEqual((out["isolated"], out["reviewed_samples"]), (1, 0))
        self.assertFalse(out["production_authorized"])
        self.assertFalse(out["apply"])

    def test_candidate_reasons_and_expiry(self):
        def candidate(*rows, **opts):
            return self.compare(rows, **opts)["candidates"][0]
        self.assertEqual(candidate()["gaps"], ["environment_unchecked", "review_missing", "unmeasured"])
        old = q.receipt(*fixture(NOW-q.TTL))
        self.assertIn("expired", candidate(old, current=ENV)["gaps"])
        fresh = q.receipt(*fixture(NOW-3600))
        changed = q.receipt(*fixture(calibration=True))
        changed["environment"]["binary"] = "a"*64
        self.assertIn("environment_changed", candidate(fresh, changed, current=ENV)["gaps"])
        failure = q.receipt(self.intent, dict(self.result, status="rejected", reason="untrusted-text"))
        detail = candidate(fresh, failure, current=ENV)
        self.assertIn("test_failed", detail["gaps"])
        self.assertNotIn("untrusted-text", json.dumps(detail))
        self.assertIsNone(detail["l2_expires"])
        detail = candidate(fresh, dict(failure, untested=True), current=ENV)
        self.assertEqual(detail["l2_expires"], fresh["expires"])
        self.assertTrue(detail["isolated"])
        self.assertFalse(detail["reviewed_sample"])
        self.assertIsNone(detail["reviewed_until"])
        self.assertIn("measurement_below_floor", detail["replay"][0]["gaps"])

    def test_counter_gaps(self):
        tail = ["EDGE_REJECT=counter", "CAL_RETRY=1 frame",
                "ERROR: production baseline busy before reservation reason=frame", "DRILL_RC=1"]
        report = rot.window_result(["EDGE_GAPS=42 3 0 2 3 1"]+tail)
        expected = dict(total=42, missing=[3, 0, 2, 3], missing_both_final=1)
        self.assertEqual(report["edge_gaps"], expected)
        self.assertEqual(report["status"], "busy")
        attempt = dict(mode="calibration")
        rot.record_response(attempt, "\n".join(["EDGE_GAPS=42 3 0 2 3 1"]+tail).encode(), NOW)
        self.assertEqual(attempt["rejected_windows"][0]["edge_gaps"], expected)
        self.assertFalse(attempt["reservation_seen"])
        for value in ("513 1 2 1 1 0", "3 4 1 0 1 0", "3 0 0 0 0 0", "3 0 0 3 2 0",
                      "3 0 0 1 2 2", "private", "1 0 0 1 0 0\nEDGE_GAPS=1 0 0 1 0 0"):
            with self.assertRaises(ValueError):
                rot.window_result(("EDGE_GAPS="+value).splitlines()+tail)
        with self.assertRaises(ValueError):
            rot.window_result(["EDGE_GAPS=1 0 0 1 0 0"]+tail[1:])

    def test_quiet_window_receipts(self):
        prefix = ["EDGE_REJECT=activity", "CAL_RETRY=1 frame", "CAL_TRANSIENT=closing",
                  "CAL_SCOPE=edge:0 inlet:1 other:1",
                  "ordinary_frame invalid=0 transient=2 unexpected=0 lost=0 outbound=0 caller=0 inbound=0",
                  "CAL_RETRY=2 frame"]
        busy = ["ERROR: production baseline busy before reservation reason=frame", "DRILL_RC=1"]
        quiet = ["CAL_WINDOW=quiet reserved=0 observed=0 qualified=0", "DRILL_RC=0"]
        report = rot.window_result(prefix+busy)
        self.assertEqual(report["transient_scope"], dict(edge=0, inlet=1, other=1))
        self.assertEqual(report["rejected_windows"][0]["edge_issues"], ["activity"])
        self.assertEqual(rot.window_result(prefix+quiet)["production_samples"], 0)
        opens = ["CAL_PRE_OPENS=3 6"]
        self.assertEqual(rot.window_result(prefix+opens+quiet)["precheck_opens"], dict(active=3, passive=6))
        for invalid in (opens*2, ["CAL_PRE_OPENS=0 0"], ["CAL_PRE_OPENS=1 private"], quiet+opens):
            with self.assertRaises(ValueError):
                rot.window_result(invalid+quiet)
        for history in ([], prefix):
            attempt, _ = fixture(calibration=True)
            rot.record_response(attempt, "\n".join(history+opens+["ERROR: system busy", "DRILL_RC=1"]).encode(), NOW)
            self.assertEqual(attempt["precheck_opens"], dict(active=3, passive=6))
            self.assertFalse(attempt["reservation_seen"])
        intent, _ = fixture(calibration=True)
        rot.record_response(intent, "\n".join(prefix+busy).encode(), NOW)
        self.assertEqual(intent["rejected_windows"], report["rejected_windows"])
        self.assertEqual(intent["status"], "busy")
        for invalid in (["CAL_RETRY=2 frame"], ["CAL_RETRY=1 counters"],
                        ["CAL_SCOPE=edge:0 inlet:1 other:0", "CAL_RETRY=1 frame"],
                        ["EDGE_REJECT=private", "CAL_RETRY=1 frame"],
                        ["CALIBRATION_RESERVED=83886080", "CAL_RETRY=1 frame"],
                        [f"CAL_RETRY={i} frame" for i in range(1, 9)]):
            with self.assertRaises(ValueError):
                rot.window_result(invalid+quiet)
        result = dict(mode="calibration")
        rot.record_response(result, b"CALIBRATION_RESERVED=83886080\nCAL_RETRY=1 frame\n"
                                    b"cleanup incomplete\nDRILL_RC=1", NOW)
        self.assertEqual(result["status"], "cleanup_failed")
        self.assertEqual(result["reserved_bytes"], 83886080)

    def test_binding_and_complete_body(self):
        for key, value in (("task_id", "x"), ("mode", "x"), ("executor", "a"*64),
                           ("status", "renewed"), ("drill_rc", 1), ("environment", {})):
            with self.subTest(key=key), self.assertRaises((ValueError, KeyError)):
                q.receipt(self.intent, dict(self.result, **{key: value}))
        for key, value in (("seconds", float("nan")), ("MiBps", float("nan")),
                           ("seconds", True), ("received", 20971519), ("http", 204),
                           ("flow_sha256", "bad"), ("frames", True), ("sha256", ""),
                           ("peer", "1.1.1.1"), ("epoch", NOW+100)):
            result = copy.deepcopy(self.result)
            result["samples"][2][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                q.receipt(self.intent, result)

    def test_cross_day_and_expiry(self):
        entry = q.receipt(*fixture(NOW-22000))
        self.assertEqual(self.compare([entry])["isolated"], 0)
        failed = dict(entry, start=NOW-1, expires=NOW-1+q.TTL, level="NONE", samples=[],
                      task_id=f"l2:{(NOW-1)//1800}:{IP}", status="transport_unknown", reserved=None)
        self.assertEqual(self.compare([entry, failed])["isolated"], 0)
        self.assertEqual(self.compare([q.receipt(*fixture(NOW-3600)), failed])["isolated"], 0)

    def test_duplicate_and_reused_flow(self):
        item = q.receipt(self.intent, self.result)
        with self.assertRaises(ValueError):
            self.compare([item, item])
        later = copy.deepcopy(item)
        later.update(start=NOW-3600, expires=NOW-3600+q.TTL)
        with self.assertRaises(ValueError):
            self.compare([later, item])

    def test_partial_publish_and_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            key = self.intent["start"]//1800
            q.inv.save(path / f"attempt-{key}.json", self.intent)
            with self.assertRaises((ValueError, FileNotFoundError)):
                q.history(path, NOW)
            q.inv.save(path / f"result-{key}.json", self.result)
            with self.assertRaises(ValueError):
                q.history(path, NOW)
            q.publish(path, self.intent, self.result)
            self.assertEqual(len(q.history(path, NOW)), 1)
            with self.assertRaises(FileExistsError):
                q.publish(path, self.intent, self.result)
            (path / f"result-{key}.json").write_text(json.dumps(dict(self.result, ip=OLD)), encoding="utf8")
            with self.assertRaises(ValueError):
                q.history(path, NOW)

    def test_renewal_never_grants_l3(self):
        item = q.receipt(*fixture(renewal=True))
        self.assertEqual(item["level"], "L2")
        self.assertEqual(self.compare([item])["reviewed_samples"], 0)

    def test_current_l2_restarts_after_observed_drift(self):
        first = q.receipt(*fixture(NOW-4500))
        changed = q.receipt(*fixture(NOW-2200, calibration=True))
        changed["environment"]["binary"] = "c"*64
        self.assertEqual(self.compare([first], current=ENV)["isolated"], 1)
        self.assertEqual(self.compare([first, changed], current=ENV)["isolated"], 0)
        self.assertEqual(self.compare([first], current=changed["environment"])["isolated"], 0)
        latest = q.receipt(*fixture())
        self.assertEqual(self.compare([first, changed, latest], current=ENV)["isolated"], 1)

    def test_renewal_followup_requires_a_separate_later_full_test(self):
        parent = q.receipt(*fixture(NOW-38000))
        intent, result = fixture(NOW-19000, renewal=True)
        intent["renewal_parent"] = result["renewal_parent"] = parent["source_sha256"]
        result["response_sha256"] = "c"*64
        trial = q.receipt(intent, result)
        self.result["response_sha256"] = "d"*64
        self.result["samples"][1].update(seconds=5.5, MiBps=3.636)
        follow = q.receipt(self.intent, self.result)
        def audit(*rows):
            return self.compare(list(rows), current=ENV)["renewal_followup"]
        self.assertEqual(audit(parent, trial)["pending"], 1)
        self.assertEqual(audit(trial, follow)["unbound"], 1)
        report = audit(follow, trial, parent)
        self.assertEqual((report["trials"], report["compared"]), (1, 1))
        self.assertEqual(report["thresholds"][1]["dropped"], 1)
        self.assertEqual(report["thresholds"][2]["confirmed"], 1)
        self.assertFalse(report["apply"] or report["production_authorized"] or report["simultaneous"])
        repeated = dict(follow, response_sha256=trial["response_sha256"])
        self.assertEqual(audit(parent, trial, repeated)["interrupted"], 1)
        failure = dict(follow, start=NOW-4500, expires=NOW-4500+q.TTL,
                       status="rejected", level="NONE", samples=[])
        self.assertEqual(audit(parent, trial, failure, follow)["interrupted"], 1)
        self.assertEqual(audit(parent, trial, dict(failure, untested=True), follow)["compared"], 1)
        drift = dict(follow, environment=dict(ENV, profile="a"*64))
        self.assertEqual(audit(parent, trial, drift)["changed"], 1)
        self.assertEqual(q.renewal_followup([parent, trial], trial["expires"], ENV)["expired"], 1)

    def test_only_current_reconciled_full_group_seeds_renewal(self):
        def store(path, intent, result):
            key = intent["start"]//1800
            q.inv.save(path / f"attempt-{key}.json", intent)
            q.inv.save(path / f"result-{key}.json", result)
            q.publish(path, intent, result)

        for fault in ("none", "wrong_parent", "changed_profile", "expired", "missing_parent"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp)
                stamp = NOW-22000 if fault == "expired" else NOW-19000
                first, full = fixture(stamp)
                store(path, first, full)
                with patch.object(rot, "executor_digest", return_value="e"*64):
                    prior = rot.previous_runs(path, NOW)[0]
                    self.assertEqual(rot.renewal_expiry(prior, NOW), 0 if fault == "expired" else stamp+q.TTL)
                with patch.object(rot, "executor_digest", return_value="d"*64):
                    self.assertFalse(rot.renewal_expiry(rot.previous_runs(path, NOW)[0], NOW))
                intent, result = fixture(renewal=True)
                if fault != "missing_parent":
                    parent = "a"*64 if fault == "wrong_parent" else prior["renewal_parent"]
                    intent["renewal_parent"] = result["renewal_parent"] = parent
                if fault == "changed_profile":
                    result["environment"]["profile"] = "b"*64
                store(path, intent, result)
                if fault != "none":
                    with self.assertRaises(ValueError):
                        rot.previous_runs(path, NOW)
                else:
                    latest = rot.latest_attempts(rot.previous_runs(path, NOW), NOW)[IP]
                    self.assertFalse(rot.renewal_expiry(latest, NOW+18000))

    def reviewed_fixture(self):
        reports, records = [], []
        for i in range(10):
            intent, result = fixture(NOW-2*86400+i*7200, calibration=True)
            result["response_sha256"] = f"{i:064x}"
            reports.append(result)
            records.append(q.receipt(intent, result))
        pairs = cal.review_input(reports, NOW)["pairs"]
        for pair in pairs:
            pair["equivalence_reviewed"] = True
            pair["live"]["unique"] = pair["shadow"]["unique"] = True
        review = dict(schema="cfip.review.v2", approved=NOW-3600, expires=NOW+3600,
                      environment=ENV.copy(), pairs=pairs,
                      calibration_receipts=[r["source_sha256"] for r in records])
        return records, review

    def test_review_binds_calibration_and_allows_later_receipt(self):
        records, review = self.reviewed_fixture()
        item = q.receipt(self.intent, self.result)
        out = self.compare(records+[item], reviewed=review, current=ENV,
                           review_pin=q.inv.digest(q.inv.encode(review)))
        self.assertEqual(out["reviewed_samples"], 1)
        self.assertEqual(out["replay"][1]["reviewed_stable"], 1)
        detail = out["candidates"][0]
        self.assertTrue(detail["reviewed_sample"])
        self.assertEqual(detail["reviewed_until"], review["expires"])
        self.assertEqual(detail["gaps"], [])
        self.assertEqual(detail["replay"][1]["gaps"], [])
        self.assertFalse(out["production_authorized"])
        self.assertFalse(out["apply"])

    def test_single_calibration_never_salvages_partial_abba(self):
        records, reports = [], []
        for i in range(20):
            intent, result = fixture(NOW-2*86400+i*3600, calibration=True)
            result.update(response_sha256=f"{i:064x}", samples=result["samples"][:2],
                          observed_legs=2, complete_legs=2, observed_bytes=41943040, reserved_bytes=41943040)
            with self.assertRaises(ValueError):
                q.receipt(intent, result)
            result["calibration_layout"] = "active_pair_v1"
            with self.assertRaises(ValueError):
                q.receipt(intent, result)
            intent["calibration_layout"] = "active_pair_v1"
            for bad in (dict(reserved_bytes=83886080), dict(complete_legs=1),
                        dict(samples=result["samples"][::-1]), dict(calibration_layout="bad")):
                with self.assertRaises(ValueError):
                    q.receipt(intent, dict(result, **bad))
            records.append(q.receipt(intent, result))
            reports.append(result)
        out = self.compare(records, current=ENV)
        self.assertEqual((out["pending_pairs"], out["current_pairs"], out["current_calibration"]["pairs"]),
                         (20, 20, 20))
        self.assertEqual((out["isolated"], out["reviewed_samples"]), (0, 0))
        self.assertEqual(self.compare(records[:-1], current=ENV)["current_calibration"]["missing_pairs"], 1)
        pairs = cal.review_input(reports, NOW)["pairs"]
        self.assertEqual(len(pairs), 20)
        for pair in pairs:
            pair["equivalence_reviewed"] = True
            pair["live"]["unique"] = pair["shadow"]["unique"] = True
        review = dict(schema="cfip.review.v2", approved=NOW-3600, expires=NOW+3600, environment=ENV,
                      pairs=pairs, calibration_receipts=[r["source_sha256"] for r in records])
        out = self.compare(records, current=ENV, reviewed=review, review_pin=q.inv.digest(q.inv.encode(review)))
        self.assertTrue(out["review_checked"])
        self.assertFalse(out["production_authorized"] or out["apply"])
        self.assertEqual(out["reviewed_samples"], 0)

    def test_review_cannot_retroactively_promote_or_renew(self):
        records, review = self.reviewed_fixture()
        for args in (dict(stamp=NOW-4000), dict(renewal=True)):
            item = q.receipt(*fixture(**args))
            out = self.compare(records+[item], reviewed=review, current=ENV,
                               review_pin=q.inv.digest(q.inv.encode(review)))
            self.assertEqual(out["reviewed_samples"], 0)
            self.assertIn("renewal_only" if "renewal" in args else "before_review", out["candidates"][0]["gaps"])
            self.assertIsNone(out["candidates"][0]["reviewed_until"])

    def test_targeted_cross_day_is_a_separate_replay(self):
        records, review = self.reviewed_fixture()
        review["approved"] = NOW-90000
        self.retained[0].update(days=1, expires=NOW+72000)
        previous = q.receipt(*fixture(NOW-86400))
        latest = q.receipt(*fixture())
        opts = dict(reviewed=review, current=ENV, review_pin=q.inv.digest(q.inv.encode(review)))
        out = self.compare(records+[previous, latest], **opts)
        row = out["replay"][1]
        self.assertEqual((row["inventory_stable"], row["reviewed_stable"]), (0, 0))
        self.assertEqual((row["targeted_only"], row["targeted_replay"]), (1, 1))
        self.assertTrue(out["candidates"][0]["replay"][1]["targeted_only"])
        self.assertEqual(out["candidates"][0]["replay"][1]["gaps"], [])
        self.assertFalse(out["production_authorized"] or out["apply"])
        self.assertEqual(self.compare([previous, latest])["replay"][1]["targeted_replay"], 0)
        failed = dict(previous, start=NOW-40000, expires=NOW-40000+q.TTL,
                      status="rejected", level="NONE", samples=[])
        for tests in ([previous], [latest], [previous, failed, latest],
                      [dict(previous, floor=3.999), latest],
                      [q.receipt(*fixture(NOW-4000)), latest],
                      [q.receipt(*fixture(NOW-91000)), latest],
                      [previous, q.receipt(*fixture(renewal=True))]):
            with self.subTest(stamps=[x["start"] for x in tests]):
                self.assertEqual(self.compare(records+tests, **opts)["replay"][1]["targeted_replay"], 0)
        self.retained[0]["days"] = 2
        row = self.compare(records+[previous, latest], **opts)["replay"][1]
        self.assertEqual((row["reviewed_stable"], row["targeted_only"], row["targeted_replay"]), (1, 0, 1))
        self.retained[0].update(days=1, expires=NOW+90000)
        self.assertEqual(self.compare(records+[previous, latest], **opts)["replay"][1]["targeted_replay"], 0)

    def test_candidate_counts_match_all_thresholds(self):
        records, review = self.reviewed_fixture()
        self.retained[0]["expires"] = NOW+30
        self.retained.append(dict(ip="104.17.153.208", days=1, success=.5, minimum=3.5, expires=NOW+120))
        out = self.compare(records+[q.receipt(*fixture())], reviewed=review, current=ENV,
                           review_pin=q.inv.digest(q.inv.encode(review)))
        self.assertEqual(out["candidates"][0]["reviewed_until"], NOW+30)
        for i, totals in enumerate(out["replay"]):
            for field in totals.keys() - {"floor"}:
                self.assertEqual(totals[field], sum(r["replay"][i][field] for r in out["candidates"]))
        self.assertIn("screen_failure", out["candidates"][1]["replay"][2]["gaps"])

    def test_review_pin_expiry_environment_and_tamper(self):
        records, original = self.reviewed_fixture()
        for problem in ("pin", "missing_pin", "expires", "environment", "pair", "receipt",
                        "schema", "changed_then_reverted"):
            review = copy.deepcopy(original)
            rows = copy.deepcopy(records)
            current = ENV.copy()
            if problem == "expires":
                review["expires"] = NOW
            if problem == "environment":
                current["profile"] = "a"*64
            if problem == "pair":
                review["pairs"][0]["live"]["seconds"] = 6
            if problem == "receipt":
                review["calibration_receipts"][0] = "b"*64
            if problem == "schema":
                review["schema"] = "cfip.review.v1"
            if problem == "changed_then_reverted":
                item = q.receipt(*fixture(NOW-1800))
                item["environment"]["profile"] = "a"*64
                rows.append(item)
            pin = q.inv.digest(q.inv.encode(review))
            if problem == "pin":
                pin = "0"*64
            if problem == "missing_pin":
                pin = None
            with self.subTest(problem=problem), self.assertRaises(ValueError):
                self.compare(rows, reviewed=review, current=current, review_pin=pin)

    def test_calibration_not_inventory(self):
        entry = q.receipt(*fixture(calibration=True))
        self.assertEqual(self.compare([entry])["pending_pairs"], 2)
        self.assertEqual(self.compare([entry])["isolated"], 0)

    def test_environment_rollback_restarts_coverage(self):
        records, review = self.reviewed_fixture()
        changed = q.receipt(*fixture(records[-1]["start"]-3600))
        changed["environment"]["profile"] = "a"*64
        rows = records+[changed]
        self.assertEqual(self.compare(rows)["current_pairs"], None)
        self.assertIsNone(self.compare(rows)["current_calibration"])
        report = self.compare(rows, current=ENV)
        self.assertEqual(report["current_pairs"], 2)
        metrics = report["current_calibration"]
        self.assertEqual((metrics["pairs"], metrics["missing_pairs"], metrics["missing_periods"]), (2, 18, 2))
        self.assertEqual(metrics["first_expiry"], records[-1]["start"]+7*86400)
        self.assertEqual(report["calibration"][0]["pairs"], 20)
        with self.assertRaises(ValueError):
            self.compare(rows, current=ENV, reviewed=review, review_pin=q.inv.digest(q.inv.encode(review)))

    def test_failed_fingerprint_invalidates_review_without_a_replacement_profile(self):
        records, review = self.reviewed_fixture()
        complete = self.compare(records, current=ENV)["current_calibration"]
        self.assertEqual((complete["missing_pairs"], complete["missing_periods"]), (0, 0))
        self.assertFalse(complete["missing_peak"])
        self.assertEqual(complete["status"], "PENDING")
        for reason in ("calibration_environment", "renewal_environment_changed", "unreviewed_xray"):
            intent, result = fixture(calibration=True)
            failed = q.receipt(intent, dict(result, status="rejected", reason=reason))
            self.assertNotIn("environment", failed)
            rows = records+[q.receipt(*fixture(NOW-2400)), failed]
            out = self.compare(rows, current=ENV)
            metrics = out["current_calibration"]
            self.assertEqual((out["isolated"], out["current_pairs"], out["pending_pairs"]), (0, 0, 20))
            self.assertTrue(metrics["missing_peak"])
            self.assertIsNone(metrics["median"])
            self.assertIsNone(metrics["first_expiry"])
            with self.assertRaises(ValueError):
                self.compare(rows, current=ENV, reviewed=review, review_pin=q.inv.digest(q.inv.encode(review)))

    def test_readonly_fingerprint(self):
        wire = rot.wire(OLD, calibration=True, inspect_env=True)
        self.assertIn(f"bash -s -- {OLD} --calibration-environment ".encode(), wire)
        self.assertNotIn(b"health monitor busy", wire)
        with self.assertRaises(ValueError):
            rot.wire(OLD, calibration=True, inspect_env=True, window=True)
        line = "CAL_ENV="+" ".join(["e"*64]*5)
        with patch.object(rot.source, "_read_bytes") as remote:
            remote.return_value = (line+"\nDRILL_RC=0\n").encode()
            self.assertEqual(rot.current_environment(OLD), dict(ENV, executor=rot.executor_digest()))
            for bad in [line, line+"\nDRILL_RC=90", line+"\n"+line+"\nDRILL_RC=0",
                        "CAL_ENV=missing\nDRILL_RC=0"]:
                remote.return_value = bad.encode()
                with self.assertRaises(ValueError):
                    rot.current_environment(OLD)

    def test_calibration_dns_diagnostic_prefix(self):
        retry = "slot=auto1 resolver=1.1.1.1 attempt=1 reason=timeout"
        later = retry.replace("auto1", "auto2")
        env = "CAL_ENV="+" ".join(["e"*64]*5)
        final = ["CAL_WINDOW=quiet reserved=0 observed=0 qualified=0", "DRILL_RC=0"]
        with patch.object(rot.source, "_read_bytes") as remote:
            remote.return_value = "\n".join([retry, later, env, "DRILL_RC=0"]).encode()
            self.assertEqual(rot.current_environment(OLD), dict(ENV, executor=rot.executor_digest()))
            report = rot.window_result([retry, "CAL_RETRY=1 frame"]+final)
            self.assertEqual(report["dns_retries"], [dict(slot="auto1", resolver="1.1.1.1")])
            self.assertEqual(report["rejected_windows"], [dict(reason="frame")])
            for bad in ([retry, retry], [later, retry], [retry.replace("=1 reason", "=2 reason")],
                        [retry.replace("timeout", "SERVFAIL")], [retry+" extra"], [retry, "unknown"]):
                remote.return_value = "\n".join(bad+[env, "DRILL_RC=0"]).encode()
                with self.assertRaises(ValueError):
                    rot.current_environment(OLD)
                with self.assertRaises(ValueError):
                    rot.window_result(bad+final)
            remote.return_value = "\n".join([retry, env, "DRILL_RC=1"]).encode()
            with self.assertRaises(ValueError):
                rot.current_environment(OLD)

    def test_current_l2_requires_environment_and_ledger(self):
        entry = q.receipt(self.intent, self.result)
        self.assertEqual(dynamic.reconciled_l2(self.compare([entry])), [])
        changed = self.compare([entry], current=dict(ENV, binary="a"*64))
        self.assertEqual(dynamic.reconciled_l2(changed), [])
        verified = self.compare([entry], current=ENV)
        self.assertEqual(dynamic.reconciled_l2(verified), [
            dict(ip=entry["ip"], minimum_MiBps=entry["floor"], expires=entry["expires"])])
        with self.assertRaises(ValueError):
            dynamic.reconciled_l2(dict(verified, isolated=2))

    def test_reviewed_dynamic_audit(self):
        records, review = self.reviewed_fixture()
        records.append(q.receipt(self.intent, self.result))
        pin = q.inv.digest(q.inv.encode(review))
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(rot.source, "read_live_slots", return_value=(None, NOW, SLOTS)), \
                patch.object(rot.source, "_read_bytes", return_value=f"{NOW} 0\n".encode()), \
                patch.object(rot, "current_environment", return_value=ENV) as env, \
                patch.object(rot, "production_status", return_value={"final": 0}), \
                patch.object(rot.collector, "verified_history",
                             return_value=[(0, {"inventory": {"completed": NOW, "cycle": "test"}})]), \
                patch.object(rot, "previous_runs", return_value=[]), \
                patch.object(q, "history", return_value=records), patch.object(dynamic.time, "time", return_value=NOW), \
                patch.object(dynamic, "snapshot", return_value=dict(retained=self.retained, queue=[], isolated=[])), \
                patch.object(dynamic, "pool", return_value=dict(retained=[], minimum_gap=10)):
            path = Path(temp)/"review.json"
            q.inv.save(path, review)
            for args in (dict(review=path), dict(review_pin=pin), dict(review=path, review_pin="0"*64)):
                with self.assertRaises(ValueError):
                    dynamic.audit(**args)
            env.assert_not_called()
            report = dynamic.audit(review=path, review_pin=pin)
            audit = report["qualification"]
            self.assertTrue(report["isolated_environment_checked"])
            self.assertEqual(report["thresholds"][-1]["isolated"], 1)
            self.assertEqual(report["isolated"], dynamic.reconciled_l2(audit))
            self.assertTrue(audit["review_checked"])
            self.assertEqual((audit["current_pairs"], audit["reviewed_samples"]), (20, 1))
            self.assertFalse(audit["production_authorized"] or audit["apply"])
            env.side_effect = [ENV, dict(ENV, binary="b"*64)]
            with self.assertRaisesRegex(dynamic.AuditError, "^environment_changed$"):
                dynamic.audit(review=path, review_pin=pin)

    def test_audit_reports_only_fixed_stage_on_read_failure(self):
        with patch.object(rot.source, "read_live_slots", side_effect=ValueError("sensitive input")):
            with self.assertRaisesRegex(dynamic.AuditError, "^slots_start$"):
                dynamic.audit()
        with patch.object(rot.source, "read_live_slots", return_value=(None, NOW, SLOTS)), \
                patch.object(rot.source, "_read_bytes", return_value=b"bad ledger"):
            with self.assertRaisesRegex(dynamic.AuditError, "^budget$"):
                dynamic.audit()
            with patch.object(rot, "current_environment", side_effect=OSError("private path")):
                with self.assertRaisesRegex(dynamic.AuditError, "^environment_start$"):
                    dynamic.audit(check_environment=True)

    def test_calibration_requires_local_progress(self):
        for key, value in (("loop_frames", 1), ("loop_frames", 4), ("loop_progress_bytes", True),
                           ("loop_progress_bytes", 26214401), ("loop_progress_bytes", None)):
            intent, result = fixture(calibration=True)
            result["samples"][-1][key] = value
            with self.subTest(field=key), self.assertRaises(ValueError):
                q.receipt(intent, result)

    def test_legacy_not_backfilled(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            q.inv.save(path / "attempt-0.json", dict(start=0))
            self.assertEqual(q.history(path, NOW), [])
        self.assertEqual(q.compare([], self.retained, SLOTS, NOW, 10)["reviewed_samples"], 0)

    def test_calibration_without_inventory(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(rot, "HOME", Path(tmp)), \
                patch.object(rot, "production_status", return_value={"final": 0}), \
                patch.object(rot.source, "read_live_slots", return_value=(None, NOW, SLOTS)), \
                patch.object(rot.time, "time", return_value=NOW), \
                patch.object(rot, "candidates", side_effect=AssertionError("inventory must not be read")):
            report = rot.run(False, calibration=True)
            self.assertEqual(report["status"], "plan")
            self.assertEqual(report["ip"], OLD)
            self.assertEqual(report["task_reason"], "calibrate")

    def test_queue_budget_and_busy(self):
        # Beijing noon, a :10 sidecar tick. Calibration exists with an empty inventory.
        now = NOW-NOW % 86400+4*3600+600
        out = schedule.queues(now, OLD, [], 0, 0)
        self.assertIsNotNone(out["choices"]["sidecar"]["proposed"])
        self.assertFalse(out["apply"])
        self.assertEqual(schedule.queues(now, OLD, [], schedule.LIMIT, 0)
                         ["choices"]["sidecar"]["skip"], "budget")
        self.assertEqual(schedule.queues(now, OLD, [], 0, 0, busy=True)
                         ["choices"]["sidecar"]["skip"], "busy")
        self.assertEqual(schedule.queues(now, OLD, [], 0, now-1)
                         ["choices"]["sidecar"]["skip"], "cooldown")

    def test_sidecar_readonly_comparison(self):
        import time
        now = int(time.time())//86400*86400+7*3600+2400
        due = [dict(ip=IP, reason="test", expires=0, task_id=f"l2:{now//1800}:{IP}")]
        params = dict(now=now, active=OLD, due=due, reserved=0, last_start=0)
        local = schedule.queues(**params)
        def simulate(command, *, payload, timeout):
            self.assertEqual(command, rot.source.SIDECAR+"python3 -I -B -")
            response = subprocess.check_output([sys.executable, "-I", "-B", "-"],
                                               input=payload, timeout=timeout)
            return json.dumps(dict(json.loads(response), epoch=now)).encode("ascii")
        with patch.object(rot.source, "_read_bytes", side_effect=simulate):
            self.assertEqual(dynamic.compare_sidecar(params, local)["selection"], "same_task")
            future = dict(params, now=now+10800, due=[dict(due[0], task_id=f"l2:{(now+10800)//1800}:{IP}")])
            plan = schedule.queues(**future)
            projection = dynamic.compare_sidecar(future, plan, sampled_at=now)
            self.assertTrue(projection["projected"])
            self.assertFalse(projection["apply"])
            self.assertEqual(projection["selection"], "same_task")
            with self.assertRaises(ValueError):
                dynamic.compare_sidecar(future, plan, sampled_at=now-91)
            with self.assertRaises(ValueError):
                dynamic.compare_sidecar(params, dict(local, apply=True))
            with self.assertRaises(ValueError):
                dynamic.compare_sidecar(dict(params, busy=True), local)

    def test_renewal_priority_and_duplicate(self):
        now = NOW-NOW % 86400+4*3600+600
        due = [dict(ip=IP, reason="renew", expires=now+1000, task_id=f"l2:{now//1800}:{IP}")]
        selected = schedule.queues(now, OLD, due, 0, 0)["choices"]["sidecar"]["proposed"]
        self.assertEqual(selected["ip"], IP)
        self.assertEqual(selected["cost"], 41943040)
        with self.assertRaises(ValueError):
            schedule.queues(now, OLD, due*2, 0, 0)

    def test_protected_and_midnight(self):
        day = NOW-NOW % 86400-28800
        for now in (day+4*3600+10*60, day+23*3600+59*60):
            self.assertEqual(schedule.queues(now, OLD, [], 0, 0)
                             ["choices"]["sidecar"]["skip"], "protected")
        # Stale/unknown balances must pass ledger parsing before planning.
        with self.assertRaises(ValueError):
            schedule.ledger(b"broken\n", NOW)
        self.assertEqual(schedule.ledger(f"{NOW-86400} 83886080\n".encode(), NOW), 0)


if __name__ == "__main__":
    unittest.main()
