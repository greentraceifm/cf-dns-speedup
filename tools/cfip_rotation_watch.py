"""Journal one scheduled invocation without changing the pinned download executor."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import stat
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
TRANSIENT = {"audit_transport", "snapshot_transport", "inventory_cycle_stale"}
TRANSFER_REASONS = {"curl_timeout", "curl_failed", "http_status", "byte_count", "body_digest"}
BLOCKS = PREFLIGHT | {"preflight", "history", "prior_unresolved", "execution", "inconsistent_outcome"}


def window(now: int) -> tuple[int, str | None]:
    tick = now // 3600 * 3600 + 2400
    return tick, rotation.schedule.windows_task(now) if tick <= LAST_TICK else None


def redirected(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def directories(home: Path) -> tuple[Path, Path]:
    root, state = home / "invocations", home / "rotation"
    if (home != rotation.HOME or not home.is_dir() or redirected(home)
            or any(redirected(path) or path.resolve() != home.resolve() / path.name
                   for path in (root, state))):
        raise ValueError("private state")
    return root, state


def load(path: Path) -> dict:
    if redirected(path):
        raise ValueError("redirected record")
    raw = rotation.inv.bounded(path)
    item = json.loads(raw)
    if type(item) is not dict or raw != rotation.inv.encode(item) + b"\n":
        raise ValueError("noncanonical record")
    return item


def checked_outcome(state: Path, entry: dict, ended: int) -> dict:
    """A completed invocation must have the original executor's three matching records."""
    key = entry["tick"] // 1800
    intent = load(state / f"attempt-{key}.json")
    result = load(state / f"result-{key}.json")
    receipt = load(state / f"qualification-v1-{key}.json")
    cal = entry["task"] == "calibrate"
    if (not entry["started"] <= intent["start"] < entry["tick"] + 300
            or type(result.get("end")) is not int or not intent["start"] <= result["end"] <= ended
            or intent["mode"] != ("calibration" if cal else "isolated")
            or (cal and intent.get("calibration_layout") != rotation.schedule.PAIR)
            or ("environment" in result and rotation.inv.digest(
                rotation.inv.encode(result["environment"])) != entry["environment_sha256"])
            or result["status"] not in NORMAL | FAILED
            or rotation.inv.encode(receipt) != rotation.inv.encode(rotation.qualification.receipt(intent, result))):
        raise ValueError("receipt mismatch")
    return result


def isolated_stop(result: dict, *, fallback: bool = False) -> bool:
    """Check settled isolated failures only. Neither outcome establishes a sample."""
    fields = {
        "complete_legs", "cycle", "drill_rc", "end", "executor",
        "incumbent", "ip", "mode", "observed_bytes", "observed_legs", "observer_version",
        "private_opens", "production_samples", "reason", "renewal", "reservation_seen",
        "reserved_bytes", "response_sha256", "source", "start", "status", "task_id",
        "task_reason", "transfer_phases",
    }
    fields |= ({"curl_rc", "failed_leg", "file_bytes", "http", "received", "role", "seconds"}
               if fallback else {"byte_frames", "byte_issue"})
    context = {"isolated_multi_day", "minimum_gap", "pending", "production", "retained",
               "shadow_before", "target_gap"}
    if not fields <= result.keys() <= fields | context:
        return False
    count = result["observed_legs"]
    phases, opens = result["transfer_phases"], result["private_opens"]
    if (result["mode"] != "isolated" or result["source"] != "inventory" or result["task_reason"] != "test"
            or result["renewal"] is not False or type(result["observer_version"]) is not int
            or result["observer_version"] != 1 or type(result["production_samples"]) is not int
            or result["production_samples"] != 0
            or any(type(rows) is not list or len(rows) != count for rows in (phases, opens))):
        return False
    if fallback:
        # The executor may continue after leg 1 times out. The parser retains the
        # first failure, even when leg 2 transferred a body but produced no sample.
        if (count != 2 or result["complete_legs"] != 0 or result["reason"] != "curl_timeout"
                or any(type(result[k]) is not int for k in ("failed_leg", "curl_rc", "http", "received", "file_bytes"))
                or result["failed_leg"] != 1 or result["role"] != "incumbent"
                or result["curl_rc"] != 28 or result["http"] != 200
                or not 0 < result["received"] == result["file_bytes"] < 20971520
                or result["observed_bytes"] != result["received"] + 20971520
                or type(result["seconds"]) is not float or not 0 < result["seconds"] <= 36):
            return False
    elif (result["reason"] != "calibration_byte_attribution" or result["byte_issue"] != "counter_read"
          or type(result["byte_frames"]) is not int or not 2 <= result["byte_frames"] <= 99999
          or count != result["complete_legs"]+1 or result["observed_bytes"] != count*20971520):
        return False
    for i, (phase, delta) in enumerate(zip(phases, opens)):
        partial = fallback and i == 0
        if (type(phase) is not dict or type(phase.get("leg")) is not int or phase["leg"] != i+1
                or phase.get("role") != rotation.ORDER[i]
                or phase.get("transfer") != ("rejected" if partial else "complete")
                or type(phase.get("received")) is not int
                or phase["received"] != (result["received"] if partial else 20971520)
                or type(delta) is not dict or delta.keys() != {"active", "passive"}
                or any(type(n) is not int or not 0 <= n < 10**10 for n in delta.values())):
            return False
        if fallback and (not valid_phase(phase) or partial and phase["seconds"] != result["seconds"]):
            return False
    return True


