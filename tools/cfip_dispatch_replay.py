"""Compare dispatch policies on synthetic Beijing days. No live I/O or receipts."""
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
    return dict(**choices, aligned=aligned, shared_only=shared, reserved_slots=protected)


def replay(now: int, demand: str) -> dict:
    """Contrast priority alone with all-day coverage under separate rolling budgets."""
    if demand not in ("empty", "test", "renew") or type(now) is not int or now < schedule.DAY:
        raise ValueError("invalid replay")
    day = (now+28800)//schedule.DAY*schedule.DAY-28800
    policies = ("windows", "sidecar", "aligned", "shared_only", "reserved_slots")
    used = dict.fromkeys(policies, 0)
    last = dict.fromkeys(policies, 0)
    metrics = {k: dict(calibrate=[], test=0, renew=0, shared_calibrations=0, shared_candidates=0,
                       budget_skips=0, missed_urgent=0) for k in policies}
    for tick in range(day+600, day+schedule.DAY, 1800):
        # A fresh hypothetical demand at each tick. No successful renewals assumed.
        ip = f"192.0.2.{2+(tick-day)//1800}"
        due = [] if demand == "empty" else [dict(
            ip=ip, reason=demand, expires=tick+900 if demand == "renew" else 0,
            task_id=f"l2:{tick//1800}:{ip}")]
        proposals = {name: compare_tick(tick, due, used[name], last[name])[name] for name in policies}
        reference = proposals["windows"]["proposed"]
        for name, row in metrics.items():
            proposal = proposals[name]
            job = proposal["proposed"]
            if demand == "renew" and not schedule.protected_time(tick) and (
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
                row[job["reason"]] += 1
            if job == reference:
                key = "shared_calibrations" if "calibration_layout" in job else "shared_candidates"
                row[key] += 1
    return {k: dict(v, planned_bytes=used[k]) for k, v in metrics.items()}


def report(now: int) -> dict:
    return dict(schema="cfip.dispatch.replay.v1", simulated=True, apply=False,
                migration_authorized=False, production_samples=0,
                scenarios={kind: replay(now, kind) for kind in ("empty", "test", "renew")})


if __name__ == "__main__":
    print(json.dumps(report(int(time.time())), sort_keys=True))
