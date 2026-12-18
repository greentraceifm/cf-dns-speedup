"""Journal one scheduled invocation without changing the pinned download executor."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import time

import cfip_rotation as rotation

BEIJING = timezone(timedelta(hours=8))
LAST_TICK = int(datetime(2026, 12, 20, 21, 40, tzinfo=BEIJING).timestamp())
SCHEMA = "cfip.windows.invocation.v1"
SKIPS = {"off_tick", "protected", "reserve_target_met", "empty_inventory",
         "global_cooldown", "no_due_candidate", "budget"}
PREFLIGHT = {"environment_changed", "inventory_cycle_stale", "layout_unverified", "audit_format", "audit_api_dns",
             "audit_consumer_failed", "audit_unreviewed_loader", "audit_occupancy_unknown",
             "audit_invalid_evidence", "audit_unverified", "audit_transport", "audit_input",
             "snapshot_transport", "maintenance_check", "snapshot_inconsistent", "slot_identity",
             "snapshot_input", "slot_dns_auto", *(f"slot_dns_auto{i}" for i in range(1, 5))}
NORMAL = {"busy", "budget", "isolated_complete", "calibration_complete", "candidate_only", "renewed"}
FAILED = {"cleanup_failed", "transfer_failed", "transport_unknown", "rejected"}


def window(now: int) -> tuple[int, str | None]:
    tick = now // 3600 * 3600 + 2400
    return tick, rotation.schedule.windows_task(now) if tick <= LAST_TICK else None


def load(path: Path) -> dict:
    raw = rotation.inv.bounded(path)
    item = json.loads(raw)
    if type(item) is not dict or raw != rotation.inv.encode(item) + b"\n":
        raise ValueError("noncanonical record")
    return item


def checked_outcome(state: Path, entry: dict) -> dict:
    """A completed invocation must have the original executor's three matching records."""
    key = entry["tick"] // 1800
    intent = load(state / f"attempt-{key}.json")
    result = load(state / f"result-{key}.json")
    receipt = load(state / f"qualification-v1-{key}.json")
    cal = entry["task"] == "calibrate"
    if (not entry["started"] <= intent["start"] < entry["tick"] + 300
            or intent["mode"] != ("calibration" if cal else "isolated")
            or (cal and intent.get("calibration_layout") != rotation.schedule.PAIR)
            or ("environment" in result and rotation.inv.digest(
                rotation.inv.encode(result["environment"])) != entry["environment_sha256"])
            or result["status"] not in NORMAL | FAILED
            or rotation.inv.encode(receipt) != rotation.inv.encode(rotation.qualification.receipt(intent, result))):
        raise ValueError("receipt mismatch")
    return result


def prior_unresolved(root: Path, state: Path, tick: int, now: int) -> bool:
    """Validate earlier journal entries and stop after interruption or blocked work."""
    # Inspect both halves. A lost start must not hide an unresolved terminal.
    entries: dict[int, set[str]] = {}
    for path in root.iterdir():
        part, _, suffix = path.stem.partition("-")
        if part not in {"start", "end"}:
            continue
        previous = int(suffix)
        if (previous > tick or path.is_symlink() or not path.is_file()
                or path.name != f"{part}-{previous}.json"):
            raise ValueError("invalid invocation history")
        entries.setdefault(previous, set()).add(part)
    for previous, parts in entries.items():
        if previous == tick:
            if parts != {"start"}:
                raise ValueError("unexpected current terminal")
            continue
        if parts != {"start", "end"}:
            return True
        previous_tick, task = window(previous)
        if task is None or previous_tick != previous:
            raise ValueError("invalid invocation tick")
        start = load(root / f"start-{previous}.json")
        if (start.keys() != {"schema", "tick", "task", "started", "environment_sha256"}
                or start["schema"] != SCHEMA or type(start["tick"]) is not int
                or start["tick"] != previous or start["task"] != task
                or type(start["started"]) is not int or not previous <= start["started"] <= previous+299
                or not rotation.qualification.HASH.fullmatch(start["environment_sha256"])):
            raise ValueError("invalid invocation start")
        final = load(root / f"end-{previous}.json")
        if (final.keys() != start.keys() | {"ended", "intent_present", "status", "reason"}
                or any(type(final[k]) is not type(v) or final[k] != v for k, v in start.items())
                or type(final["ended"]) is not int or not start["started"] <= final["ended"] <= now
                or type(final["intent_present"]) is not bool
                or type(final["status"]) is not str or type(final["reason"]) is not str):
            raise ValueError("invalid invocation terminal")
        status, reason = final["status"], final["reason"]
        files = [state / f"{part}-{previous//1800}.json"
                 for part in ("attempt", "result", "qualification-v1")]
        if status == "blocked":
            return True
        if status == "skip" and reason in SKIPS and not final["intent_present"]:
            if any(item.exists() or item.is_symlink() for item in files):
                raise ValueError("unexpected records for skipped invocation")
            continue
        if status in NORMAL | FAILED and reason == "rotation_receipt" and final["intent_present"]:
            if checked_outcome(state, start)["status"] != status:
                raise ValueError("changed invocation outcome")
            if status in {"cleanup_failed", "transport_unknown"}:
                return True
            continue
        raise ValueError("unresolved invocation terminal")
    return False


