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
            or type(result["observer_version"]) is not int or type(result["start"]) is not int
            or type(result["production_samples"]) is not int
            or result.get("renewal", False) is not renewal or result["production_samples"] != 0
            or str(source.project_ip(ip)) != ip or (cal and (renewal or ip != live))
            or (not cal and ip in intent["slots"].values())):
        raise ValueError("inconsistent intent")
    status = result["status"]
    entry = dict(schema=SCHEMA, task_id=intent["task_id"], ip=ip, start=start, expires=start+TTL,
                 source_sha256=inv.digest(inv.encode([intent, result])), status=status,
                 mode=intent["mode"], level="NONE", reason=result.get("reason", status),
                 reserved=result.get("reserved_bytes"), observed=result.get("observed_bytes"))
    if "calibration_layout" in intent or "calibration_layout" in result:
        if not cal or intent.get("calibration_layout") != "active_pair_v1" or (
                result.get("calibration_layout") != intent["calibration_layout"]):
            raise ValueError("inconsistent calibration layout")
        entry["calibration_layout"] = intent["calibration_layout"]
    if "renewal_parent" in intent or "renewal_parent" in result:
        if (not renewal or not HASH.fullmatch(intent.get("renewal_parent", ""))
                or intent["renewal_parent"] != result.get("renewal_parent")):
            raise ValueError("invalid renewal parent")
        entry["renewal_parent"] = intent["renewal_parent"]
    if status not in COMPLETE:
        entry["untested"] = (status in ("busy", "budget") and result.get("reservation_seen") is False
                             and result.get("drill_rc") in (1, 75) and result.get("complete_legs") == 0
                             and not any(k in result for k in ("observed_bytes", "reserved_bytes", "samples")))
        return entry
    expected = ("production", "incumbent", "incumbent", "production") if cal else (
        "incumbent", "candidate", "candidate", "incumbent")
    if renewal or status == "candidate_only":
        expected = ("candidate", "candidate")
    if cal:
        expected = expected[:2*len(calibration.pair_indices(entry))]
    samples, env = result["samples"], result["environment"]
    legs, body = len(expected), len(expected)*20971520
    if status == "candidate_only":
        failure = result["incumbent_failure"]
        if (failure["failed_leg"] not in (1, 4) or failure["role"] != "incumbent"
                or not 0 <= failure["received"] < 20971520 or failure["file_bytes"] != failure["received"]):
            raise ValueError("invalid partial transfer")
        legs = 3 if failure["failed_leg"] == 1 else 4
        body = (legs-1)*20971520 + failure["received"]
    if (any(type(result[k]) is not int for k in ("observed_legs", "observed_bytes", "complete_legs",
                                                 "drill_rc", "reserved_bytes"))
            or not calibration.valid_environment(env) or env["executor"] != intent["executor"]
            or result["observed_legs"] != legs or result["observed_bytes"] != body
            or result["complete_legs"] != legs-int(status == "candidate_only")
            or cal and result["equivalence_reviewed"] is not False
            or not HASH.fullmatch(result["response_sha256"]) or result["drill_rc"] != 0
            or result["reservation_seen"] is not True
            or entry["reserved"] != (2 if renewal or "calibration_layout" in entry else 4)*20971520
            or type(result["end"]) is not int or not 0 <= result["end"]-start <= 350
            or cal != (status == "calibration_complete") or renewal != (status == "renewed")
            or tuple(s["role"] for s in samples) != expected):
        raise ValueError("invalid terminal")
    previous = start-5
    seen = set()
    for i, s in enumerate(samples):
        elapsed = s["seconds"]
        fields = {"role", "peer", "epoch", "seconds", "MiBps", "frames", "reply_bytes",
                  "http", "received", "sha256", "flow_sha256"}
        if s["role"] == "production":
            fields.update(("loop_frames", "loop_progress_bytes"))
        if set(s) != fields:
            raise ValueError("unrecognized observation evidence")
        if s["role"] == "production" and (
                type(s.get("loop_frames")) is not int or type(s.get("loop_progress_bytes")) is not int
                or not 2 <= s["loop_frames"] <= s["frames"]
                or not s["loop_frames"] <= s["loop_progress_bytes"] <= 26214400):
            raise ValueError("missing loopback progress")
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
    records.sort(key=lambda item: item["start"])
    latest = {}
    for item in records:
        if item["mode"] == "calibration":
            continue
        # Only current observations need a parent within the seven-day ledger.
        if item["status"] == "renewed" and now < item["expires"]:
            parent = latest.get(item["ip"])
            if (not parent or parent["status"] != "isolated_complete"
                    or parent["source_sha256"] != item.get("renewal_parent")
                    or parent["environment"] != item["environment"] or parent["floor"] < 2
                    or not item["start"] < parent["expires"] <= item["start"]+3600
                    or item["end"] >= parent["expires"]):
                raise ValueError("unverified renewal")
        if not item.get("untested"):
            latest[item["ip"]] = item
    return records


