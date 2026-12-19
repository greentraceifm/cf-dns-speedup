"""Read-only equivalence dossier and retest simulation for the existing VM36 ledger."""
import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import time

import cfip_dispatch_trial as trial
import cfip_qualification as q
import cfip_retest_plan as planner
import cfip_rotation as rotation
import cfip_schedule as schedule

SCHEMA = "cfip.path.dossier.v1"
REQUIRED_PAIRS = 20
CHECKS = ("request_binding", "verified_tcp_peer", "egress", "transport", "target",
          "dialer_difference", "sample_order", "independent_observation")


def fingerprint(data: object) -> str:
    return q.inv.digest(q.inv.encode(data))


def load_private(path: Path) -> dict:
    def unique(items: list[tuple[str, object]]) -> dict:
        obj = dict(items)
        if len(obj) != len(items):
            raise ValueError("duplicate key")
        return obj

    data = json.loads(q.inv.bounded(path), object_pairs_hook=unique)
    if type(data) is not dict:
        raise ValueError("invalid review input")
    return data


def monitor_wait(result: dict, executor: str) -> str:
    """Interpret only the two pre-reservation exits in the reviewed rotation script."""
    phase, lock = result.get("health_phase_s"), result.get("health_lock_s")
    if (result["executor"] != executor or result.get("drill_rc") != 75
            or type(phase) is not int or type(lock) is not int
            or not 0 <= phase <= 52 or not 0 <= lock <= 20 or phase+lock > 52
            or type(result.get("end")) is not int or not phase+lock <= result["end"]-result["start"] <= 350
            or "observed_legs" in result):
        return "health_wait_unknown"
    if phase == 52:
        return "health_phase_deadline"
    if lock == 20 or phase+lock == 52:
        return "health_lock_deadline"
    return "health_wait_unknown"


