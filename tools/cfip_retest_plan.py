"""Frozen, download-free comparison of the Windows schedule and a half-hour planner."""
from collections import Counter
import math

import cfip_qualification as q
import cfip_schedule as schedule


def midnight(stamp: int) -> int:
    return (stamp+28800)//schedule.DAY*schedule.DAY-28800


def candidate_limit(tick: int, calibrations: set[int]) -> int:
    """Protect every subsequent calibration, including each six-hour tranche."""
    later = sorted(t for t in calibrations if t > tick)
    limit = schedule.planning_limit(tick, "sidecar")
    for count, future in enumerate(later, 1):
        limit = min(limit, schedule.planning_limit(future, "sidecar")-count*schedule.GROUP)
    return limit


def retest_possible(tick: int, due: int, expiry: int, used: int, calibrations: set[int]) -> bool:
    """Keep the full retest chain if it can still fit, deferring tomorrow's decision."""
    tomorrow = midnight(tick)+schedule.DAY
    for future in range(tick+1800, expiry-schedule.FINISH, 1800):
        if schedule.protected_time(future):
            continue
        if future >= tomorrow:
            if future >= due and schedule.windows_task(future) != "calibrate":
                return True
            continue
        if future in calibrations:
            used += schedule.GROUP
        elif future >= due and used+2*schedule.GROUP <= candidate_limit(future, calibrations):
            return True
    return False


