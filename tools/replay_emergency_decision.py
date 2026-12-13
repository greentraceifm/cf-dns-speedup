#!/usr/bin/env python3
"""Offline, single-slot CFIP decision replay. Output is JSONL on stdout.

Run: python tools/replay_emergency_decision.py shadow samples.tsv [--as-of EPOCH]
Or:  python tools/replay_emergency_decision.py SCENARIO.json PAIRS.tsv CYCLES.tsv
Shadow also reads a sibling run-status.tsv if present. A published skipped
or stopped run reports its task_id, status, started_legs and protection reason.
Run status is diagnostic only. Standalone samples retain their original output.
Use an empty TSV with its header for a known empty observation source. The
scenario supplies target (auto[1-4] with optional DNS suffix), policy and an
ordered list of frames. Each frame is an as-of snapshot {epoch, slots}, with
an optional simulated outcome; see tests/test_replay_emergency_decision.py.
Every timestamp is Unix seconds at completion. Inputs must be complete up to
the frame time. Use separate snapshots for late-arriving retrospective data.

PAIRS accepts vm36-paired-probe.sh samples.tsv (isolated path, shadow only)
or independent same-production-path leg records (PAIR_FIELDS below). In that
format each leg must complete the production 20 MiB object. Its connection
IDs refer to the transfer and correlated outbound observation and must be
unique to that connection. A real row expires at the first explicit expiry
or six-hour age limit of either leg. The raw cycles
are independent stability measurements identified by (task_id, candidate_ip).
For the same-path format only, --trust-policy accepts a separately trusted
JSON manifest with source="vm36_production_forwarding", evidence_sha256 (the
exact TSV bytes), path_id and profile_sha256. Supply the manifest from the
trusted production-policy observer. The replay cannot establish its provenance.
The example policy in the tests is experimental. Set degraded_below and
min_gain in MiB/s and min_ratio as a multiplier for each replay.

The only executable dependency is Bash with the repo's usual awk/coreutils.
No apply mode, remote calls, production config, or persistent state.
"""

import argparse
import csv
import hashlib
import io
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from fractions import Fraction
from itertools import groupby
from pathlib import Path


MIB = 1048576
TTL = 21600
REAL_BYTES = 20 * MIB
PAIR_FIELDS = (
    "task_id observed_epoch expires_epoch role candidate_ip peer_ip connection_id "
    "peer_connection_id peer_source path_mode path_id config_fingerprint target "
    "protocol unit expected_bytes bytes elapsed_ms http curl_exit"
).split()
CYCLE_FIELDS = "task_id observed_epoch candidate_ip expected_bytes bytes elapsed_ms http curl_exit".split()
VM36_FIELDS = (
    "task_id sequence path_mode start_epoch expires_epoch requested_candidate proxy_pid socks_port "
    "curl_local outbound_local actual_peer attribution profile_sha256 url expected_bytes http "
    "received_bytes elapsed_s MiBps body_sha256 curl_rc transfer"
).split()
VM36_PATHS = ("production_socks_1070", "candidate_isolated_xray", "candidate_isolated_xray", "production_socks_1070")
RUN_STATUS_HEADER = "task_id\tstatus\tstarted_legs\treason"
BASELINE_STOPS = {"production_baseline_invalid", "production_baseline_busy"}
PREFLIGHT_STOPS = {"production_counters_unreadable", "baseline_busy_or_unreadable", "production_opens_during_preflight"}
RUNNING_STOPS = {"production_busy_or_unreadable_before_leg", "production_busy_or_unreadable_during_candidate",
                 "ambiguous_socket_table", "socket_changed", "concurrent_or_unobserved_tcp"}
CONTEXT = ("path_id", "config_fingerprint", "target", "protocol", "unit", "expected_bytes")
OBS_HEADER = "observed_at ip previous_latency_ms previous_speed_mbps min_speed_mbps avg_speed_mbps ok_rounds".split()
REAL_HEADER = (
    "observed_at section remarks address port bytes total_s speed_bps speed_MBps http status resolved_ip "
    "path_mode peer_source peer_ip connection_id peer_connection_id path_id config_fingerprint "
    "expected_bytes curl_exit expires_epoch task_id"
).split()


