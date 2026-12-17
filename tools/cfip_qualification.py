"""Immutable shadow receipts. No legacy import, DNS writes or in-band approval."""
import json
from pathlib import Path
import re

import cfip_calibration as calibration
from cfip_health import validated_slots
from collect_cfip_inventory import inv, shadow, source

SCHEMA = "cfip.qualification.v1"
HASH = re.compile("[0-9a-f]{64}")
TTL = shadow.replay.TTL
COMPLETE = {"isolated_complete", "candidate_only", "renewed", "calibration_complete"}


def receipt(intent: dict, result: dict) -> dict:
    validated_slots(intent["slots"])
    ip, start = intent["ip"], intent["start"]
    live = intent["slots"]["auto"]
    cal = intent["mode"] == "calibration"
    renewal = intent["renewal"]
    tag = "cal" if cal else "l2"
    if (type(start) is not int or type(renewal) is not bool or type(intent["observer_version"]) is not int
            or intent["observer_version"] != 1
            or intent["mode"] not in ("isolated", "calibration")
            or not HASH.fullmatch(intent["script"]) or not HASH.fullmatch(intent["executor"])
            or any(intent[k] != result[k] for k in ("task_id", "mode", "start", "ip", "source",
                                                     "cycle", "executor", "observer_version"))
            or intent["task_id"] != f"{tag}:{start//1800}:{ip}" or result["incumbent"] != live
            or result.get("renewal", False) is not renewal or result["production_samples"] != 0
            or str(source.project_ip(ip)) != ip or (cal and (renewal or ip != live))
            or (not cal and ip in intent["slots"].values())):
        raise ValueError("inconsistent intent")
    status = result["status"]
    entry = dict(schema=SCHEMA, task_id=intent["task_id"], ip=ip, start=start, expires=start+TTL,
                 source_sha256=inv.digest(inv.encode([intent, result])), status=status,
                 mode=intent["mode"], level="NONE", reason=result.get("reason", status),
                 reserved=result.get("reserved_bytes"), observed=result.get("observed_bytes"))
    if status not in COMPLETE:
        entry["untested"] = (status in ("busy", "budget") and result.get("reservation_seen") is False
                             and result.get("drill_rc") in (1, 75) and result.get("complete_legs") == 0
                             and not any(k in result for k in ("observed_bytes", "reserved_bytes", "samples")))
        return entry
    expected = ("production", "incumbent", "incumbent", "production") if cal else (
        "incumbent", "candidate", "candidate", "incumbent")
    if renewal or status == "candidate_only":
        expected = ("candidate", "candidate")
    samples, env = result["samples"], result["environment"]
    legs, body = len(expected), len(expected)*20971520
    if status == "candidate_only":
        failure = result["incumbent_failure"]
        if (failure["failed_leg"] not in (1, 4) or failure["role"] != "incumbent"
                or not 0 <= failure["received"] < 20971520 or failure["file_bytes"] != failure["received"]):
            raise ValueError("invalid partial transfer")
        legs = 3 if failure["failed_leg"] == 1 else 4
        body = (legs-1)*20971520 + failure["received"]
    if (not calibration.valid_environment(env) or env["executor"] != intent["executor"]
            or result["observed_legs"] != legs or result["observed_bytes"] != body
            or result["complete_legs"] != legs-int(status == "candidate_only")
            or cal and result["equivalence_reviewed"] is not False
            or not HASH.fullmatch(result["response_sha256"]) or result["drill_rc"] != 0
            or result["reservation_seen"] is not True or entry["reserved"] != (2 if renewal else 4)*20971520
            or type(result["end"]) is not int or not 0 <= result["end"]-start <= 350
            or cal != (status == "calibration_complete") or renewal != (status == "renewed")
            or tuple(s["role"] for s in samples) != expected):
        raise ValueError("invalid terminal")
    previous = start-5
    seen = set()
    for i, s in enumerate(samples):
        elapsed = s["seconds"]
        if (not HASH.fullmatch(s["flow_sha256"]) or s["flow_sha256"] in seen
                or any(type(s[k]) is not int for k in ("frames", "epoch", "reply_bytes", "http", "received"))
                or s["frames"] < 2 or not 20971520 <= s["reply_bytes"] <= 26214400
                or s["peer"] != (ip if s["role"] == "candidate" else live)
                or s["http"] != 200 or s["received"] != 20971520 or s["sha256"] != shadow.BODY
                or type(elapsed) not in (int, float) or not 0 < elapsed <= 35
                or type(s["MiBps"]) not in (int, float) or not abs(s["MiBps"]-20/elapsed) <= .000501
                or not previous <= s["epoch"] or s["epoch"]+elapsed > result["end"]+5
                or i % 2 and s["epoch"]+elapsed-samples[i-1]["epoch"] > 120):
            raise ValueError("invalid flow")
        previous = s["epoch"]+elapsed
        seen.add(s["flow_sha256"])
    entry.update(level="CAL" if cal else "L2", environment=env, samples=samples,
                 response_sha256=result["response_sha256"],
                 reason="awaiting_review" if cal else "isolated_only", end=result["end"])
    if not cal:
        entry["floor"] = min(20/s["seconds"] for s in samples if s["role"] == "candidate")
    return entry