def replay(now: int, slots: dict, retained: list[dict], records: list[dict], current: dict,
           reserved: int, *, busy: bool = False, series_start: int = 0) -> dict:
    """Replay today's remaining ticks. No future wins, budget resets or new inventory."""
    q.validated_slots(slots)
    if (type(now) is not int or now <= 0 or type(reserved) is not int or not 0 <= reserved <= schedule.LIMIT
            or type(series_start) is not int or not 0 <= series_start <= len(records)
            or type(busy) is not bool or not q.calibration.valid_environment(current) or len(retained) > 25):
        raise ValueError("snapshot")
    active = slots["auto"]
    day = midnight(now)
    last = 0
    births = {row["ip"]: row["expires"]-2*schedule.DAY for row in retained}
    latest, roots, covered = {}, {}, set()
    for index, item in enumerate(sorted(records, key=lambda r: r["start"])):
        stamp = item["start"]
        if (item["schema"] != q.SCHEMA or type(stamp) is not int or not 0 <= now-stamp < 7*schedule.DAY
                or stamp//1800 <= last//1800 or item.get("end", stamp) > now):
            raise ValueError("ledger")
        last = stamp
        if index < series_start or q.environment_break(item, current):
            roots.clear()
            covered.clear()
            latest.clear()
            continue
        if item["mode"] != "isolated" or item.get("untested"):
            continue
        ip = item["ip"]
        if ip not in births or stamp < births[ip]:
            continue
        latest[ip] = item
        if (item["status"] != "isolated_complete" or item["level"] != "L2"
                or item["environment"] != current or item["samples"][0]["peer"] != active
                or item["floor"] < 3.5):
            roots.pop(ip, None)
            covered.discard(ip)
            continue
        if ip not in roots:
            roots[ip] = item
        elif stamp-roots[ip]["start"] >= q.TTL and midnight(stamp) > midnight(roots[ip]["end"]):
            covered.add(ip)

    deadlines, renewals, cross_day, fresh, gaps = {}, {}, {}, {}, {}
    full_rechecks = {}
    for row in retained:
        ip, expiry = row["ip"], row["expires"]
        floor = row["minimum"]
        if (str(q.source.project_ip(ip)) != ip or ip in slots.values() or ip in deadlines
                or type(expiry) is not int or not now < expiry <= now+2*schedule.DAY
                or type(row["rank"]) is not int or not 1 <= row["rank"] <= 25
                or type(floor) not in (float, int) or not math.isfinite(floor) or floor < 2):
            raise ValueError("inventory")
        deadlines[ip] = expiry
        prior = latest.get(ip)
        seed = roots.get(ip)
        if seed and floor >= 3.5 and ip not in covered and row["days"] < 2:
            due = max(midnight(seed["end"])+schedule.DAY, seed["start"]+q.TTL)
            if due+schedule.FINISH >= expiry:
                gaps[ip] = "inventory_deadline"
            else:
                cross_day[ip] = due
        if (prior and prior["status"] == "isolated_complete"
                and prior["samples"][0]["peer"] == active and prior["floor"] >= 2
                and prior["expires"] > now):
            renewals[ip] = prior["expires"]
        # Match the dynamic queue's final-hour revisit. Neither a partial
        # group nor a two-leg trial can seed another two-leg renewal.
        if (prior and prior["status"] in ("candidate_only", "renewed")
                and prior["level"] == "L2" and prior["environment"] == current
                and prior["floor"] >= 2 and prior["expires"] == prior["start"]+q.TTL):
            full_rechecks[ip] = prior["expires"]
        fresh[ip] = prior["start"]+q.TTL if prior else now

    # Keep a full next-day retest ahead of a trial that would break its evidence chain.
    jobs, used, assigned = [], reserved, set()
    skipped = Counter()
    cal_ticks = {day+h*3600+2400 for h in schedule.CALIBRATION_HOURS}
    for tick in range(day+600, day+schedule.DAY, 1800):
        if tick < now:
            continue
        if busy or schedule.protected_time(tick) or tick-last < 1800:
            skipped["busy" if busy else "protected" if schedule.protected_time(tick) else "cooldown"] += 1
            continue
        choices = []
        for row in retained:
            ip = row["ip"]
            if ip in assigned or tick+schedule.FINISH >= deadlines[ip]:
                continue
            renewal = renewals.get(ip, 0)
            if ip in cross_day:
                if tick >= cross_day[ip]:
                    choices.append((0, deadlines[ip], row["rank"], "cross_day", ip, 2))
                    continue
                if not schedule.FINISH < renewal-tick <= schedule.WINDOW or retest_possible(
                        tick, cross_day[ip], deadlines[ip], used, cal_ticks):
                    continue
            if schedule.FINISH < renewal-tick <= schedule.WINDOW:
                choices.append((1, min(renewal, deadlines[ip]), row["rank"], "renew", ip, 1))
            elif ip in full_rechecks and schedule.FINISH < full_rechecks[ip]-tick <= schedule.WINDOW:
                choices.append((2, min(full_rechecks[ip], deadlines[ip]), row["rank"], "test", ip, 2))
            elif ip not in cross_day and tick >= fresh[ip]:
                choices.append((3, deadlines[ip], row["rank"], "test", ip, 2))
        # The existing single-pair windows reserve a place for calibration even with no inventory.
        if tick in cal_ticks:
            choices.append((-1, tick+schedule.FINISH, 0, "calibrate", active, 1))
        if not choices:
            continue
        limit = schedule.planning_limit(tick, "sidecar")
        cal_limit = candidate_limit(tick, cal_ticks)
        affordable = [c for c in choices if used+c[-1]*schedule.GROUP <= limit and
                      (c[3] == "calibrate" or used+c[-1]*schedule.GROUP <= cal_limit)]
        if not affordable:
            skipped["budget"] += 1
            continue
        _, _, _, kind, ip, groups = min(affordable)
        cost = groups*schedule.GROUP
        tag = "cal" if kind == "calibrate" else "l2"
        jobs.append(dict(task_id=f"{tag}:{tick//1800}:{ip}", start=tick, reason=kind, cost=cost,
                         ip=ip, windows_slot=schedule.windows_task(tick)))
        if kind != "calibrate":
            assigned.add(ip)
        if kind == "renew" and ip in cross_day:
            gaps[ip] = "renewal_only"
        used += cost
        last = tick
    for ip, due in cross_day.items():
        if ip not in assigned:
            gaps[ip] = "next_day" if due >= day+schedule.DAY else "unscheduled"
    return dict(schema="cfip.retest.plan.v1", simulated=True, apply=False, production_samples=0,
                jobs=jobs, skipped=dict(skipped), cross_day_due=cross_day, cross_day_gaps=gaps,
                reserved_bytes=reserved, planned_bytes=used-reserved, combined_bytes=used)