def valid_phase(phase: dict) -> bool:
    timing = {"seconds", "tls_ready_s", "ttfb_s", "after_tls_s", "response_s", "response_MiBps"}
    if (phase.keys() != timing | {"leg", "role", "transfer", "received"}
            or any(type(phase[k]) is not float for k in timing)):
        return False
    tls, first, elapsed = phase["tls_ready_s"], phase["ttfb_s"], phase["seconds"]
    duration = phase["response_s"]
    return (0 < tls <= first < elapsed <= 36 and duration > 0
            and abs(first-tls-phase["after_tls_s"]) <= 1e-8
            and abs(elapsed-first-duration) <= 1e-8
            and abs(phase["received"]/1048576/duration-phase["response_MiBps"]) <= .000501)


def resolved(result: dict) -> bool:
    status = result["status"]
    if status in rotation.qualification.COMPLETE:
        # The caller has already reconstructed and verified the v1 receipt.
        return True
    if (type(result.get("drill_rc")) is not int or result["drill_rc"] not in (1, 75)
            or type(result.get("end")) is not int or not 0 <= result["end"]-result["start"] <= 350
            or type(result.get("complete_legs")) is not int
            or not rotation.qualification.HASH.fullmatch(result.get("response_sha256", ""))):
        return False
    if status in {"busy", "budget"}:
        return (result.get("reservation_seen") is False and result.get("complete_legs") == 0
                and not {"samples", "observed_bytes", "observed_legs", "reserved_bytes"}.intersection(result))
    legs = 2 if result.get("renewal") or result.get("calibration_layout") == rotation.schedule.PAIR else 4
    if (result["drill_rc"] != 1 or result.get("reservation_seen") is not True
            or type(result.get("reserved_bytes")) is not int or result["reserved_bytes"] != legs*20971520
            or type(result.get("observed_bytes")) is not int or type(result.get("observed_legs")) is not int
            or not 0 <= result["observed_bytes"] <= result["reserved_bytes"]
            or not 0 <= result["complete_legs"] <= result["observed_legs"] <= legs):
        return False
    if status == "transfer_failed":
        failed = result.get("failed_leg")
        if failed == 1 and result["observed_legs"] > 1:
            return isolated_stop(result, fallback=True)
        received = result.get("received")
        order = (rotation.CAL_ORDER if result.get("mode") == "calibration" else
                 rotation.ORDER[1:3] if result.get("renewal") else rotation.ORDER)
        return (result.get("reason") in TRANSFER_REASONS and type(failed) is int
                and failed == result["observed_legs"] and 1 <= failed <= legs
                and result["complete_legs"] < failed and result.get("role") == order[failed-1]
                and type(received) is int and 0 <= received <= 20971520
                and result["complete_legs"]*20971520 + received <= result["observed_bytes"]
                <= (failed-1)*20971520 + received)
    if status == "rejected" and result.get("mode") == "isolated":
        # rc=1 above is required: failed cleanup or unlock returns 90.
        return isolated_stop(result)
    return (status == "rejected" and result.get("mode") == "calibration"
            and result.get("reason") in {"calibration_byte_attribution", "calibration_flow_identity"})


