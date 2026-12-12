"""CFIP V2 offline inventory, budget and decision replay. No network or apply mode."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import re
import runpy
import sys

import replay_emergency_decision as replay

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sidecar"))
import cfip_inventory as inventory

LOCAL = timezone(timedelta(hours=8))
DAY = 86400
LIMIT = 1024 * replay.MIB
BODY = "ae07013a948fc3b2bbe699e25522e6d6e20e0bc298fceb051a755f3a860b32f3"
OBJECT = "https://greentrace-speedtest.pages.dev/20mb.bin"
V2 = dict(degraded_below="1", min_gain="1", min_ratio="3", include_midrange=1)


def verify_connections(rows, trust):
    # Replay the exact verifier exercised by the native and full-system
    # fixtures. Only sanitized, bounded observation windows belong here.
    lab = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tests/test-xray-client-route.py"))
    windows = trust.get("connections", {})
    lanes = trust.get("lanes", {})
    if set(lanes) != {"incumbent", "candidate"}:
        raise ValueError("missing fixed lanes")
    if any(len({lane[key] for lane in lanes.values()}) != 2 for key in ("port", "inbound", "outbound", "dialer")):
        raise ValueError("shared measurement lane")
    sessions = set()
    if len(rows) != len(windows):
        raise ValueError("incomplete observer windows")
    for row in rows:
        conn = row["connection_id"]
        window = windows.get(conn)
        if not window or not replay.attributed(row):
            raise ValueError("missing connection attribution")
        generation = window["generation"]
        if (not replay.evidence_id(generation) or generation != window["generation_after"]
                or window["observed_epoch"] != replay.uint(row["observed_epoch"])
                or window["task_id"] != row["task_id"] or window["role"] != row["role"]):
            raise ValueError("observer window mismatch")
        config = lanes[row["role"]]
        lane = lab["FixedLane"](("127.0.0.1", replay.uint(config["port"])),
                                config["inbound"], config["outbound"], config["dialer"])
        caller = ("127.0.0.1", replay.uint(window["caller_port"]))
        sockets = {(tuple(local), tuple(remote)) for local, remote in window["established"]}
        try:
            proof = lab["fixed_peer_evidence"](
                lane, (caller, lane.listener), ("greentrace-speedtest.pages.dev", 443),
                (row["candidate_ip"], 443), window["access"], window["info"], sockets)
        except lab["EvidenceError"]:
            raise ValueError("native peer evidence rejected") from None
        key = generation, proof.session
        if key in sessions or "%s:%d" % proof.dial[0] != row["outbound_local"]:
            raise ValueError("ambiguous or mismatched observer session")
        sessions.add(key)


def load_evidence(pairs, cycles, policy, now):
    """Require a separately supplied binding for both inputs, never a self-reported pass."""
    trust = json.loads(inventory.bounded(policy))
    data = inventory.bounded(pairs)
    history = inventory.bounded(cycles)
    profile = trust["path_id"], trust["profile_sha256"]
    if (trust["source"] != "vm36_production_forwarding" or not replay.evidence_id(profile[0])
            or not re.fullmatch("[0-9a-f]{64}", profile[1])
            or inventory.digest(data) != trust["evidence_sha256"]
            or inventory.digest(history) != trust["cycles_sha256"]):
        raise ValueError("untrusted production evidence")
    rows = replay.table(pairs, replay.PAIR_FIELDS + ["body_sha256", "peer_port", "outbound_local"], data=data)
    seen = set()
    endpoints = defaultdict(list)
    verify_after = []
    for row in rows:
        key = row["task_id"], row["role"]
        if (key in seen or replay.uint(row["observed_epoch"]) > now
                or (row["path_id"], row["config_fingerprint"]) != profile):
            raise ValueError("conflicting production evidence")
        seen.add(key)
        if row["curl_exit"] == "0":
            verify_after.append(row.copy())
        host, _, port = row["outbound_local"].rpartition(":")
        end_ms = replay.uint(row["observed_epoch"]) * 1000
        start_ms = end_ms - replay.uint(row["elapsed_ms"])
        endpoints[row["outbound_local"], row["peer_ip"], row["peer_port"]].append((start_ms, end_ms))
        if (row["target"] != OBJECT or row["body_sha256"] != BODY or row["protocol"] != "https/http1.1"
                or row["peer_port"] != "443" or not host or replay.address(host) != host
                or not 1 <= replay.uint(port) <= 65535):
            # Keep a negative sample in sequence; never revive a prior win by filtering it.
            row["curl_exit"] = "1"
    for spans in endpoints.values():
        spans.sort()
        if any(start <= previous_end for (_, previous_end), (start, _) in zip(spans, spans[1:])):
            raise ValueError("ambiguous outbound connection")
    verify_connections(verify_after, trust)
    measurements = replay.table(cycles, replay.CYCLE_FIELDS, data=history)
    if any(replay.uint(r["observed_epoch"]) > now or replay.uint(r["expected_bytes"]) != replay.REAL_BYTES
           for r in measurements):
        raise ValueError("invalid stability measurement")
    return rows, measurements, profile


def pool(cycles, slots, now, high=()):
    if not replay.known_slots(slots, replay.slot_names("auto")):
        raise ValueError("unknown or duplicate occupancy")
    histories = defaultdict(list)
    seen = set()
    total = 0
    reasons = Counter()
    last = None
    for raw in sorted(cycles, key=lambda item: item["started"]):
        cycle = inventory.verify(raw, now)
        if cycle["cycle"] in seen or (last and last["completed"] >= cycle["started"]):
            raise ValueError("overlapping or repeated cycle")
        last = cycle
        seen.add(cycle["cycle"])
        for row in cycle["rows"]:
            total += sum(int(row[f"bytes{i}"]) for i in (1, 2))
            reasons[row["reason"]] += 1
            if now - row["epoch"] <= 5 * DAY:
                histories[row["candidate_ip"]].append(row)
            else:
                reasons["expired_rows"] += 1
    latest = {r["candidate_ip"] for r in last["rows"]} if last else set()
    ranked = []
    rejected = {}
    for ip, history in histories.items():
        current = history[-1]
        age = now - current["epoch"]
        if ip in slots.values():
            rejected[ip] = "occupied"
        elif current["reason"] != "observed":
            rejected[ip] = current["reason"]
        elif age > 2 * DAY:
            rejected[ip] = "retest_expired"
        else:
            passed = [r for r in history if r["reason"] == "observed"]
            rates = [Decimal(r[f"round{i}_MBps"]) for r in passed for i in (1, 2)]
            floor = min(rates)
            kind = "reserve" if floor >= Decimal("3.5") else "emergency"
            if ip in high and ip in latest and age <= replay.TTL and floor >= Decimal("6.5"):
                kind = "hot"
            ranked.append(dict(ip=ip, tier=inventory.grade(floor), kind=kind,
                               success=len(passed) / len(history), minimum=float(floor),
                               average=float(sum(rates) / len(rates)), age_s=age,
                               days=len({datetime.fromtimestamp(r["epoch"], LOCAL).date() for r in passed})))
    fresh = {r["ip"] for r in ranked if r["ip"] in latest and r["age_s"] <= replay.TTL}
    ranked.sort(key=lambda r: (r["kind"] != "hot", r["ip"] not in fresh, -r["success"], -r["minimum"],
                               -r["average"], r["age_s"], r["ip"]))
    for r in ranked[25:]:
        rejected[r["ip"]] = "capacity"
    ranked = ranked[:25]
    hot = []
    for r in ranked:
        if r["kind"] == "hot":
            if len(hot) == 5:
                r["kind"] = "reserve"
            else:
                hot.append(r["ip"])
    available = [r["ip"] for r in ranked if r["ip"] in fresh]
    retests = [r for r in ranked if r["ip"] not in available]
    new = [r for r in ranked if r["ip"] in available and r["ip"] not in hot]
    gained = [ip for ip in available if len(histories[ip]) == 1]
    return dict(slots=slots, retained=ranked, hot=hot, excluded=rejected,
                fresh_before_capacity=sorted(fresh),
                available=available, new_observations=gained,
                retest=[r["ip"] for r in retests[:2] + new[:1]], observations=dict(reasons),
                observed_bytes=total, retained_per_gib=len(ranked) * LIMIT / total if total else None)


def day_budget(hot, busy=(), used=0):
    """One serialized day of capped bodies, not a production scheduler."""
    if not 0 <= hot <= 5 or not 0 <= used <= LIMIT:
        raise ValueError("invalid hot count")
    spent = used
    skipped = Counter()
    planned = Counter()
    for minute in range(0, 1440, 5):
        work = [("health", 5, 4096)]
        if minute % 30 == 0:
            work.append(("screen", 5, 256 * 1024))
        if minute % 60 == 0:
            work.append(("hot", hot, 256 * 1024))
        if 1080 <= minute < 1380 and minute % 60 == 0:
            work.append(("peak_pair", 1, 2 * replay.REAL_BYTES))
        for name, count, size in work:
            if minute in busy:
                skipped["busy"] += count
            elif spent + size * count > LIMIT:
                skipped["budget"] += count
            else:
                planned[name] += count
                spent += size * count
    return dict(planned=dict(planned), skipped=dict(skipped), bytes=spent, remaining=LIMIT - spent)


def compare(result, slots, now, rows, cycles, profile, target="auto"):
    frame = dict(epoch=now, slots=slots)
    decisions = {}
    # Rank qualified hot spares before truncating the pool to 25.
    available = set(result["fresh_before_capacity"])
    pairs, _ = replay.paired_history(rows, now, replay.Policy.load(V2).pair_window)
    recent_slow = {p.current for p in pairs if p.current in slots.values() and p.valid
                   and p.current_rate < 1 and now - p.epoch <= 1800}
    for key, gain in (("reference", "1.5"), ("v2", "1")):
        scenario = dict(target=target, frames=[frame], policy=dict(V2, min_gain=gain))
        decision = next(replay.replay(scenario, rows, cycles, trusted_profile=profile,
                                      available=available))
        if len(recent_slow) > 1:
            decision.update(action="hold", desired_ip=slots[target], eligible=0, tasks=[],
                            reason="check_shared_upstream", result="no_change")
        decisions[key] = decision
    return decisions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", nargs="+", type=Path)
    parser.add_argument("--slots", required=True, type=Path, help="JSON mapping auto through auto4")
    parser.add_argument("--as-of", type=replay.uint, required=True)
    parser.add_argument("--target", choices=replay.slot_names("auto"), default="auto")
    parser.add_argument("--evidence", nargs=3, type=Path, metavar=("PAIRS", "CYCLES", "TRUST"))
    args = parser.parse_args()
    now = args.as_of
    slots = json.loads(inventory.bounded(args.slots))
    manifests = [json.loads(inventory.bounded(path)) for path in args.inventory]
    result = pool(manifests, slots, now)
    decisions = {}
    if args.evidence:
        rows, cycles, profile = load_evidence(*args.evidence, now)
        decisions = compare(result, slots, now, rows, cycles, profile, args.target)
        result = pool(manifests, slots, now, decisions["v2"]["high"])
    print(json.dumps(dict(mode="offline_only", apply=False, inventory=result, decisions=decisions,
                          budget=day_budget(len(result["hot"]))), sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, TypeError, OverflowError) as exc:
        raise SystemExit(f"shadow input rejected: {exc}")