def run_once(home: Path, pin: str) -> dict:
    now = int(time.time())
    tick, task = window(now)
    if task is None:
        return dict(status="skip", reason="expired" if tick > LAST_TICK else "off_tick")
    if not rotation.qualification.HASH.fullmatch(pin):
        raise ValueError("pin")
    root = home / "invocations"
    state = home / "rotation"
    if (home != rotation.HOME or not home.is_dir() or home.is_symlink() or root.is_symlink() or state.is_symlink()
            or root.resolve().parent != home.resolve() or state.resolve().parent != home.resolve()):
        raise ValueError("private state")
    root.mkdir(mode=0o700, exist_ok=True)
    start = dict(schema=SCHEMA, tick=tick, task=task, started=now, environment_sha256=pin)
    end_path = root / f"end-{tick}.json"
    if end_path.exists() or end_path.is_symlink():
        raise ValueError("existing terminal")
    # Atomic create-only publication also excludes a second caller before preflight.
    rotation.inv.save(root / f"start-{tick}.json", start)
    files = [state / f"{part}-{tick//1800}.json" for part in ("attempt", "result", "qualification-v1")]
    intent = files[0]
    terminal = dict(**start, status="blocked", reason="history")
    try:
        if not state.is_dir():
            raise ValueError("missing rotation history")
        attempts = rotation.previous_runs(state, now)
        try:
            unresolved = prior_unresolved(root, state, tick, now)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            unresolved = True
        if unresolved or any(path.exists() or path.is_symlink() for path in files) or any(
                r["status"] not in (NORMAL | FAILED) - {"cleanup_failed", "transport_unknown"} for r in attempts):
            terminal["reason"] = "prior_unresolved"
        elif window(int(time.time())) != (tick, task):
            terminal.update(status="skip", reason="off_tick")
        else:
            terminal["reason"] = "execution"
            result = rotation.run(True, scheduled=pin)
            status = result["status"]
            if status == "skip" and result["reason"] in SKIPS and not any(
                    path.exists() or path.is_symlink() for path in files):
                terminal.update(status=status, reason=result["reason"])
            elif status in NORMAL | FAILED:
                terminal["reason"] = "inconsistent_outcome"
                saved = checked_outcome(state, start)
                # The executor adds shadow_after to the return value after committing the receipt.
                if rotation.inv.encode(saved) == rotation.inv.encode(
                        {k: v for k, v in result.items() if k != "shadow_after"}):
                    terminal.update(status=status, reason="rotation_receipt")
            else:
                terminal["reason"] = "inconsistent_outcome"
    except rotation.PreflightError as exc:
        terminal["reason"] = str(exc) if str(exc) in PREFLIGHT else "preflight"
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        # The stage is public. Exception text and subprocess output are not.
        pass
    terminal.update(ended=int(time.time()), intent_present=intent.is_file())
    rotation.inv.save(end_path, terminal)
    return terminal


def read_day(home: Path, now: int) -> list[dict]:
    """Do not infer that the scheduler failed to wake from missing local files."""
    root = home / "invocations"
    state = home / "rotation"
    if (home.is_symlink() or root.is_symlink() or root.resolve().parent != home.resolve()
            or state.is_symlink() or state.resolve().parent != home.resolve()):
        raise ValueError("private state")
    day = (now+28800)//86400*86400-28800
    rows = []
    for hour in range(24):
        tick, task = window(day+hour*3600+2400)
        if not task or tick > now:
            continue
        row = dict(hour=hour, task=task, status="no_invocation_record")
        rows.append(row)
        beginning, end = (root / f"{part}-{tick}.json" for part in ("start", "end"))
        if beginning.is_symlink() or end.is_symlink():
            raise ValueError("invalid journal link")
        if not beginning.exists() and not end.exists():
            continue
        start = load(beginning)
        if (start.keys() != {"schema", "tick", "task", "started", "environment_sha256"}
                or start["schema"] != SCHEMA or type(start["tick"]) is not int
                or start["tick"] != tick or start["task"] != task
                or type(start["started"]) is not int or not tick <= start["started"] <= min(now, tick+299)
                or not rotation.qualification.HASH.fullmatch(start["environment_sha256"])):
            raise ValueError("invalid start")
        row["status"] = "no_terminal_record"
        if not end.exists():
            continue
        final = load(end)
        if (final.keys() != start.keys() | {"ended", "intent_present", "status", "reason"}
                or any(type(final[k]) is not type(v) or final[k] != v for k, v in start.items())
                or type(final["ended"]) is not int or not start["started"] <= final["ended"] <= now
                or type(final["intent_present"]) is not bool):
            raise ValueError("invalid terminal")
        status, reason = final["status"], final["reason"]
        if not (status == "skip" and reason in SKIPS and not final["intent_present"]
                or status == "blocked" and reason in PREFLIGHT | {"preflight", "history", "prior_unresolved",
                                                                 "execution", "inconsistent_outcome"}
                or status in NORMAL | FAILED and reason == "rotation_receipt" and final["intent_present"]):
            raise ValueError("invalid outcome")
        if reason == "rotation_receipt" and checked_outcome(state, start)["status"] != status:
            raise ValueError("changed outcome")
        if status == "skip" and any((state / f"{part}-{tick//1800}.json").exists()
                                    for part in ("attempt", "result", "qualification-v1")):
            raise ValueError("unexpected rotation records")
        row.update(status=status, reason=reason, intent_present=final["intent_present"])
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scheduled", metavar="ENV_SHA256")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if args.once != (args.scheduled is not None):
        parser.error("use --scheduled ENV_SHA256 and --once together")
    if args.once:
        report = run_once(rotation.HOME, args.scheduled)
        print(json.dumps(report, sort_keys=True))
        return int(report["status"] not in NORMAL | {"skip"})
    print(json.dumps(dict(today=read_day(rotation.HOME, int(time.time())), scheduler_wake_verified=False,
                          production_samples=0, apply=False), sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        raise SystemExit("CFIP_INVOCATION=BLOCKED invalid or conflicting local journal") from None