def publish(state: Path, intent: dict, result: dict) -> None:
    item = receipt(intent, result)
    inv.save(state / f"qualification-v1-{item['start']//1800}.json", item)


def history(state: Path, now: int) -> list[dict]:
    """Reconcile intent, terminal and receipt. A partial publish cannot revive a win."""
    if state.is_symlink() or not state.is_dir():
        raise ValueError("unavailable ledger")
    records, verified = [], set()
    for path in state.glob("attempt-*.json"):
        intent = json.loads(inv.bounded(path))
        if "observer_version" not in intent or now-intent["start"] >= 7*shadow.DAY:
            continue
        key = intent["start"]//1800
        if path.name != f"attempt-{key}.json" or intent["start"] > now:
            raise ValueError("invalid task identity")
        result = json.loads(inv.bounded(state / f"result-{key}.json"))
        raw = inv.bounded(state / f"qualification-v1-{key}.json")
        item = receipt(intent, result)
        if raw != inv.encode(item)+b"\n" or item.get("end", 0) > now:
            raise ValueError("ledger mismatch")
        records.append(item)
        verified.add(key)
    for path in state.glob("qualification-v1-*.json"):
        key = int(path.stem.removeprefix("qualification-v1-"))
        if path.name != f"qualification-v1-{key}.json" or (
                key >= (now-7*shadow.DAY)//1800 and key not in verified
                and now-json.loads(inv.bounded(path))["start"] < 7*shadow.DAY):
            raise ValueError("orphan receipt")
    return sorted(records, key=lambda item: item["start"])


