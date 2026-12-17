"""Download-free renewal planning for the sidecar and Windows audit."""
import json
import re
import sys
from ipaddress import IPv4Address

DAY = 86400
GROUP = 40 * 1024**2
LIMIT = 1024**3
WINDOW = 3600
FINISH = 300


def queues(now: int, active: str, due: list[dict], reserved: int, last_start: int,
           *, busy: bool = False) -> dict:
    """Compare one dispatch at the current tick. Never consume a reservation."""
    if (any(type(n) is not int for n in (now, reserved, last_start)) or type(busy) is not bool
            or not 0 <= reserved <= LIMIT or not 0 <= last_start <= now
            or str(IPv4Address(active)) != active or len(due) > 25):
        raise ValueError("invalid dispatch snapshot")
    groups = dict(renew=[], calibrate=[dict(ip=active, task_id=f"cal:{now//1800}:{active}",
                                          cost=2*GROUP)], test=[])
    seen = {active}
    for row in due:
        ip, kind = row["ip"], row["reason"]
        if (kind not in ("renew", "test") or str(IPv4Address(ip)) != ip or ip in seen
                or row["task_id"] != f"l2:{now//1800}:{ip}" or type(row["expires"]) is not int
                or (kind == "renew" and not FINISH < row["expires"]-now <= WINDOW)
                or (kind == "test" and row["expires"] > now)):
            raise ValueError("invalid or duplicate task")
        seen.add(ip)
        groups[kind].append(dict(row, cost=GROUP if kind == "renew" else 2*GROUP))
    second = (now+28800) % DAY
    protected = second+350 >= DAY or (second+350 >= 255*60 and second < 305*60)
    stop = ("busy" if busy else "protected" if protected else
            "cooldown" if now-last_start < 1800 else None)
    # Alternate calibration and discovery; a due renewal takes priority.
    order = ("renew", "calibrate", "test") if now//1800 % 2 == 0 else ("renew", "test", "calibrate")
    choices = {}
    for name, tick, allowed in (("windows", second//60 % 180 == 40 and 6 <= second//3600 <= 21,
                                 ("renew", "test")), ("sidecar", second//60 % 30 == 10, order)):
        job = next((groups[k][0] for k in allowed if groups[k]), None)
        reason = stop or ("off_tick" if not tick else "empty" if not job else
                          "budget" if job["cost"]+reserved > LIMIT else None)
        choices[name] = dict(skip=reason, proposed=None if reason else job)
    return dict(schema="cfip.dispatch.v1", queues=groups, choices=choices, apply=False)


def ledger(raw: bytes, now: int) -> int:
    match = re.fullmatch(rb"([1-9][0-9]{9}) (0|[1-9][0-9]{0,9})\n", raw)
    if not match:
        raise ValueError("budget format")
    stamp, used = map(int, match.groups())
    if stamp > now or used > LIMIT:
        raise ValueError("budget range")
    return used if (stamp+28800)//DAY == (now+28800)//DAY else 0


def plan(now: int, candidates: list[dict], reserved: int, last_start: int,
         cadence: str) -> dict:
    """Plan one renewal per currently valid isolated observation, never future wins."""
    if (any(type(v) is not int for v in (now, reserved, last_start))
            or not 0 <= reserved <= LIMIT or not 0 <= last_start <= now
            or not isinstance(candidates, list) or len(candidates) > 25):
        raise ValueError("invalid snapshot")
    day = (now + 28800) // DAY * DAY - 28800
    if cadence == "windows":
        times = [day + h*3600 + 2400 for h in range(6, 22, 3)]
    elif cadence == "sidecar":
        times = list(range(day + 600, day + DAY, 1800))
    else:
        raise ValueError("unknown cadence")
    earliest = max(now, last_start+1800)
    tomorrow = [t+DAY for t in times if t+DAY >= earliest]
    times = [t for t in times if t >= earliest]
    jobs, gaps, seen = [], [], set()
    for row in sorted(candidates, key=lambda r: (min(r["expires"], r["inventory_expires"]),
                                                  r["expires"], r["ip"])):
        ip, expiry, inventory = row["ip"], row["expires"], row["inventory_expires"]
        if (str(IPv4Address(ip)) != ip or ip in seen or type(expiry) is not int
                or type(inventory) is not int or not now < expiry <= now+21600
                or not now < inventory <= now+2*DAY):
            raise ValueError("invalid candidate")
        seen.add(ip)
        deadline = min(expiry, inventory)
        start = next((t for t in times if expiry-WINDOW <= t and t+FINISH < deadline), None)
        if start is None or reserved+GROUP > LIMIT:
            reason = "budget" if start is not None else "no_slot"
            # Never assume a new day's budget or count deferred jobs as scheduled.
            if start is None and any(expiry-WINDOW <= t and t+FINISH < deadline for t in tomorrow):
                reason = "next_day"
            gaps.append(dict(ip=ip, reason=reason, deadline=deadline))
            continue
        times.remove(start)
        reserved += GROUP
        jobs.append(dict(ip=ip, start=start, task_id=f"l2:{start//1800}:{ip}", deadline=deadline))
    return dict(schema="cfip.renewal.v1", cadence=cadence, jobs=jobs, gaps=gaps,
                planned_bytes=len(jobs)*GROUP, apply=False)


if __name__ == "__main__":
    try:
        print(json.dumps(plan(**json.load(sys.stdin)), sort_keys=True))
    except (ValueError, KeyError, TypeError, OSError, OverflowError):
        sys.exit("CFIP_SCHEDULE=BLOCKED invalid snapshot")
