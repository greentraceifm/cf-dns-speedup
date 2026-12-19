"""Read-only V3.3 inventory and budget replay. No measurement or DNS update."""
import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import time
from typing import Iterator

import cfip_rotation as rotation
import cfip_dispatch_replay as replay
import cfip_schedule
import cfip_qualification
from cfip_health import validated_slots
from cfip_v2_shadow import pool

INPUT_ERRORS = (ValueError, TypeError, KeyError, OSError, ArithmeticError, AttributeError, IndexError)


class AuditError(ValueError):
    """Only local stage names may cross the CLI boundary."""


@contextmanager
def audit_stage(name: str) -> Iterator[None]:
    try:
        yield
    except INPUT_ERRORS:
        raise AuditError(name) from None


def budget(size: int, hot: int) -> dict:
    """Compare four-leg calibration with hypothetical two-leg renewal."""
    if size not in (40, 80) or hot not in (1, 3, 5):
        raise ValueError("unsupported comparison")
    # Renew at age five hours. The busiest calendar day can contain five renewals.
    demand = hot * 5 * size
    return dict(schema="cfip.budget.v1", hot=hot, group_MiB=size, screening_MiB=720/4,
                daily_renewal_MiB=demand, renewal_gap_MiB=max(0, demand-600),
                fault_reserve_MiB=200, other_MiB=44, apply=False)


def snapshot(manifests: list, slots: dict, now: int, attempts: list) -> dict:
    validated_slots(slots)
    data = pool(manifests, slots, now, dynamic=True)
    rows = [dict(ip=r["ip"], rank=r["rank"], epoch=now-r["age_s"]) for r in data["retained"]]
    data["isolated"] = rotation.shortlist(rows, slots, attempts, now)["candidates"]
    latest = rotation.latest_attempts(attempts, now)
    tasks = []
    for row in rotation.queue(rows, attempts, now, dynamic=True):
        ip = row["ip"]
        expiry = rotation.renewal_expiry(latest.get(ip, {}), now)
        tasks.append(dict(ip=ip, rank=row["rank"], task_id=f"l2:{now//1800}:{ip}",
                          reason="renew" if expiry > now else "test", expires=expiry))
    data["queue"] = tasks
    data["production_qualified"] = None
    return data


def reconciled_l2(qualification: dict) -> list[dict]:
    """Only the ledger can establish a current L2 floor, including at readback."""
    if qualification["current_calibration"] is None:
        return []
    rows = [dict(ip=r["ip"], minimum_MiBps=r["last_floor_MiBps"], expires=r["l2_expires"])
            for r in qualification["candidates"] if r["isolated"]]
    if len(rows) != qualification["isolated"]:
        raise ValueError("inconsistent L2 count")
    return sorted(rows, key=lambda r: (-r["minimum_MiBps"], -r["expires"], r["ip"]))


def common_tick(manifests: list, slots: dict, attempts: list, now: int, reserved: int,
                *, half_hour: bool = False) -> dict | None:
    """Project the next shared or half-hour tick. Never assume a budget reset."""
    day = (now+28800)//cfip_schedule.DAY*cfip_schedule.DAY-28800
    ticks = range(day+600, day+cfip_schedule.DAY, 1800)
    tick = next((t for t in ticks if t > now and (half_hour or cfip_schedule.windows_task(t))), None)
    if tick is None:
        return None
    # Rebuild from manifests: expiry, task IDs and renewal priority can all change.
    due = snapshot(manifests, slots, tick, attempts)["queue"]
    return dict(now=tick, active=slots["auto"], due=due, reserved=reserved,
                calibration_layout=cfip_schedule.PAIR,
                last_start=max((a["start"] for a in attempts), default=0))