def uint(value):
    text = str(value)
    if not re.fullmatch(r"0|[1-9][0-9]{0,15}", text):
        raise ValueError(f"invalid unsigned integer {text!r}")
    return int(text)


def address(text):
    return str(ipaddress.IPv4Address(text))


def table(path, fields, *, allow_vm36=False, data=None):
    with io.StringIO((data if data is not None else path.read_bytes()).decode("utf-8-sig"), newline="") as stream:
        rows = csv.DictReader(stream, delimiter="\t")
        native = allow_vm36 and set(VM36_FIELDS) <= set(rows.fieldnames or [])
        if native:
            fields = VM36_FIELDS
        if not rows.fieldnames or len(set(rows.fieldnames)) != len(rows.fieldnames) or not set(fields) <= set(rows.fieldnames):
            raise ValueError(f"{path}: missing or repeated TSV columns; expected {' '.join(fields)}")
        records = []
        for row in rows:
            if None in row or any(value is None or any(ch in value for ch in "\r\n\t") for value in row.values()):
                raise ValueError(f"{path}:{rows.line_num}: malformed TSV")
            if not row["task_id"] or uint(row["start_epoch" if native else "observed_epoch"]) == 0:
                raise ValueError(f"{path}:{rows.line_num}: missing task or time")
            address(row["requested_candidate" if native else "candidate_ip"])
            records.append({key: row[key] for key in fields})
        return records


def rate(row):
    size, expected, ms = (uint(row[key]) for key in ("bytes", "expected_bytes", "elapsed_ms"))
    if row["http"] != "200" or row["curl_exit"] != "0" or not size or size != expected or not ms:
        return Fraction(0)
    return Fraction(size * 1000, ms * MIB)


def as_decimal(value):
    # Production consumers parse fixed-point text. Truncate toward zero so a
    # value just below a gate cannot round up across it.
    scaled = int(value * 1_000_000)
    return f"{scaled // 1_000_000}.{scaled % 1_000_000:06d}"


