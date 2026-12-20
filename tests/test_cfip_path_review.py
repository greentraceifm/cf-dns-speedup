import copy
from contextlib import contextmanager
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

    def observations(self, records):
        legs = []
        for row in records:
            for i, s in enumerate(row["samples"]):
                common = dict(task_id=row["task_id"], observation=f"{row['response_sha256']}:{i}",
                              epoch=s["epoch"], role=s["role"], peer=s["peer"], matches=1,
                              socket_sha256=path.fingerprint(["socket", len(legs)]))
                binding = dict(common, reused=False, flow_sha256=s["flow_sha256"],
                               request_sha256=path.fingerprint(["request", len(legs)]),
                               raw_sha256=path.fingerprint(["binding", len(legs)]))
                egress = dict(common, rx_bytes=s["received"]+500, tx_bytes=1000,
                              path_sha256=path.fingerprint("path"),
                              raw_sha256=path.fingerprint(["egress", len(legs)]))
                legs.append(dict(binding=binding, egress=egress))
        return dict(schema="cfip.path.witness.v1", environment_sha256=PIN,
                    evidence_sha256=path.dossier(records, NOW, ENV, PIN)["evidence_sha256"],
                    sources={k: path.fingerprint(k) for k in ("binding", "egress")}, legs=legs)

    def test_first_pair_observations_do_not_satisfy_coverage(self):
        intent, result = fixture(calibration=True)
        intent["calibration_layout"] = result["calibration_layout"] = "active_pair_v1"
        result.update(samples=result["samples"][:2], observed_legs=2, complete_legs=2,
                      reserved_bytes=41943040, observed_bytes=41943040)
        records = [path.q.receipt(intent, result)]
        report = path.dossier(records, NOW, ENV, PIN)
        witness = self.observations(records)
        result = path.check_witness(records, report, witness, path.fingerprint(witness))
        self.assertEqual((result["status"], result["legs"]), ("CONSISTENT_ONLY", 2))
        self.assertIs(result["source_authenticity_verified"], False)
        self.assertIs(result["independence_verified"], False)
        self.assertFalse(result["apply"] or result["production_samples"] or result["production_authorized"])
        self.assertEqual(report["status"], "BLOCKED")
        self.assertNotIn(SLOTS["auto"], str(result))
        with self.assertRaises(ValueError):
            path.check_witness([], path.dossier([], NOW, ENV, PIN), self.observations([]),
                               path.fingerprint(self.observations([])))

    def test_reviewer_and_observer_pin_different_material(self):
        witness = self.observations(self.records)
        digest = path.fingerprint(witness)
        att = dict(self.attestation, schema="cfip.path.review.v2", witness_sha256=digest)

        def verify(envelope, evidence, pin, rows=None):
            return path.check_review(rows or self.records, ENV, NOW, PIN, envelope,
                                     path.fingerprint(envelope), witness=evidence, witness_pin=pin)

        result = verify(att, witness, digest)
        self.assertEqual(result["witness"]["legs"], 40)
        self.assertFalse(result["production_authorized"] or result["apply"])
        later = path.q.receipt(*fixture(calibration=True))
        self.assertTrue(verify(att, witness, digest, self.records+[later])["newer_evidence"])
        for args in ((att, None, None), (att, witness, PIN), (self.attestation, witness, digest),
                     (dict(att, witness_sha256=PIN), witness, digest)):
            with self.assertRaises(ValueError):
                verify(*args)
        witness["legs"][0]["binding"]["raw_sha256"] = path.fingerprint("changed")
        with self.assertRaises(ValueError):
            verify(att, witness, digest)
        with self.assertRaises(ValueError):
            verify(att, witness, path.fingerprint(witness))

    def test_reject_unbound_ambiguous_or_replayed_observations_even_if_repinned(self):
        records = self.records[:1]
        report = path.dossier(records, NOW, ENV, PIN)
        original = self.observations(records)
        first = original["legs"][0]
        changes = (("binding", "reused", True), ("binding", "matches", True),
                   ("binding", "observation", "unrelated"), ("binding", "role", "candidate"),
                   ("binding", "request_sha256", first["binding"]["request_sha256"]),
                   ("binding", "raw_sha256", first["egress"]["raw_sha256"]),
                   ("binding", "flow_sha256", first["binding"]["flow_sha256"]),
                   ("egress", "matches", 2), ("egress", "peer", SLOTS["auto1"]),
                   ("egress", "epoch", NOW), ("egress", "task_id", "unrelated"),
                   ("egress", "path_sha256", path.fingerprint("other exit")),
                   ("egress", "socket_sha256", first["egress"]["socket_sha256"]),
                   ("egress", "raw_sha256", records[0]["source_sha256"]),
                   ("egress", "rx_bytes", 20971519), ("egress", "tx_bytes", 0))
        for source, key, value in changes:
            with self.subTest(key=key), self.assertRaises(ValueError):
                modified = copy.deepcopy(original)
                modified["legs"][1][source][key] = value
                path.check_witness(records, report, modified, path.fingerprint(modified))
        sources = original["sources"]
        for change in (dict(legs=original["legs"][:-1]), dict(legs=original["legs"][::-1]),
                       dict(environment_sha256="0"*64), dict(evidence_sha256="0"*64),
                       dict(sources=dict(sources, binding=sources["egress"])),
                       dict(sources=dict(sources, binding=ENV["executor"]))):
            modified = dict(original, **change)
            with self.assertRaises(ValueError):
                path.check_witness(records, report, modified, path.fingerprint(modified))

    def test_observer_cannot_be_a_dossier_or_other_task_digest(self):
        other = path.q.receipt(*fixture())
        records = self.records[:1] + [other]
        report = path.dossier(records, NOW, ENV, PIN)
        for source in ("binding", "egress"):
            for value in (PIN, report["evidence"]["pairs_sha256"], report["evidence"]["flows_sha256"],
                          other["response_sha256"], other["samples"][0]["flow_sha256"], "0"*64):
                with self.subTest(source=source, value=value), self.assertRaisesRegex(ValueError, "identity"):
                    witness = self.observations(records)
                    witness["sources"][source] = value
                    path.check_witness(records, report, witness, path.fingerprint(witness))

    def test_reused_socket_even_when_both_sources_agree(self):
        report = path.dossier(self.records, NOW, ENV, PIN)
        for i in (1, 4):
            witness = self.observations(self.records)
            for source in ("binding", "egress"):
                witness["legs"][i][source]["socket_sha256"] = witness["legs"][0][source]["socket_sha256"]
            with self.subTest(i=i), self.assertRaisesRegex(ValueError, "reused witness"):
                path.check_witness(self.records, report, witness, path.fingerprint(witness))

    def test_different_exit_between_pairs_or_tasks_is_not_one_series(self):
        report = path.dossier(self.records, NOW, ENV, PIN)
        for start in (2, 4):
            witness = self.observations(self.records)
            for leg in witness["legs"][start:]:
                leg["egress"]["path_sha256"] = path.fingerprint("another route")
            with self.subTest(start=start), self.assertRaisesRegex(ValueError, "path changed"):
                path.check_witness(self.records, report, witness, path.fingerprint(witness))

    def transit_fixture(self, records=None):
        if records is None:
            records = [path.q.receipt(*fixture(calibration=True))]
        witness = self.observations(records)
        transit = {name: dict(schema="cfip.transit.v1", role=name, issuer_sha256=path.fingerprint(name), rows=[])
                   for name in path.TRANSIT}
        flat = [s for row in records for s in row["samples"]]
        for i, (leg, sample) in enumerate(zip(witness["legs"], flat, strict=True)):
            binding = leg["binding"]
            key = binding["socket_sha256"]
            for name, (left, right) in path.TRANSIT.items():
                item = dict(epoch=sample["epoch"], matches=1, reused=False,
                            raw_sha256=path.fingerprint([name, i, "raw"]))
                item[left] = key
                key = binding["request_sha256"] if name == "target" else path.fingerprint([name, i, "link"])
                item[right] = key
                if name in ("uplink", "edge"):
                    item["peer"] = sample["peer"]
                if name == "target":
                    item.update({k: sample[k] for k in ("http", "received", "sha256")})
                transit[name]["rows"].append(item)
        return records, witness, transit

    def test_review_pins_entire_transit_snapshot_without_promoting(self):
        records, witness, transit = self.transit_fixture(self.records)
        pins = {name: path.fingerprint(v) for name, v in transit.items()}
        old = dict(self.attestation, schema="cfip.path.review.v2", witness_sha256=path.fingerprint(witness))
        att = dict(old, schema="cfip.path.review.v3", transit_sha256=path.fingerprint(pins))
        args = dict(witness=witness, witness_pin=att["witness_sha256"], transit=transit, transit_pins=pins)
        with self.snapshot(records):
            report = path.audit(PIN, att, path.fingerprint(att), **args)
        checked = report["review"]
        self.assertEqual((checked["scope"], checked["transit"]["legs"]), ("bound_transit", 40))
        self.assertEqual(checked["transit"]["transit_sha256"], att["transit_sha256"])
        self.assertEqual((report["status"], report["trusted_pairs"], report["verified_hot"]), ("BLOCKED", 0, 0))
        self.assertFalse(checked["newer_evidence"] or checked["production_authorized"])
        self.assertIn("source_independence_unverified", report["trusted_reasons"])
        later = path.q.receipt(*fixture(calibration=True))
        with self.snapshot(records+[later]):
            report = path.audit(PIN, att, path.fingerprint(att), **args)
        self.assertIn("review_snapshot_changed", report["trusted_reasons"])
        self.assertEqual(report["review"]["transit"]["legs"], 40)
        for envelope, changes in ((old, {}), (att, dict(transit=None)), (att, dict(transit_pins=None)),
                                  (dict(att, transit_sha256="f"*64), {})):
            with self.assertRaises(ValueError):
                path.check_review(records, ENV, NOW, PIN, envelope, path.fingerprint(envelope),
                                  **dict(args, **changes))
        transit["edge"]["rows"][-1]["raw_sha256"] = path.fingerprint("substitution")
        for current in (pins, dict(pins, edge=path.fingerprint(transit["edge"]))):
            with self.assertRaises(ValueError):
                path.check_review(records, ENV, NOW, PIN, att, path.fingerprint(att),
                                  **dict(args, transit_pins=current))

    def verify_transit(self, records, witness, transit, pins=None):
        if pins is None:
            pins = {k: path.fingerprint(v) for k, v in transit.items()}
        return path.check_transit(records, path.dossier(records, NOW, ENV, PIN), witness,
                                  path.fingerprint(witness), transit, pins)

    def test_transit_joins_unordered_exports_without_promoting(self):
        records, witness, transit = self.transit_fixture()
        transit["edge"]["rows"].reverse()
        transit["target"]["rows"].reverse()
        result = self.verify_transit(records, witness, transit)
        self.assertEqual((result["legs"], result["sources"], result["status"]), (4, 5, "CONSISTENT_ONLY"))
        for k in ("independence_verified", "source_authenticity_verified", "request_binding_verified",
                  "egress_verified", "production_samples", "apply", "production_authorized"):
            self.assertFalse(result[k])
        self.assertNotIn(SLOTS["auto"], str(result))
        for name, (_, right) in path.TRANSIT.items():
            bad = copy.deepcopy(transit)
            a, b = bad[name]["rows"][:2]
            a[right], b[right] = b[right], a[right]
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.verify_transit(records, witness, bad)

    def test_transit_rejects_missing_reused_late_and_substituted_links(self):
        records, witness, transit = self.transit_fixture()
        now = records[0]["samples"][0]["epoch"]
        for name, field, value in (
                ("edge", "peer", SLOTS["auto1"]), ("uplink", "peer", SLOTS["auto2"]),
                ("edge", "matches", True), ("origin", "reused", True), ("origin", "matches", 2),
                ("edge", "epoch", now-1), ("tunnel", "epoch", now+6), ("target", "epoch", True),
                ("target", "received", 20971519), ("target", "http", 204), ("target", "sha256", "0"*64),
                ("tunnel", "stream_sha256", witness["legs"][0]["binding"]["socket_sha256"]),
                ("origin", "raw_sha256", transit["edge"]["rows"][0]["raw_sha256"]),
                ("origin", "stream_sha256", transit["origin"]["rows"][1]["stream_sha256"]),
                ("edge", "self_verified", True)):
            bad = copy.deepcopy(transit)
            bad[name]["rows"][0][field] = value
            with self.subTest(name=name, field=field), self.assertRaises(ValueError):
                self.verify_transit(records, witness, bad)
        pins = {k: path.fingerprint(v) for k, v in transit.items()}
        with self.assertRaises(ValueError):
            self.verify_transit(records, witness, transit, dict(pins, edge="e"*64))
        for name in path.TRANSIT:
            bad = copy.deepcopy(transit)
            bad[name]["issuer_sha256"] = witness["sources"]["binding"]
            with self.assertRaises(ValueError):
                self.verify_transit(records, witness, bad)
            bad = copy.deepcopy(transit)
            bad[name]["rows"].pop()
            with self.assertRaises(ValueError):
                self.verify_transit(records, witness, bad)
            del bad[name]
            with self.assertRaises(ValueError):
                self.verify_transit(records, witness, bad)
        for kwargs in (dict(transit={}), dict(transit_pins={}), dict(transit={}, transit_pins={}),
                       dict(transit={}, transit_pins={}, witness={}, witness_pin=PIN, attestation={})):
            with self.assertRaisesRegex(ValueError, "transit"):
                path.audit(PIN, **kwargs)

    def test_private_inputs_reject_duplicate_keys_and_partial_options(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)/"input.json"
            for body in ('{"legs":[{"matches":2,"matches":1}]}', '[]'):
                target.write_text(body, encoding="utf8")
                with self.assertRaises(ValueError):
                    path.load_private(target)
        for options in (dict(witness_pin=PIN), dict(witness={})):
            with self.assertRaisesRegex(ValueError, "incomplete witness"):
                path.audit(PIN, **options)
        for options in (dict(review_pin=PIN), dict(attestation=self.attestation)):
            with self.assertRaisesRegex(ValueError, "incomplete review"):
                path.audit(PIN, **options)

    def test_independent_check_never_grants_qualification(self):
        result = self.check(self.records, self.attestation)
        self.assertEqual(result["status"], "REVIEW_ONLY")
        self.assertEqual(result["scope"], "legacy_metadata_only")
        self.assertIsNone(result["witness"])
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

    def test_monitor_deadlines_require_bound_pre_reservation_evidence(self):
        with tempfile.TemporaryDirectory() as root:
            state = Path(root)
            rows = []
            for i, (phase, lock) in enumerate(((52, 0), (51, 1), (0, 20), (32, 20), (0, 0),
                                                 (52, False), (53, 0), (40, 13), (None, None))):
                stamp = NOW-3600*(10-i)
                intent, result = fixture(stamp, calibration=True)
                for field in ("samples", "environment", "observed_bytes", "reserved_bytes", "observed_legs"):
                    result.pop(field)
                result.update(status="busy", reason="health_lock", complete_legs=0, reservation_seen=False,
                              drill_rc=75, end=stamp+54)
                if phase is not None:
                    result.update(health_phase_s=phase, health_lock_s=lock)
                for name, raw in (("attempt", intent), ("result", result)):
                    path.q.inv.save(state/f"{name}-{stamp//1800}.json", raw)
                rows.append(path.q.receipt(intent, result))
            original = copy.deepcopy(rows)
            series, report = path.executor_series(state, rows, ENV)
            self.assertEqual(series, original)
            self.assertEqual(report["seven_day_counts"], {"busy": 9})
            self.assertEqual(report["seven_day_monitor_waits"], {
                "health_phase_deadline": 1, "health_lock_deadline": 3, "health_wait_unknown": 5})
            self.assertEqual(path.executor_series(state, rows, dict(ENV, executor="a"*64))[1]
                             ["seven_day_monitor_waits"], {"health_wait_unknown": 9})
            result.update(health_phase_s=52, health_lock_s=0)
            for bad in (dict(drill_rc=1), dict(end=stamp+1), dict(observed_legs=0)):
                self.assertEqual(path.monitor_wait(dict(result, **bad), ENV["executor"]), "health_wait_unknown")
            file = state/f"result-{stamp//1800}.json"
            file.write_bytes(path.q.inv.encode(result))
            with self.assertRaisesRegex(ValueError, "changed attempt"):
                path.executor_series(state, rows, ENV)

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
            self.assertEqual(audit, dict(seven_day_counts={"rejected": 3}, seven_day_monitor_waits={},
                                         calibration_executors=2,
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

    @contextmanager
    def snapshot(self, records, now=NOW, *, legacy_hot=0):
        rot = path.rotation
        used = sum(r["reserved"] for r in records if r["start"] >= path.planner.midnight(now))
        raw = f"{now} {used}\n".encode()
        with patch.object(rot, "preflight", return_value=({"layout": "absent", "final": legacy_hot}, now, SLOTS)), \
                patch.object(rot, "current_environment", return_value=ENV) as environment, \
                patch.object(rot, "read_budget", return_value=raw) as budget, \
                patch.object(rot, "candidates", return_value=("test", "inventory", [])), \
                patch.object(rot.collector, "verified_history", return_value=[
                    ({"receipt": {"cycle": "test"}}, {"inventory": {}})]), \
                patch.object(rot, "previous_runs", return_value=[]), \
                patch.object(path.q, "history", return_value=records), \
                patch.object(path.q.shadow, "pool", return_value={"retained": []}), \
                patch.object(rot.source, "read_live_slots", return_value=(None, now, SLOTS)), \
                patch.object(path.time, "time", return_value=now):
            yield environment, budget, raw

    def test_trial_is_optional_does_not_change_evidence_and_rejects_late_readback(self):
        tick = path.trial.LAST_TICK
        now = tick-10
        result = dict(first=tick, sampled=now, simulated=True)
        with self.snapshot([], now), patch.object(path.trial, "remaining", return_value=[[tick, []]]), \
                patch.object(path.trial, "compare", return_value=result) as compare:
            original = path.audit(PIN)
            compare.assert_not_called()
            report = path.audit(PIN, dispatch_trial=True)
            self.assertEqual(report.pop("dispatch_trial"), result)
            self.assertEqual(report, original)
            with patch.object(path.time, "time", side_effect=[now, tick]), self.assertRaisesRegex(ValueError, "stale"):
                path.audit(PIN, dispatch_trial=True)
        with self.snapshot([], now, legacy_hot=3), patch.object(path.trial, "compare") as compare:
            with self.assertRaises(ValueError):
                path.audit(PIN, dispatch_trial=True)
            compare.assert_not_called()

    def test_legacy_pool_does_not_supply_session_verified_standbys(self):
        for count in (0, 1, 2, 3, 5):
            with self.subTest(count=count), self.snapshot(self.records, legacy_hot=count):
                report = path.audit(PIN)
                self.assertEqual(report["verified_hot"], 0)
                self.assertEqual(report["legacy_hot"], count)
                self.assertEqual(report["windows_legacy_hold"], count >= 3)
                self.assertEqual((report["legacy_pairs"], report["trusted_pairs"]), (20, 0))
                self.assertEqual(report["status"], "BLOCKED")
                self.assertFalse(report["production_authorized"] or report["apply"])

    def test_device_hooks_and_legacy_coverage_cannot_replace_session_evidence(self):
        for counts in (b"[0,0]\n", b"[1,1]\n"):
            with self.subTest(counts=counts), self.snapshot(self.records, legacy_hot=3), \
                    patch.object(path.rotation.source, "_read_bytes", return_value=counts):
                report = path.audit(PIN, observe_hooks=True)
                self.assertEqual((report["legacy_pairs"], report["legacy_hot"]), (20, 3))
                self.assertEqual((report["trusted_pairs"], report["verified_hot"]), (0, 0))
                self.assertEqual(report["trusted_status"], "BLOCKED")
                self.assertIn("request_binding_missing", report["trusted_reasons"])
                self.assertIn("egress_evidence_missing", report["trusted_reasons"])
                self.assertFalse(report["production_authorized"] or report["apply"])

    def test_relabelled_v1_receipts_are_not_session_evidence(self):
        intent, result = fixture(calibration=True)
        intent["observer_version"] = result["observer_version"] = 2
        with self.assertRaisesRegex(ValueError, "inconsistent intent"):
            path.q.receipt(intent, result)
        witness = self.observations(self.records)
        witness["schema"] = "cfip.session.v2"
        with self.snapshot(self.records), self.assertRaisesRegex(ValueError, "witness scope"):
            path.audit(PIN, witness=witness, witness_pin=path.fingerprint(witness))

    def test_legacy_hold_with_no_samples_does_not_report_success(self):
        with self.snapshot([], legacy_hot=3), patch("builtins.print") as output:
            self.assertEqual(path.main(["--environment-pin", PIN]), 1)
        report = json.loads(output.call_args.args[0])
        self.assertEqual((report["verified_hot"], report["legacy_hot"]), (0, 3))
        self.assertTrue(report["windows_legacy_hold"])
        self.assertEqual(report["trusted_missing_pairs"], 20)

    def test_legacy_coverage_never_clears_dossier_or_cli(self):
        report = path.dossier(self.records, NOW, ENV, PIN)
        self.assertEqual(report["legacy_status"], "PENDING_REVIEW")
        # Frozen from reviewed_fixture() at 638d291a (043), before the status split.
        self.assertEqual(report["evidence_sha256"], "f43be73c4eb5410e41d4ff171bd928ca17f15fbe6f344514521a7021735ed39b")
        self.assertEqual((report["status"], report["trusted_status"]), ("BLOCKED", "BLOCKED"))
        self.assertEqual((report["legacy_pairs"], report["legacy_missing_pairs"]), (20, 0))
        with self.snapshot(self.records), patch("builtins.print") as output:
            self.assertEqual(path.main(["--environment-pin", PIN]), 1)
            result = json.loads(output.call_args.args[0])
        self.assertEqual((result["trusted_pairs"], result["trusted_missing_pairs"]), (0, 20))
        self.assertEqual(result["trusted_reasons"], ["session_observer_unavailable",
                         "request_binding_missing", "egress_evidence_missing", "bound_review_missing"])
        self.assertIsNone(result["session_pairs"])
        self.assertFalse(result["production_authorized"] or result["apply"] or result["production_samples"])

    def test_consistent_witness_and_legacy_review_cannot_authenticate_sources(self):
        witness = self.observations(self.records)
        digest = path.fingerprint(witness)
        bound = dict(self.attestation, schema="cfip.path.review.v2", witness_sha256=digest)
        later = path.q.receipt(*fixture(calibration=True))
        for att, observed, changed in ((self.attestation, False, False), (None, True, False),
                                       (bound, True, False), (bound, True, True)):
            records = self.records + ([later] if changed else [])
            with self.subTest(bound=att == bound, observed=observed, changed=changed), self.snapshot(records):
                report = path.audit(PIN, att, path.fingerprint(att) if att else None,
                                    witness=witness if observed else None, witness_pin=digest if observed else None)
                self.assertEqual((report["status"], report["trusted_pairs"]), ("BLOCKED", 0))
                self.assertEqual(report["legacy_pairs"], 22 if changed else 20)
                self.assertFalse(report["production_authorized"] or report["apply"] or report["verified_hot"])
                reasons = report["trusted_reasons"]
                self.assertEqual(report["reasons"], reasons)
                self.assertEqual("bound_review_missing" in reasons, att != bound)
                self.assertEqual("review_snapshot_changed" in reasons, changed)
                self.assertEqual("source_authenticity_unverified" in reasons, observed)
                self.assertEqual("source_independence_unverified" in reasons, observed)
                self.assertEqual("request_binding_missing" in reasons, not observed)

    def test_three_legacy_pairs_plus_seventeen_windows_are_not_twenty_trusted_pairs(self):
        now = WindowCapacity.start + 12*3600 + 1200
        records = [path.q.receipt(*fixture(now-86400, calibration=True))]
        intent, result = fixture(now-82800, calibration=True)
        intent["calibration_layout"] = result["calibration_layout"] = path.schedule.PAIR
        result.update(samples=result["samples"][:2], observed_legs=2, complete_legs=2,
                      reserved_bytes=41943040, observed_bytes=41943040, response_sha256="d"*64)
        records.append(path.q.receipt(intent, result))
        with self.snapshot(records, now):
            report = path.audit(PIN, windows_through=WindowCapacity.day + timedelta(days=2))
        capacity = report["windows_capacity"]
        self.assertEqual((report["legacy_pairs"], report["trusted_pairs"]), (3, 0))
        self.assertEqual((report["legacy_missing_pairs"], report["trusted_missing_pairs"]), (17, 20))
        self.assertEqual((capacity["additional_pairs_at_most"], capacity["legacy_minimum_shortfall"]), (17, 0))
        self.assertEqual(capacity["minimum_shortfall"], 3)
        self.assertEqual(capacity["trusted_additional_pairs_with_current_observer"], 0)
        self.assertEqual(capacity["trusted_shortfall_with_current_observer"], 20)

    def test_changed_environment_discards_legacy_series_and_mismatches_block(self):
        drift = dict(self.records[-1], environment=dict(ENV, profile="a"*64))
        with self.snapshot(self.records[:-1] + [drift]):
            report = path.audit(PIN)
            self.assertEqual((report["legacy_pairs"], report["trusted_pairs"]), (0, 0))
            self.assertIn("coverage", report["reasons"])
            with patch.object(path.q, "compare", return_value={"current_pairs": 1}):
                with self.assertRaisesRegex(ValueError, "count disagreement"):
                    path.audit(PIN)
        for change in (dict(legacy_observer="v2"), dict(session_observer="v2"), dict(session_pairs=1)):
            with self.assertRaisesRegex(ValueError, "unexpected observer"):
                path.gate_v1(dict(report, **change))

    def test_readback_rejects_budget_or_fingerprint_change(self):
        with self.snapshot([]) as (environment, budget, raw):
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