def compare_sidecar(inputs: dict, local: dict, *, sampled_at: int | None = None,
                    strict_shared: bool = False) -> dict:
    """Ask .110 to evaluate the same frozen input in memory, without installing a scheduler."""
    code = Path(cfip_schedule.__file__).read_bytes()
    encoded = json.dumps(inputs, allow_nan=False, sort_keys=True).encode("ascii")
    policy = Path(replay.__file__).read_bytes() if strict_shared else b""
    if len(encoded) > 16384 or len(code)+len(policy) > 32768:
        raise ValueError("oversized dispatch")
    digest = hashlib.sha256(code + (b"\0"+policy if strict_shared else b"")).hexdigest()
    comparison = cfip_schedule.dispatch_replay(inputs)
    selected = inputs.get("calibration_layout", cfip_schedule.ABBA)
    if comparison[selected]["dispatch"] != local or local["apply"] is not False:
        raise ValueError("local dispatch drift")
    if strict_shared:
        if selected != cfip_schedule.PAIR or not policy:
            raise ValueError("invalid shared layout")
        comparison[selected]["dispatch"]["choices"]["sidecar"] = replay.strict_choice(
            inputs["now"], local, inputs["reserved"])
    # Keep data separate from executable bytes, including when a candidate has unusual fields.
    payload = (b"import hashlib,json,time,sys,types\nmodule=" + repr(code).encode("ascii")
               + b"\npolicy=" + repr(policy).encode("ascii")
               + b"\ndata=" + repr(encoded).encode("ascii") + b"""
planner = sys.modules["cfip_schedule"] = types.ModuleType("cfip_schedule")
exec(compile(module, "cfip_schedule.py", "exec"), vars(planner))
inputs = json.loads(data)
layouts = planner.dispatch_replay(inputs)
if policy:
    scope = {"__name__": "cfip_dispatch_replay"}
    exec(compile(policy, "cfip_dispatch_replay.py", "exec"), scope)
    dispatch = layouts[planner.PAIR]["dispatch"]
    dispatch["choices"]["sidecar"] = scope["strict_choice"](inputs["now"], dispatch, inputs["reserved"])
    module += b"\\0" + policy
print(json.dumps(dict(epoch=int(time.time()), sha256=hashlib.sha256(module).hexdigest(),
                      layouts=layouts)))
""")
    remote = json.loads(rotation.source._read_bytes(
        rotation.source.SIDECAR+"python3 -I -B -", payload=payload, timeout=30))
    clock = inputs["now"] if sampled_at is None else sampled_at
    if (remote["sha256"] != digest or rotation.inv.encode(remote["layouts"]) != rotation.inv.encode(comparison)
            or type(remote["epoch"]) is not int or abs(remote["epoch"]-clock) > 90):
        raise ValueError("sidecar dispatch drift")
    proposals = comparison[selected]["dispatch"]["choices"]
    old = proposals["windows"]["proposed"]
    new = proposals["sidecar"]["proposed"]
    selection = "both_idle" if old is None and new is None else "same_task" if old == new else "different"
    if strict_shared:
        return dict(schema="cfip.dispatch.strict.v1", runtime="MATCH", sha256=digest, epoch=remote["epoch"],
                    policy="strict_shared", choices=proposals, projected=sampled_at is not None,
                    tick=inputs["now"], apply=False, selection=selection)
    return dict(schema="cfip.dispatch.audit.v1", runtime="MATCH", sha256=digest, epoch=remote["epoch"],
                coverage_replay=comparison[selected]["coverage"],
                layouts={key: dict(coverage=row["coverage"],
                                   choice=row["dispatch"]["choices"]["sidecar"])
                         for key, row in comparison.items()},
                projected=sampled_at is not None, tick=inputs["now"],
                selection=selection, apply=False)