def executor_series(state: Path, records: list[dict], current: dict) -> tuple[list[dict], dict]:
    """Recover the executor of failed v1 attempts without rewriting their receipts."""
    series = []
    totals, recent, waits = Counter(), Counter(), Counter()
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
            intent, result = (load_private(state / f"{kind}-{key}.json")
                              for kind in ("attempt", "result"))
            if q.receipt(intent, result) != row:
                raise ValueError("changed attempt")
            executor = intent["executor"]
            if row["mode"] == "calibration" and row["status"] == "busy" and row["reason"] == "health_lock":
                detail = monitor_wait(result, current["executor"]) if row["untested"] else "health_wait_unknown"
                waits[detail] += 1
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
    return series, dict(seven_day_counts=dict(totals), seven_day_monitor_waits=dict(waits),
                        calibration_executors=len(versions),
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
    report = dict(schema=SCHEMA, legacy_status="BLOCKED" if reasons else "PENDING_REVIEW",
                  legacy_reasons=reasons, legacy_observer="v1", legacy_pairs=stats["pairs"],
                  legacy_missing_pairs=stats["missing_pairs"], session_observer="UNAVAILABLE",
                  session_pairs=None, evidence=evidence, evidence_sha256=fingerprint(evidence),
                  production_samples=0, apply=False, production_authorized=False)
    gate_v1(report)
    return report


def check_witness(records: list[dict], report: dict, witness: dict, witness_pin: str) -> dict:
    """Cross-check two redacted observations per leg. Trust in their issuers is external."""
    evidence = report["evidence"]
    if (type(witness) is not dict or type(witness_pin) is not str or not q.HASH.fullmatch(witness_pin)
            or fingerprint(witness) != witness_pin
            or set(witness) != {"schema", "environment_sha256", "evidence_sha256", "sources", "legs"}
            or witness["schema"] != "cfip.path.witness.v1"
            or witness["environment_sha256"] != evidence["environment_sha256"]
            or witness["evidence_sha256"] != report["evidence_sha256"]
            or type(witness["legs"]) is not list or not evidence["receipts"]):
        raise ValueError("witness scope")
    sources = witness["sources"]
    if (type(sources) is not dict or set(sources) != {"binding", "egress"}
            or any(type(v) is not str or not q.HASH.fullmatch(v) for v in sources.values())
            or len(set(sources.values())) != 2):
        raise ValueError("witness sources")
    receipts = {r["source_sha256"]: r for r in records}
    # No digest already available from the ledger can identify an independent source.
    seen = set(receipts) | {witness_pin, report["evidence_sha256"], evidence["environment_sha256"],
                            evidence["pairs_sha256"], evidence["flows_sha256"], "0"*64}
    for row in records:
        seen.update(row.get("environment", {}).values())
        if "response_sha256" in row:
            seen.add(row["response_sha256"])
        for sample in row.get("samples", []):
            seen.update((sample["flow_sha256"], sample["sha256"]))
    if seen.intersection(sources.values()):
        raise ValueError("witness identity")
    seen.update(sources.values())
    expected = [(receipts[digest], i, sample) for digest in evidence["receipts"]
                for i, sample in enumerate(receipts[digest]["samples"])]
    series_path = None
    for (row, index, sample), leg in zip(expected, witness["legs"], strict=True):
        if (type(leg) is not dict or set(leg) != {"binding", "egress"}
                or type(leg["binding"]) is not dict or type(leg["egress"]) is not dict):
            raise ValueError("witness leg")
        binding, egress = leg["binding"], leg["egress"]
        common = dict(task_id=row["task_id"], observation=f"{row['response_sha256']}:{index}",
                      peer=sample["peer"], epoch=sample["epoch"], role=sample["role"])
        if (set(binding) != common.keys() | {"flow_sha256", "request_sha256", "socket_sha256",
                                            "raw_sha256", "matches", "reused"}
                or set(egress) != common.keys() | {"socket_sha256", "raw_sha256", "path_sha256",
                                                   "rx_bytes", "tx_bytes", "matches"}
                or any(type(obs["epoch"]) is not int or type(obs["matches"]) is not int
                       or obs["matches"] != 1 or any(obs[k] != v for k, v in common.items())
                       for obs in (binding, egress))
                or binding["reused"] is not False or binding["flow_sha256"] != sample["flow_sha256"]
                or binding["socket_sha256"] != egress["socket_sha256"]
                or type(egress["rx_bytes"]) is not int or not sample["received"] <= egress["rx_bytes"] < 2**64
                or type(egress["tx_bytes"]) is not int or not 0 < egress["tx_bytes"] < 2**64):
            raise ValueError("witness disagreement")
        path = egress["path_sha256"]
        if type(path) is not str or not q.HASH.fullmatch(path) or path in seen:
            raise ValueError("witness path")
        if series_path is None:
            series_path = path
        elif path != series_path:
            raise ValueError("witness path changed")
        for value in (binding["raw_sha256"], egress["raw_sha256"], binding["request_sha256"],
                      binding["socket_sha256"]):
            if type(value) is not str or not q.HASH.fullmatch(value) or value in seen or value == path:
                raise ValueError("invalid or reused witness")
            seen.add(value)
    return dict(status="CONSISTENT_ONLY", legs=len(expected), witness_sha256=witness_pin,
                source_authenticity_verified=False, independence_verified=False,
                production_samples=0, production_authorized=False, apply=False)


# Join by independent observations of each link, not by timestamps or list position.
# The dial includes the observed peer and any independently reconciled NAT mapping.
TRANSIT = {
    "uplink": ("socket_sha256", "dial_sha256"),
    "edge": ("dial_sha256", "upgrade_sha256"),
    "tunnel": ("upgrade_sha256", "stream_sha256"),
    "origin": ("stream_sha256", "exit_sha256"),
    "target": ("exit_sha256", "request_sha256"),
}


def check_transit(records: list[dict], report: dict, witness: dict, witness_pin: str,
                  transit: dict, pins: dict) -> dict:
    """Compare detached per-hop exports with a complete local binding and egress witness."""
    checked = check_witness(records, report, witness, witness_pin)
    if (type(transit) is not dict or type(pins) is not dict or set(transit) != TRANSIT.keys()
            or set(pins) != TRANSIT.keys()):
        raise ValueError("transit scope")
    rows = {r["source_sha256"]: r for r in records}
    samples = [s for d in report["evidence"]["receipts"] for s in rows[d]["samples"]]
    used = {"0"*64, witness_pin, report["evidence_sha256"], witness["environment_sha256"],
            *witness["sources"].values(), *rows, report["evidence"]["flows_sha256"],
            report["evidence"]["pairs_sha256"]}
    for record in records:
        used.update(record.get("environment", {}).values())
        used.add(record.get("response_sha256"))
        for sample in record.get("samples", []):
            used.update((sample["flow_sha256"], sample["sha256"]))
    for leg in witness["legs"]:
        for observation in leg.values():
            used.update(v for k, v in observation.items() if k.endswith("_sha256"))

    def unique(value: str) -> None:
        if type(value) is not str or not q.HASH.fullmatch(value) or value in used:
            raise ValueError("transit duplicate or invalid identity")
        used.add(value)

    indexes = {}
    for name, (left, right) in TRANSIT.items():
        source = transit[name]
        unique(pins[name])
        if (type(source) is not dict or set(source) != {"schema", "role", "issuer_sha256", "rows"}
                or source["schema"] != "cfip.transit.v1" or source["role"] != name
                or fingerprint(source) != pins[name] or type(source["rows"]) is not list
                or len(source["rows"]) != checked["legs"]):
            raise ValueError("transit source")
        unique(source["issuer_sha256"])
        index = {}
        for item in source["rows"]:
            fields = {left, right, "epoch", "matches", "reused", "raw_sha256"}
            if name in ("uplink", "edge"):
                fields.add("peer")
            if name == "target":
                fields.update(("http", "received", "sha256"))
            if (type(item) is not dict or set(item) != fields or type(item["epoch"]) is not int
                    or type(item["matches"]) is not int or item["matches"] != 1 or item["reused"] is not False
                    or type(item[left]) is not str or item[left] in index or type(item[right]) is not str):
                raise ValueError("transit observation")
            unique(item["raw_sha256"])
            if name != "target":
                unique(item[right])
            index[item[left]] = item
        indexes[name] = index
    for sample, leg in zip(samples, witness["legs"], strict=True):
        binding = leg["binding"]
        key = binding["socket_sha256"]
        previous = sample["epoch"] - 5
        for name, (_, right) in TRANSIT.items():
            item = indexes[name].pop(key, None)
            if (item is None or not previous <= item["epoch"] <= sample["epoch"]+sample["seconds"]
                    or name in ("uplink", "edge") and item["peer"] != sample["peer"]):
                raise ValueError("transit chain")
            previous, key = item["epoch"], item[right]
            if name == "target" and (key != binding["request_sha256"] or previous < sample["epoch"]
                    or any(type(item[k]) is not type(sample[k]) or item[k] != sample[k]
                           for k in ("http", "received", "sha256"))):
                raise ValueError("transit target")
    return dict(status="CONSISTENT_ONLY", legs=len(samples), sources=len(indexes),
                witness_sha256=witness_pin, transit_sha256=fingerprint(pins),
                source_authenticity_verified=False, independence_verified=False,
                request_binding_verified=False, egress_verified=False,
                production_samples=0, apply=False, production_authorized=False)


def check_review(records: list[dict], current: dict, now: int, pin: str, attestation: dict,
                 review_pin: str, *, witness: dict | None = None, witness_pin: str | None = None,
                 transit: dict | None = None, transit_pins: dict | None = None) -> dict:
    """Match an independently pinned review to exactly the receipts available at approval."""
    routed = attestation.get("schema") == "cfip.path.review.v3"
    bound = routed or attestation.get("schema") == "cfip.path.review.v2"
    keys = {"schema", "evidence_sha256", "checks", "review"}
    if bound:
        keys.add("witness_sha256")
    if routed:
        keys.add("transit_sha256")
    if (type(review_pin) is not str or not q.HASH.fullmatch(review_pin) or fingerprint(attestation) != review_pin
            or set(attestation) != keys or (not bound and attestation["schema"] != "cfip.path.review.v1")
            or bound != (witness is not None) or bound != (witness_pin is not None)
            or (bound and attestation["witness_sha256"] != witness_pin)
            or routed != (transit is not None) or routed != (transit_pins is not None)
            or (routed and attestation["transit_sha256"] != fingerprint(transit_pins))
            or type(attestation["checks"]) is not dict or set(attestation["checks"]) != set(CHECKS)
            or not all(v is True for v in attestation["checks"].values())):
        raise ValueError("attestation")
    review = attestation["review"]
    approved = q.verify_review(records, review, current, now, fingerprint(review))
    snapshot = [r for r in records if r["start"] <= approved]
    original = dossier(snapshot, approved, current, pin)
    latest = dossier(records, now, current, pin)
    if (latest["legacy_status"] != "PENDING_REVIEW" or original["legacy_status"] != "PENDING_REVIEW"
            or attestation["evidence_sha256"] != original["evidence_sha256"]
            or original["evidence"]["receipts"] != review["calibration_receipts"]):
        raise ValueError("inconsistent evidence")
    checked = check_witness(snapshot, original, witness, witness_pin) if bound else None
    chain = check_transit(snapshot, original, witness, witness_pin, transit, transit_pins) if routed else None
    return dict(status="REVIEW_ONLY", approved=approved, apply=False, production_authorized=False,
                witness=checked, transit=chain,
                scope="bound_transit" if routed else "bound_observations" if bound else "legacy_metadata_only",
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


HOOK_FILTER = """
    if length != 1 or (.[0].nftables|type) != "array" then error("format") else .[0].nftables end |
    if length == 0 or any(.[];
        (type != "object" or length != 1) or
        (if has("metainfo") then (.metainfo|type) != "object"
         else (.chain.family|type) != "string" or (.chain.family|length) == 0 or
              (.chain | has("hook") and (.hook|type != "string" or length == 0)) end))
    then error("format") else . end |
    [.[] | .chain | select(.family=="netdev")] |
    [(map(select(.hook=="ingress"))|length), (map(select(.hook=="egress"))|length)]
"""


def device_hooks() -> dict:
    """Count only device hooks. No rule contents or interface names leave VM36."""
    script = b"""set -eu
set -o pipefail
export LC_ALL=C
if ! command -v nft >/dev/null; then echo ABSENT; exit 0; fi
timeout 4 nft -j list chains 2>/dev/null | jq -ces '""" + HOOK_FILTER.encode("ascii") + b"'\n"
    raw = rotation.source._read_bytes(rotation.source.VM36 + " --stdin", payload=script, timeout=18)
    result = dict(status="UNAVAILABLE", ingress=None, egress=None, egress_verified=False,
                  request_binding_verified=False, production_samples=0)
    if raw == b"ABSENT\n":
        return result
    counts = json.loads(raw)
    if (type(counts) is not list or len(counts) != 2
            or any(type(n) is not int or not 0 <= n < 2**32 for n in counts)):
        raise ValueError("device metadata")
    result.update(status="PRESENT_UNVERIFIED" if all(counts) else "MISSING_HOOK",
                  ingress=counts[0], egress=counts[1])
    return result


def windows_capacity(now: int, through: date, attempts: list[dict], missing: int, reserved: int,
                     *, since: int | None = None) -> dict:
    """Optimistic ceiling only. Never extend the owner, reserve traffic or credit future pairs."""
    if (type(now) is not int or now <= 0 or type(through) is not date or type(attempts) is not list
            or type(missing) is not int or not 0 <= missing <= REQUIRED_PAIRS or type(reserved) is not int
            or not 0 <= reserved <= schedule.LIMIT
            or since is not None and (type(since) is not int or not 0 < since <= now)):
        raise ValueError("windows snapshot")
    today = datetime.fromtimestamp(now, timezone(timedelta(hours=8))).date()
    days = (through-today).days + 1
    if days > 7:
        raise ValueError("windows horizon")
    used = {}
    for row in attempts:
        stamp = row["start"]
        if type(stamp) is not int or not 0 < stamp <= now or stamp//1800 in used:
            raise ValueError("windows attempt")
        used[stamp//1800] = row
    starts = sorted(r["start"] for r in attempts)
    last = starts[-1] if starts else 0
    gaps = []
    elapsed = []
    free = 0
    daily = []
    for offset in range(days):
        midnight = planner.midnight(now) + offset*schedule.DAY
        capacity = max(0, schedule.SHADOW_LIMIT - (0 if offset else reserved)) // schedule.GROUP
        remaining = 0
        for hour in range(24):
            tick = midnight + hour*3600 + 40*60
            task = schedule.windows_task(tick)
            if not task:
                continue
            row = used.get(tick//1800)
            if now >= tick+300:
                # The half-hour lock is wider than the authorized start window.
                # Even an on-time intent does not identify the calling scheduler.
                if since is not None and tick < since:
                    continue
                prior = max((s for s in starts if s < tick), default=0)
                if row is None:
                    gaps.append(dict(hour=hour, task=task))
                    status = "cooldown_entire_window" if prior+1800 >= tick+300 else "unexplained"
                elif not tick <= row["start"] < tick+300:
                    status = "other_in_interval"
                elif row.get("mode") != ("calibration" if task == "calibrate" else "isolated"):
                    status = "mode_unverified"
                else:
                    status = "in_window_intent"
                elapsed.append(dict(hour=hour, task=task, status=status))
            elif row is None and task == "calibrate" and last+1800 < tick+300:
                remaining += 1
        possible = min(remaining, capacity)
        daily.append(dict(day=(today+timedelta(days=offset)).isoformat(), remaining=remaining,
                          additional_pairs_at_most=possible))
        free += possible
    return dict(through_beijing=through.isoformat(), additional_pairs_at_most=free,
                minimum_shortfall=max(0, missing-free), today_windows_without_intent=gaps,
                today_elapsed=elapsed, since_epoch=since, scheduler_wake_verified=False,
                daily=daily, simulated=True, apply=False, production_samples=0)


def gate_v1(report: dict) -> None:
    """Keep v1 statistics reproducible without giving them session-level credit."""
    metrics = report["evidence"]["metrics"]
    if (report["legacy_observer"] != "v1" or report["legacy_pairs"] != metrics["pairs"]
            or report["session_observer"] != "UNAVAILABLE" or report["session_pairs"] is not None):
        raise ValueError("unexpected observer or pair count")
    review = report.get("review")
    witness = review["witness"] if review else report.get("witness")
    # A pinned comparison checks consistency only. Its source and independence
    # cannot be authenticated by this version of the observer.
    missing = ["session_observer_unavailable"]
    if witness is None:
        missing.extend(("request_binding_missing", "egress_evidence_missing"))
    else:
        missing.extend(("source_authenticity_unverified", "source_independence_unverified"))
    if not review or review["scope"] not in ("bound_observations", "bound_transit"):
        missing.append("bound_review_missing")
    elif review["newer_evidence"]:
        missing.append("review_snapshot_changed")
    # v1 cannot verify a session. A legacy pool count must never bypass this gate.
    report.update(verified_hot=0, trusted_pairs=0, trusted_missing_pairs=REQUIRED_PAIRS, trusted_status="BLOCKED",
                  trusted_reasons=missing, status="BLOCKED", reasons=[*report["legacy_reasons"], *missing])


def audit(pin: str, attestation: dict | None = None, review_pin: str | None = None, *,
          witness: dict | None = None, witness_pin: str | None = None,
          transit: dict | None = None, transit_pins: dict | None = None,
          observe_hooks: bool = False, windows_through: date | None = None,
          windows_since: int | None = None, dispatch_trial: bool = False) -> dict:
    """Recheck live identity, archived deliveries and budget around the immutable receipts."""
    if windows_since is not None and windows_through is None:
        raise ValueError("missing Windows horizon")
    if (witness is None) != (witness_pin is None):
        raise ValueError("incomplete witness")
    if ((transit is None) != (transit_pins is None) or transit is not None and witness is None
            or attestation is not None and (transit is not None) != (attestation.get("schema") == "cfip.path.review.v3")):
        raise ValueError("incomplete or out-of-scope transit")
    if (attestation is None) != (review_pin is None):
        raise ValueError("incomplete review")
    live, stamp, slots = rotation.preflight()
    current = rotation.current_environment(slots["auto"])
    if fingerprint(current) != pin:
        raise ValueError("environment")
    hooks = device_hooks() if observe_hooks else None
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
    comparison = None
    if dispatch_trial:
        if (schedule.protected_time(now) or live["final"] >= 3
                or any(a["status"] == "unconfirmed" for a in attempts)):
            raise ValueError("trial unavailable")
        frames = trial.remaining(now, [p["inventory"] for _, p in deliveries], slots, attempts)
        comparison = trial.compare(now, frames, schedule.ledger(raw, now),
                                   max((a["start"] for a in attempts), default=0))
    if observe_hooks and hooks != device_hooks():
        raise ValueError("device hook drift")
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
    if comparison is not None:
        if not comparison["sampled"] <= now < comparison["first"]:
            raise ValueError("stale trial")
        report["dispatch_trial"] = comparison
    if summary["current_pairs"] != report["legacy_pairs"]:
        raise ValueError("calibration count disagreement")
    if observe_hooks:
        report["device_hooks"] = hooks
    if attestation is not None:
        report["review"] = check_review(series, current, now, pin, attestation, review_pin,
                                        witness=witness, witness_pin=witness_pin,
                                        transit=transit, transit_pins=transit_pins)
    elif transit is not None:
        report["transit"] = check_transit(series, report, witness, witness_pin, transit, transit_pins)
        report["witness"] = check_witness(series, report, witness, witness_pin)
    elif witness is not None:
        report["witness"] = check_witness(series, report, witness, witness_pin)
    if attestation is not None or witness is not None:
        gate_v1(report)
    # Cooldown and debits survive a change of executor. Replay uses the full
    # ledger with a break at the last excluded task.
    excluded = len(records) - len(series)
    plan = planner.replay(now, slots, stock, records, current, reserved, series_start=excluded)
    # Mirror the existing scheduled rotation guard for this snapshot only.
    report.update(epoch=now, layout=live["layout"], legacy_hot=summary["legacy"],
                  windows_legacy_hold=summary["legacy"] >= 3, inventory=len(stock),
                  calibration_attempts=diagnostics,
                  isolated=summary["isolated"], screens=summary["replay"],
                  **accounting(records, now, reserved),
                  forecast=dict(planned_bytes=plan["planned_bytes"],
                  combined_bytes=plan["combined_bytes"], counts=dict(Counter(j["reason"] for j in plan["jobs"])),
                  gaps=dict(Counter(plan["cross_day_gaps"].values())), simulated=True))
    if windows_through is not None:
        capacity = windows_capacity(now, windows_through, attempts, report["trusted_missing_pairs"],
                                    reserved, since=windows_since)
        # Calendar slots are a hypothetical upper bound even if every future
        # attempt could be witnessed. The installed v1 cannot do that.
        capacity.update(legacy_minimum_shortfall=max(
            0, report["legacy_missing_pairs"] - capacity["additional_pairs_at_most"]),
            trusted_additional_pairs_with_current_observer=0,
            trusted_shortfall_with_current_observer=report["trusted_missing_pairs"])
        report["windows_capacity"] = capacity
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment-pin", required=True)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--review-pin")
    parser.add_argument("--witness", type=Path, help="Private redacted per-leg observations")
    parser.add_argument("--witness-pin", help="Independently supplied canonical witness SHA-256")
    parser.add_argument("--transit", type=Path, help="Private detached per-hop receipts, requires --witness")
    parser.add_argument("--transit-pins", type=Path, help="Separately approved per-hop canonical digests")
    parser.add_argument("--observe-hooks", action="store_true", help="Read netdev hook counts only")
    parser.add_argument("--dispatch-trial", action="store_true",
                        help="Compare frozen remaining-day queues in memory on .110 without dispatching")
    parser.add_argument("--windows-through", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="Last authorized Beijing date for the Windows forecast only")
    parser.add_argument("--windows-since", type=int, metavar="EPOCH",
                        help="First applicable schedule time (Unix seconds). Does not reset cooldown or budget.")
    args = parser.parse_args(argv)
    try:
        verified = audit(args.environment_pin, load_private(args.review) if args.review else None,
                         args.review_pin, witness=load_private(args.witness) if args.witness else None,
                         transit=load_private(args.transit) if args.transit else None,
                         transit_pins=load_private(args.transit_pins) if args.transit_pins else None,
                         witness_pin=args.witness_pin, observe_hooks=args.observe_hooks, windows_through=args.windows_through,
                         windows_since=args.windows_since, dispatch_trial=args.dispatch_trial)
    except (KeyError, TypeError, AttributeError, ValueError, OSError, IndexError, ArithmeticError):
        raise SystemExit("CFIP_PATH_REVIEW=BLOCKED invalid or unstable snapshot") from None
    print(json.dumps(verified, sort_keys=True, allow_nan=False))
    return int(verified["status"] == "BLOCKED")


if __name__ == "__main__":
    raise SystemExit(main())