def stamp(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def visible_tasks(rows, now, key):
    groups = defaultdict(list)
    for row in rows:
        if int(row["observed_epoch"]) <= now and row not in groups[key(row)]:
            groups[key(row)].append(row)
    return groups


def shadow_reason(legs, now, window):
    if any(now > uint(r["expires_epoch"]) for r in legs):
        return "expired"
    seq = [uint(r["sequence"]) for r in legs]
    if len(seq) != len(set(seq)):
        return "conflicting_task_sequence"
    if seq != [1, 2, 3, 4]:
        return "incomplete_task"
    if tuple(r["path_mode"] for r in legs) != VM36_PATHS:
        return "unexpected_path_sequence"
    if any(uint(a["expires_epoch"]) - TTL > uint(b["start_epoch"]) for a, b in zip(legs, legs[1:])):
        return "overlapping_or_reordered_legs"
    if max(uint(r["expires_epoch"]) - TTL for r in legs) - min(uint(r["start_epoch"]) for r in legs) > window:
        return "outside_pair_window"
    if any(len({r[k] for r in legs}) != 1 for k in ("profile_sha256", "url", "requested_candidate", "body_sha256")):
        return "different_profile_or_object"
    if not all(re.fullmatch("[0-9a-f]{64}", legs[0][k]) for k in ("body_sha256", "profile_sha256")):
        return "unverified_profile_or_body"
    if (legs[0]["proxy_pid"] != legs[3]["proxy_pid"] or legs[1]["proxy_pid"] != legs[2]["proxy_pid"]
            or legs[0]["proxy_pid"] == legs[1]["proxy_pid"]):
        return "proxy_owner_mismatch"
    for r in legs:
        if (r["transfer"] != "complete" or r["curl_rc"] != "0" or r["http"] != "206"
                or uint(r["expected_bytes"]) != 8 * MIB or uint(r["received_bytes"]) != 8 * MIB
                or Fraction(r["elapsed_s"]) <= 0):
            return "incomplete_range_transfer"
        if r["attribution"] != "socket_verified":
            return "unknown_attribution"
        if not re.fullmatch(r"127\.0\.0\.1:[1-9][0-9]{0,4}", r["curl_local"]) or r["outbound_local"] == "unknown":
            return "unknown_connection"
        peer, _, port = r["actual_peer"].rpartition(":")
        try:
            if not (address(peer) == peer and 0 < uint(port) <= 65535):
                return "unknown_peer"
        except ValueError:
            return "unknown_peer"
        isolated = r["path_mode"] == "candidate_isolated_xray"
        if uint(r["proxy_pid"]) == 0 or r["socks_port"] != ("19080" if isolated else "1070"):
            return "proxy_owner_mismatch"
        if (peer == r["requested_candidate"]) != isolated:
            return "peer_mismatch"
    if legs[0]["actual_peer"] != legs[3]["actual_peer"]:
        return "incumbent_peer_changed"
    return "isolated_candidate_shadow_only"


def shadow_counts(rows, now, window):
    """Read the probe's native ABBA evidence without crediting the isolated IP."""
    tasks = defaultdict(list)
    for row in rows:
        # Producer records expiry at transfer completion + 21600, start at
        # transfer launch. A decision before completion cannot see this leg.
        end = uint(row["expires_epoch"]) - TTL
        if end < uint(row["start_epoch"]):
            raise ValueError("inconsistent VM36 observation timestamps")
        if end <= now and row not in tasks[row["task_id"]]:
            tasks[row["task_id"]].append(row)
    counts = dict(eligible=0, tasks=len(tasks), complete=0, decisions=[])
    if not tasks:
        counts["reason"] = "no_visible_task"
    for task, legs in sorted(tasks.items()):
        legs = sorted(legs, key=lambda row: uint(row["sequence"]))
        try:
            reason = shadow_reason(legs, now, window)
        except (ValueError, ZeroDivisionError):
            reason = "invalid_measurement"
        decision = dict(task_id=task, eligible=0, reason=reason)
        if reason == "isolated_candidate_shadow_only":
            counts["complete"] += 1
            speeds = [Fraction(uint(r["received_bytes"]), MIB) / Fraction(r["elapsed_s"]) for r in legs]
            decision.update(incumbent_min_mib_s=as_decimal(min(speeds[0], speeds[3])),
                            isolated_min_mib_s=as_decimal(min(speeds[1:3])))
        counts["decisions"].append(decision)
    return counts


def shadow_report(samples, now):
    rows = table(samples, VM36_FIELDS, allow_vm36=True)
    counts = shadow_counts(rows, now, Policy.pair_window)
    rejected = dict(eligible=0, tasks=0, complete=0, decisions=[], reason="invalid_run_status")
    try:
        text = samples.with_name("run-status.tsv").read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return counts
    except (OSError, UnicodeError):
        return rejected

    # The producer publishes exactly one newline-terminated record per directory.
    lines = text.split("\n")
    if len(lines) != 3 or lines[0] != RUN_STATUS_HEADER or lines[2] or len(lines[1].split("\t")) != 4:
        return rejected
    task, status, started, reason = lines[1].split("\t")
    match = re.fullmatch(r"cfip-peer-pair\.([0-9]{8}T[0-9]{6}Z)\.[A-Za-z0-9]{8}", task)
    if not match or started not in ("0", "1", "2", "3", "4"):
        return rejected
    try:
        task_start = datetime.strptime(match[1], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return rejected
    n = int(started)
    if not ((status == "finished" and n == 4 and reason == "none")
            or (status == "skipped" and n == 0 and reason in BASELINE_STOPS | PREFLIGHT_STOPS)
            or (status == "stopped" and n > 0 and reason in PREFLIGHT_STOPS | RUNNING_STOPS)):
        return rejected
    directory = samples.parent.resolve().name
    if (directory.startswith("cfip-peer-pair.") and directory != task) or any(r["task_id"] != task for r in rows):
        return {**rejected, "reason": "run_status_task_mismatch"}
    if (len(rows) != n or any(r["sequence"] != str(i) or r["path_mode"] != VM36_PATHS[i - 1]
                              for i, r in enumerate(rows, 1))):
        return {**rejected, "reason": "run_status_sample_mismatch"}
    # A published summary must not reveal later legs in an earlier replay frame.
    if now < int(task_start.timestamp()) or any(uint(r["expires_epoch"]) - TTL > now for r in rows):
        return counts
    counts.update(task_id=task, status=status, started_legs=n)
    if status != "finished":
        counts.update(tasks=1, complete=0, reason=reason,
                      decisions=[dict(task_id=task, eligible=0, reason=reason)])
    return counts


def champion_history(rows, now):
    """Reduce raw cycles conservatively to independent consecutive Beijing days."""
    by_ip = defaultdict(lambda: defaultdict(list))
    for (ip, _), versions in visible_tasks(rows, now, lambda r: (r["candidate_ip"], r["task_id"])).items():
        for row in versions:
            epoch = int(row["observed_epoch"])
            speed = rate(row) if len(versions) == 1 else Fraction(0)
            by_ip[ip][(epoch + 8 * 3600) // 86400].append((epoch, speed))
    observations = []
    for ip, days in by_ip.items():
        day = max(days)
        while day in days:
            measurements = days[day]
            epoch = max(t for t, _ in measurements)
            speed = min(s for _, s in measurements)
            observations.append((stamp(epoch), ip, 0, 0, as_decimal(speed), as_decimal(speed), int(speed > 0)))
            day -= 1
    return sorted(observations)


@dataclass(frozen=True)
class Pair:
    task: str
    epoch: int
    current: str
    candidate: str
    context: tuple
    current_rate: Fraction
    candidate_rate: Fraction
    valid: bool
    started: Fraction


def evidence_id(text):
    return (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:@/-]*", text) is not None
            and text.lower() not in {"unknown", "none", "null", "unavailable"})


def attributed(row):
    return (
        row["path_mode"] == "production_passwall"
        and row["peer_source"] == "outbound_connection"
        and row["peer_ip"] == row["candidate_ip"]
        and row["connection_id"] == row["peer_connection_id"]
        and all(evidence_id(row[k]) for k in ("task_id", "connection_id", "path_id"))
        and row["curl_exit"] == "0"
        and row["unit"] == "MiB/s"
        and all(row[k] and row[k].lower() not in {"unknown", "none", "-"} for k in CONTEXT)
        and re.fullmatch(r"[0-9a-f]{64}", row["config_fingerprint"]) is not None
    )


def paired_history(rows, now, window):
    pairs, real = [], []
    tasks = visible_tasks(rows, now, lambda r: r["task_id"])
    owners = defaultdict(set)
    simultaneous = defaultdict(set)
    for task, legs in tasks.items():
        for leg in legs:
            owners[leg["connection_id"]].add(task)
            if leg["role"] == "candidate":
                simultaneous[leg["candidate_ip"], leg["observed_epoch"]].add(task)
    for task, legs in tasks.items():
        epoch = max(int(r["observed_epoch"]) for r in legs)
        expires = min(min(uint(r["expires_epoch"]), int(r["observed_epoch"]) + TTL) for r in legs)
        controls = [r for r in legs if r["role"] == "incumbent"]
        candidates = [r for r in legs if r["role"] == "candidate"]
        if any(r["role"] not in {"incumbent", "candidate"} for r in legs):
            raise ValueError(f"unknown role in task {task}")
        control = controls[0] if controls else None
        for candidate in candidates:
            ip = candidate["candidate_ip"]
            end = int(candidate["observed_epoch"])
            context = tuple(candidate[k] for k in CONTEXT)
            start = min(Fraction(int(r["observed_epoch"])) - Fraction(uint(r["elapsed_ms"]), 1000) for r in legs)
            comparable = bool(
                len(legs) == 2 and len(controls) == len(candidates) == 1
                and all(attributed(r) for r in legs)
                and all(owners[r["connection_id"]] == {task} for r in legs)
                and tuple(control[k] for k in CONTEXT) == context
                and uint(candidate["expected_bytes"]) == REAL_BYTES
                and control["candidate_ip"] != ip and control["connection_id"] != candidate["connection_id"]
                and len(simultaneous[ip, candidate["observed_epoch"]]) == 1
                and epoch - start <= window
            )
            old_rate = rate(control) if control else Fraction(0)
            new_rate = rate(candidate)
            valid = bool(comparable and epoch <= now <= expires and old_rate and new_rate)
            pairs.append(Pair(task, epoch, control["candidate_ip"] if control else "", ip,
                              context, old_rate, new_rate, valid, start))
            # Keep explicit failures. The real consumer sees latest failures and
            # same-second conflicts, even when an older successful row exists.
            real_rate = new_rate if valid else Fraction(0)
            real.append((stamp(end), "offline", "paired", ip, 443, candidate["bytes"],
                         as_decimal(Fraction(uint(candidate["elapsed_ms"]), 1000)),
                         int(real_rate * MIB), as_decimal(real_rate), candidate["http"],
                         "ok" if valid else "degraded", ip, candidate["path_mode"], candidate["peer_source"],
                         candidate["peer_ip"], candidate["connection_id"], candidate["peer_connection_id"],
                         candidate["path_id"], candidate["config_fingerprint"], candidate["expected_bytes"],
                         candidate["curl_exit"], expires, task))
        # A newer unpaired incumbent measurement must interrupt any earlier streak.
        if controls and not candidates:
            pairs.append(Pair(task, epoch, control["candidate_ip"], "", (), 0, 0, False, epoch))
    return pairs, sorted(real)


def slot_names(target):
    match = re.fullmatch(r"auto[1-4]?((?:\.[a-zA-Z0-9-]+)*)", target)
    if not match:
        raise ValueError("target must name one of the five auto slots")
    return ["auto" + suffix + match[1] for suffix in ("", "1", "2", "3", "4")]


def known_slots(slots, names):
    if not isinstance(slots, dict) or slots.keys() != set(names):
        return False
    try:
        return all(isinstance(ip, str) and address(ip) == ip for ip in slots.values()) and len(set(slots.values())) == 5
    except ValueError:
        return False


def stable_gate(cycles, real, slots, target, now, *, trusted_profile=None, screen_floor=6.5):
    bridge = Path(__file__).with_name("replay-stable-gate.sh").resolve()
    bash = shutil.which("bash")
    if os.name == "nt":
        git_bash = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe"
        if git_bash.exists():
            bash = str(git_bash)
    if not bash:
        raise ValueError("Bash is required for the existing champion and stable consumers")
    with tempfile.TemporaryDirectory() as work:
        for name, header, rows in (("observations", OBS_HEADER, cycles), ("real", REAL_HEADER, real),
                                   ("slots", ("name", "ip"), sorted(slots.items()))):
            with open(Path(work) / name, "w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
                writer.writerow(header)
                writer.writerows(rows)
        # Never inherit caller's *_FILE or CFST_* overrides into the shell.
        env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "TEMP", "TMP") if k in os.environ}
        path_id, profile_sha256 = trusted_profile or ("", "")
        proc = subprocess.run([bash, bridge.as_posix(), "observations", "real", "slots", target, str(now),
                               path_id, profile_sha256, str(screen_floor)],
                              cwd=work, env=env, capture_output=True, encoding="utf-8", errors="replace")
        if proc.returncode:
            raise ValueError(f"stable replay failed: {proc.stderr.strip()}")
    summary, *rows = proc.stdout.splitlines()
    counts = dict(field.split("=", 1) for field in summary.split(";"))
    ips = [line.split("\t")[0] for line in rows]
    if counts["occupancy_known"] != "1" or int(counts["final"]) != len(ips):
        raise ValueError("stable replay returned an incomplete gate")
    return ips, {key: int(val) for key, val in counts.items()}


@dataclass(frozen=True)
class Policy:
    degraded_below: Fraction
    min_gain: Fraction
    min_ratio: Fraction
    min_span: int = 300
    max_gap: int = 1800
    pair_window: int = 120
    cooldown: int = 7200
    include_midrange: int = 0

    @classmethod
    def load(cls, values):
        p = cls(**{k: Fraction(str(v)) if k in {"degraded_below", "min_gain", "min_ratio"} else uint(v)
                   for k, v in values.items()})
        if not (0 < p.degraded_below <= 2 and p.min_gain > 0 and p.min_ratio > 1
                and 0 < p.pair_window <= p.min_span <= p.max_gap <= TTL and p.cooldown > 0
                and p.include_midrange in (0, 1)):
            raise ValueError("invalid offline policy")
        return p


def sustained(pairs, current, free_target, now, policy, used, since):
    """Latest consecutive tasks for each candidate, with no cherry-picking."""
    eligible = []
    for ip in sorted({p.candidate for p in pairs if p.candidate and free_target(p.candidate)}):
        related = sorted((p for p in pairs if p.candidate == ip or
                          (not p.candidate and p.current == current)), key=lambda p: p.epoch)
        windows = [list(g) for _, g in groupby(related, key=lambda p: p.epoch)]
        if len(windows) < 2 or any(len(w) != 1 for w in windows[-2:]):
            continue
        a, b = (w[0] for w in windows[-2:])
        if (not all(p.valid and p.current == current and p.started >= since and p.task not in used for p in (a, b))
                or a.context != b.context or not policy.min_span <= b.epoch - a.epoch <= policy.max_gap
                or b.started <= a.epoch or now - b.epoch > policy.max_gap):
            continue
        eligible.append((ip, a, b))
    return eligible


def simulate(slots, target, desired, outcome):
    """Replay observations around a hypothetical write and compare-before-restore."""
    if outcome is None:
        return "plan_only"
    after = {**slots, target: desired}
    if outcome.get("before") != slots:
        return "prewrite_conflict"
    observed = outcome.get("after")
    if outcome.get("api_success") is not True:
        return "write_failed" if observed == slots else "write_unconfirmed"
    if observed != after:
        return "write_unconfirmed"
    if outcome.get("health_ok") is True:
        return "verified"
    if outcome.get("before_rollback") != after:
        return "rollback_conflict"
    if outcome.get("rollback_success") is not True or outcome.get("after_rollback") != slots:
        return "rollback_unconfirmed"
    return "rolled_back"


def replay(scenario, rows, cycles, *, trusted_profile=None, available=None):
    policy = Policy.load(scenario["policy"])
    target = scenario["target"]
    names = slot_names(target)
    used = set()
    active = None
    blocked = None
    cooldown_until = since = previous = 0
    native = [r for r in rows if "requested_candidate" in r]
    rows = [r for r in rows if "requested_candidate" not in r]
    for frame in scenario["frames"]:
        now, slots = uint(frame["epoch"]), frame["slots"]
        if now <= previous:
            raise ValueError("frames must advance in time")
        previous = now
        result = dict(epoch=now, name=target, current_ip=None, desired_ip=None,
                      action="hold", reason="", final=None, eligible=0, tasks=[], result="no_change",
                      emergency_active=active is not None, cooldown_until=cooldown_until)
        if native:
            result["paired_shadow"] = shadow_counts(native, now, policy.pair_window)
        if not known_slots(slots, names):
            if "outcome" in frame:
                raise ValueError("simulated outcome supplied without a complete snapshot")
            result["reason"] = "unknown_occupancy"
            yield result
            continue
        current = slots[target]
        result.update(current_ip=current, desired_ip=current)
        visible = [r for r in rows if int(r["observed_epoch"]) <= now]
        # Reject the visible batch on a trust mismatch; dropping just a bad
        # row could resurrect an older pass. Future rows cannot veto this frame.
        untrusted = any((r["path_id"], r["config_fingerprint"]) != trusted_profile for r in visible)
        pairs, real = paired_history([] if untrusted else visible, now, policy.pair_window)
        high, counts = stable_gate(champion_history(cycles, now), real, slots, target, now,
                                   trusted_profile=trusted_profile)
        if available is not None:
            high = [ip for ip in high if ip in available]
        result.update(final=len(high), high=high, gate=counts)
        options = sustained(pairs, current, lambda ip: ip not in slots.values()
                            and (available is None or ip in available), now, policy, used, since)
        if blocked or (active and active[1] != current):
            blocked = blocked or "active_slot_changed"
            result["reason"] = blocked
        elif now < cooldown_until:
            result.update(reason="cooldown", cooldown_until=cooldown_until)
        elif high and not active:
            result["reason"] = "high_grade_available"
        else:
            choices = []
            for ip, a, b in options:
                if active:
                    good = (ip in high or ip == active[0]) and all(
                        p.candidate_rate >= Fraction("6.5") and p.candidate_rate > p.current_rate for p in (a, b))
                else:
                    good = all(p.current_rate < policy.degraded_below and 2 <= p.candidate_rate
                               and (policy.include_midrange or p.candidate_rate < Fraction("3.5"))
                               and p.candidate_rate - p.current_rate >= policy.min_gain
                               and p.candidate_rate >= p.current_rate * policy.min_ratio for p in (a, b))
                    # The control may also have been probed against another
                    # challenger between or after these two tasks.
                    if any(not p.valid or p.current_rate >= policy.degraded_below
                           for p in pairs if p.current == current and p.epoch >= a.epoch):
                        good = False
                if good:
                    choices.append((-min(a.candidate_rate, b.candidate_rate), ip, a.task, b.task))
            if choices:
                _, ip, first, last = min(choices)
                why = ("original_recovered" if ip == active[0] else "high_grade_recovered") if active else "sustained_improvement"
                result.update(action="plan_exit" if active else "plan_enter", desired_ip=ip,
                              tasks=[first, last], reason=why)
            else:
                result["reason"] = "await_recovery" if active else "insufficient_comparable_evidence"
                if untrusted:
                    result["reason"] = "untrusted_production_evidence"
                elif not active and not rows and native:
                    result["reason"] = "shadow_only"
        if result["action"] != "hold":
            result["eligible"] = 1
            used.update(result["tasks"])
            status = simulate(slots, target, result["desired_ip"], frame.get("outcome"))
            result["result"] = status
            if status == "verified":
                since = now
                if active:
                    active = None
                    cooldown_until = now + policy.cooldown
                else:
                    active = (current, result["desired_ip"])
            elif status == "rolled_back":
                since, cooldown_until = now, now + policy.cooldown
            elif status in {"write_unconfirmed", "rollback_conflict", "rollback_unconfirmed"}:
                blocked = status
        elif "outcome" in frame:
            raise ValueError("simulated outcome supplied for a frame without a plan")
        result.update(emergency_active=active is not None, cooldown_until=cooldown_until)
        yield result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    if sys.argv[1:2] == ["shadow"]:
        parser.add_argument("samples", type=Path)
        parser.add_argument("--as-of", type=uint, default=int(time.time()))
        args = parser.parse_args(sys.argv[2:])
        try:
            print(json.dumps(shadow_report(args.samples, args.as_of), sort_keys=True))
        except (OSError, ValueError, KeyError, OverflowError) as exc:
            parser.exit(2, f"shadow replay: {exc}\n")
        return
    for arg in ("scenario", "pairs", "cycles"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--trust-policy", type=Path, help="independent approved production evidence manifest")
    args = parser.parse_args()
    try:
        scenario = json.loads(args.scenario.read_text(encoding="utf-8-sig"))
        data = args.pairs.read_bytes()
        rows = table(args.pairs, PAIR_FIELDS, allow_vm36=True, data=data)
        profile = None
        if args.trust_policy is not None:
            trust = json.loads(args.trust_policy.read_text(encoding="utf-8-sig"))
            if (trust["source"] != "vm36_production_forwarding" or not trust["path_id"]
                    or not re.fullmatch("[0-9a-f]{64}", trust["profile_sha256"])
                    or trust["evidence_sha256"] != hashlib.sha256(data).hexdigest()):
                raise ValueError("production policy evidence manifest mismatch")
            profile = (trust["path_id"], trust["profile_sha256"])
        for report in replay(scenario, rows, table(args.cycles, CYCLE_FIELDS), trusted_profile=profile):
            print(json.dumps(report, sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        parser.exit(2, f"replay: {exc}\n")


if __name__ == "__main__":
    main()
