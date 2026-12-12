import contextlib
import csv
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/replay-midrange-supply.py"
OBS = ROOT / "tests/fixtures/midrange-sidecar-20261208-12.tsv"
# Dec 9 five-slot audit and Dec 10-12 single auto3 transitions documented in
# docs/cfip-stable-reserve-implementation-2026-12-12.zh-CN.md (pre-sync values).
SLOTS = ROOT / "tests/fixtures/midrange-slots-before-sync-20261208-12.tsv"
spec = importlib.util.spec_from_file_location("supply", TOOL)
supply = importlib.util.module_from_spec(spec)
spec.loader.exec_module(supply)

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