def verify_review(records: list[dict], reviewed: dict, current: dict, now: int, pin: str | None) -> int:
    """The review pin must be provided by the reviewer, outside the task ledger."""
    if (not isinstance(pin, str) or not HASH.fullmatch(pin) or inv.digest(inv.encode(reviewed)) != pin
            or reviewed.get("schema") != "cfip.review.v2" or not calibration.valid_environment(current)
            or reviewed.get("environment") != current or type(reviewed.get("approved")) is not int
            or type(reviewed.get("expires")) is not int
            or not reviewed["approved"] <= now < reviewed["expires"] <= reviewed["approved"]+7*shadow.DAY):
        raise ValueError("invalid independent review")
    approved = reviewed["approved"]
    matches = []
    for item in sorted(records, key=lambda r: r["start"]):
        if item["start"] > approved:
            if environment_break(item, current):
                raise ValueError("environment changed after review")
            continue
        if environment_break(item, current):
            matches.clear()
        elif item["level"] == "CAL" and item["environment"] == current and item["end"] <= approved:
            if now-item["start"] < 7*shadow.DAY:
                matches.append(item)
    if [r["source_sha256"] for r in matches] != reviewed.get("calibration_receipts"):
        raise ValueError("unbound calibration receipts")
    reports = [dict(r, incumbent=r["ip"], executor=current["executor"], equivalence_reviewed=False,
                    production_samples=0, drill_rc=0, reservation_seen=True, observed_bytes=r["observed"],
                    reserved_bytes=r["reserved"], observed_legs=len(r["samples"]), complete_legs=len(r["samples"]))
               for r in matches]
    draft = calibration.review_input(reports, now)["pairs"]
    for pair, actual in zip(reviewed["pairs"], draft, strict=True):
        if (dict(pair, equivalence_reviewed=False, live=dict(pair["live"], unique=False),
                 shadow=dict(pair["shadow"], unique=False)) != actual):
            raise ValueError("unbound review")
    if calibration.evaluate(reviewed["pairs"], current, current, approved)["status"] != "REVIEW_ONLY":
        raise ValueError("invalid independent review")
    return approved


def environment_break(item: dict, current: dict) -> bool:
    # A failed end-of-run fingerprint check has no trusted environment attached.
    return (item.get("reason") in ("calibration_environment", "renewal_environment_changed", "unreviewed_xray")
            or ("environment" in item and item["environment"] != current))


def renewal_followup(records: list[dict], now: int, current: dict | None) -> dict:
    """Compare actual two-leg trials to the next independent full retest, never to their seed."""
    floors = [dict(minimum_MiBps=cut, confirmed=0, dropped=0, improved=0, below=0)
              for cut in (6.5, 4.0, 3.5, 2.0)]
    report = dict(schema="cfip.renewal.followup.v1", trials=0, compared=0, pending=0,
                  expired=0, interrupted=0, unbound=0, changed=0, thresholds=floors,
                  simultaneous=False, production_authorized=False, apply=False)
    last, waiting = {}, {}
    for row in sorted(records, key=lambda r: r["start"]):
        if not 0 <= now-row["start"] < 7*shadow.DAY:
            continue
        if current is not None and environment_break(row, current):
            report["changed"] += len(waiting)
            waiting.clear()
            last.clear()
            continue
        if row["mode"] == "calibration" or row.get("untested"):
            continue
        ip = row["ip"]
        prior = last.get(ip)
        last[ip] = row
        trial = waiting.pop(ip, None)
        if trial:
            if row["start"] >= trial["expires"] or row.get("end", 0) >= trial["expires"]:
                report["expired"] += 1
            elif (row["status"] != "isolated_complete" or row["start"] < trial["end"]
                  or row["response_sha256"] in (trial["response_sha256"], trial["parent_response"])):
                report["interrupted"] += 1
            elif (row["environment"] != trial["environment"]
                  or row["samples"][0]["peer"] != trial["incumbent"]):
                report["changed"] += 1
            else:
                report["compared"] += 1
                for bucket in floors:
                    cut = bucket["minimum_MiBps"]
                    before, after = trial["floor"] >= cut, row["floor"] >= cut
                    key = ("confirmed" if after else "dropped") if before else ("improved" if after else "below")
                    bucket[key] += 1
        if row["status"] != "renewed":
            continue
        report["trials"] += 1
        if (not prior or prior["status"] != "isolated_complete" or prior["floor"] < 2
                or prior["source_sha256"] != row.get("renewal_parent")
                or prior["response_sha256"] == row["response_sha256"]
                or prior["environment"] != row["environment"]
                or not row["start"] < prior["expires"] <= row["start"]+3600
                or row["end"] >= prior["expires"]):
            report["unbound"] += 1
            continue
        waiting[ip] = dict(row, incumbent=prior["samples"][0]["peer"], parent_response=prior["response_sha256"])
    for trial in waiting.values():
        report["pending" if now < trial["expires"] else "expired"] += 1
    return report


