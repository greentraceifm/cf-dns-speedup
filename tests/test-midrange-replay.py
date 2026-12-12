import contextlib
import csv
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/replay-midrange-supply.py"
OBS = ROOT / "tests/fixtures/midrange-sidecar-20261208-12.tsv"
# Dec 9 five-slot audit and Dec 10-12 single auto3 transitions documented in
# docs/cfip-stable-reserve-implementation-2026-12-12.zh-CN.md (pre-sync values).
SLOTS = ROOT / "tests/fixtures/midrange-slots-before-sync-20261208-12.tsv"
DRILL = ROOT / "tests/fixtures/midrange-drill-20261212-sanitized.txt"
SLOW_DRILL = ROOT / "tests/fixtures/midrange-drill-20261212-1630-sanitized.txt"
DISCOVERY_DRILL = ROOT / "tests/fixtures/midrange-drill-20261212-1744-sanitized.txt"
EVENING_DRILL = ROOT / "tests/fixtures/midrange-drill-20261212-1802-sanitized.txt"
PEAK_DRILL = ROOT / "tests/fixtures/midrange-drill-20261212-1929-sanitized.txt"
INDEX = OBS.with_name("midrange-drills.tsv")
DRILL_IP = "104.17.142.200"
spec = importlib.util.spec_from_file_location("supply", TOOL)
supply = importlib.util.module_from_spec(spec)
spec.loader.exec_module(supply)
sys.path.insert(0, str(TOOL.parent))
import sidecar_cycle

START = date(2026, 12, 8)
A, B = "104.17.1.2", "104.17.1.10"
FIVE = ["104.18.1." + str(i) for i in range(1, 6)]
FULL = 20971520


def day(n):
    return str(START + timedelta(days=n))


def sample(n=0, ip=A, **changes):
    row = dict(beijing_day=day(n), ip=ip, min_MiBps="4.1", avg_MiBps="4.2",
               occupied_before_sync="0", formal_top3="0", http1="200", http2="200",
               bytes1=str(FULL), bytes2=str(FULL))
    return {**row, **changes}


def result(n, ip=A, **changes):
    row = dict(probe_day=day(n), available_day=day(n + 1), ip=ip,
               path_mode="router_isolated_xray", status="pass", min_MiBps="4.0",
               http1="200", http2="200", bytes1=str(FULL), bytes2=str(FULL))
    return {**row, **changes}


def snapshots(count):
    return [dict(zip(supply.SLOT_FIELDS, [day(i)] + FIVE)) for i in range(count)]


def ips(report):
    return [row["ip"] for row in report["queue"]]


