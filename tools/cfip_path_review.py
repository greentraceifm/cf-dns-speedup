"""Read-only equivalence dossier and retest simulation for the existing VM36 ledger."""
import argparse
from collections import Counter
import json
from pathlib import Path
import time

import cfip_qualification as q
import cfip_retest_plan as planner
import cfip_rotation as rotation
import cfip_schedule as schedule

SCHEMA = "cfip.path.dossier.v1"
CHECKS = ("request_binding", "verified_tcp_peer", "egress", "transport", "target",
          "dialer_difference", "sample_order", "independent_observation")


def fingerprint(data: object) -> str:
    return q.inv.digest(q.inv.encode(data))


def executor_series(state: Path, records: list[dict], current: dict) -> tuple[list[dict], dict]:
    """Recover the executor of failed v1 attempts without rewriting their receipts."""
    series = []
    totals, recent = Counter(), Counter()
    versions = set()
    unbound = 0
    seen = set()
    for row in records:
        # A version boundary must not hide replayed evidence.
        for sample in row.get("samples", []):
            if sample["flow_sha256"] in seen:
                raise ValueError("reused flow")
            seen.add(sample["flow_sha256"])
        if "environment" in row:
            executor = row["environment"]["executor"]
        else:
            key = row["start"] // 1800
            intent, result = (json.loads(q.inv.bounded(state / f"{kind}-{key}.json"))
                              for kind in ("attempt", "result"))
            if q.receipt(intent, result) != row:
                raise ValueError("changed attempt")
            executor = intent["executor"]
        calibration = row["mode"] == "calibration"
        if calibration:
            versions.add(executor)
            status = row["status"]
            bucket = status if status in ("busy", "budget", "calibration_complete") else "rejected"
            totals[bucket] += 1
        if executor != current["executor"] or q.environment_break(row, current):
            series.clear()
            recent.clear()
            unbound = 0
            continue
        series.append(row)
        if calibration:
            recent[bucket] += 1
            unbound += int("environment" not in row)
    return series, dict(seven_day_counts=dict(totals), calibration_executors=len(versions),
                        current_series_counts=dict(recent), without_full_environment=unbound)


def dossier(records: list[dict], now: int, current: dict, pin: str) -> dict:
    """Use the entire uninterrupted calibration window, including failed attempts."""
    if type(now) is not int or not q.calibration.valid_environment(current) or fingerprint(current) != pin:
        raise ValueError("environment")
    group, history, flows = [], [], set()
    seen_flows, sources = set(), set()
    counts = Counter()
    previous = -1
    for row in records:
        start = row["start"]
        if (row["schema"] != q.SCHEMA or type(start) is not int or not 0 <= now-start < 7*schedule.DAY
                or previous >= start//1800 or row.get("end", start) > now
                or not q.HASH.fullmatch(row["source_sha256"]) or row["source_sha256"] in sources):
            raise ValueError("ledger")
        previous = start//1800
        sources.add(row["source_sha256"])
        for sample in row.get("samples", []):
            flow = sample["flow_sha256"]
            if not q.HASH.fullmatch(flow) or flow in seen_flows:
                raise ValueError("reused flow")
            seen_flows.add(flow)
        if q.environment_break(row, current):
            group.clear()
            history.clear()
            flows.clear()
            counts.clear()
            continue
        if row["mode"] != "calibration":
            continue
        history.append(row["source_sha256"])
        status = row["status"]
        counts[status if status in ("busy", "budget", "calibration_complete") else "rejected"] += 1
        if row["level"] != "CAL":
            continue
        if status != "calibration_complete" or row["environment"] != current:
            raise ValueError("calibration")
        flows.update(sample["flow_sha256"] for sample in row["samples"])
        group.append(row)
    reports = [dict(r, incumbent=r["ip"], executor=current["executor"], equivalence_reviewed=False,
                    production_samples=0, drill_rc=0, reservation_seen=True, observed_bytes=r["observed"],
                    reserved_bytes=r["reserved"], observed_legs=len(r["samples"]), complete_legs=len(r["samples"]))
               for r in group]
    pairs = q.calibration.review_input(reports, now)["pairs"]
    stats = q.coverage(group, current)
    reasons = []
    if stats["missing_periods"] or stats["missing_peak"] or stats["missing_pairs"]:
        reasons.append("coverage")
    if pairs and (stats["median"] > .15 or stats["p90"] > .30 or stats["directional_bias"]):
        reasons.append("deviation")
    order = {"production_first": [], "isolated_first": []}
    for pair in pairs:
        live, shadow = pair["live"], pair["shadow"]
        key = "production_first" if live["start"] < shadow["start"] else "isolated_first"
        order[key].append(live["seconds"]/shadow["seconds"] - 1)
    by_order = {name: dict(count=len(values), **(q.calibration.deviation_metrics(values) if values else {}))
                for name, values in order.items()}
    evidence = dict(environment_sha256=pin, history=history, counts=dict(counts), metrics=stats,
                    receipts=[r["source_sha256"] for r in group], pairs_sha256=fingerprint(pairs),
                    flows_sha256=fingerprint(sorted(flows)), required_checks=list(CHECKS),
                    by_order=by_order)
    return dict(schema=SCHEMA, status="BLOCKED" if reasons else "PENDING_REVIEW", reasons=reasons,
                evidence=evidence, evidence_sha256=fingerprint(evidence), production_samples=0,
                apply=False, production_authorized=False)