def compare(records: list[dict], retained: list[dict], slots: dict, now: int, legacy: int,
            *, reviewed: dict | None = None, current: dict | None = None, review_pin: str | None = None) -> dict:
    """Replay only. Reviewed hashes must come from an independent review, never the executor."""
    validated_slots(slots)
    free = {r["ip"]: r for r in retained if now < r["expires"] <= now+2*shadow.DAY
            and r["ip"] not in slots.values()}
    if len(free) != len(retained) or type(legacy) is not int or legacy < 0:
        raise ValueError("invalid inventory")
    approved = review_deadline = None
    if (reviewed is None) != (review_pin is None) or (
            current is not None and not calibration.valid_environment(current)):
        raise ValueError("incomplete review or environment")
    if reviewed is not None:
        approved = verify_review(records, reviewed, current, now, review_pin)
        review_deadline = min([reviewed["expires"]] + [
            item["start"] + 7*shadow.DAY for item in records
            if item["source_sha256"] in reviewed["calibration_receipts"]])
    seen, flows, latest, observed = set(), set(), {}, {}
    pairs = 0
    current_group = []
    environments, full_tests = {}, {}
    for item in sorted(records, key=lambda x: x["start"]):
        key = item["start"]//1800
        if item["schema"] != SCHEMA or key in seen or item["start"] > now or item["expires"] != item["start"]+TTL:
            raise ValueError("invalid or duplicated task")
        seen.add(key)
        for s in item.get("samples", []):
            if s["flow_sha256"] in flows:
                raise ValueError("reused flow")
            flows.add(s["flow_sha256"])
        if current is not None and environment_break(item, current):
            current_group.clear()
            latest.clear()
            full_tests.clear()
        if item["mode"] == "calibration":
            if item["level"] == "CAL" and now-item["start"] < 7*shadow.DAY:
                pairs += len(calibration.pair_indices(item))
                if current == item["environment"]:
                    current_group.append(item)
                key = inv.digest(inv.encode(item["environment"]))
                environments.setdefault(key, []).append(item)
            continue
        if now-item["start"] >= 5*shadow.DAY or item["ip"] not in free or item.get("untested"):
            continue
        observed[item["ip"]] = item
        if current is not None and "environment" in item and item["environment"] != current:
            continue
        latest[item["ip"]] = item
        # Never bridge a failed test, a partial group, or a change of path.
        if (item["status"] != "isolated_complete" or item["level"] != "L2"
                or item["end"] > now or item["environment"] != current or approved is None
                or item["start"] <= approved or any(s["epoch"] <= approved for s in item["samples"])
                or any(s["peer"] != slots["auto"] for s in item["samples"] if s["role"] == "incumbent")):
            full_tests.pop(item["ip"], None)
        else:
            full_tests.setdefault(item["ip"], []).append(item)
    l2, l3 = {}, {}
    for ip, item in latest.items():
        if item["level"] != "L2" or now >= item["expires"] or item["floor"] < 2:
            continue
        l2[ip] = item["floor"]
        if ip in full_tests:
            l3[ip] = item["floor"]

    def detail(ip: str) -> dict:
        row = free[ip]
        item = observed.get(ip)
        gaps = []
        if current is None:
            gaps.append("environment_unchecked")
        if approved is None:
            gaps.append("review_missing")
        if item is None:
            gaps.append("unmeasured")
        elif item["level"] != "L2":
            gaps.append("test_failed")
        else:
            if ip not in latest:
                gaps.append("environment_changed")
            if now >= item["expires"]:
                gaps.append("expired")
            if item["status"] != "isolated_complete":
                gaps.append("renewal_only" if item["status"] == "renewed" else "candidate_only")
            if approved is not None and (item["start"] <= approved or
                                         any(s["epoch"] <= approved for s in item["samples"])):
                gaps.append("before_review")
            if any(s["peer"] != slots["auto"] for s in item["samples"] if s["role"] == "incumbent"):
                gaps.append("incumbent_changed")
        # Report historical deadlines separately from the replay's earliest cutoff.
        return dict(ip=ip, inventory_expires=row["expires"], minimum_MiBps=row["minimum"],
                    days=row["days"], success=row["success"], last_start=item and item["start"],
                    last_floor_MiBps=item and item.get("floor"),
                    l2_expires=item["expires"] if item and item["level"] == "L2" else None,
                    isolated=ip in l2, reviewed_sample=ip in l3, gaps=gaps, replay=[],
                    reviewed_until=min(row["expires"], item["expires"], review_deadline)
                    if ip in l3 else None)

    details = {ip: detail(ip) for ip in free}

    def threshold(floor: float) -> dict:
        screened = {ip for ip, row in free.items() if row["minimum"] >= floor}
        baseline = {ip for ip in screened if free[ip]["days"] >= 2 and free[ip]["success"] == 1}
        recent = {ip for ip, speed in l3.items() if ip in screened and speed >= floor
                  and free[ip]["success"] == 1}
        targeted = set()
        for ip in recent:
            tests = full_tests[ip]
            # Only the newest test supplies current speed. Older groups supply
            # trend evidence within the same 48-hour inventory lifetime.
            start = free[ip]["expires"] - 2*shadow.DAY
            valid = [r for r in tests if r["start"] >= start]
            if (len(valid) >= 2 and min(r["floor"] for r in valid) >= floor
                    and valid[-1]["start"] - valid[0]["start"] >= TTL
                    and (valid[0]["end"]+28800)//shadow.DAY < (valid[-1]["start"]+28800)//shadow.DAY):
                targeted.add(ip)
        stable = recent & baseline
        for ip, candidate in details.items():
            gaps = []
            if ip not in screened:
                gaps.append("screen_below_floor")
            if free[ip]["success"] != 1:
                gaps.append("screen_failure")
            if free[ip]["days"] < 2 and ip not in targeted:
                gaps.append("cross_day_missing")
            speed = candidate["last_floor_MiBps"]
            if speed is not None and speed < floor:
                gaps.append("measurement_below_floor")
            candidate["replay"].append(dict(floor=floor, screened=ip in screened,
                                             inventory_stable=ip in baseline, reviewed_stable=ip in stable,
                                             targeted_only=ip in targeted and ip not in stable,
                                             targeted_replay=ip in stable or ip in targeted, gaps=gaps))
        return dict(floor=floor, screened=len(screened), inventory_stable=len(baseline),
                    reviewed_stable=len(stable), targeted_only=len(targeted - baseline),
                    targeted_replay=len(stable | targeted))

    replay = [threshold(f) for f in (6.5, 4.0, 3.5, 2.0)]
    return dict(schema=SCHEMA, legacy=legacy, isolated=len(l2), pending_pairs=pairs,
                current_pairs=sum(len(calibration.pair_indices(r)) for r in current_group)
                if current is not None else None,
                current_calibration=coverage(current_group, current) if current is not None else None,
                review_checked=approved is not None,
                renewal_followup=renewal_followup(records, now, current),
                calibration=[calibration_metrics(key, group) for key, group in environments.items()],
                reviewed_samples=len(l3), production_authorized=False, apply=False,
                replay=replay, candidates=list(details.values()))


def calibration_metrics(key: str, group: list[dict]) -> dict:
    """Describe a single environment, without asserting session attribution."""
    deviations, periods = [], set()
    for record in group:
        rows = record["samples"]
        for a, b in calibration.pair_indices(record):
            hour = (min(rows[a]["epoch"], rows[b]["epoch"])//3600 + 8) % 24
            periods.add("peak" if 18 <= hour < 23 else "morning" if 6 <= hour < 12
                        else "afternoon" if 12 <= hour < 18 else "night")
            deviations.append(rows[a]["seconds"]/rows[b]["seconds"] - 1)
    return dict(environment=key, pairs=len(deviations), periods=sorted(periods),
                **calibration.deviation_metrics(deviations), status="PENDING")


def coverage(group: list[dict], current: dict) -> dict:
    """Show only the uninterrupted calibration series. Never issue a review."""
    key = inv.digest(inv.encode(current))
    metrics = calibration_metrics(key, group) if group else dict(
        environment=key, pairs=0, periods=[], median=None, p90=None, directional_bias=None, status="PENDING")
    return dict(metrics, missing_pairs=max(0, 20-metrics["pairs"]),
                missing_periods=max(0, 3-len(metrics["periods"])),
                missing_peak="peak" not in metrics["periods"],
                first_expiry=group[0]["start"]+7*shadow.DAY if group else None)
