import sys
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import cfip_calibration as cal
import cfip_reconcile as audit
import cfip_doctor as doctor
import cfip_rehearsal as drill


class V3(unittest.TestCase):
    def setUp(self):
        self.entry = {"sha": "a"*40, "id": "CFIP-20261216-001", "record": {"deploy": []}}
        self.profile = dict.fromkeys(("passwall", "xray", "binary", "profile", "executor", "dependencies"), "b"*64)
        self.pairs = []
        self.now = 1800000000
        for i in range(24):
            leg = dict(http=200, bytes=20971520, sha256=cal.BODY, seconds=5,
                       peer="192.0.2.1", start=self.now-86400+i*3600, unique=True)
            self.pairs.append(dict(profile=self.profile["profile"], equivalence_reviewed=True,
                                   environment=self.profile.copy(), active_ip=leg["peer"],
                                   live=dict(leg, role="production", observation=f"a{i}"),
                                   shadow=dict(leg, role="isolated", observation=f"b{i}", start=leg["start"]+6)))

    def evaluate(self):
        return cal.evaluate(self.pairs, self.profile, self.profile, self.now)

    def test_never_grant(self):
        report = self.evaluate()
        self.assertEqual(report["status"], "REVIEW_ONLY")
        self.assertFalse(report["apply"])
        self.assertEqual(report["production_samples"], 0)

    def test_incomplete(self):
        for key, bad in dict(peer="192.0.2.2", observation="a0", unique=False, bytes=1,
                             start=0, sha256="", http=204, seconds=float("nan")).items():
            with self.subTest(key=key):
                leg = self.pairs[-1]["shadow"]
                old, leg[key] = leg[key], bad
                self.assertEqual(self.evaluate()["status"], "BLOCKED")
                leg[key] = old

    def test_profile(self):
        self.assertEqual(cal.evaluate([], self.profile, {}, self.now)["reason"], "compatibility")

    def test_environment_drift(self):
        self.pairs[3]["environment"]["binary"] = "c"*64
        self.assertEqual(self.evaluate()["reason"], "path")

    def test_shared_wrong_peer(self):
        self.pairs[0]["active_ip"] = "192.0.2.2"
        self.assertEqual(self.evaluate()["reason"], "peer")

    def test_concurrent(self):
        self.pairs[0]["shadow"]["start"] -= 3
        self.assertEqual(self.evaluate()["reason"], "window")

    def test_bias(self):
        for pair in self.pairs:
            pair["live"]["seconds"] = 5.1
        self.assertTrue(self.evaluate()["directional_bias"])
        self.assertEqual(self.evaluate()["status"], "BLOCKED")

    def test_coverage(self):
        self.pairs = self.pairs[:19]
        self.assertEqual(self.evaluate()["reason"], "coverage")

    def test_receipts(self):
        base = audit.compare(self.entry, {})
        self.assertEqual(base["states"]["github"], "PENDING")
        item = dict(self.entry, digest=base["digest"])
        states = audit.compare(self.entry, dict(local=item, github=item, notion={"unreachable": True},
                                                openclaw=dict(item, sha="x")))["states"]
        self.assertEqual(states, dict(local="MATCH", github="BLOCKED", notion="UNREACHABLE",
                                      openclaw="DRIFT", sidecar="NOT_APPLICABLE", vm36="NOT_APPLICABLE"))

    def test_deployment(self):
        self.entry["record"] = dict(deploy=["vm36"], artifacts={"vm36": "a"*64})
        result = audit.compare(self.entry, {})
        self.assertEqual(result["states"]["vm36"], "NOT_DEPLOYED")
        item = dict(self.entry, digest=result["digest"], installed="b"*64)
        self.assertEqual(audit.compare(self.entry, {"vm36": item})["states"]["vm36"], "DRIFT")

    def test_router_dependencies(self):
        script = (ROOT / "tools/vm36-doctor.sh").read_text("utf8")
        self.assertIn("for tool in " + " ".join(doctor.SPEC["profiles"]["vm36"]) + "; do", script)

    def test_restore_only(self):
        with self.assertRaises(ValueError):
            drill.payload("127.0.0.1")
        candidate = "104.21.34.75"
        command = drill.payload(candidate).splitlines()[2]
        self.assertEqual(command, b"bash -s -- 104.21.34.75 <<'CFIP_RESTORE_ONLY'")
        data = (b"VM36_PROFILE_DRILL=PASS auto_A_record=172.67.74.75 candidate=104.21.34.75 "
                b"parsed=3 malformed_rejected=1 staged_copy_restored=byte_exact "
                b"test_listeners_after=0 live_pid_unchanged=1 production_candidate_samples=0\n"
                b"RESTORE_RC=0\n")
        self.assertTrue(drill.verify(data, "172.67.74.75", candidate))
        for bad in (data[:-2], data.replace(b"after=0", b"after=1"), data + data):
            self.assertFalse(drill.verify(bad, "172.67.74.75", candidate))

    @patch.object(audit, "git", return_value="tree")
    @patch.object(audit, "remote")
    def test_remote(self, remote, git):
        sha = self.entry["sha"]
        commit = dict(sha=sha, commit=dict(tree=dict(sha="tree")))
        def run(index, **changes):
            row = dict(head_sha=sha, event="push", repository=dict(full_name=audit.REPO),
                       path=".github/workflows/"+audit.WORKFLOWS[index],
                       id=index+1, status="completed", conclusion="success")
            return dict(workflow_runs=[dict(row, **changes)])
        for last, expected in [(run(1), "MATCH"), (run(1, head_sha="x"), "DRIFT"),
                               (run(1, conclusion="failure"), "BLOCKED"),
                               (dict(workflow_runs=[]), "PENDING"), (OSError(), "UNREACHABLE")]:
            remote.side_effect = [commit, run(0), last]
            self.assertEqual(audit.github_status(self.entry)["state"], expected)


if __name__ == "__main__":
    unittest.main()