def check_review(records: list[dict], current: dict, now: int, pin: str, attestation: dict,
                 review_pin: str) -> dict:
    """Match an independently pinned review to exactly the receipts available at approval."""
    if (not q.HASH.fullmatch(review_pin) or fingerprint(attestation) != review_pin
            or set(attestation) != {"schema", "evidence_sha256", "checks", "review"}
            or attestation["schema"] != "cfip.path.review.v1"
            or set(attestation["checks"]) != set(CHECKS)
            or not all(v is True for v in attestation["checks"].values())):
        raise ValueError("attestation")
    review = attestation["review"]
    approved = q.verify_review(records, review, current, now, fingerprint(review))
    snapshot = [r for r in records if r["start"] <= approved]
    original = dossier(snapshot, approved, current, pin)
    latest = dossier(records, now, current, pin)
    if (latest["status"] != "PENDING_REVIEW" or original["status"] != "PENDING_REVIEW"
            or attestation["evidence_sha256"] != original["evidence_sha256"]
            or original["evidence"]["receipts"] != review["calibration_receipts"]):
        raise ValueError("inconsistent evidence")
    return dict(status="REVIEW_ONLY", approved=approved, apply=False, production_authorized=False,
                reviewed_sha256=original["evidence_sha256"],
                newer_evidence=latest["evidence_sha256"] != original["evidence_sha256"],
                valid_until=min(review["expires"], original["evidence"]["metrics"]["first_expiry"]))


def accounting(records: list[dict], now: int, reserved: int) -> dict:
    """VM36 may also reserve for other probes. Never recycle an unattributed debit."""
    charged = known = 0
    for row in records:
        if row["start"] < planner.midnight(now):
            continue
        cost, body = row["reserved"], row["observed"]
        if cost is not None:
            if type(cost) is not int or cost not in (schedule.GROUP, 2*schedule.GROUP):
                raise ValueError("reservation")
            charged += cost
        if body is not None:
            if type(body) is not int or cost is None or not 0 <= body <= cost:
                raise ValueError("body")
            known += body
    if charged > reserved:
        raise ValueError("missing reservations")
    return dict(known_body_bytes=known, reserved_bytes=reserved, receipt_reserved_bytes=charged,
                other_reserved_bytes=reserved-charged)


def audit(pin: str, attestation: dict | None = None, review_pin: str | None = None) -> dict:
    """Recheck live identity, archived deliveries and budget around the immutable receipts."""
    live, stamp, slots = rotation.preflight()
    current = rotation.current_environment(slots["auto"])
    if fingerprint(current) != pin:
        raise ValueError("environment")
    raw = rotation.read_budget()
    state = rotation.HOME / "rotation"
    archive = rotation.HOME / "inventory"
    now = int(time.time())
    cycle, origin, _ = rotation.candidates(archive, slots, now)
    if origin != "inventory":
        raise ValueError("inventory")
    deliveries = rotation.collector.verified_history(archive, now)
    records = q.history(state, now)
    attempts = rotation.previous_runs(state, now)
    checked = rotation.current_environment(slots["auto"])
    _, end, occupied = rotation.source.read_live_slots()
    if (slots != {name: str(ip) for name, ip in occupied.items()} or current != checked
            or not stamp <= end <= stamp+180 or rotation.read_budget() != raw):
        raise ValueError("drift")
    now = int(time.time())
    if (abs(now-end) > 90 or planner.midnight(stamp) != planner.midnight(now)
            or schedule.protected_time(stamp) != schedule.protected_time(now)
            or records != q.history(state, now) or attempts != rotation.previous_runs(state, now)
            or deliveries != rotation.collector.verified_history(archive, now)
            or deliveries[-1][0]["receipt"]["cycle"] != cycle
            or any(a["status"] == "unconfirmed" for a in attempts)):
        raise ValueError("unstable snapshot")
    reserved = schedule.ledger(raw, now)
    stock = q.shadow.pool([p["inventory"] for _, p in deliveries], slots, now, dynamic=True)["retained"]
    series, diagnostics = executor_series(state, records, current)
    summary = q.compare(series, stock, slots, now, live["final"], current=current)
    report = dossier(series, now, current, pin)
    if attestation is not None or review_pin is not None:
        if not attestation or not review_pin:
            raise ValueError("incomplete review")
        report["review"] = check_review(series, current, now, pin, attestation, review_pin)
    # Cooldown and debits survive a change of executor. Replay uses the full
    # ledger with a break at the last excluded task.
    excluded = len(records) - len(series)
    plan = planner.replay(now, slots, stock, records, current, reserved, series_start=excluded)
    report.update(epoch=now, layout=live["layout"], verified_hot=live["final"], inventory=len(stock),
                  calibration_attempts=diagnostics,
                  isolated=summary["isolated"], screens=summary["replay"],
                  legacy_observer="v1", session_observer="UNAVAILABLE", legacy_pairs=summary["current_pairs"],
                  session_pairs=None, **accounting(records, now, reserved),
                  forecast=dict(planned_bytes=plan["planned_bytes"],
                  combined_bytes=plan["combined_bytes"], counts=dict(Counter(j["reason"] for j in plan["jobs"])),
                  gaps=dict(Counter(plan["cross_day_gaps"].values())), simulated=True))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment-pin", required=True)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--review-pin")
    args = parser.parse_args()
    try:
        verified = audit(args.environment_pin, json.loads(q.inv.bounded(args.review)) if args.review else None,
                         args.review_pin)
    except (KeyError, TypeError, AttributeError, ValueError, OSError, IndexError, ArithmeticError):
        raise SystemExit("CFIP_PATH_REVIEW=BLOCKED invalid or unstable snapshot") from None
    print(json.dumps(verified, sort_keys=True, allow_nan=False))
    raise SystemExit(int(verified["status"] == "BLOCKED"))
