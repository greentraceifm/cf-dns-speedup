"""Run locally with python -B tests/test_replay_emergency_decision.py."""

import csv
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import replay_emergency_decision as replay


NOW = 1797054000
TARGET = "auto.example.test"
SLOTS = dict(zip(replay.slot_names(TARGET), (f"192.0.2.{i}" for i in range(1, 6))))
OLD = SLOTS[TARGET]
A, B, C = ("198.51.100.10", "198.51.100.11", "198.51.100.12")
POLICY = {"degraded_below": "1", "min_gain": "1.5", "min_ratio": "3"}
PROFILE = ("vm36-real-forwarding", "a" * 64)


def pair(task, end, ip=A, speed="2.5", current=OLD, old_speed="0.5"):
    size = 20 * replay.MIB
    candidate_ms = int(Fraction(20000) / Fraction(speed))
    control_ms = int(Fraction(20000) / Fraction(old_speed))
    gap = max(7, (candidate_ms + 999) // 1000)
    base = dict(task_id=task, expires_epoch=str(end + replay.TTL), expected_bytes=str(size),
                bytes=str(size), peer_source="outbound_connection", path_mode="production_passwall",
                path_id="vm36-real-forwarding", config_fingerprint="a" * 64, target="fixture-object",
                protocol="https/h2", unit="MiB/s", http="200", curl_exit="0")
    legs = []
    for role, peer, epoch, ms in (("incumbent", current, end - gap, control_ms),
                                  ("candidate", ip, end, candidate_ms)):
        conn = task + "-" + role
        legs.append(dict(base, observed_epoch=str(epoch), role=role, candidate_ip=peer, peer_ip=peer,
                         elapsed_ms=str(ms), connection_id=conn, peer_connection_id=conn))
    return legs


def cycle(day, ip, speed="6.50", task=None):
    row = pair("unused", day, ip, speed)[1]
    return {k: row[k] if k != "task_id" else (task or str(day)) for k in replay.CYCLE_FIELDS}


def frame(epoch=NOW, slots=SLOTS, **kwargs):
    return dict(epoch=epoch, slots=dict(slots), **kwargs)


def reports(pairs=(), cycles=(), frames=None, **policy):
    scenario = dict(policy={**POLICY, **policy}, target=TARGET, frames=frames or [frame()])
    return list(replay.replay(scenario, pairs, cycles, trusted_profile=PROFILE))


def streak(end=NOW, ip=A, **args):
    return pair(f"{ip}-{end}-1", end - 360, ip, **args) + pair(f"{ip}-{end}-2", end, ip, **args)


def receipt(before, desired):
    return dict(before=before, after={**before, TARGET: desired}, api_success=True, health_ok=True)


class StableQualification(unittest.TestCase):
    def test_raw_history_into_actual_champion_and_consumer(self):
        # Supply each whole cycle, including already-qualified IPs. A common
        # cycle time is how the existing champion builder recognizes its cohort.
        real, cycles, frames = [], [], [frame(NOW - 100)]
        for n, ip in enumerate((A, B, C), 1):
            end = NOW + n * 360
            for known_ip in (A, B, C)[:n]:
                cycles.extend((cycle(end - 86400, known_ip), cycle(end, known_ip)))
            real.extend(pair("real-" + ip, end, ip, "6.50"))
            frames.append(frame(end))
        result = reports(real, cycles, frames)
        self.assertEqual([r["final"] for r in result], [0, 1, 2, 3])
        self.assertEqual(set(result[-1]["high"]), {A, B, C})
        self.assertEqual(result[-1]["gate"]["promotion_ready"], 3)

    def test_independent_fresh_inputs_and_inclusive_boundaries(self):
        raw = [cycle(NOW - 86400, A), cycle(NOW, A)]
        real = pair("real", NOW, A, "6.50")
        for text, legs, obs in (
            ("real only", real, []), ("champion only", [], raw),
            ("one cycle twice", real, [raw[1], raw[1]]),
            ("same day", real, [cycle(NOW - 60, A), raw[1]]),
            ("day gap", real, [cycle(NOW - 2 * 86400, A), raw[1]]),
            ("replayed task next day", real, [cycle(NOW - 86400, A, task="x"), cycle(NOW, A, task="x")]),
            ("6.49 real", pair("slow", NOW, A, "6.49"), raw),
            ("6.49 champion", real, [raw[0], cycle(NOW, A, "6.49")]),
            ("failed cycle", real, [raw[0], dict(raw[1], curl_exit="28")]),
            ("conflicting real tasks", real + pair("other", NOW, A, "6.50"), raw),
            ("stale champion", real, [cycle(NOW - 108001, A), cycle(NOW - 21601, A)]),
            ("stale real", pair("old", NOW - 21601, A, "6.50"), raw),
        ):
            with self.subTest(text):
                self.assertEqual(reports(legs, obs)[0]["final"], 0)
        # Keep both real legs fresh while crossing only the champion age limit.
        result = reports(pair("later", NOW + 100, A, "6.50"), raw, [frame(NOW + 21600), frame(NOW + 21601)])
        self.assertEqual([r["final"] for r in result], [1, 0])
        self.assertEqual([r["gate"]["real_qualified"] for r in result], [1, 1])
        for bad in (dict(bytes="0"), dict(path_mode="isolated_xray"), dict(peer_ip=OLD)):
            legs = [real[0], {**real[1], **bad}]
            self.assertEqual(reports(legs, raw)[0]["final"], 0)

    def test_either_leg_expiring_in_the_production_consumer(self):
        for case in ("control_age", "candidate_age", "control_expiry", "candidate_expiry"):
            with self.subTest(case):
                legs = pair("edge", NOW, A, "6.50")
                leg = legs[0 if case.startswith("control") else 1]
                if case == "candidate_age":
                    # The candidate can finish first in a same-window production pair.
                    legs[0]["observed_epoch"] = str(NOW + 45)
                    legs[0]["expires_epoch"] = str(NOW + 45 + replay.TTL)
                if case.endswith("age"):
                    boundary = int(leg["observed_epoch"]) + replay.TTL
                    # Force age alone to constrain the pair.
                    leg["expires_epoch"] = str(boundary + 100)
                else:
                    boundary = NOW + 60
                    leg["expires_epoch"] = str(boundary)
                cycles = [cycle(boundary - 86400, A), cycle(boundary, A)]
                good_rows = None
                for now, valid in ((boundary, True), (boundary + 1, False)):
                    pairs, rows = replay.paired_history(legs, now, 120)
                    row = dict(zip(replay.REAL_HEADER, rows[0], strict=True))
                    self.assertEqual((pairs[0].valid, row["status"], row["expires_epoch"]),
                                     (valid, "ok" if valid else "degraded", boundary))
                    self.assertEqual(Fraction(row["speed_MBps"]) > 0, valid)
                    ips, gate = replay.stable_gate(replay.champion_history(cycles, now), rows, SLOTS,
                                                   TARGET, now, trusted_profile=PROFILE)
                    self.assertEqual((ips, gate["real_qualified"], gate["final"]),
                                     ([A] if valid else [], int(valid), int(valid)))
                    if valid:
                        good_rows = rows
                # The previously emitted ok row must also expire without regeneration.
                ips, gate = replay.stable_gate(replay.champion_history(cycles, boundary + 1), good_rows,
                                               SLOTS, TARGET, boundary + 1, trusted_profile=PROFILE)
                self.assertEqual((ips, gate["real_qualified"], gate["final"]), ([], 0, 0))

    def test_both_transfers_complete_and_peers_attributable(self):
        cycles = [cycle(NOW - 86400, A), cycle(NOW, A)]
        for index in (0, 1):
            for defect in (dict(bytes=str(20 * replay.MIB - 1)), dict(curl_exit="28"), dict(http="206"),
                           dict(peer_ip="unknown"), dict(peer_source="curl_remote_ip"),
                           dict(peer_connection_id="other-socket"),
                           dict(connection_id="unavailable", peer_connection_id="unavailable")):
                with self.subTest(index=index, defect=defect):
                    legs = pair("before", NOW - 100, A, "6.50") + pair("latest", NOW, A, "6.50")
                    legs[2 + index].update(defect)
                    _, rows = replay.paired_history(legs, NOW, 120)
                    self.assertEqual([r[replay.REAL_HEADER.index("status")] for r in rows], ["ok", "degraded"])
                    result, = reports(legs, cycles)
                    self.assertEqual((result["gate"]["real_history_ips"], result["gate"]["real_qualified"],
                                      result["final"]), (1, 0, 0))
        legs = pair("short-object", NOW, A, "6.50")
        for leg in legs:
            leg.update(bytes=str(19 * replay.MIB), expected_bytes=str(19 * replay.MIB))
        result, = reports(legs, cycles)
        self.assertEqual((result["gate"]["real_qualified"], result["final"]), (0, 0))

    def test_production_consumer_checks_evidence_even_on_ok_rows(self):
        # Replay once, then change individual wire fields after row generation.
        # All candidates also qualify through the independent champion builder.
        changes = (
            ({}, "qualified"),
            ({"bytes": "20971519"}, "incomplete_transfer"),
            ({"expected_bytes": "20971519"}, "incomplete_transfer"),
            ({"curl_exit": "28"}, "incomplete_transfer"),
            ({"peer_ip": OLD}, "unverified_peer"),
            ({"peer_connection_id": "wrong"}, "unverified_peer"),
            ({"speed_bps": "1"}, "inconsistent_speed"),
            ({"total_s": "3.077", "speed_MBps": "6.50", "speed_bps": str(int(20971520 / 3.077))},
             "speed_below_min"),
        )
        cycles, wire = [], []
        for n, (fields, _) in enumerate(changes):
            ip = f"198.51.100.{10+n}"
            cycles.extend(cycle(t, ip) for t in (NOW - 86400, NOW))
            _, rows = replay.paired_history(pair(f"task-{n}", NOW, ip, "6.50"), NOW, 120)
            row = dict(zip(replay.REAL_HEADER, rows[0], strict=True))
            self.assertEqual(row["status"], "ok")
            row.update(fields)
            wire.append([row[k] for k in replay.REAL_HEADER])
        ips, gate = replay.stable_gate(replay.champion_history(cycles, NOW), wire, SLOTS, TARGET, NOW,
                                       trusted_profile=PROFILE)
        self.assertEqual((ips, gate["real_history_ips"], gate["final"]), ([A], len(changes), 1))
        for reason in {reason for _, reason in changes}:
            self.assertEqual(gate["real_" + reason], sum(r == reason for _, r in changes))

    def test_consumer_requires_independent_path_and_profile(self):
        cycles = replay.champion_history([cycle(NOW - 86400, A), cycle(NOW, A)], NOW)
        _, rows = replay.paired_history(pair("matching", NOW, A, "6.50"), NOW, 120)
        for trust in (None, ("another-path", PROFILE[1]), (PROFILE[0], "b" * 64), PROFILE):
            with self.subTest(trust=trust):
                ips, gate = replay.stable_gate(cycles, rows, SLOTS, TARGET, NOW, trusted_profile=trust)
                expected = int(trust == PROFILE)
                self.assertEqual((ips, gate["real_qualified"], gate["final"]),
                                 ([A] if expected else [], expected, expected))
    def test_free_distinct_candidates_and_high_grade_veto(self):
        cycles = [cycle(t, B) for t in (NOW - 86400, NOW)]
        legs = streak() + pair("high", NOW - 1, B, "6.50")
        r = reports(legs, cycles)[0]
        self.assertEqual((r["final"], r["reason"]), (1, "high_grade_available"))
        r = reports(legs, cycles, [frame(slots={**SLOTS, "auto3.example.test": B})])[0]
        self.assertEqual((r["final"], r["desired_ip"]), (0, A))


class EmergencyReplay(unittest.TestCase):
    def test_sustained_independent_tasks_single_slot_and_dedupe(self):
        legs = streak() + streak(ip=B, speed="3") + streak(ip=C, speed="2")
        result = reports(legs + legs, frames=[frame(), frame(NOW + 1)])
        self.assertEqual((result[0]["action"], result[0]["desired_ip"], result[0]["result"]),
                         ("plan_enter", B, "plan_only"))
        self.assertNotIn(B, [result[1]["desired_ip"]])
        self.assertFalse(result[0]["emergency_active"])
        self.assertEqual(reports(streak() * 2, frames=[frame(), frame(NOW + 1)])[1]["action"], "hold")
        self.assertEqual(reports(pair("one", NOW) * 3)[0]["action"], "hold")

    def test_invalid_or_interrupted_measurements(self):
        for bad in (dict(unit="MB/s"), dict(target="other"), dict(protocol="http/1.1"),
                    dict(config_fingerprint="b" * 64), dict(path_id="other"), dict(path_mode="sidecar"),
                    dict(expected_bytes="123"), dict(bytes="0"), dict(phase="unused", http="206"),
                    dict(elapsed_ms="0"), dict(curl_exit="28"), dict(peer_ip="127.0.0.1"),
                    dict(peer_source="curl_remote_ip"), dict(peer_connection_id="unrelated"),
                    dict(expires_epoch=str(NOW - 1)), dict(observed_epoch=str(NOW + 1)),
                    dict(candidate_ip=SLOTS["auto1.example.test"]), dict(observed_epoch=str(NOW - 160))):
            with self.subTest(bad):
                legs = streak()
                legs[-1].update(bad)
                self.assertEqual(reports(legs)[0]["action"], "hold")
        legs = streak()
        for extra in (pair("newer-recovery", NOW + 50, B, old_speed="2"),
                      [pair("unfinished", NOW + 50)[0]], [dict(legs[-1], http="500")],
                      pair("same-second", NOW, A, "3")):
            self.assertEqual(reports(legs + extra, frames=[frame(NOW + 50)])[0]["action"], "hold")
        legs = streak()
        legs[-1]["connection_id"] = legs[-1]["peer_connection_id"] = legs[1]["connection_id"]
        self.assertEqual(reports(legs)[0]["action"], "hold")

    def test_gate_edges_snapshots_and_clock(self):
        for first, last, kwargs in (
                (NOW - 299, NOW, {}), (NOW - 1801, NOW, {}), (NOW - 360, NOW, {"speed": "1.99"}),
                (NOW - 360, NOW, {"speed": "3.5"}), (NOW - 360, NOW, {"old_speed": "1"})):
            legs = pair("first", first, **kwargs) + pair("last", last, **kwargs)
            self.assertEqual(reports(legs)[0]["action"], "hold")
        self.assertEqual(reports(streak(speed="2"), min_gain="1.51")[0]["action"], "hold")
        self.assertEqual(reports(streak(speed="2"), min_ratio="4.01")[0]["action"], "hold")
        self.assertEqual(reports(streak(speed="2"), min_ratio="4")[0]["action"], "plan_enter")
        for slots in ({}, {**SLOTS, TARGET: "unavailable"}, {**SLOTS, TARGET: SLOTS["auto1.example.test"]}):
            self.assertIsNone(reports(streak(), frames=[frame(slots=slots)])[0]["final"])
        self.assertEqual(reports(streak(), frames=[frame(slots={**SLOTS, "auto4.example.test": A})])[0]["action"], "hold")
        self.assertEqual(reports(streak(), frames=[frame(NOW + 1801)])[0]["action"], "hold")
        with self.assertRaisesRegex(ValueError, "advance"):
            reports([], frames=[frame(), frame()])

    def test_exit_to_recovered_original_cooldown_and_reentry(self):
        active = {**SLOTS, TARGET: A}
        restored = NOW + 750
        legs = streak() + streak(restored, ip=OLD, current=A, speed="6.5", old_speed="2.5")
        legs += streak(restored + 7200)
        frames = [frame(outcome=receipt(SLOTS, A)), frame(NOW + 1, active),
                  frame(restored, active, outcome=receipt(active, OLD)), frame(restored + 7199),
                  frame(restored + 7200)]
        result = reports(legs, frames=frames)
        self.assertEqual([r["reason"] for r in result], [
            "sustained_improvement", "await_recovery", "original_recovered", "cooldown", "sustained_improvement"])
        self.assertEqual([r["emergency_active"] for r in result], [True, True, False, False, False])
        self.assertEqual(result[2]["cooldown_until"], restored + 7200)
        drift = reports(streak(), frames=[frames[0], frame(NOW + 1)])[1]
        self.assertEqual(drift["reason"], "active_slot_changed")

    def test_exit_to_new_qualified_high_requires_current_pairs(self):
        end = NOW + 750
        active = {**SLOTS, TARGET: A}
        pairs = streak() + streak(end, ip=B, current=A, speed="7", old_speed="2.5")
        cycles = [cycle(end - 86400, B, "7"), cycle(end - 360, B, "7")]
        frames = [frame(outcome=receipt(SLOTS, A)), frame(end - 360, active), frame(end, active)]
        result = reports(pairs, cycles, frames)
        self.assertEqual((result[1]["final"], result[1]["action"]), (1, "hold"))
        self.assertEqual((result[2]["reason"], result[2]["desired_ip"]), ("high_grade_recovered", B))

    def test_write_failure_rollback_conflict_and_verified_terminals(self):
        after = {**SLOTS, TARGET: A}
        rollback = dict(before=SLOTS, api_success=True, after=after, health_ok=False,
                        before_rollback=after, rollback_success=True, after_rollback=SLOTS)
        third_party = {**after, TARGET: C}
        for status, change, latched in (
                ("write_failed", dict(api_success=False, after=SLOTS), False),
                ("write_unconfirmed", dict(api_success=False, after=after), True),
                ("write_unconfirmed", dict(after=third_party), True),
                ("prewrite_conflict", dict(before={**SLOTS, "auto3.example.test": A}), False),
                ("rollback_conflict", dict(before_rollback=third_party), True),
                ("rollback_conflict", dict(before_rollback={**after, "auto3.example.test": OLD}), True),
                ("rollback_unconfirmed", dict(rollback_success=False), True),
                ("rollback_unconfirmed", dict(after_rollback=after), True),
                ("rolled_back", {}, False)):
            with self.subTest(status, change=change):
                result = reports(streak(), frames=[frame(outcome={**rollback, **change}), frame(NOW + 1)])
                self.assertEqual(result[0]["result"], status)
                self.assertFalse(result[0]["emergency_active"])
                self.assertEqual(result[0]["cooldown_until"] > 0, status == "rolled_back")
                if latched:
                    self.assertEqual(result[1]["reason"], status)

    def test_cli_reads_only_and_uses_tsv_headers(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "scenario").write_text(json.dumps(dict(policy=POLICY, target=TARGET, frames=[frame()])))
            for name, fields, rows in (("pairs", replay.PAIR_FIELDS, streak()), ("cycles", replay.CYCLE_FIELDS, [])):
                with (root / name).open("w", newline="") as stream:
                    writer = csv.DictWriter(stream, fieldnames=fields, delimiter="\t")
                    writer.writeheader()
                    writer.writerows(rows)
            before = {p.name: p.read_bytes() for p in root.iterdir()}
            cmd = [sys.executable, "-B", replay.__file__, "scenario", "pairs", "cycles"]
            r = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(r.stdout)["reason"], "untrusted_production_evidence")
            self.assertEqual(before, {p.name: p.read_bytes() for p in root.iterdir()})
            manifest = dict(source="vm36_production_forwarding", evidence_sha256=hashlib.sha256(before["pairs"]).hexdigest(),
                            path_id=PROFILE[0], profile_sha256=PROFILE[1])
            trusted_cmd = cmd + ["--trust-policy", "approved"]
            for path_id, reason in (("another-path", "untrusted_production_evidence"), (PROFILE[0], "sustained_improvement")):
                (root / "approved").write_text(json.dumps({**manifest, "path_id": path_id}))
                r = subprocess.run(trusted_cmd, cwd=root, capture_output=True, text=True, check=True)
                self.assertEqual(json.loads(r.stdout)["reason"], reason)
            (root / "pairs").write_bytes(before["pairs"] + b"\n")
            r = subprocess.run(trusted_cmd, cwd=root, capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("manifest mismatch", r.stderr)


PROBE_TASK = "cfip-peer-pair.20261212T020605Z.XXKoMKBo"
STATUS_HEADER = "task_id\tstatus\tstarted_legs\treason\n"


def native_legs():
    rows = []
    for i, role in enumerate(("production_socks_1070", "candidate_isolated_xray",
                              "candidate_isolated_xray", "production_socks_1070"), 1):
        end = NOW - 40 + 10 * i
        isolated = role == "candidate_isolated_xray"
        rows.append(dict(task_id=PROBE_TASK, sequence=str(i), path_mode=role, start_epoch=str(end - 5),
                         expires_epoch=str(end + replay.TTL), requested_candidate=A, proxy_pid="33" if isolated else "22",
                         socks_port="19080" if isolated else "1070", curl_local=f"127.0.0.1:{40000+i}",
                         outbound_local=f"192.0.2.40:{41000+i}", actual_peer=(A if isolated else OLD) + ":443",
                         attribution="socket_verified", profile_sha256="b" * 64, url="https://example.test/20mb.bin",
                         expected_bytes="8388608", http="206", received_bytes="8388608", elapsed_s="4.0" if isolated else "5.0",
                         MiBps="2.000" if isolated else "1.600", body_sha256="c" * 64, curl_rc="0", transfer="complete"))
    return rows


def write_samples(path, rows):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=replay.VM36_FIELDS, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


class NativeShadowReplay(unittest.TestCase):
    def test_header_only_skip_reason_through_shadow_cli(self):
        with tempfile.TemporaryDirectory() as work:
            samples = Path(work) / "samples.tsv"
            write_samples(samples, [])
            cmd = [sys.executable, "-B", replay.__file__, "shadow", str(samples), "--as-of", str(NOW)]
            plain = json.loads(subprocess.check_output(cmd, text=True))
            self.assertEqual(plain, dict(eligible=0, tasks=0, complete=0, decisions=[], reason="no_visible_task"))
            status = samples.with_name("run-status.tsv")
            status.write_text(STATUS_HEADER + PROBE_TASK + "\tskipped\t0\tproduction_baseline_invalid\n", encoding="utf-8")
            before = {p.name: p.read_bytes() for p in samples.parent.iterdir()}
            actual = json.loads(subprocess.check_output(cmd, text=True))
            self.assertEqual((actual["task_id"], actual["status"], actual["started_legs"], actual["reason"]),
                             (PROBE_TASK, "skipped", 0, "production_baseline_invalid"))
            self.assertEqual((actual["tasks"], actual["eligible"], actual["complete"], actual["decisions"]),
                             (1, 0, 0, [dict(task_id=PROBE_TASK, eligible=0, reason=actual["reason"])]))
            self.assertEqual(before, {p.name: p.read_bytes() for p in samples.parent.iterdir()})
            self.assertEqual(replay.shadow_report(samples, NOW - 86400), plain)

    def test_malformed_or_mismatched_run_status(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work) / PROBE_TASK
            root.mkdir()
            samples, status = root / "samples.tsv", root / "run-status.tsv"
            write_samples(samples, [])
            skipped = PROBE_TASK + "\tskipped\t0\tproduction_baseline_invalid\n"
            for content in ("", STATUS_HEADER, STATUS_HEADER + skipped.rstrip("\n"), STATUS_HEADER + skipped * 2,
                            STATUS_HEADER.replace("status", "result") + skipped,
                            STATUS_HEADER + skipped.replace("\t0\t", "\t1\t"),
                            STATUS_HEADER + skipped.replace("skipped", "stopped"),
                            STATUS_HEADER + skipped.replace("skipped", "finished"),
                            STATUS_HEADER + skipped.replace("skipped", "partial"),
                            STATUS_HEADER + skipped.replace("production_baseline_invalid", "none"),
                            STATUS_HEADER + skipped.replace("production_baseline_invalid", "approve"),
                            STATUS_HEADER + skipped.replace("20261212", "20261331")):
                with self.subTest(content=content):
                    status.write_text(content, encoding="utf-8")
                    r = replay.shadow_report(samples, NOW)
                    self.assertEqual((r["eligible"], r["complete"], r["reason"]), (0, 0, "invalid_run_status"))
            status.write_bytes(b"\xff")
            self.assertEqual(replay.shadow_report(samples, NOW)["reason"], "invalid_run_status")
            status.write_text(STATUS_HEADER + skipped.replace("XXKoMKBo", "XXKoMKBa"), encoding="utf-8")
            self.assertEqual(replay.shadow_report(samples, NOW)["reason"], "run_status_task_mismatch")
            legs = native_legs()
            status.write_text(STATUS_HEADER + PROBE_TASK + "\tfinished\t4\tnone\n", encoding="utf-8")
            for rows, why in ((legs[:3], "run_status_sample_mismatch"),
                              ([legs[0], legs[0], *legs[2:]], "run_status_sample_mismatch"),
                              ([*legs[:3], dict(legs[3], task_id="another-task")], "run_status_task_mismatch")):
                write_samples(samples, rows)
                r = replay.shadow_report(samples, NOW)
                self.assertEqual((r["eligible"], r["complete"], r["reason"]), (0, 0, why))

    def test_stopped_and_finished_remain_shadow_only(self):
        with tempfile.TemporaryDirectory() as work:
            samples, status = Path(work) / "samples.tsv", Path(work) / "run-status.tsv"
            legs = native_legs()
            for n in (1, 2, 3, 4):
                write_samples(samples, legs[:n])
                status.write_text(STATUS_HEADER + f"{PROBE_TASK}\tstopped\t{n}\tambiguous_socket_table\n",
                                  encoding="utf-8")
                r = replay.shadow_report(samples, NOW)
                self.assertEqual((r["eligible"], r["complete"], r["started_legs"], r["reason"]),
                                 (0, 0, n, "ambiguous_socket_table"))
                self.assertEqual(r["decisions"][0]["eligible"], 0)
            status.write_text(STATUS_HEADER + PROBE_TASK + "\tfinished\t4\tnone\n", encoding="utf-8")
            for rows, complete, why in ((legs, 1, "isolated_candidate_shadow_only"),
                                        ([*legs[:3], dict(legs[3], actual_peer="unknown")], 0, "unknown_peer")):
                write_samples(samples, rows)
                r = replay.shadow_report(samples, NOW)
                self.assertEqual((r["status"], r["started_legs"], r["eligible"], r["complete"],
                                  r["decisions"][0]["reason"]), ("finished", 4, 0, complete, why))
                self.assertEqual(replay.shadow_report(samples, NOW - 5), replay.shadow_counts(rows, NOW - 5, 120))

    def test_exact_producer_header_direct_cli_and_zero_eligible(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            # Extract the actual producer's header to catch schema drift at its source.
            producer = Path(replay.__file__).with_name("vm36-paired-probe.sh").read_text(encoding="utf-8")
            declaration = next(line for line in producer.splitlines() if "$'task_id\\t" in line)
            header = declaration.split("$'", 1)[1].split("'", 1)[0].split("\\t")
            samples = root / "samples.tsv"
            rows = native_legs()
            with samples.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=header, delimiter="\t", lineterminator="\n")
                writer.writeheader()
                writer.writerows(rows + rows)
            cmd = [sys.executable, "-B", replay.__file__, "shadow", str(samples), "--as-of", str(NOW)]
            data = json.loads(subprocess.check_output(cmd, cwd=root, text=True))
            self.assertEqual((data["eligible"], data["tasks"], data["complete"]), (0, 1, 1))
            decision = data["decisions"][0]
            self.assertEqual((decision["eligible"], decision["reason"], decision["isolated_min_mib_s"]),
                             (0, "isolated_candidate_shadow_only", "2.000000"))
            # Even an independent manifest naming the native profile cannot
            # turn an isolated Xray leg into a production-policy observation.
            raw = replay.table(samples, replay.PAIR_FIELDS, allow_vm36=True)
            scenario = dict(target=TARGET, policy=POLICY, frames=[frame()])
            r, = replay.replay(scenario, raw, [cycle(NOW - 86400, A), cycle(NOW, A)],
                               trusted_profile=(PROFILE[0], rows[0]["profile_sha256"]))
            self.assertEqual((r["eligible"], r["final"], r["reason"]), (0, 0, "shadow_only"))

    def test_native_shadow_refusal_reasons(self):
        for change, why in (
            (dict(attribution="ambiguous_socket_table", actual_peer="unknown"), "unknown_attribution"),
            (dict(actual_peer="unknown"), "unknown_peer"), (dict(actual_peer=OLD + ":443"), "peer_mismatch"),
            (dict(http="200"), "incomplete_range_transfer"), (dict(received_bytes="8388607"), "incomplete_range_transfer"),
            (dict(expected_bytes="8388607"), "incomplete_range_transfer"), (dict(curl_rc="28"), "incomplete_range_transfer"),
            (dict(body_sha256="0" * 64), "different_profile_or_object"), (dict(path_mode="production_passwall"), "unexpected_path_sequence"),
        ):
            legs = native_legs()
            legs[1].update(change)
            result = replay.shadow_counts(legs, NOW, 120)["decisions"][0]
            self.assertEqual((result["eligible"], result["reason"]), (0, why))
        legs = native_legs()
        for rows, now, why in ((legs, NOW - 5, "incomplete_task"), (legs, NOW + replay.TTL, "expired"),
                               (legs + [dict(legs[1], elapsed_s="9")], NOW, "conflicting_task_sequence")):
            self.assertEqual(replay.shadow_counts(rows, now, 120)["decisions"][0]["reason"], why)


if __name__ == "__main__":
    unittest.main(verbosity=2)
