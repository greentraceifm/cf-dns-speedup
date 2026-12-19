"""Join scheduled Windows calls to immutable forecasts and verified receipts locally."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import time
from xml.etree import ElementTree

import cfip_dispatch_audit as audit
import cfip_rotation_watch as watch


def sleep_windows(raw: bytes, now: int) -> list[tuple[float, float]]:
    """Only a paired system event can establish sleep across a whole call window."""
    if len(raw) > 2**20:
        raise ValueError("oversized power history")
    root = ElementTree.fromstring(raw)
    windows = []
    if root.tag != "Events":
        raise ValueError("power envelope")
    for event in root:
        system = event.find("{*}System")
        if (system is None or system.find("{*}Provider").get("Name") != "Microsoft-Windows-Power-Troubleshooter"
                or system.findtext("{*}EventID") != "1" or system.findtext("{*}Channel") != "System"):
            raise ValueError("power source")
        pair = []
        for key in ("SleepTime", "WakeTime"):
            field, = event.findall(f"{{*}}EventData/{{*}}Data[@Name='{key}']")
            if not field.text or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,7})?Z", field.text):
                raise ValueError("power timestamp")
            # Windows FILETIME has a seventh decimal. Round sleep up, not down.
            stamp = datetime.fromisoformat(field.text[:-1] + "+00:00").timestamp()
            pair.append(stamp + (0.000001 if key == "SleepTime" and len(field.text) > 27
                                 and field.text[-2] != "0" else 0))
        start, end = pair
        if not 0 < start < end <= now+1:
            raise ValueError("power range")
        windows.append((start, end))
    windows.sort()
    if any(a[1] > b[0] for a, b in zip(windows, windows[1:])):
        raise ValueError("overlapping power records")
    return windows


def windows_power(now: int) -> list[tuple[float, float]]:
    if os.name != "nt":
        raise ValueError("requires Windows")
    since = datetime.fromtimestamp(now-7*audit.schedule.DAY, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    query = ("*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] "
             f"and EventID=1 and TimeCreated[@SystemTime >= '{since}']]]")
    exe = Path(os.environ["SystemRoot"]) / "System32" / "wevtutil.exe"
    raw = subprocess.check_output([str(exe), "qe", "System", "/q:"+query, "/f:xml",
                                   "/e:Events", "/uni:true", "/c:257"], timeout=15, stderr=subprocess.DEVNULL)
    windows = sleep_windows(raw, now)
    if len(windows) > 256:
        raise ValueError("truncated power history")
    return windows


def coverage(row: dict, tick: int, now: int, windows: list[tuple[float, float]]) -> str:
    if row["status"] == "no_invocation_record":
        if row["receipt_present"]:
            return "unlinked_receipt"
        if now < tick+300:
            return "window_open"
        if any(start <= tick and tick+300 <= end for start, end in windows):
            return "sleep_covered"
        return "unknown_gap"
    if row["status"] == "no_terminal_record":
        return "missing_terminal"
    if row["requires_review"]:
        return "review_required"
    if row["intent_present"] != row["receipt_present"]:
        return "unlinked_receipt"
    return row["status"]


def timing(row: dict) -> str:
    """Describe local timestamps only. Never attribute an unlinked receipt to a call."""
    delay = row.get("intent_delay_s")
    if delay is not None and not 0 <= delay < 300:
        return "outside_call_window"
    if "call_delay_s" not in row:
        return "orphan_intent" if delay is not None else "no_start"
    if delay is None:
        return "start_only" if row["status"] == "no_terminal_record" else "no_intent"
    if not row.get("intent_present") or row["requires_review"] or row["status"] != row["receipt_status"]:
        return "unverified_timing"
    if delay < row["call_delay_s"]:
        raise ValueError("intent predates invocation")
    if row["call_delay_s"] >= 60:
        return "late_start"
    return "late_intent" if delay >= 60 else "first_minute"


def joint_choice(old: dict | None, strict: dict | None, pin: str) -> str:
    """Compare validated forecasts only against their own planner version."""
    code = Path(audit.schedule.__file__).read_bytes()
    policy = Path(audit.dynamic.replay.__file__).read_bytes()
    executor = audit.rotation.executor_digest()
    for projection, module in ((old, code), (strict, code+b"\0"+policy)):
        if projection and (projection["environment"] != pin or projection["executor"] != executor
                           or projection["planner"] != audit.inv.digest(module)):
            return "version_drift"
    if old is None or strict is None:
        return "missing_projection"
    if old["inputs"] != strict["inputs"]:
        return "different_inputs"
    if any(old[k] != strict[k] for k in ("tick", "reserved", "windows", "windows_skip")):
        raise ValueError("conflicting Windows forecasts for identical inputs")
    if old["selection"] == strict["selection"] == "same_task":
        return "same_task"
    return "no_common_task"


def projection_at(directory: Path, tick: int, now: int, strict: bool) -> dict | None:
    path = directory / f"projection-{tick}.json"
    if watch.redirected(path):
        raise ValueError("redirected projection")
    if not path.exists():
        return None
    forecast = audit.read_projection(path, now)
    if strict != (forecast.get("policy") == "strict_shared"):
        raise ValueError("mixed dispatch policies")
    return forecast


def report(home: Path, now: int, *, days: int = 1, power: bool = False,
           since: int | None = None, strict_shared: bool = False, joint_pin: str | None = None) -> dict:
    if type(days) is not int or not 1 <= days <= 7 or (
            since is not None and (type(since) is not int or not 0 < since <= now)):
        raise ValueError("invalid audit range")
    windows = windows_power(now) if power else []
    journal, state = watch.directories(home)
    directory = home / ("dispatch-strict-shared" if strict_shared else "dispatch-audit")
    other = home / "dispatch-strict-shared"
    if joint_pin is not None and (strict_shared or not audit.HASH.fullmatch(joint_pin)
                                  or not other.is_dir() or watch.redirected(other)):
        raise ValueError("invalid paired policy audit")
    if not state.is_dir() or not directory.is_dir() or watch.redirected(directory):
        raise ValueError("missing local evidence")
    watch.check_record_paths(state)
    records = audit.rotation.qualification.history(state, now)
    by_interval = {item["start"] // 1800: item for item in records}
    if len(records) != len(by_interval):
        raise ValueError("duplicate interval")
    day = (now + 28800) // audit.schedule.DAY * audit.schedule.DAY - 28800
    rows = []
    counts: Counter[str] = Counter()
    starts = range(day-(days-1)*audit.schedule.DAY, day+1, audit.schedule.DAY)
    calls = ((base, call) for base in starts
             for call in watch.read_day(home, min(now, base+audit.schedule.DAY-1)))
    for base, call in calls:
        tick = base + call["hour"] * 3600 + 2400
        if since is not None and tick < since:
            continue
        forecast = projection_at(directory, tick, now, strict_shared)
        receipt = by_interval.get(tick // 1800)
        row = dict(call, comparison="no_projection", receipt_present=receipt is not None,
                   date=datetime.fromtimestamp(tick, watch.BEIJING).date().isoformat())
        if forecast:
            row["comparison"] = audit.outcome(forecast, records, now)
            if forecast["selection"] != "same_task":
                reason, win_job, sidecar = audit.selection_gap(forecast)
                row["gap"] = dict(reason=reason, windows=win_job, sidecar=sidecar)
        if joint_pin is not None:
            strict = projection_at(other, tick, now, True)
            joint = joint_choice(forecast, strict, joint_pin)
            row["joint_selection"] = joint
            if strict and strict["selection"] != "same_task":
                reason, win_job, sidecar = audit.selection_gap(strict)
                row["strict_gap"] = dict(reason=reason, windows=win_job, sidecar=sidecar)
            if joint != "same_task":
                row["comparison"] = joint
            elif audit.outcome(strict, records, now) != row["comparison"]:
                raise ValueError("conflicting execution evidence")
        if receipt:
            reserved, observed = receipt["reserved"], receipt["observed"]
            if ((reserved is not None and (type(reserved) is not int or not 0 <= reserved <= audit.schedule.LIMIT))
                    or (observed is not None and (type(observed) is not int or reserved is None
                                                  or not 0 <= observed <= reserved))):
                raise ValueError("invalid byte accounting")
            status = receipt["status"]
            if status not in watch.NORMAL | watch.FAILED:
                raise ValueError("unknown receipt status")
            row.update(intent_delay_s=receipt["start"] - tick, receipt_status=status,
                       reserved_bytes=reserved, observed_bytes=observed)
        if call["status"] != "no_invocation_record":
            start = watch.load(journal / f"start-{tick}.json")
            row["call_delay_s"] = start["started"] - tick
            if joint_pin is not None and start["environment_sha256"] != joint_pin:
                row["comparison"] = "version_drift"
            elif joint_pin is None and forecast and start["environment_sha256"] != forecast["environment"]:
                raise ValueError("invocation environment changed")
        row["timing"] = timing(row)
        if row["timing"] in {"first_minute", "late_start", "late_intent"}:
            row["start_to_intent_s"] = row["intent_delay_s"] - row["call_delay_s"]
        # A receipt without a terminal can be historical or interrupted.
        if row["comparison"] in ("matched_execution", "matched_calibration"):
            if row["timing"] != "first_minute":
                row["comparison"] = "unconfirmed_invocation"
        row["coverage"] = coverage(row, tick, now, windows)
        counts[row["comparison"]] += 1
        rows.append(row)
    return dict(schema="cfip.dispatch.evidence.v1", day=datetime.fromtimestamp(now, watch.BEIJING).date().isoformat(),
                policy="joint" if joint_pin is not None else "strict_shared" if strict_shared else "sidecar",
                rows=rows, counts=dict(counts), apply=False, migration_authorized=False,
                days=days, since=since, power_checked=power, coverage=dict(Counter(r["coverage"] for r in rows)),
                timing=dict(Counter(r["timing"] for r in rows)),
                scheduler_wake_verified=False, production_samples=0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=1)
    parser.add_argument("--since", type=int, help="First eligible schedule tick, Unix seconds")
    parser.add_argument("--windows-power", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--strict-shared", action="store_true", help="compare only strict shared projections")
    mode.add_argument("--joint-pin", help="compare both policies once per invocation under this environment SHA256")
    args = parser.parse_args()
    try:
        print(json.dumps(report(watch.rotation.HOME, int(time.time()), days=args.days,
                                power=args.windows_power, since=args.since, strict_shared=args.strict_shared,
                                joint_pin=args.joint_pin),
                         sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, IndexError,
            ElementTree.ParseError, subprocess.SubprocessError):
        raise SystemExit("CFIP_DISPATCH_EVIDENCE=BLOCKED missing or conflicting evidence") from None
