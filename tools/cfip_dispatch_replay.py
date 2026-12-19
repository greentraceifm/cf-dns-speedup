"""Compare dispatch policies on synthetic or frozen Beijing days. No I/O or receipts."""
import hashlib
import json
import time

import cfip_schedule as schedule


def _select(result: dict, order: tuple[str, ...], remaining: int) -> dict:
    job = next((result["queues"][k][0] for k in order if result["queues"][k]), None)
    if job is None:
        return dict(skip="empty", proposed=None)
    if job["cost"] > remaining:
        return dict(skip="budget", proposed=None)
    return dict(skip=None, proposed=job)


def strict_choice(now: int, result: dict, reserved: int) -> dict:
    """Use the sidecar's own guards and queues. Never copy the Windows proposal."""
    baseline = result["choices"]["sidecar"]
    window = schedule.windows_task(now)
    if baseline["skip"] not in (None, "budget"):
        return baseline
    if not window:
        return dict(skip="off_tick", proposed=None)
    order = ("calibrate",) if window == "calibrate" else ("renew", "test")
    return _select(result, order, schedule.planning_limit(now, "sidecar")-reserved)


def compare_tick(now: int, due: list[dict], reserved: int, last_start: int, *,
                 busy: bool = False) -> dict:
    """Use the same inputs and sidecar budget for every alternative at this tick."""
    result = schedule.queues(now, "192.0.2.1", due, reserved, last_start,
                             busy=busy, calibration_layout=schedule.PAIR)
    choices = result["choices"]
    baseline = choices["sidecar"]
    window = schedule.windows_task(now)
    aligned = shared = protected = baseline
    if baseline["skip"] in (None, "budget"):
        remaining = schedule.planning_limit(now, "sidecar")-reserved
        if window:
            order = ("renew", "calibrate") if window == "calibrate" else ("renew", "test")
            aligned = shared = _select(result, order, remaining)
        else:
            shared = dict(skip="off_tick", proposed=None)
        # Protect future common slots without deducting the daytime reserve twice.
        minute = (now+28800) % schedule.DAY // 60
        later = sum(h*60+40 > minute for h in schedule.CALIBRATION_HOURS)
        later += 2*sum(h*60+40 > minute for h in schedule.CANDIDATE_HOURS)
        spare = schedule.SHADOW_LIMIT-reserved-later*schedule.GROUP
        order = ("calibrate",) if window == "calibrate" else ("renew", "test")
        protected = _select(result, order, min(remaining, spare))
    return dict(**choices, aligned=aligned, shared_only=shared, reserved_slots=protected,
                strict_shared=strict_choice(now, result, reserved))


def replay(now: int, demand: str) -> dict:
    """Contrast priority alone with all-day coverage under separate rolling budgets."""
    if demand not in ("empty", "test", "renew") or type(now) is not int or now < schedule.DAY:
        raise ValueError("invalid replay")
    day = (now+28800)//schedule.DAY*schedule.DAY-28800
    frames = []
    for tick in range(day+600, day+schedule.DAY, 1800):
        # Each tick introduces a fresh hypothetical candidate.
        ordinal = 2+(tick-day)//1800
        frames.append([tick, [] if demand == "empty" else [[ordinal, tick+900 if demand == "renew" else 0]]])
    return simulate(frames, 0, 0)["policies"]


def simulate(frames: list, reserved: int, last_start: int) -> dict:
    """Use anonymous candidate numbers. One attempt per address, no assumed wins."""
    if (not 1 <= len(frames) <= 48 or type(reserved) is not int or not 0 <= reserved <= schedule.LIMIT
            or type(last_start) is not int or not 0 <= last_start <= frames[0][0]):
        raise ValueError("invalid horizon")
    day = (frames[0][0]+28800)//schedule.DAY*schedule.DAY-28800
    policies = ("windows", "sidecar", "aligned", "shared_only", "reserved_slots", "strict_shared")
    used = dict.fromkeys(policies, reserved)
    last = dict.fromkeys(policies, last_start)
    assigned = {name: set() for name in policies}
    trace = hashlib.sha256()
    metrics = {k: dict(calibrate=[], test=0, renew=0, shared_calibrations=0, shared_candidates=0,
                       budget_skips=0, missed_urgent=0) for k in policies}
    for index, (tick, queue) in enumerate(frames):
        if (type(tick) is not int or tick % 1800 != 600 or tick >= day+schedule.DAY
                or tick != frames[0][0]+index*1800 or len(queue) > 25):
            raise ValueError("invalid tick")
        due = []
        for ordinal, expiry in queue:
            if (type(ordinal) is not int or not 2 <= ordinal <= 254 or type(expiry) is not int
                    or expiry != 0 and not schedule.FINISH < expiry-tick <= schedule.WINDOW):
                raise ValueError("invalid demand")
            ip = f"192.0.2.{ordinal}"
            due.append(dict(ip=ip, reason="renew" if expiry else "test", expires=expiry,
                            task_id=f"l2:{tick//1800}:{ip}"))
        if len({r["ip"] for r in due}) != len(due):
            raise ValueError("duplicate candidate")
        queues = {name: [r for r in due if r["ip"] not in assigned[name]] for name in policies}
        proposals = {name: compare_tick(tick, queues[name], used[name], last[name])[name] for name in policies}
        trace.update(json.dumps([tick, proposals], sort_keys=True, separators=(",", ":")).encode())
        reference = proposals["windows"]["proposed"]
        for name, row in metrics.items():
            proposal = proposals[name]
            job = proposal["proposed"]
            if any(r["reason"] == "renew" for r in queues[name]) and not schedule.protected_time(tick) and (
                    not job or job.get("reason") != "renew"):
                row["missed_urgent"] += 1
            if not job:
                row["budget_skips"] += int(proposal["skip"] == "budget")
                continue
            used[name] += job["cost"]
            last[name] = tick
            if "calibration_layout" in job:
                row["calibrate"].append((tick-day)//60)
            else:
                assigned[name].add(job["ip"])
                row[job["reason"]] += 1
            if job == reference:
                key = "shared_calibrations" if "calibration_layout" in job else "shared_candidates"
                row[key] += 1
    return dict(trace_sha256=trace.hexdigest(),
                policies={k: dict(v, planned_bytes=used[k]-reserved) for k, v in metrics.items()})


def report(now: int) -> dict:
    return dict(schema="cfip.dispatch.replay.v1", simulated=True, apply=False,
                migration_authorized=False, production_samples=0,
                scenarios={kind: replay(now, kind) for kind in ("empty", "test", "renew")})


if __name__ == "__main__":
    print(json.dumps(report(int(time.time())), sort_keys=True))
