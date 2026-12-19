"""Record a local, download-free half-hour projection and compare subsequent receipts."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import time

import cfip_dynamic as dynamic
import cfip_rotation as rotation
from cfip_rotation_watch import LAST_TICK, redirected
import cfip_schedule as schedule
from collect_cfip_inventory import inv

SCHEMA = "cfip.dispatch.projection.v1"
ROOT = rotation.HOME / "dispatch-audit"
STRICT_ROOT = rotation.HOME / "dispatch-strict-shared"
HASH = re.compile("[0-9a-f]{64}")


def choice(job: dict | None) -> dict | None:
    if job is None:
        return None
    return dict(task=inv.digest(job["task_id"].encode("ascii")), cost=job["cost"],
                layout=job.get("calibration_layout", job.get("reason")))


def validate(report: dict, now: int) -> None:
    tick, sampled, reserved = (report[k] for k in ("tick", "sampled", "reserved"))
    strict = report.get("policy") == "strict_shared"
    if (report["schema"] != SCHEMA or report["apply"] is not False
            or ("policy" in report and not strict) or (strict and tick > LAST_TICK)
            or any(type(v) is not int for v in (tick, sampled, reserved, now))
            or not 0 < sampled <= now or not sampled < tick <= sampled+1800 or tick % 1800 != 600
            or (tick+28800)//schedule.DAY != (sampled+28800)//schedule.DAY
            or not 0 <= reserved <= schedule.LIMIT
            or not all(HASH.fullmatch(report[k]) for k in ("planner", "inputs", "executor", "environment"))):
        raise ValueError("invalid projection")
    costs = {"test": 2*schedule.GROUP, "renew": schedule.GROUP, schedule.PAIR: schedule.GROUP}
    for name in ("windows", "sidecar"):
        job, skip = report[name], report[name+"_skip"]
        if job is None:
            if skip not in ("busy", "protected", "cooldown", "off_tick", "empty", "budget"):
                raise ValueError("missing skip")
        elif (skip is not None or not HASH.fullmatch(job["task"]) or job["layout"] not in costs
              or type(job["cost"]) is not int or job["cost"] != costs[job["layout"]]
              or reserved+job["cost"] > (schedule.LIMIT if not strict and name == "windows" and job["layout"] != schedule.PAIR
                                          else schedule.planning_limit(tick, name))
              or schedule.protected_time(tick)
              or (strict or name == "windows") and schedule.windows_task(tick) != (
                  "calibrate" if job["layout"] == schedule.PAIR else "candidate")):
            raise ValueError("invalid proposal")
    old, new = report["windows"], report["sidecar"]
    if report["selection"] != ("both_idle" if old is None and new is None else
                               "same_task" if old == new else "different"):
        raise ValueError("selection mismatch")


def read_projection(path: Path, now: int) -> dict:
    if redirected(path):
        raise ValueError("redirected projection")
    raw = inv.bounded(path)
    saved = json.loads(raw)
    report = saved["projection"]
    if (path.name != f"projection-{report['tick']}.json"
            or raw != inv.encode(dict(projection=report, sha256=inv.digest(inv.encode(report))))+b"\n"):
        raise ValueError("projection readback")
    validate(report, now)
    return report


def capture(data: dict, now: int, directory: Path, *, environment_pin: str | None = None) -> dict:
    projection = data["half_hour_projection"]
    if projection is None:
        return dict(status="next_day", apply=False)
    tick = projection["tick"]
    audit = data["sidecar_audit"]
    policy = "strict_shared" if environment_pin is not None else "sidecar"
    if (data["apply"] is not False or projection["apply"] is not False or audit["apply"] is not False
            or any(row.get("policy", "sidecar") != policy for row in (audit, projection))
            or projection["projected"] is not True or projection["runtime"] != "MATCH"
            or audit["runtime"] != "MATCH" or audit["projected"] is not False
            or audit["tick"] != projection["sampled_at"] or now >= tick
            or projection["sha256"] != audit["sha256"]
            or projection["reserved_bytes"] != data["reserved_bytes"]):
        raise ValueError("invalid projection")
    report = dict(schema=SCHEMA, tick=tick, sampled=projection["sampled_at"],
                  planner=projection["sha256"], inputs=projection["input_sha256"],
                  executor=rotation.executor_digest(), reserved=projection["reserved_bytes"],
                  environment=data["qualification"]["current_calibration"]["environment"],
                  apply=False, selection=projection["selection"])
    if environment_pin is not None:
        if (report["environment"] != environment_pin or data["qualification"]["legacy"] >= 3
                or directory == ROOT or tick > LAST_TICK):
            raise ValueError("strict projection unavailable")
        report["policy"] = policy
    for name in ("windows", "sidecar"):
        proposal = projection["choices"][name]
        report[name] = choice(proposal["proposed"])
        report[name+"_skip"] = proposal["skip"]
    validate(report, now)
    if redirected(directory) or directory.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("private directory required")
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / f"projection-{tick}.json"
    try:
        inv.save(path, dict(projection=report, sha256=inv.digest(inv.encode(report))))
    except FileExistsError:
        pass
    original = read_projection(path, now)
    if dict(original, sampled=report["sampled"]) != report:
        raise ValueError("existing projection differs")
    return original


def outcome(report: dict, records: list[dict], now: int) -> str:
    """A matching intent alone cannot certify a completed download or migration."""
    validate(report, now)
    tick = report["tick"]
    if now-tick >= 7*schedule.DAY:
        return "expired"
    if now < tick:
        return "pending"
    rows = [r for r in records if tick//1800 == r["start"]//1800]
    if len(rows) > 1:
        raise ValueError("duplicate interval")
    if report["selection"] != "same_task":
        return "no_common_task"
    if not rows:
        return "missing" if now >= (tick//1800+1)*1800 else "pending"
    item = rows[0]
    expected = report["windows"]
    if item["start"] > now or item.get("end", 0) > now:
        raise ValueError("future receipt")
    if not tick <= item["start"] < tick+60:
        return "off_tick"
    pair = expected["layout"] == schedule.PAIR
    if (inv.digest(item["task_id"].encode("ascii")) != expected["task"]
            or item["mode"] != ("calibration" if pair else "isolated")):
        return "different_task"
    if item["reserved"] is not None and item["reserved"] != expected["cost"]:
        return "drift"
    if item["status"] != {"renew": "renewed", "test": "isolated_complete",
                          schedule.PAIR: "calibration_complete"}[expected["layout"]]:
        return "incomplete"
    if (item["level"] != ("CAL" if pair else "L2") or item["reserved"] != expected["cost"]
            or item["observed"] != expected["cost"] or pair and item.get("calibration_layout") != schedule.PAIR
            or item["environment"]["executor"] != report["executor"]
            or inv.digest(inv.encode(item["environment"])) != report["environment"]):
        return "drift"
    return "matched_calibration" if pair else "matched_execution"


def selection_gap(report: dict) -> tuple[str, str, str]:
    """Describe a validated disagreement using only the two recorded choices."""
    def label(name: str) -> str:
        job = report[name]
        if job is None:
            return report[name+"_skip"]
        return "calibrate" if job["layout"] == schedule.PAIR else job["layout"]

    windows, sidecar = label("windows"), label("sidecar")
    if report["selection"] == "both_idle":
        reason = "both_idle"
    elif report["windows"] is None:
        reason = "windows_skipped"
    elif report["sidecar"] is None:
        reason = "sidecar_skipped"
    elif windows != sidecar:
        reason = "different_layout"
    elif report["windows"]["task"] != report["sidecar"]["task"]:
        reason = "different_identity"
    else:
        raise ValueError("unexplained selection mismatch")
    return reason, windows, sidecar


def summary(directory: Path, now: int, *, strict_shared: bool = False) -> dict:
    if redirected(directory):
        raise ValueError("invalid directory")
    records = rotation.qualification.history(rotation.HOME / "rotation", now)
    counts = {}
    gaps: Counter[tuple[str, str, str]] = Counter()
    for path in directory.glob("projection-*.json"):
        report = read_projection(path, now)
        if strict_shared != (report.get("policy") == "strict_shared"):
            raise ValueError("mixed dispatch policies")
        if report["tick"] <= now-7*schedule.DAY:
            continue
        status = outcome(report, records, now)
        if strict_shared and status in ("matched_execution", "matched_calibration"):
            status = "receipt_only"
        counts[status] = counts.get(status, 0)+1
        if status == "no_common_task":
            gaps[selection_gap(report)] += 1
    details = [dict(reason=reason, windows=windows, sidecar=sidecar, count=count)
               for (reason, windows, sidecar), count in sorted(gaps.items())]
    return dict(counts=counts, selection_gaps=details, apply=False, migration_authorized=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", action="store_true", help="write one local forecast only")
    parser.add_argument("--strict-shared", action="store_true", help="separate common-window shadow audit")
    parser.add_argument("--environment-pin", help="required for strict shared recording")
    args = parser.parse_args()
    try:
        result = {}
        directory = STRICT_ROOT if args.strict_shared else ROOT
        if (args.environment_pin is not None) != (args.record and args.strict_shared):
            raise ValueError("unexpected or missing environment pin")
        if args.strict_shared:
            result.update(policy="strict_shared", apply=False, production_samples=0, migration_authorized=False)
        if args.record:
            if args.strict_shared and (not HASH.fullmatch(args.environment_pin) or int(time.time()) >= LAST_TICK):
                raise ValueError("invalid pin or expired schedule")
            snapshot = dynamic.audit(sidecar=True, check_environment=True, half_hour=True,
                                     strict_shared=args.strict_shared)
            result["projection"] = capture(snapshot, int(time.time()), directory,
                                           environment_pin=args.environment_pin)
        result["history"] = summary(directory, int(time.time()), strict_shared=args.strict_shared)
        print(json.dumps(result, sort_keys=True))
    except dynamic.INPUT_ERRORS:
        raise SystemExit("CFIP_DISPATCH_AUDIT=BLOCKED projection or receipt unavailable") from None