def legacy_terminal(intent: dict, result: dict) -> bool:
    """Recognize only the pre-observer formats. These cannot establish cleanup themselves."""
    fields = {"cycle", "ip", "script", "slots", "source", "start"}
    if (intent.keys() not in (fields, fields | {"mode"})
            or {"observer_version", "renewal"}.intersection(result)
            or result.get("incumbent") != intent["slots"]["auto"]
            or result.get("mode") != intent.get("mode", "isolated")
            or any(result[k] != intent[k] for k in ("script", "slots") if k in result)
            or not rotation.qualification.HASH.fullmatch(intent["script"])
            or type(result.get("complete_legs")) is not int or not 0 <= result["complete_legs"] <= 4
            or not rotation.qualification.HASH.fullmatch(result.get("response_sha256", ""))):
        return False
    # 294644e introduced task identifiers on isolated results before v1 intents.
    if {"task_id", "task_reason"}.intersection(result) and (
            intent.get("mode") != "isolated" or result.get("task_reason") not in {"test", "renew"}
            or result.get("task_id") != f"l2:{intent['start']//1800}:{intent['ip']}"):
        return False
    status, reason = result["status"], result.get("reason")
    if "drill_rc" not in result:
        # 27affa3 persisted the decoded response hash but not the remote exit code.
        return ("mode" not in intent and "reservation_seen" not in result and "reason" not in result
                and status in {"isolated_complete", "rejected"} and result["mode"] == "isolated")
    rc = result["drill_rc"]
    if type(rc) is not int or type(result.get("reservation_seen")) is not bool:
        return False
    if status == "isolated_complete":
        return rc == 0 and result["reservation_seen"] and result["complete_legs"] == 4
    if status in {"busy", "budget"}:
        return rc in (1, 75) and (result["reservation_seen"] or result["complete_legs"] == 0)
    if not result["reservation_seen"]:
        return False
    if status == "transfer_failed":
        return rc == 1 and (reason is None or reason in TRANSFER_REASONS)
    return status == "rejected" and (
        rc == 0 and reason == "invalid_receipt"
        or rc == 1 and result["mode"] == "calibration"
        and reason in {"calibration_production_peer", "calibration_byte_attribution"})


def rotation_unresolved(state: Path, attempts: list[dict], now: int, pin: str) -> bool:
    """A clean current full run may close a legacy prefix, never a gap or v1 failure."""
    if any(row.get("status") not in NORMAL | {"transfer_failed", "rejected"} for row in attempts):
        return True
    executor = rotation.executor_digest()
    checkpoint_needed = versioned = current = False
    last_end = 0
    for row in sorted(attempts, key=lambda item: item["start"]):
        key = row["start"]//1800
        intent = load(state / f"attempt-{key}.json")
        result = load(state / f"result-{key}.json")
        receipt = state / f"qualification-v1-{key}.json"
        if (type(intent["start"]) is not int or type(result["start"]) is not int
                or intent["start"] != row["start"] or result["start"] != row["start"]
                or result["status"] != row["status"] or type(result.get("end")) is not int
                or not last_end <= row["start"] <= result["end"] <= min(now, row["start"]+350)):
            return True
        last_end = result["end"]
        if "observer_version" not in intent:
            if versioned or redirected(receipt) or receipt.exists() or not legacy_terminal(intent, result):
                return True
            checkpoint_needed = True
            continue
        versioned = True
        expected = rotation.qualification.receipt(intent, result)
        if rotation.inv.encode(load(receipt)) != rotation.inv.encode(expected) or not resolved(result):
            return True
        if intent["executor"] != executor:
            if current:
                return True
            continue
        current = True
        if "environment" in result:
            if rotation.inv.digest(rotation.inv.encode(result["environment"])) != pin:
                return True
            if result["status"] in {"isolated_complete", "calibration_complete"}:
                checkpoint_needed = False
    return checkpoint_needed or (versioned and not current)


def check_record_paths(state: Path) -> None:
    """Check aliases before previous_runs opens any records, including on Windows."""
    for path in state.iterdir():
        kind, _, suffix = path.stem.rpartition("-")
        if kind.casefold() not in {"attempt", "result", "qualification-v1"}:
            continue
        if (path.name != f"{kind.casefold()}-{int(suffix)}.json" or redirected(path)
                or not path.is_file() or not (state / f"attempt-{suffix}.json").is_file()):
            raise ValueError("invalid rotation record")


