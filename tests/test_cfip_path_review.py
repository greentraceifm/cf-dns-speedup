import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cfip_path_review as path
from test_cfip_qualification import ENV, NOW, SLOTS, fixture
import test_cfip_qualification as samples

PIN = path.fingerprint(ENV)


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
            budget.side_effect = [raw, f"{NOW} 1\n".encode()]
            with self.assertRaises(ValueError):
                path.audit(PIN)
            budget.side_effect = None
            environment.side_effect = [ENV, dict(ENV, profile="a"*64)]
            with self.assertRaises(ValueError):
                path.audit(PIN)


if __name__ == "__main__":
    unittest.main()