def compare(records: list[dict], retained: list[dict], slots: dict, now: int, legacy: int,
            *, reviewed: dict | None = None, current: dict | None = None) -> dict:
    """Replay only. Reviewed hashes must come from an independent review, never the executor."""
    validated_slots(slots)
    free = {r["ip"]: r for r in retained if now < r["expires"] <= now+2*shadow.DAY
            and r["ip"] not in slots.values()}
    if len(free) != len(retained) or type(legacy) is not int or legacy < 0:
        raise ValueError("invalid inventory")
    allowed = set()
    if reviewed is not None:
        # Bind the external review to these exact measured legs. Neither a claimed
        # approval nor a set of synthetic benchmark timings can replace a receipt.
        matches = [r for r in records if r["level"] == "CAL" and r["environment"] == current
                   and r["end"] <= reviewed["approved"] and now-r["start"] < 7*shadow.DAY]
        reports = [dict(r, incumbent=r["ip"], executor=current["executor"], equivalence_reviewed=False,
                        production_samples=0, drill_rc=0, reservation_seen=True, observed_bytes=r["observed"],
                        reserved_bytes=r["reserved"], observed_legs=4, complete_legs=4) for r in matches]
        draft = calibration.review_input(reports, now)["pairs"]
        for pair, actual in zip(reviewed["pairs"], draft, strict=True):
            if (dict(pair, equivalence_reviewed=False, live=dict(pair["live"], unique=False),
                     shadow=dict(pair["shadow"], unique=False)) != actual):
                raise ValueError("unbound review")
        verdict = calibration.evaluate(reviewed["pairs"], reviewed["environment"], current, now)
        if (verdict["status"] != "REVIEW_ONLY" or reviewed["schema"] != "cfip.review.v1"
                or type(reviewed["approved"]) is not int or reviewed["approved"] > now
                or any(x[k]["start"]+x[k]["seconds"] > reviewed["approved"]
                       for x in reviewed["pairs"] for k in ("live", "shadow"))):
            raise ValueError("invalid independent review")
        allowed = set(reviewed["receipts"])
        if len(allowed) != len(reviewed["receipts"]) or not all(HASH.fullmatch(h) for h in allowed):
            raise ValueError("invalid reviewed receipts")
    seen, flows, latest = set(), set(), {}
    pairs = 0
    environments = {}
    for item in sorted(records, key=lambda x: x["start"]):
        key = item["start"]//1800
        if item["schema"] != SCHEMA or key in seen or item["start"] > now or item["expires"] != item["start"]+TTL:
            raise ValueError("invalid or duplicated task")
        seen.add(key)
        for s in item.get("samples", []):
            if s["flow_sha256"] in flows:
                raise ValueError("reused flow")
            flows.add(s["flow_sha256"])
        if item["mode"] == "calibration":
            if item["level"] == "CAL" and now-item["start"] < 7*shadow.DAY:
                pairs += 2
                key = inv.digest(inv.encode(item["environment"]))
                environments.setdefault(key, []).append(item)
            continue
        if now-item["start"] >= 5*shadow.DAY or item["ip"] not in free:
            continue
        if item.get("untested"):
            continue
        latest[item["ip"]] = item
    l2, l3 = {}, {}
    for ip, item in latest.items():
        if item["level"] != "L2" or now >= item["expires"] or item["floor"] < 2:
            continue
        l2[ip] = item["floor"]
        if (item["source_sha256"] in allowed and item["status"] == "isolated_complete"
                and item["start"] > reviewed["approved"] and item["environment"] == current
                and all(s["peer"] == slots["auto"] for s in item["samples"] if s["role"] == "incumbent")):
            l3[ip] = item["floor"]
    return dict(schema=SCHEMA, legacy=legacy, isolated=len(l2), pending_pairs=pairs,
                calibration=[calibration_metrics(key, group) for key, group in environments.items()],
                reviewed_samples=len(l3), production_authorized=False, apply=False,
                replay=[dict(floor=f, screened=sum(r["minimum"] >= f for r in retained),
                             reviewed_stable=sum(speed >= f and free[ip]["minimum"] >= f
                                                 and free[ip]["days"] >= 2 and free[ip]["success"] == 1
                                                 for ip, speed in l3.items()))
                        for f in (6.5, 4.0, 3.5, 2.0)])


def calibration_metrics(key: str, group: list[dict]) -> dict:
    """Describe a single environment, without asserting session attribution."""
    deviations, periods = [], set()
    for record in group:
        rows = record["samples"]
        for a, b in ((0, 1), (3, 2)):
            hour = (min(rows[a]["epoch"], rows[b]["epoch"])//3600 + 8) % 24
            periods.add("peak" if 18 <= hour < 23 else "morning" if 6 <= hour < 12
                        else "afternoon" if 12 <= hour < 18 else "night")
            deviations.append(rows[a]["seconds"]/rows[b]["seconds"] - 1)
    return dict(environment=key, pairs=len(deviations), periods=sorted(periods),
                **calibration.deviation_metrics(deviations), status="PENDING")