def journal_entries(root: Path) -> dict[int, set[str]]:
    entries: dict[int, set[str]] = {}
    if not root.exists():
        return entries
    for path in root.iterdir():
        part, _, suffix = path.stem.partition("-")
        if part.casefold() not in {"start", "end"}:
            continue
        previous = int(suffix)
        if (part not in {"start", "end"} or redirected(path) or not path.is_file()
                or path.name != f"{part}-{previous}.json"):
            raise ValueError("invalid invocation history")
        entries.setdefault(previous, set()).add(part)
    return entries


def checked_terminal(state: Path, start: dict, final: dict, now: int) -> bool:
    """Return whether another window may run. A blocked preflight never consumed a tick's budget."""
    if (final.keys() != start.keys() | {"ended", "intent_present", "status", "reason"}
            or any(type(final[k]) is not type(v) or final[k] != v for k, v in start.items())
            or type(final["ended"]) is not int or not start["started"] <= final["ended"] <= now
            or type(final["intent_present"]) is not bool
            or type(final["status"]) is not str or type(final["reason"]) is not str):
        raise ValueError("invalid invocation terminal")
    status, reason = final["status"], final["reason"]
    files = [state / f"{part}-{start['tick']//1800}.json" for part in ("attempt", "result", "qualification-v1")]
    if status == "blocked" and reason in BLOCKS:
        # A dependent stop is re-evaluated against the original cause on every pass.
        return (reason in TRANSIENT | {"prior_unresolved"} and not final["intent_present"]
                and not any(path.exists() or redirected(path) for path in files))
    if status == "skip" and reason in SKIPS and not final["intent_present"]:
        if any(path.exists() or redirected(path) for path in files):
            raise ValueError("unexpected records for skipped invocation")
        return True
    if status in NORMAL | FAILED and reason == "rotation_receipt" and final["intent_present"]:
        result = checked_outcome(state, start, final["ended"])
        if result["status"] != status:
            raise ValueError("changed invocation outcome")
        return resolved(result)
    raise ValueError("invalid outcome")


def prior_unresolved(root: Path, state: Path, tick: int, now: int, pin: str | None = None) -> bool:
    """Validate earlier journal entries and stop after interruption or blocked work."""
    for previous, parts in journal_entries(root).items():
        if previous > tick:
            raise ValueError("future invocation")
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
        if not checked_terminal(state, start, final, now) or (pin is not None and start["environment_sha256"] != pin):
            return True
    return False


def run_once(home: Path, pin: str) -> dict:
    now = int(time.time())
    tick, task = window(now)
    if task is None:
        return dict(status="skip", reason="expired" if tick > LAST_TICK else "off_tick")
    if not rotation.qualification.HASH.fullmatch(pin):
        raise ValueError("pin")
    root, state = directories(home)
    root.mkdir(mode=0o700, exist_ok=True)
    start = dict(schema=SCHEMA, tick=tick, task=task, started=now, environment_sha256=pin)
    end_path = root / f"end-{tick}.json"
    if end_path.exists() or redirected(end_path):
        raise ValueError("existing terminal")
    # Atomic create-only publication also excludes a second caller before preflight.
    rotation.inv.save(root / f"start-{tick}.json", start)
    files = [state / f"{part}-{tick//1800}.json" for part in ("attempt", "result", "qualification-v1")]
    intent = files[0]
    terminal = dict(**start, status="blocked", reason="history")
    try:
        if not state.is_dir():
            raise ValueError("missing rotation history")
        try:
            check_record_paths(state)
            unresolved = prior_unresolved(root, state, tick, now, pin)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            unresolved = True
        if (unresolved or any(path.exists() or redirected(path) for path in files)
                or rotation_unresolved(state, rotation.previous_runs(state, now), now, pin)):
            terminal["reason"] = "prior_unresolved"
        elif window(int(time.time())) != (tick, task):
            terminal.update(status="skip", reason="off_tick")
        else:
            terminal["reason"] = "execution"
            result = rotation.run(True, scheduled=pin)
            status = result["status"]
            if status == "skip" and result["reason"] in SKIPS and not any(
                    path.exists() or redirected(path) for path in files):
                terminal.update(status=status, reason=result["reason"])
            elif status in NORMAL | FAILED:
                terminal["reason"] = "inconsistent_outcome"
                saved = checked_outcome(state, start, int(time.time()))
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
    root, state = directories(home)
    journal_entries(root)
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
        cleared = checked_terminal(state, start, final, now)
        row.update(status=final["status"], reason=final["reason"], intent_present=final["intent_present"],
                   requires_review=not cleared)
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