def audit(*, sidecar: bool = False, check_environment: bool = False,
          review: Path | None = None, review_pin: str | None = None,
          half_hour: bool = False, strict_shared: bool = False) -> dict:
    if strict_shared and not (half_hour and sidecar and check_environment):
        raise ValueError("shared projection requires checked half-hour audit")
    if (review is None) != (review_pin is None):
        raise ValueError("incomplete review")
    reviewed = None
    if review is not None:
        reviewed = json.loads(rotation.inv.bounded(review))
        if not isinstance(reviewed, dict) or rotation.inv.digest(rotation.inv.encode(reviewed)) != review_pin:
            raise ValueError("unverified review")
    with audit_stage("slots_start"):
        _, stamp, occupied = rotation.source.read_live_slots()
        slots = {name: str(ip) for name, ip in occupied.items()}
    with audit_stage("environment_start"):
        current = rotation.current_environment(slots["auto"]) if check_environment or reviewed is not None else None
    with audit_stage("budget"):
        raw = rotation.read_budget()
        now = int(time.time())
        reserved = cfip_schedule.ledger(raw, now)
    if abs(now-stamp) > 90:
        raise AuditError("clock")
    with audit_stage("inventory"):
        history = rotation.collector.verified_history(rotation.HOME / "inventory", now)
        if not history:
            raise ValueError("no delivery")
        manifests = [p["inventory"] for _, p in history]
    with audit_stage("rotation"):
        attempts = rotation.previous_runs(rotation.HOME / "rotation", now)
        if strict_shared and (cfip_schedule.protected_time(now)
                              or any(a["status"] == "unconfirmed" for a in attempts)):
            raise ValueError("projection unavailable")
        data = snapshot(manifests, slots, now, attempts)
    expiry = {r["ip"]: r["expires"] for r in data["retained"]}
    latest = rotation.latest_attempts(attempts, now)
    last = max((a["start"] for a in attempts), default=0)
    data["reserved_bytes"] = reserved
    inputs = dict(now=now, active=slots["auto"], due=data["queue"], reserved=reserved, last_start=last,
                  calibration_layout=cfip_schedule.PAIR)
    data["dispatch"] = cfip_schedule.queues(**inputs)
    if sidecar:
        with audit_stage("sidecar"):
            data["sidecar_audit"] = compare_sidecar(inputs, data["dispatch"], strict_shared=strict_shared)
        forecast = common_tick(manifests, slots, attempts, now, reserved, half_hour=half_hour)
        data["common_tick_projection"] = None
        if forecast is not None:
            planned = cfip_schedule.queues(**forecast)
            with audit_stage("sidecar_projection"):
                comparison = compare_sidecar(forecast, planned, sampled_at=now, strict_shared=strict_shared)
            data["common_tick_projection"] = dict(comparison, choices=comparison.get("choices", planned["choices"]),
                                                  sampled_at=now, reserved_bytes=reserved,
                                                  input_sha256=rotation.inv.digest(rotation.inv.encode(forecast)))
        if half_hour:
            data["half_hour_projection"] = data.pop("common_tick_projection")
    with audit_stage("legacy"):
        live = rotation.production_status()
    if current is not None:
        with audit_stage("environment_end"):
            checked = rotation.current_environment(slots["auto"])
        if checked != current:
            raise AuditError("environment_changed")
        with audit_stage("slots_end"):
            _, end, after = rotation.source.read_live_slots()
        if occupied != after or not stamp <= end <= stamp+180 or abs(end-time.time()) > 90:
            raise AuditError("slots_changed_or_stale")
        # Expire observations at readback, even when the review spans a TTL boundary.
        sampled = now
        now = max(now, end, int(time.time()))
        if strict_shared:
            with audit_stage("projection_readback"):
                if (live["final"] >= 3 or cfip_schedule.protected_time(now)
                        or (now+28800)//cfip_schedule.DAY != (sampled+28800)//cfip_schedule.DAY
                        or raw != rotation.read_budget()
                        or attempts != rotation.previous_runs(rotation.HOME / "rotation", now)
                        or history != rotation.collector.verified_history(rotation.HOME / "inventory", now)):
                    raise ValueError("projection drift")
    with audit_stage("qualification"):
        data["qualification"] = cfip_qualification.compare(
            cfip_qualification.history(rotation.HOME / "rotation", now), data["retained"], slots, now, live["final"],
            reviewed=reviewed, current=current, review_pin=review_pin)
        data["isolated"] = reconciled_l2(data["qualification"])
        data["isolated_environment_checked"] = current is not None
        isolated = [dict(r, inventory_expires=expiry[r["ip"]]) for r in data["isolated"]
                    if rotation.renewal_expiry(latest.get(r["ip"], {}), now) == r["expires"]
                    and latest[r["ip"]]["renewal_environment"] == current]
    data["thresholds"] = [
        dict(minimum_MiBps=cut, inventory=sum(r["minimum"] >= cut for r in data["retained"]),
             isolated=sum(r["minimum_MiBps"] >= cut for r in data["isolated"]))
        for cut in (6.5, 4.0, 3.5, 2.0)]
    data["renewal_replay"] = [
        cfip_schedule.plan(now, isolated, reserved, last, mode) for mode in ("windows", "sidecar")]
    data["replay_current_slots"] = []
    for i, m in enumerate(manifests, 1):
        frame = pool(manifests[:i], slots, m["completed"], dynamic=True)
        data["replay_current_slots"].append(dict(cycle=m["cycle"], count=len(frame["retained"]),
                                                   gap=frame["minimum_gap"]))
    data["budget_replay"] = [budget(size, hot) for size in (80, 40) for hot in (1, 3, 5)]
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", action="store_true", required=True)
    parser.add_argument("--compare-sidecar", action="store_true", help="run the planner only on .110")
    parser.add_argument("--check-environment", action="store_true", help="verify live VM36 fingerprints twice")
    parser.add_argument("--review", type=Path, help="independent review JSON for read-only replay")
    parser.add_argument("--review-pin", help="canonical digest obtained independently from the reviewer")
    args = parser.parse_args()
    try:
        print(json.dumps(audit(sidecar=args.compare_sidecar, check_environment=args.check_environment,
                               review=args.review, review_pin=args.review_pin), sort_keys=True, allow_nan=False))
    except AuditError as exc:
        raise SystemExit(f"CFIP_DYNAMIC=BLOCKED stage={exc}") from None
    except INPUT_ERRORS:
        raise SystemExit("CFIP_DYNAMIC=BLOCKED unverified input") from None
