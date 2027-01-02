"""Download-free renewal planning for the sidecar and Windows audit."""
import json
import re
import sys
from ipaddress import IPv4Address

DAY = 86400
GROUP = 40 * 1024**2
LIMIT = 1024**3
WINDOW = 3600
# Include the SSH round trip, monitor lock and cleanup, not just the drill.
FINISH = 350
DISCOVERY = 210*60  # 03:30 Beijing, earliest daily trigger
SHADOW_LIMIT = LIMIT - (200 + 44) * 1024**2
ABBA = "active_calibration_v1"
PAIR = "active_pair_v1"
CANDIDATE_HOURS = (6, 9, 12, 15, 18, 21)
CALIBRATION_HOURS = (0, 2, 7, 10, 13, 16, 19)


def windows_task(epoch: int) -> str | None:
    """One Windows owner. A missed trigger cannot borrow a later slot."""
    hour, second = divmod((epoch+28800) % DAY, 3600)
    if not 2400 <= second < 2700 or protected_time(epoch):
        return None
    if hour in CALIBRATION_HOURS:
        return "calibrate"
    return "candidate" if hour in CANDIDATE_HOURS else None


def protected_time(epoch: int) -> bool:
    second = (epoch+28800) % DAY
    return second+FINISH >= DAY or (second+FINISH >= DISCOVERY and second < 305*60)


def planning_limit(epoch: int, cadence: str) -> int:
    if cadence == "windows":
        return SHADOW_LIMIT
    # Leave room for a calibration and a retest in each later daytime period.
    hour = (epoch+28800) % DAY // 3600
    return SHADOW_LIMIT - 4*GROUP*sum(hour < start for start in (6, 12, 18))


def queues(now: int, active: str, due: list[dict], reserved: int, last_start: int,
           *, busy: bool = False, calibration_layout: str = ABBA) -> dict:
    """Compare one dispatch at the current tick. Never consume a reservation."""
    if (any(type(n) is not int for n in (now, reserved, last_start)) or type(busy) is not bool
            or calibration_layout not in (PAIR, ABBA)
            or not 0 <= reserved <= LIMIT or not 0 <= last_start <= now
            or str(IPv4Address(active)) != active or len(due) > 25):
        raise ValueError("invalid dispatch snapshot")
    # Changing the planned layout must never create a second dispatch identity.
    calibration = dict(ip=active, task_id=f"cal:{now//1800}:{active}",
                       calibration_layout=calibration_layout,
                       cost=GROUP if calibration_layout == PAIR else 2*GROUP)
    groups = dict(renew=[], calibrate=[calibration], test=[])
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
    stop = ("busy" if busy else "protected" if protected_time(now) else
            "cooldown" if now-last_start < 1800 else None)
    # Alternate calibration and discovery; a due renewal takes priority.
    order = ("renew", "calibrate", "test") if now//1800 % 2 == 0 else ("renew", "test", "calibrate")
    choices = {}
    task = windows_task(now)
    windows = ("calibrate",) if task == "calibrate" else ("renew", "test")
    for name, tick, allowed in (("windows", task is not None, windows),
                                 ("sidecar", second//60 % 30 == 10, order)):
        job = next((groups[k][0] for k in allowed if groups[k]), None)
        if name == "windows" and task == "calibrate":
            job = dict(calibration, calibration_layout=PAIR, cost=GROUP)
        reason = stop or ("off_tick" if not tick else "empty" if not job else
                          "budget" if job["cost"]+reserved > planning_limit(now, name) else None)
        choices[name] = dict(skip=reason, proposed=None if reason else job)
    return dict(schema="cfip.dispatch.v1", queues=groups, choices=choices, apply=False)


def coverage_replay(now: int, active: str, candidate: str | None, *,
                    calibration_layout: str = ABBA) -> dict:
    """Synthetic saturation test. Charge every planned attempt, assume no wins."""
    day = (now+28800)//DAY*DAY-28800
    last = used = 0
    hours = []
    tests = 0
    for tick in range(day+600, day+DAY, 1800):
        due = [] if candidate is None else [dict(ip=candidate, reason="test", expires=0,
                                                task_id=f"l2:{tick//1800}:{candidate}")]
        choice = queues(tick, active, due, used, last,
                        calibration_layout=calibration_layout)["choices"]["sidecar"]
        job = choice["proposed"]
        if job is None:
            continue
        used += job["cost"]
        last = tick
        if job["ip"] == active:
            hours.append((tick-day)//3600)
        else:
            tests += 1
    return dict(schema="cfip.coverage.replay.v1", simulated=True, apply=False, ticks=48,
                calibration_layout=calibration_layout,
                max_pairs=len(hours)*(1 if calibration_layout == PAIR else 2),
                calibration_hours=hours, tests=tests, planned_bytes=used)


def dispatch_replay(inputs: dict) -> dict:
    """Compare mutually exclusive layouts on identical frozen tasks, without I/O."""
    candidate = next((row["ip"] for row in inputs["due"] if row["reason"] == "test"), None)
    return {layout: dict(dispatch=queues(**dict(inputs, calibration_layout=layout)),
                         coverage=coverage_replay(inputs["now"], inputs["active"], candidate,
                                                  calibration_layout=layout))
            for layout in (PAIR, ABBA)}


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
        times = [day + h*3600 + 2400 for h in CANDIDATE_HOURS]
    elif cadence == "sidecar":
        times = list(range(day + 600, day + DAY, 1800))
    else:
        raise ValueError("unknown cadence")
    times = [t for t in times if not protected_time(t)]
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
        available = [t for t in times if expiry-WINDOW <= t and t+FINISH < deadline]
        start = next((t for t in available if reserved+GROUP <= planning_limit(t, cadence)), None)
        if start is None:
            reason = "budget" if available else "no_slot"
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