class MidrangeReplay(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux"), "native Sidecar shell and flock")
    def test_sidecar_observe_to_journal_to_queue(self):
        # Run the real selection, validation, both exporters and log functions.
        # Only the machine checks, real network traffic and Xray are replaced.
        script = r"""
        set -Eeuo pipefail
        export SIDECAR_CONFIG_FILE=/dev/null CREDENTIAL_SOURCE=/dev/null
        export SIDECAR_DATA_DIR=$PWD/cfip-sidecar SIDECAR_RUN_DIR=$PWD/run
        export SIDECAR_EXPORT_DIR=$PWD/cfip-sidecar-export SIDECAR_RESERVE_ENABLED=1
        export DOCKER_BIN=false CURL_BIN=false
        date() { command date -u -d @1797105217 "$@"; }
        fixed_clock_python() {
          case "$1" in
            */export-candidates.py|*/export-reserve-candidates.py) ;;
            *) "$TEST_PYTHON" "$@"; return ;;
          esac
          "$TEST_PYTHON" -c 'import runpy,sys,time
time.time = lambda: 1797105217
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")' "$@"
        }
        export PYTHON_BIN=fixed_clock_python
        source "$1"
        gate_check() { :; }
        network_check() { :; }
        image_check() { :; }
        host_public_ip_probe_once() { echo 192.0.2.1; }
        sidecar_public_ip_probe_once() { echo 192.0.2.2; }
        start_xray() { :; }
        stop_xray() { :; }
        run_direct_scan() {
          {
            echo 'ip,a,b,c,d,speed'
            for n in 10 2 1 3 4 5 6; do echo "104.17.2.$n,0,0,0,0,9"; done
          } >"$2"
        }
        curl_proxy_round() {
          local rate=4 bytes=20971520
          case "$candidate" in
            *.1) rate=7 ;;
            *.3) rate=5 ;;
            *.4) bytes=1024 ;;
            *.5) rate=2 ;;
            *.6) printf '000\t0\t0\n'; return ;;
          esac
          if [[ $TEST_MODE == empty ]]; then rate=2; fi
          printf '200\t%d\t%d\n' "$bytes" "$((rate*1048576))"
        }
        observe
        """
        for mode in ("normal", "empty"):
            path = self.tmp / mode
            path.mkdir()
            journal = subprocess.check_output(
                ["bash", "-c", script, "test", ROOT / "sidecar/cfip-sidecar.sh"], cwd=path,
                env={"PATH": os.environ["PATH"], "TEST_PYTHON": sys.executable, "TZ": "UTC",
                     "LC_ALL": "C", "TEST_MODE": mode}, text=True)
            journal = journal.replace(str(path), "/var/lib")
            report = path / "cfip-sidecar/sidecar-observation.latest.tsv"
            count = len(report.read_text(encoding="utf-8").splitlines()) - 1
            self.assertEqual(count, 7)
            instant = datetime.strptime(journal[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=supply.timezone.utc)
            today = instant.astimezone(supply.BEIJING).date()
            slots = {today: {supply.IPv4Address(ip) for ip in FIVE}}
            date_key, samples = supply.read_journal(io.StringIO(journal), count, today, slots)
            plan, = supply.shadow_queues({date_key: samples}, slots, {})
            self.assertEqual(plan["formal_top3"]["ips"], [] if mode == "empty" else
                             ["104.17.2.1", "104.17.2.3", "104.17.2.2"])
            self.assertEqual(ips(plan), [None, None, None if mode == "empty" else "104.17.2.10"])
            self.assertEqual(plan["three_verified_days"], [])

    @staticmethod
    def journal():
        # UTC service logs for an artificial Dec 13 Beijing cycle.
        stamp = "2026-12-12 19:53:37 "
        lines = ["2026-12-12 19:30:53 path probe passed: host/sidecar exit relation is same"]
        for i in range(1, 6):
            lines.append(stamp + f"proxy validation: candidate=104.17.2.{i} min=4.0{6-i}MB/s avg=4.60MB/s "
                         f"status=low http1=200 http2=200 bytes1={FULL} bytes2={FULL}")
        lines.append(stamp + "candidate export complete: exported_candidates=3; "
                     "destination=/var/lib/cfip-sidecar-export/candidates.latest.tsv")
        for i in range(1, 4):
            lines.append(f"candidate export row: epoch=1797105217 rank={i} candidate=104.17.2.{i}")
        lines.append(stamp + "reserve candidate export complete: exported_reserve_candidates=0; "
                     "destination=/var/lib/cfip-sidecar-export/reserve-candidates.latest.tsv")
        lines.append(stamp + "observation complete: report=/var/lib/cfip-sidecar/observations/"
                     "sidecar-observation-20261212-193053.tsv; no DNS or champion-pool update was attempted")
        return "\n".join(lines) + "\n"

    def test_journal_matches_actual_formal_ranks_and_beijing_occupancy(self):
        snap = snapshots(7)
        snap[5]["auto4"] = "104.17.2.4"
        slots = self.tsv("slots.tsv", supply.SLOT_FIELDS, snap)
        journal = self.tmp / "sample.log"
        journal.write_text(self.journal(), encoding="utf-8")
        args = [OBS, "--slots", slots, "--journal", journal, 5]
        report = json.loads(self.cli(*args, day(5), "--queue-day", day(5)))
        self.assertEqual(report["formal_top3"], {"mode": "observed", "ips": [f"104.17.2.{i}" for i in range(1, 4)]})
        self.assertEqual(ips(report)[-1], "104.17.2.5")
        self.assertEqual(report["queue"][-1]["sidecar_transfer"], "complete")
        self.assertEqual(report["queue"][-1]["verified_probe_days"], [])
        self.assertEqual(report["planned_bytes"], 6 * FULL)
        self.assertIsNone(ips(json.loads(self.cli(*args, day(6), "--queue-day", day(5))))[-1])
        self.assertEqual(ips(json.loads(self.cli(*args, day(6), "--queue-day", day(6))))[-1], "104.17.2.5")

    def test_journal_rejects_partial_mixed_legacy_and_inconsistent_cycles(self):
        log = self.journal()
        where = {START + timedelta(days=5): set()}
        for invalid in (log + log, *["\n".join(log.splitlines()[:i] + log.splitlines()[i + 1:])
                                    for i in range(len(log.splitlines()))],
                        log.replace("rank=1", "rank=2"), log.replace("1797105217", "1797105216", 1),
                        log.replace("rank=2 candidate=104.17.2.2", "rank=2 candidate=104.17.2.5"),
                        log.replace("candidate=104.17.2.5", "candidate=104.17.2.4"),
                        log.replace("20261212-193053", "20261211-193053"),
                        log.replace("relation is same", "relation is unknown"),
                        log.replace("exported_reserve_candidates=0", "exported_reserve_candidates=1"),
                        log.replace("19:53:37 proxy", "19:32:00 proxy", 1).replace("193053.tsv", "193300.tsv"),
                        log.replace(" http1=200 http2=200 bytes1=20971520 bytes2=20971520", "")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                supply.read_journal(io.StringIO(invalid), 5, max(where), where)
        for count, visible, slots in [(4, max(where), where), (5, START, where), (5, max(where), {})]:
            with self.assertRaises(ValueError):
                supply.read_journal(io.StringIO(log), count, visible, slots)

    def test_journal_short_download_cannot_take_the_discovery_position(self):
        log = self.journal().replace("min=4.02MB/s avg=4.60MB/s status=low http1=200 http2=200 bytes1=20971520",
                                     "min=4.02MB/s avg=4.60MB/s status=low http1=200 http2=200 bytes1=1")
        slots = self.tsv("slots.tsv", supply.SLOT_FIELDS, snapshots(6))
        command = [sys.executable, "-B", TOOL, OBS, "--slots", slots, "--journal", "-", "5", day(5),
                   "--queue-day", day(5)]
        report = json.loads(subprocess.check_output(command, input=log, text=True))
        self.assertEqual(ips(report)[-1], "104.17.2.5")

    SERVICE = ["Result=success", "ActiveState=inactive", "ExecMainStatus=0", "InvocationID=" + "a" * 32,
               "ExecMainStartTimestamp=@1797103840", "ExecMainExitTimestamp=@1797105218"]
    AUDIT = ["SERVICE=success", "SERVICE_STATUS=inactive", "REPORT_PRESENT=1", "REPORT_ROWS=5",
             "EXPORT_PRESENT=1", "EXPORT_ROWS=3"]

    @staticmethod
    def live_dns(addresses=FIVE):
        return ["VM36_SNAPSHOT=1797106195 1797106199"] + [
            f"DNS {slot}.greentraceifm.top | 127.0.0.1={ip} | 192.168.1.1={ip} | 1.1.1.1={ip}"
            for slot, ip in zip(supply.SLOT_FIELDS[1:], addresses)]

    def test_live_slots_reject_missing_conflicting_duplicate_or_invalid_evidence(self):
        good = self.live_dns()
        for invalid in (good[:-1], good + good[1:2], good[:1] + good[1:][::-1],
                        self.live_dns([*FIVE[:4], FIVE[0]]), self.live_dns([*FIVE[:4], "127.0.0.1"]),
                        self.live_dns([*FIVE[:4], "8.8.8.8"]),
                        self.live_dns([*FIVE[:4], "QUERY_ERROR"]),
                        [*good[:-1], good[-1].replace("1.1.1.1=" + FIVE[-1], "1.1.1.1=" + A)],
                        ["VM36_SNAPSHOT=1797106195 1797106190", *good[1:]],
                        ["VM36_SNAPSHOT=1797106099 1797106190", *good[1:]]):
            with self.subTest(invalid=invalid), patch.object(
                    sidecar_cycle, "_read", side_effect=[["VM36_KEY_AUTH=PASS"], invalid]), self.assertRaises(ValueError):
                sidecar_cycle.read_live_slots()
        with patch.object(sidecar_cycle, "_read", return_value=[]) as read, self.assertRaises(ValueError):
            sidecar_cycle.read_live_slots()
        read.assert_called_once_with(sidecar_cycle.VM36 + " --check")

    def run_live(self, slots, dns, *, fail=False):
        class Clock(datetime):
            @classmethod
            def now(cls, tz):
                return cls(2026, 12, 13, 4, 10, tzinfo=tz)

        argv = ["tool", str(OBS), "--slots", str(slots), "--live-cycle"]
        marker = "NEVER_PRINT_RAW"
        reads = [self.SERVICE, [marker, *self.journal().splitlines()], self.AUDIT + [marker], self.SERVICE,
                 ["VM36_KEY_AUTH=PASS"], dns]
        out = io.StringIO()
        with patch.object(sidecar_cycle, "_read", side_effect=reads) as read, \
                patch.object(supply, "datetime", Clock), patch.object(sys, "argv", argv), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            if fail:
                with self.assertRaises(SystemExit):
                    supply.main()
                self.assertEqual(out.getvalue(), "")
                return
            supply.main()
        self.assertNotIn(marker, out.getvalue())
        commands = [item.args[0] for item in read.call_args_list]
        self.assertEqual(commands[:-1], [sidecar_cycle.STATUS, sidecar_cycle.SIDECAR +
                                         "journalctl --no-pager -o cat -u cfip-sidecar.service "
                                         "_SYSTEMD_INVOCATION_ID=" + "a" * 32, sidecar_cycle.AUDIT,
                                         sidecar_cycle.STATUS, sidecar_cycle.VM36 + " --check"])
        self.assertTrue(commands[-1].endswith(sidecar_cycle.VM36 + " --stdin"))
        return json.loads(out.getvalue())

    def test_live_cycle_consistent_read_only_and_no_raw_output(self):
        slots = self.tsv("slots.tsv", supply.SLOT_FIELDS, snapshots(6))
        plan = self.run_live(slots, self.live_dns())
        self.assertEqual(plan["mode"], "shadow")
        self.assertEqual(ips(plan)[-1], "104.17.2.4")
        self.assertEqual(plan["sidecar_audit"]["invocation"], "a" * 32)
        self.assertEqual(plan["vm36_snapshot"]["slots"]["auto4"], FIVE[-1])
        self.assertEqual(ips(plan)[:2], ["172.67.67.80", "104.18.30.89"])
        self.assertEqual(len(plan["drill_evidence"]), 5)

    def test_live_cycle_uses_current_occupancy_with_or_without_prior_snapshot(self):
        dns = self.live_dns(["104.17.2.4", *FIVE[1:]])
        self.assertEqual(ips(self.run_live(SLOTS, dns))[-1], "104.17.2.5")
        history = snapshots(6)
        history[-1]["auto3"] = "104.17.2.5"
        prior = self.tsv("before-sync.tsv", supply.SLOT_FIELDS, history)
        self.assertIsNone(ips(self.run_live(prior, dns))[-1])
        for stamp in ("VM36_SNAPSHOT=1797106100 1797106109", "VM36_SNAPSHOT=1797106200 1797106201"):
            self.run_live(prior, [stamp, *dns[1:]], fail=True)

    def test_rebuild_live_history_preserves_both_occupancy_sets_and_original_picks(self):
        history = snapshots(6)
        history[-1]["auto3"] = "104.17.2.5"
        before = self.tsv("before.tsv", supply.SLOT_FIELDS, history)
        plan = self.run_live(before, self.live_dns(["104.17.2.4", *FIVE[1:]]))
        saved = self.tmp / "decision.json"
        saved.write_text(json.dumps(plan), encoding="utf-8")
        self.assertIsNone(ips(plan)[-1])
        for source in (SLOTS, before):
            args = [OBS, "--slots", source, "--prior-live", saved, "--queue-day", day(5)]
            rebuilt = json.loads(self.cli(*args))
            self.assertEqual(rebuilt, {k: plan[k] for k in rebuilt})
        later = self.tsv("later.tsv", supply.SLOT_FIELDS, snapshots(5) + [snapshots(7)[6]])
        next_plan = json.loads(self.cli(OBS, "--slots", later, "--prior-live", saved, "--queue-day", day(6)))
        self.assertTrue(set(ips(next_plan)).isdisjoint({"104.17.2.4", "104.17.2.5"}))

    def test_prior_live_missing_rows_conflicts_and_altered_picks_fail_closed(self):
        plan = self.run_live(SLOTS, self.live_dns())
        saved = self.tmp / "decision.json"
        snap = plan["vm36_snapshot"]
        for invalid in ({"queue": []}, {"sidecar_samples": plan["sidecar_samples"][:-1]},
                        {"drill_evidence": plan["drill_evidence"][:-1]},
                        {"vm36_snapshot": {**snap, "epoch": snap["started"] - 1}},
                        {"vm36_snapshot": {**snap, "prior_ips": FIVE[:4]}},
                        {"decision_day": day(6)}, {"sidecar_audit": {}}):
            changed = {**plan, **invalid}
            changed["evidence_sha256"] = supply.evidence_digest(changed)
            saved.write_text(json.dumps(changed), encoding="utf-8")
            run = subprocess.run([sys.executable, "-B", TOOL, OBS, "--slots", SLOTS, "--prior-live", saved],
                                 text=True, capture_output=True)
            self.assertEqual(run.returncode, 2, run.stderr)
            self.assertEqual(run.stdout, "")
        plan["sidecar_samples"][0]["avg_MiBps"] = "4.61"
        saved.write_text(json.dumps(plan), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "evidence changed"):
            supply.restore_live_decision(saved, {}, {})

    def test_live_cycle_rejects_unstable_or_unsuccessful_service_and_missing_audit(self):
        for before, audit, after in [
                (self.SERVICE, self.AUDIT, [*self.SERVICE[:3], "InvocationID=" + "b" * 32, *self.SERVICE[4:]]),
                (self.SERVICE, self.AUDIT, self.SERVICE[:-1] + ["ExecMainExitTimestamp=@1797105221"]),
                (["Result=exit-code", *self.SERVICE[1:]], self.AUDIT, self.SERVICE),
                (["ActiveState=active", self.SERVICE[0], *self.SERVICE[2:]], self.AUDIT, self.SERVICE),
                ([*self.SERVICE[:3], "InvocationID=invalid input", *self.SERVICE[4:]], self.AUDIT, self.SERVICE),
                (self.SERVICE, self.AUDIT[:-1], self.SERVICE),
                (self.SERVICE, self.AUDIT + ["REPORT_ROWS=6"], self.SERVICE)]:
            with patch.object(sidecar_cycle, "_read", side_effect=[before, [], audit, after]), \
                    self.assertRaises(ValueError):
                sidecar_cycle.read_latest()

    def test_live_cycle_checks_audit_rows_and_both_clock_bounds(self):
        day_key = START + timedelta(days=5)
        for start, end, count, exported in [(1797103840, 1797105218, 4, 3), (1797103840, 1797105218, 5, 2),
                                           (1797104000, 1797105218, 5, 3), (1797103840, 1797105216, 5, 3)]:
            audit = sidecar_cycle.CycleAudit("a" * 32, start, end, count, exported)
            with self.assertRaises(ValueError):
                supply.read_journal(io.StringIO(self.journal()), count, day_key, {day_key: set()}, audit=audit)

    def test_live_transport_failure_does_not_disclose_remote_output(self):
        failure = subprocess.CalledProcessError(1, "ssh", output=b"NEVER_PRINT_RAW")
        with patch.object(subprocess, "check_output", side_effect=failure), self.assertRaises(ValueError) as err:
            sidecar_cycle.read_latest()
        self.assertNotIn("NEVER_PRINT_RAW", str(err.exception))

    def test_five_complete_cycles(self):
        cycles = supply.read_cycles(OBS)
        self.assertEqual([12] * 5, [len(rows) for rows in cycles.values()])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            supply.replay(cycles)
        self.assertIn("extra_unique=45 extra_consecutive=0 extra_with_verified_full_download=0", output.getvalue())
        self.assertEqual(output.getvalue().count("formal=rank_model"), 4)
        self.assertEqual(output.getvalue().count("formal=observed"), 1)
        self.assertIn("extra_seen_anywhere_next_day=0", output.getvalue())

    def test_discovery_comparison_drops_failed_transfers_but_keeps_unknowns(self):
        records = [sample(formal_top3="1", bytes2="1"), sample(ip=B, http1="503"),
                   sample(ip="104.17.1.11", bytes1="unknown"), sample(ip="104.17.1.12", bytes2="0")]
        observations = self.tsv("failed.tsv", supply.OBS_FIELDS, records)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            supply.replay(supply.read_cycles(observations))
        self.assertIn("free_mid=1 outside_three=1 extra_pick=104.17.1.11", output.getvalue())
        self.assertIn("extra_with_verified_full_download=0 discovery_slot_unique_top=0 "
                      "discovery_slot_unique_extra=1", output.getvalue())
        self.assertEqual(ips(self.plans(records, snapshots(1))[0]), [None, None, "104.17.1.11"])

    def test_dec12_isolated_measurement_only_affects_next_decision(self):
        # Dec 12 15:18 VM36 drill, see docs/cfip-paired-path-followup-2026-12-12.zh-CN.md.
        # Simulate the next decision with the 15:23 slots, not a Dec 13 observation.
        ip = "104.17.142.200"
        with SLOTS.open(encoding="utf-8-sig", newline="") as f:
            slots = list(csv.DictReader(f, delimiter="\t"))
        slots.append({**slots[-1], "beijing_day": day(5), "auto3": "104.21.37.100"})
        simulated = self.tsv("simulated.tsv", supply.SLOT_FIELDS, slots)
        args = [OBS, "--slots", simulated, "--drill", DRILL, day(5), "--queue-day"]
        self.assertEqual(self.cli(*args, day(4)), self.cli(OBS, "--slots", SLOTS, "--queue-day", day(4)))
        report = json.loads(self.cli(*args, day(5)))
        self.assertEqual(ips(report), [ip, "162.159.131.3", None])
        self.assertEqual([r.get("verified_probe_days", []) for r in report["queue"]], [[day(4)], [], []])
        self.assertEqual(report["three_verified_days"], [])
        self.assertEqual(report["planned_bytes"], 4 * FULL)
        slots[-1]["auto3"] = ip
        self.tsv("simulated.tsv", supply.SLOT_FIELDS, slots)
        self.assertNotIn(ip, ips(json.loads(self.cli(*args, day(5)))))

    def test_drill_needs_all_legs_and_restoration_and_cannot_double_count(self):
        source = DRILL.read_text(encoding="utf-8")
        later = date.fromisoformat(day(5))
        drill = self.tmp / "drill.txt"
        for old, new in (("http=200", "http=502"), ("20971520", "20971519"),
                         ("peer=104.17.142.200", "peer=104.17.142.201"),
                         ("peer=162.159.237.251", "peer=unknown"), ("3.506", "3.526"),
                         ("ae0701", "000000"), ("1797059907", "1797059900"),
                         ("1797059934", "1797060934"), ("live_pid_unchanged=1", "live_pid_unchanged=0"),
                         ("production_candidate_samples=0", "production_candidate_samples=1"),
                         (source.splitlines()[2] + "\n", ""), (source.splitlines()[-1] + "\n", "")):
            with self.subTest(field=old), self.assertRaises(ValueError):
                drill.write_text(source.replace(old, new, 1), encoding="utf-8")
                supply.add_drill({}, drill, later)
        with self.assertRaises(ValueError):
            supply.add_drill({}, DRILL, date.fromisoformat(day(4)))
        results = supply.read_results(self.tsv("result.tsv", supply.RESULT_FIELDS,
                                               [result(4, "104.17.142.200")]))
        with self.assertRaises(ValueError):
            supply.add_drill(results, DRILL, later)

    def test_dec12_slow_drill_removes_only_failed_retest_at_next_decision(self):
        later = date.fromisoformat(day(5))
        candidate = supply.IPv4Address("104.26.14.168")
        results = {}
        # Without this synthetic Dec 11 pass the Dec 10 seed expires on its own.
        prior = self.synthetic_drill([5] * 6, n=3, ip=str(candidate))
        supply.add_drill(results, prior, date.fromisoformat(day(4)))
        supply.add_drill(results, DRILL, later)
        slots = supply.read_slots(SLOTS)
        # The next date is simulated with the observed post-sync five slots.
        slots[later] = {supply.IPv4Address(ip) for ip in (
            "162.159.237.251", "104.26.1.38", "104.17.129.81", "104.21.37.100", "104.17.131.246")}
        cycles = supply.read_cycles(OBS)
        control = list(supply.shadow_queues(cycles, slots, results))
        self.assertEqual(ips(control[-1]), [DRILL_IP, str(candidate), None])
        self.assertEqual(control[-1]["queue"][1]["verified_probe_days"], [day(3)])
        supply.add_drill(results, SLOW_DRILL, later)
        self.assertEqual(results[later - timedelta(days=1)][candidate], supply.Result(later, False))
        plans = list(supply.shadow_queues(cycles, slots, results))
        self.assertEqual(plans[:-1], control[:-1])
        self.assertIn(str(candidate), ips(plans[-2]))
        self.assertEqual(ips(plans[-1]), [DRILL_IP, "162.159.131.3", None])
        self.assertEqual(plans[-1]["queue"][0]["verified_probe_days"], [day(4)])
        self.assertEqual(plans[-1]["three_verified_days"], [])
        self.assertEqual(plans[-1]["isolated_pending_review"], [])

    def test_dec12_full_queue_only_earns_two_first_days(self):
        cycles, slots = supply.read_cycles(OBS), supply.read_slots(SLOTS)
        later = date.fromisoformat(day(5))
        # Freeze the Dec 12 post-sync slots for a simulated next decision.
        slots[later] = {supply.IPv4Address(ip) for ip in (
            "162.159.237.251", "104.26.1.38", "104.17.129.81", "104.21.37.100", "104.17.131.246")}
        results = {}
        for path in (DRILL, SLOW_DRILL, DISCOVERY_DRILL):
            supply.add_drill(results, path, later)
        plans = list(supply.shadow_queues(cycles, slots, results))
        self.assertEqual(plans[:-1], list(supply.shadow_queues(cycles, slots, {}))[:-1])
        self.assertEqual(ips(plans[-2]), [DRILL_IP, "104.26.14.168", "162.159.131.3"])
        self.assertEqual(ips(plans[-1]), ["162.159.131.3", DRILL_IP, None])
        self.assertEqual([r["verified_probe_days"] for r in plans[-1]["queue"][:2]], [[day(4)]] * 2)
        self.assertEqual(plans[-1]["planned_bytes"], 4 * FULL)
        self.assertEqual(plans[-1]["three_verified_days"], [])
        self.assertEqual(plans[-1]["isolated_pending_review"], [])

    def test_evening_drill_vetoes_earlier_midrange_credit_in_either_order(self):
        with SLOTS.open(encoding="utf-8-sig", newline="") as f:
            slots = list(csv.DictReader(f, delimiter="\t"))
        slots.append({**slots[-1], "beijing_day": day(5), "auto3": "104.21.37.100"})
        simulated = self.tsv("simulated.tsv", supply.SLOT_FIELDS, slots)
        for pair in ((DISCOVERY_DRILL, EVENING_DRILL), (EVENING_DRILL, DISCOVERY_DRILL)):
            args = [OBS, "--slots", simulated]
            for path in (DRILL, SLOW_DRILL, *pair):
                args.extend(["--drill", path, day(5)])
            report = json.loads(self.cli(*args, "--queue-day", day(5)))
            self.assertEqual(ips(report)[0], DRILL_IP)
            self.assertNotIn("162.159.131.3", ips(report))
            self.assertEqual(report["queue"][0]["verified_probe_days"], [day(4)])
            self.assertEqual(report["three_verified_days"], [])
            self.assertEqual(report["isolated_pending_review"], [])

    def test_peak_recheck_replaces_both_unstable_seeds_without_adding_credit(self):
        later = date.fromisoformat(day(5))
        cycles, slots = supply.read_cycles(OBS), supply.read_slots(SLOTS)
        slots[later] = set(slots[date.fromisoformat(day(3))])
        results = {}
        supply.add_drills(results, [(path, later) for path in
                                    (PEAK_DRILL, DRILL, SLOW_DRILL, DISCOVERY_DRILL, EVENING_DRILL)])
        same_day = results[date.fromisoformat(day(4))]
        self.assertEqual(len(same_day), 3)
        self.assertFalse(any(row.passed for row in same_day.values()))
        plan = list(supply.shadow_queues(cycles, slots, results))[-1]
        self.assertEqual(ips(plan), ["172.67.67.80", "104.18.30.89", None])
        self.assertEqual([r["verified_probe_days"] for r in plan["queue"][:2]], [[], []])
        self.assertEqual(plan["planned_bytes"], 4 * FULL)
        self.assertEqual(plan["three_verified_days"], [])
        self.assertEqual(plan["isolated_pending_review"], [])

    def test_indexed_replay_matches_complete_batch_only_when_visible(self):
        with SLOTS.open(encoding="utf-8-sig", newline="") as source:
            slots = list(csv.DictReader(source, delimiter="\t"))
        slots.append({**slots[-1], "beijing_day": day(5), "auto3": "104.21.37.100"})
        simulated = self.tsv("simulated.tsv", supply.SLOT_FIELDS, slots)
        args = [OBS, "--slots", simulated, "--indexed-drills"]
        reports = [json.loads(line) for line in self.cli(*args).splitlines()]
        self.assertTrue(all(r["drill_evidence"] == [] for r in reports[:-1]))
        self.assertEqual(len(reports[-1]["drill_evidence"]), 5)
        self.assertEqual(ips(reports[-1]), ["172.67.67.80", "104.18.30.89", None])
        self.assertEqual(reports[-1]["planned_bytes"], 4 * FULL)
        self.assertTrue(all(not row.get("verified_probe_days") for row in reports[-1]["queue"]))
        overlap = self.tsv("overlap.tsv", supply.RESULT_FIELDS, [result(4)])
        for option in (["--drill", DRILL, day(5)], ["--results", overlap]):
            proc = subprocess.run([sys.executable, "-B", TOOL, *args, *option], capture_output=True)
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(proc.stdout, b"")
            self.assertIn(b"conflicts with an indexed day", proc.stderr)
        next_day = self.tsv("new.tsv", supply.RESULT_FIELDS, [result(5, "172.67.67.80")])
        self.assertEqual(self.cli(*args, "--results", next_day), self.cli(*args))
        slots[4]["auto3"] = DRILL_IP
        self.tsv("simulated.tsv", supply.SLOT_FIELDS, slots)
        proc = subprocess.run([sys.executable, "-B", TOOL, *args], capture_output=True)
        self.assertEqual(proc.returncode, 2)
        self.assertIn(b"historical queue", proc.stderr)
        self.assertEqual(proc.stdout, b"")

    def drill_inventory(self):
        records = list(supply.rows(INDEX, [supply.DRILL_FIELDS]))
        for row in records:
            name = row["filename"]
            text = (INDEX.parent / name).read_text(encoding="utf-8")
            (self.tmp / name).write_bytes(text.replace("\n", "\r\n").encode())
        return records

    def test_indexed_drills_order_independent_but_no_missing_duplicate_or_extra(self):
        records = self.drill_inventory()
        def load(batch):
            return supply.indexed_drills(self.tsv("inventory.tsv", supply.DRILL_FIELDS, batch))
        self.assertEqual(load(records[::-1]), supply.indexed_drills(INDEX))
        for changed in ([], records[:-1], records + records[:1],
                        [*records[:-1], {**records[-1], "daily_count": "4"}],
                        [*records[:-1], {**records[-1], "available_day": day(6)}],
                        [*records[:-1], {**records[-1], "filename": "../" + PEAK_DRILL.name}]):
            with self.assertRaises(ValueError):
                load(changed)
        (self.tmp / PEAK_DRILL.name).unlink()
        for changed in (records, records[:-1]):
            with self.assertRaises(ValueError):
                load(changed)

    def test_tampered_evening_drill_blocks_before_live_ssh(self):
        self.tsv(INDEX.name, supply.DRILL_FIELDS, self.drill_inventory())
        observations = self.tmp / OBS.name
        observations.write_bytes(OBS.read_bytes())
        (self.tmp / PEAK_DRILL.name).write_bytes(DRILL.read_bytes())
        args = ["tool", str(observations), "--slots", str(SLOTS), "--live-cycle"]
        err, out = io.StringIO(), io.StringIO()
        with patch.object(sidecar_cycle, "_read") as read, \
                patch.object(sys, "argv", args), contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit):
                supply.main()
        read.assert_not_called()
        self.assertEqual(out.getvalue(), "")
        self.assertIn("drill digest mismatch", err.getvalue())

    def test_different_candidates_share_one_serial_drill_window(self):
        later = date.fromisoformat(day(5))
        overlap = self.synthetic_drill([5] * 6, ip="104.26.14.168", clock="15:18:25")
        valid = {}
        supply.add_drills(valid, [(SLOW_DRILL, later), (DRILL, later)])
        self.assertEqual(len(valid[date.fromisoformat(day(4))]), 2)
        for paths in ((DRILL, overlap), (overlap, DRILL)):
            batch = [(path, later) for path in paths]
            indexed = [(supply.read_drill(path, later), later, "a" * 64) for path in paths]
            for direct, sealed in ((batch, ()), ([], indexed)):
                results = {}
                with self.assertRaisesRegex(ValueError, "overlapping VM36 drills"):
                    supply.add_drills(results, direct, indexed=sealed)
                self.assertEqual(results, {})

    def test_same_day_drills_must_be_distinct_and_visible_together(self):
        later = date.fromisoformat(day(5))
        for clock, visible in ((None, later), ("15:18:25", later),
                               ("19:00:00", later + timedelta(days=1))):
            path = self.synthetic_drill([5] * 6, clock=clock) if clock else DRILL
            with self.assertRaises(ValueError):
                supply.add_drills({}, [(DRILL, later), (path, visible)])
        other = self.synthetic_drill([5] * 6, clock="19:00:00")
        other.write_text(other.read_text().replace("162.159.237.251", "162.159.237.250"))
        with self.assertRaises(ValueError):
            supply.add_drills({}, [(DRILL, later), (other, later)])
        for seconds, passed in ((5, True), (3, True), (7, False)):
            other = self.synthetic_drill([seconds] * 6, clock="19:00:00")
            results = {}
            supply.add_drills(results, [(DRILL, later), (other, later)])
            self.assertEqual(results[START + timedelta(days=4)],
                             {supply.IPv4Address(DRILL_IP): supply.Result(later, passed)})

    def test_newer_slow_drill_supersedes_late_fast_receipt_in_either_input_order(self):
        ip = "104.26.14.168"
        fast = self.synthetic_drill([5, 5, 3, 3, 5, 5], n=3, ip=ip)
        cycles, slots = supply.read_cycles(OBS), supply.read_slots(SLOTS)
        for n in (5, 6):
            slots[date.fromisoformat(day(n))] = slots[date.fromisoformat(day(4))]

        def replay(drills):
            results = {}
            for path, visible in drills:
                supply.add_drill(results, path, date.fromisoformat(day(visible)))
            return list(supply.shadow_queues(cycles, slots, results))

        control = replay([(fast, 5)])
        self.assertEqual(control[5]["isolated_pending_review"][0]["ip"], ip)
        for visible in (5, 6):
            drills = [(fast, visible), (SLOW_DRILL, 5)]
            reports = replay(drills)
            self.assertEqual(reports, replay(reversed(drills)))
            self.assertEqual(reports[:5], control[:5])
            self.assertTrue(all(not r["isolated_pending_review"] for r in reports))
            self.assertNotIn(ip, ips(reports[visible]))
        self.assertEqual(replay([(fast, 5), (SLOW_DRILL, 6)])[5], control[5])

    def test_active_socket_delta_is_diagnostic_only(self):
        source = DRILL.read_text(encoding="utf-8")
        drill = self.tmp / "delta.txt"
        delta = source.replace("production_socks_1070 peer=unknown local=unknown",
                               "production_socks_1070_delta peer=162.159.237.251:443 local=redacted")
        drill.write_text(delta, encoding="utf-8")
        self.assertEqual(self.drill_result(drill), self.drill_result(DRILL))
        for value in ("unknown", "104.17.142.200:443"):
            drill.write_text(delta.replace("162.159.237.251:443", value, 1), encoding="utf-8")
            with self.assertRaises(ValueError):
                self.drill_result(drill)

    def test_ordinary_socket_corroboration_is_optional_and_diagnostic_only(self):
        suffix = " corroborated_peer=162.159.237.251:443 socket_delta=1"
        path = self.tmp / "corroborated.txt"
        for source in (DRILL, self.synthetic_drill([3, 5, 38.461538, 38.461538, 5, 3])):
            lines = source.read_text(encoding="utf-8").splitlines()
            expected = self.drill_result(source)
            for indices in ((0,), (5,), (0, 5)):
                annotated = [line + suffix if i in indices else line for i, line in enumerate(lines)]
                path.write_text("\n".join(annotated) + "\n", encoding="utf-8")
                self.assertEqual(self.drill_result(path), expected)
        self.assertEqual(expected, supply.Result(date.fromisoformat(day(5)), False))

        source = DRILL.read_text(encoding="utf-8").splitlines()
        legacy = source[0].replace("production_socks_1070 peer=unknown local=unknown",
                                   "production_socks_1070_delta peer=162.159.237.251:443 local=redacted")
        for i, bad in ((0, source[0] + suffix.replace("162.159.237.251", DRILL_IP)),
                       (5, source[5] + suffix.replace(":443", ":80")),
                       (0, source[0] + suffix.replace("delta=1", "delta=0")),
                       (0, source[0] + suffix.split(" socket_delta")[0]),
                       (0, source[0] + " socket_delta=1"), (0, source[0] + suffix * 2),
                       (0, source[0].replace("local=unknown", "local=redacted") + suffix),
                       (0, legacy + suffix), (1, source[1] + suffix), (2, source[2] + suffix)):
            lines = source.copy()
            lines[i] = bad
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            with self.subTest(line=bad), self.assertRaises(ValueError):
                self.drill_result(path)

    def test_drill_recomputes_unrounded_rate_at_midrange_floor(self):
        source = DRILL.read_text(encoding="utf-8")
        drill = self.tmp / "near-floor.txt"
        for elapsed, ok in (("5.714285", True), ("5.714286", False)):
            with self.subTest(elapsed=elapsed):
                drill.write_text(source.replace("5.704845 MiBps=3.506", elapsed + " MiBps=3.500"),
                                 encoding="utf-8")
                results = {}
                supply.add_drill(results, drill, date.fromisoformat(day(5)))
                self.assertEqual(results[date.fromisoformat(day(4))][supply.IPv4Address("104.17.142.200")].passed, ok)

    def synthetic_drill(self, durations, n=4, marked=True, gap=2, offsets=None, clock="15:18:20", ip=DRILL_IP):
        # Only the receipt format and peers come from the fixture. No live measurements.
        source = DRILL.read_text(encoding="utf-8").replace(DRILL_IP, ip).splitlines()
        drill = self.tmp / f"synthetic-{n}.txt"
        base = int(datetime.fromisoformat(f"{day(n)}T{clock}+08:00").timestamp())
        start = base
        lines = []
        for i, seconds in enumerate(durations):
            if offsets is not None:
                start = base + offsets[i]
            rest = source[i].partition(" mode=")[2].partition(" elapsed=")[0]
            elapsed = supply.Decimal(f"{seconds:.6f}")
            rate = supply.Decimal(20) / elapsed
            lines.append(f"sample={start} mode={rest} elapsed={elapsed:.6f} MiBps={rate:.3f} "
                         f"body_sha256={supply.OBJECT_SHA}")
            start += int(seconds) + 1 + gap
        lines.append(source[-1] + (" timing=low_speed_v1" if marked else ""))
        drill.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return drill

    def drill_result(self, drill):
        results = {}
        supply.add_drill(results, drill, date.fromisoformat(day(5)))
        return results[date.fromisoformat(day(4))][supply.IPv4Address(DRILL_IP)]

    def test_video_diagnostics_cannot_count_even_with_valid_download_lines(self):
        path = self.tmp / "video.txt"
        for timing in ("video_only_v1", "video_ranges_v1"):
            path.write_text(DRILL.read_text(encoding="utf-8").rstrip() + f" timing={timing}\n",
                            encoding="utf-8")
            with self.subTest(timing=timing), self.assertRaises(ValueError):
                self.drill_result(path)

    def test_drill_isolated_local_requires_endpoint_or_explicit_redaction(self):
        path = self.tmp / "local.txt"
        for marked in (False, True):
            source = self.synthetic_drill([5] * 6, marked=marked).read_text(encoding="utf-8")
            path.write_text(source.replace("local=redacted", "local=192.0.2.1:65535"), encoding="utf-8")
            self.assertTrue(self.drill_result(path).passed)
            for i in (1, 2, 3, 4):
                for local in ("unknown", "999.1.1.1:1234", "192.0.2.1:0", "192.0.2.1:65536"):
                    lines = source.splitlines()
                    lines[i] = lines[i].replace("redacted", local)
                    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
                    with self.subTest(marked=marked, leg=i, local=local), self.assertRaises(ValueError):
                        self.drill_result(path)

    def test_serial_clock_carries_fractional_seconds_through_windows_and_midnight(self):
        # A single fractional carry fits the recorded second, two here cannot.
        for marked in (False, True):
            self.assertTrue(self.drill_result(self.synthetic_drill(
                [4.9] * 6, marked=marked, offsets=[0, 4, 10, 15, 20, 25])).passed)
            with self.assertRaisesRegex(ValueError, "sequence"):
                self.drill_result(self.synthetic_drill(
                    [4.9] * 6, marked=marked, offsets=[0, 4, 8, 15, 20, 25]))

        # Nominal finish 599.9 s, earliest serial finish 600.328571 s.
        durations = [71.428571, 71.428571, 5, 5, 71.428571, 71.9]
        for clock, first_gap in (("15:18:20", 280), ("23:50:00", 280), ("23:50:01", 279)):
            offsets = [0] + [first_gap + d for d in (0, 75, 130, 177, 248)]
            with self.subTest(clock=clock), self.assertRaisesRegex(ValueError, "window"):
                self.drill_result(self.synthetic_drill(durations, offsets=offsets, clock=clock))

        # Fractional carry into the second control pushes ABBA from 300 to 300.9 s.
        self.assertFalse(self.drill_result(self.synthetic_drill(
            [5, 90, 5, 4.9, 90, 5], offsets=[0, 10, 125, 216, 220, 350])).passed)

    def test_normal_drill_cannot_credit_a_delayed_pair_under_group_budget(self):
        for seconds in (3, 5):
            def load(offsets):
                return self.drill_result(self.synthetic_drill(
                    [5, 5, seconds, seconds, 5, 5], marked=False, offsets=offsets))

            boundary = load([0, 10, 130 - seconds, 140, 255, 265])
            self.assertTrue(boundary.passed if seconds == 5 else boundary.review_minimum is not None)
            for offsets in ([0, 10, 131 - seconds, 140, 255, 265],
                            [0, 10, 130 - seconds, 140, 256, 265]):
                with self.subTest(seconds=seconds, offsets=offsets):
                    self.assertEqual(load(offsets), supply.Result(date.fromisoformat(day(5)), False))

    def test_low_speed_mode_preserves_legacy_and_comparison_windows(self):
        def load(durations, **kwargs):
            return self.drill_result(self.synthetic_drill(durations, **kwargs)).passed

        self.assertTrue(load([71.428571, 71.428571, 5, 5, 71.428571, 71.428571]))
        self.assertTrue(load([38.461538, 38.461538, 5, 5, 38.461538, 38.461538]))
        self.assertFalse(load([71.428571] * 6))  # complete low-speed diagnostic
        self.assertFalse(load([5, 90, 5, 5, 90, 5], gap=30))  # a pair exceeds 120 s
        with self.assertRaises(ValueError):
            load([71.428571] * 6, marked=False)
        with self.assertRaises(ValueError):
            load([90.000001] * 6)
        with self.assertRaises(ValueError):
            load([90] * 6, gap=20)  # group exceeds 600 s
        limits = [5, 90, 5, 5, 60, 5]
        self.assertTrue(load(limits, offsets=[0, 10, 125, 190, 250, 595]))
        self.assertFalse(load(limits, offsets=[0, 10, 126, 190, 250, 595]))
        self.assertFalse(load(limits, offsets=[0, 10, 125, 189, 250, 595]))
        self.assertFalse(load(limits, offsets=[0, 10, 125, 191, 251, 595]))

    def drill_reports(self, drills, seeds, occupied=None):
        slots = snapshots(5)
        for row in slots:
            row["auto"] = "162.159.237.251"
        if occupied is not None:
            slots[occupied]["auto4"] = DRILL_IP
        obs = self.tsv("seeds.tsv", list(seeds[0]) if seeds else supply.OBS_FIELDS, seeds)
        args = [obs, "--slots", self.tsv("slots.tsv", supply.SLOT_FIELDS, slots)]
        for path, visible in drills:
            args.extend(["--drill", path, day(visible)])
        return [json.loads(line) for line in self.cli(*args).splitlines()]

    def test_cli_three_distinct_synthetic_drills_from_empty_history(self):
        seeds = [sample(ip=DRILL_IP), sample(ip=B, formal_top3="1")]
        drills = [(self.synthetic_drill([slow, slow, 5, 5, slow, slow], n=n), n + 1)
                  for n, slow in enumerate((71.428571, 38.461538, 71.428571))]
        self.assertEqual(self.drill_reports(drills, []), self.drill_reports([], []))
        baseline = self.drill_reports([], seeds)
        reports = self.drill_reports(drills, seeds)
        self.assertEqual(reports[0], baseline[0])
        self.assertEqual([r["formal_top3"] for r in reports], [r["formal_top3"] for r in baseline])
        for n, role in enumerate(("discovery", "retest", "retest")):
            row = next(row for row in reports[n]["queue"] if row["ip"] == DRILL_IP)
            self.assertEqual((row["role"], row["verified_probe_days"]), (role, [day(i) for i in range(n)]))
        self.assertEqual([r["three_verified_days"] for r in reports[:4]], [[], [], [], [DRILL_IP]])
        self.assertEqual(reports[3]["planned_bytes"], 0)
        self.assertTrue(all(r["mode"] == "shadow" and not r["isolated_pending_review"] for r in reports))
        late = self.drill_reports([*drills[:2], (drills[2][0], 4)], seeds)
        self.assertEqual(late[:4], self.drill_reports(drills[:2], seeds)[:4])
        self.assertEqual(late[4]["three_verified_days"], [DRILL_IP])

    def test_cli_fast_isolated_pair_is_review_only_on_first_visible_decision(self):
        seeds = [sample(ip=DRILL_IP)]
        # Both sides of the cutoff display 6.500. Only the unrounded minimum counts.
        fast = self.synthetic_drill([5, 5, 3, 3.076923, 5, 5], n=0)
        drills = [(fast, 2)]
        reports = self.drill_reports(drills, seeds)
        self.assertEqual(reports[:2], self.drill_reports([], seeds)[:2])
        self.assertEqual([r["isolated_pending_review"] for r in reports], [[], [], [
            {"ip": DRILL_IP, "probe_day": day(0), "available_day": day(2), "min_MiBps": "6.500000"}
        ], [], []])
        self.assertTrue(all(not r["three_verified_days"] for r in reports))
        self.assertEqual(reports[2]["planned_rounds"], 0)
        for seed_rows, occupied in (([], None), (seeds, 2), (seeds + [sample(2, DRILL_IP, formal_top3="1")], None)):
            self.assertFalse(self.drill_reports(drills, seed_rows, occupied)[2]["isolated_pending_review"])
        near = self.synthetic_drill([5, 5, 3, 3.076924, 5, 5], n=0)
        report = self.drill_reports([(near, 1)], seeds)[1]
        self.assertEqual(report["isolated_pending_review"], [])
        self.assertEqual(report["queue"][0]["verified_probe_days"], [day(0)])
        stale = self.synthetic_drill([5, 5, 3, 3, 5, 5], n=0, offsets=[0, 10, 130, 140, 150, 160])
        self.assertFalse(self.drill_reports([(stale, 1)], seeds)[1]["isolated_pending_review"])

    def test_fast_review_expires_by_measurement_and_cannot_survive_invalidation(self):
        fast = self.synthetic_drill([5, 5, 3, 3, 5, 5], n=0)
        seeds = [sample(ip=DRILL_IP, available_day=day(0))]
        control = self.drill_reports([(fast, 2)], seeds)
        self.assertEqual(len(control[2]["isolated_pending_review"]), 1)
        self.assertFalse(self.drill_reports([(fast, 3)], seeds)[3]["isolated_pending_review"])
        self.assertFalse(self.drill_reports([(fast, 2)], seeds, occupied=1)[2]["isolated_pending_review"])
        for change in (dict(formal_top3="1"), dict(occupied_before_sync="1"),
                       dict(http2="503"), dict(bytes1="1"), dict(min_MiBps="0.52")):
            with self.subTest(change=change):
                later = sample(1, DRILL_IP, available_day=day(2), **change)
                reports = self.drill_reports([(fast, 2)], seeds + [later])
                self.assertEqual(reports[:2], control[:2])
                self.assertFalse(reports[2]["isolated_pending_review"])
        future = sample(1, DRILL_IP, available_day=day(3), http2="503")
        self.assertEqual(self.drill_reports([(fast, 2)], seeds + [future])[:3], control[:3])

    def test_only_latest_visible_matched_drill_can_request_review(self):
        fast = self.synthetic_drill([5, 5, 3, 3, 5, 5], n=0)
        newer = self.synthetic_drill([5, 5, 2, 2, 5, 5], n=1)
        seeds = [sample(ip=DRILL_IP)]
        reports = self.drill_reports([(newer, 2), (fast, 2)], seeds)
        self.assertEqual([row["probe_day"] for row in reports[2]["isolated_pending_review"]], [day(1)])
        mid = self.synthetic_drill([5] * 6, n=1)
        self.assertFalse(self.drill_reports([(fast, 2), (mid, 2)], seeds)[2]["isolated_pending_review"])

    def test_late_older_failure_does_not_hide_a_newer_issued_fast_drill(self):
        seeds = [sample(ip=DRILL_IP)]
        slow = self.synthetic_drill([5, 5, 38.461538, 38.461538, 5, 5], n=0)
        fast = self.synthetic_drill([5, 5, 3, 3, 5, 5], n=1)
        reports = self.drill_reports([(slow, 2), (fast, 2)], seeds)
        self.assertIn(DRILL_IP, ips(reports[1]))
        self.assertEqual([row["probe_day"] for row in reports[2]["isolated_pending_review"]], [day(1)])
        self.assertEqual(reports[2]["planned_rounds"], 0)
        self.assertEqual(reports[2]["three_verified_days"], [])
        early = self.drill_reports([(slow, 1), (fast, 2)], seeds)
        self.assertNotIn(DRILL_IP, ips(early[1]))
        self.assertEqual(early[2]["isolated_pending_review"], [])

    def test_real_five_day_queues_and_budget(self):
        reports = [json.loads(line) for line in self.cli(OBS, "--slots", SLOTS).splitlines()]
        self.assertEqual([r["planned_candidates"] for r in reports], [1, 3, 3, 3, 3])
        self.assertEqual(sum(r["planned_bytes"] for r in reports), 520 * 1024**2)
        appearances = Counter(ip for r in reports for ip in ips(r) if ip)
        self.assertEqual(sorted(appearances.values()), [1, 1, 2, 3, 3, 3])
        self.assertEqual(ips(reports[0]), [None, None, "104.17.153.99"])
        latest = reports[-1]
        self.assertEqual(ips(latest), ["104.17.142.200", "104.26.14.168", "162.159.131.3"])
        self.assertEqual([r["sidecar_day"] for r in latest["queue"]], [day(3), day(2), day(4)])
        self.assertEqual(latest["formal_top3"], {"mode": "observed", "ips": [
            "162.159.138.160", "104.26.1.167", "172.67.199.62"]})
        for n, report in enumerate(reports):
            with self.subTest(day=n):
                self.assertEqual(json.loads(self.cli(OBS, "--slots", SLOTS, "--queue-day", day(n))), report)
                actual = [ip for ip in ips(report) if ip is not None]
                self.assertEqual(len(set(actual)), len(actual))
                self.assertTrue(set(actual).isdisjoint(report["formal_top3"]["ips"]))
                self.assertEqual([r["role"] for r in report["queue"]], ["retest", "retest", "discovery"])
                self.assertEqual((report["candidate_budget"], report["round_budget"], report["byte_budget"]),
                                 (3, 6, 6 * FULL))
                self.assertEqual(report["planned_rounds"], len(actual) * 2)
                self.assertEqual(report["planned_bytes"], report["planned_rounds"] * FULL)
                self.assertEqual(report["three_verified_days"], [])
                for r in report["queue"]:
                    if r["ip"]:
                        self.assertEqual(r["verified_probe_days"], [])
                        self.assertEqual(r["sidecar_transfer"], "unknown")

    @staticmethod
    def cli(*args):
        return subprocess.check_output([sys.executable, "-B", str(TOOL), *map(str, args)], text=True)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)

    def tsv(self, name, fields, records):
        path = self.tmp / name
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields, delimiter="\t")
            writer.writeheader()
            writer.writerows(records)
        return path

    def plans(self, samples, slots, results=()):
        fields = list(samples[0]) if samples else supply.OBS_FIELDS
        observations = self.tsv("observations.tsv", fields, samples)
        occupancy = self.tsv("slots.tsv", supply.SLOT_FIELDS, slots)
        feedback = self.tsv("results.tsv", supply.RESULT_FIELDS, results)
        return list(supply.shadow_queues(supply.read_cycles(observations), supply.read_slots(occupancy),
                                         supply.read_results(feedback)))

    def test_determinism_with_reordered_inputs_and_numeric_tie(self):
        samples = [sample(ip=B), sample(), sample(1, "104.17.1.22")]
        slots = snapshots(4)
        results = [result(0), result(1)]
        reports = self.plans(samples, slots, results)
        self.assertEqual(ips(reports[0])[-1], A)
        self.assertEqual(reports, self.plans(samples[::-1], slots[::-1], results[::-1]))
        self.assertEqual(self.cli(OBS, "--slots", SLOTS), self.cli(OBS, "--slots", SLOTS))

    def test_expiry_uses_measurement_day_and_leaves_slots_vacant(self):
        reports = self.plans([sample()], snapshots(5))
        self.assertEqual([r["planned_candidates"] for r in reports], [1, 1, 1, 0, 0])
        self.assertEqual(ips(reports[2]), [A, None, None])
        self.assertEqual(reports[3]["planned_bytes"], 0)
        reports = self.plans([sample()], snapshots(5), [result(0, available_day=day(3))])
        self.assertEqual(ips(reports[3]), [None] * 3)

    def test_occupancy_excludes_all_five_positions_and_ends_retention(self):
        for slot in supply.SLOT_FIELDS[1:]:
            with self.subTest(slot=slot):
                slots = snapshots(4)
                slots[1][slot] = A
                reports = self.plans([sample(), sample(3)], slots, [result(0)])
                self.assertEqual(ips(reports[0])[-1], A)
                self.assertNotIn(A, ips(reports[1]) + ips(reports[2]))
                self.assertEqual(reports[3]["queue"][2]["verified_probe_days"], [])

    def test_late_cycles_are_atomic_and_cannot_backdate_a_queue(self):
        delayed = [sample(ip=ip, available_day=day(2)) for ip in (A, B)]
        reports = self.plans(delayed, snapshots(4))
        self.assertEqual(reports[:2], self.plans([], snapshots(2)))
        self.assertEqual(ips(reports[2]), [None, None, A])
        self.assertEqual(ips(reports[3]), [None] * 3)
        slots = snapshots(3)
        slots[1]["auto4"] = A
        self.assertNotIn(A, ips(self.plans(delayed, slots)[2]))
        with self.assertRaises(ValueError):
            self.plans([delayed[0], {**delayed[1], "available_day": day(1)}], snapshots(3))

    def test_only_three_distinct_matched_full_probe_days_complete_followup(self):
        # The Sidecar seed is complete, but supplies no VM36 days. B was never measured.
        results = [result(0), result(1), result(2), result(2, ip=B)]
        reports = self.plans([sample()], snapshots(4), results)
        self.assertEqual([r["three_verified_days"] for r in reports], [[], [], [], [A]])
        self.assertEqual(reports[2]["queue"][0]["verified_probe_days"], [day(0), day(1)])
        self.assertNotIn(A, ips(reports[3]))
        with self.assertRaisesRegex(ValueError, "duplicate result"):
            self.plans([sample()], snapshots(2), [result(0), result(0)])
        with self.assertRaisesRegex(ValueError, "decision"):
            self.plans([sample()], snapshots(2), [result(0, available_day=day(0))])

    def test_distinct_days_with_gaps_and_rolling_evidence_expiry(self):
        reports = self.plans([sample()], snapshots(8), [result(0), result(2), result(4)])
        self.assertEqual(reports[5]["three_verified_days"], [A])
        self.assertEqual(reports[6]["three_verified_days"], [])
        self.assertEqual(reports[6]["queue"][0]["verified_probe_days"], [day(2), day(4)])
        self.assertEqual(reports[7]["planned_rounds"], 0)

    def test_discovery_remains_open_without_a_new_cycle(self):
        reports = self.plans([sample(), sample(ip=B)], snapshots(2))
        self.assertEqual(ips(reports[1]), [A, B, None])

    def test_late_result_affects_only_decisions_after_arrival(self):
        samples = [sample(), sample(ip=B)]
        slots = snapshots(4)
        delayed = result(0, available_day=day(2))
        reports = self.plans(samples, slots, [delayed])
        self.assertEqual(reports[:2], self.plans(samples, slots[:2]))
        self.assertEqual(reports[2]["queue"][0]["verified_probe_days"], [day(0)])
        # A slower delivery of the earlier pass cannot undo a newer failure.
        results = [result(0, available_day=day(3)), result(1, status="fail")]
        reports = self.plans(samples, slots, results)
        self.assertNotIn(A, ips(reports[2]) + ips(reports[3]))

    def test_cli_delayed_feedback_changes_retest_priority(self):
        # Synthetic feedback for a real fixture pick. No matching result exists on disk.
        candidate = "104.17.136.112"
        feedback = self.tsv("synthetic-results.tsv", supply.RESULT_FIELDS,
                            [result(1, candidate, available_day=day(3))])
        args = [OBS, "--slots", SLOTS, "--queue-day"]
        self.assertEqual(self.cli(*args, day(2)), self.cli(*args, day(2), "--results", feedback))
        self.assertNotIn(candidate, ips(json.loads(self.cli(*args, day(3)))))
        report = json.loads(self.cli(*args, day(3), "--results", feedback))
        first = report["queue"][0]
        self.assertEqual((first["role"], first["ip"], first["verified_probe_days"]),
                         ("retest", candidate, [day(1)]))
        self.assertEqual(report["planned_bytes"], 6 * FULL)

    def test_off_plan_result_for_a_known_seed_earns_no_credit(self):
        reports = self.plans([sample(), sample(ip=B)], snapshots(2), [result(0, ip=B)])
        self.assertEqual(ips(reports[0]), [None, None, A])
        selected = next(r for r in reports[1]["queue"] if r["ip"] == B)
        self.assertEqual(selected["verified_probe_days"], [])

    def test_negatives_supersede_older_seed_or_pass(self):
        for change in (dict(status="low"), dict(http1="503"), dict(bytes2=str(FULL - 1)),
                       dict(bytes1="unknown"), dict(bytes2=str(FULL + 1)), dict(min_MiBps="3.49"),
                       dict(min_MiBps="6.5")):
            with self.subTest(result=change):
                reports = self.plans([sample()], snapshots(3), [result(0), result(1, **change)])
                self.assertNotIn(A, ips(reports[2]))
        for change in (dict(occupied_before_sync="1"), dict(formal_top3="1"), dict(http2="503"),
                       dict(bytes1=str(FULL - 1)), dict(min_MiBps="3.49"),
                       dict(min_MiBps="6.50", avg_MiBps="6.51")):
            with self.subTest(sample=change):
                reports = self.plans([sample(), sample(1, **change)], snapshots(3), [result(0)])
                self.assertNotIn(A, ips(reports[1]) + ips(reports[2]))
        for minimum in ("3.50", "6.499"):
            reports = self.plans([sample(min_MiBps=minimum, avg_MiBps=minimum)], snapshots(1))
            self.assertEqual(ips(reports[0])[-1], A)

    def test_rank_model_precedes_occupancy_and_byte_filter(self):
        samples = [sample(ip=f"104.17.1.{i}", formal_top3="unknown") for i in range(1, 7)]
        samples[0]["http1"] = "503"
        samples[1]["occupied_before_sync"] = "1"
        samples[2]["bytes1"] = "1"  # formal exporter ranks on HTTP and speed
        report = self.plans(samples, snapshots(1))[0]
        self.assertEqual(report["formal_top3"]["ips"], [s["ip"] for s in samples[1:4]])
        self.assertEqual(ips(report)[-1], samples[4]["ip"])
        for bad in ([sample(formal_top3="unknown"), sample(ip=B)],
                    [{**s, "formal_top3": "1"} for s in samples[1:5]],
                    [sample(formal_top3="1", http1="503")]):
            with self.assertRaises(ValueError):
                self.plans(bad, snapshots(1))

    def test_invalid_inputs_fail_closed(self):
        for bad in ([sample(), sample()], [sample(min_MiBps="NaN")], [sample(occupied_before_sync="?")],
                    [sample(bytes1="-1")], [sample(available_day=day(-1))]):
            with self.assertRaises(ValueError):
                self.plans(bad, snapshots(1))
        slot = snapshots(1)[0]
        for bad in ([slot, slot], [{**slot, "auto4": slot["auto"]}], [{**slot, "auto3": "unknown"}]):
            with self.assertRaises(ValueError):
                self.plans([sample()], bad)
        with self.assertRaises(ValueError):
            self.plans([sample()], snapshots(2), [result(0, path_mode="sidecar_proxy")])
        completed = subprocess.run([sys.executable, "-B", TOOL, OBS, "--slots", SLOTS,
                                    "--queue-day", day(5)], capture_output=True, text=True)
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(completed.stdout, "")
        self.assertIn("missing decision-day five-slot snapshot", completed.stderr)


if __name__ == "__main__":
    unittest.main()
