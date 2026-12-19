"""Join scheduled Windows calls to immutable forecasts and verified receipts locally."""
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import time

import cfip_dispatch_audit as audit
import cfip_rotation_watch as watch


def report(home: Path, now: int) -> dict:
    journal, state = watch.directories(home)
    directory = home / "dispatch-audit"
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
    for call in watch.read_day(home, now):
        tick = day + call["hour"] * 3600 + 2400
        path = directory / f"projection-{tick}.json"
        if watch.redirected(path):
            raise ValueError("redirected projection")
        forecast = audit.read_projection(path, now) if path.exists() else None
        receipt = by_interval.get(tick // 1800)
        row = dict(call, comparison="no_projection", receipt_present=receipt is not None)
        if forecast:
            row["comparison"] = audit.outcome(forecast, records, now)
            if forecast["selection"] != "same_task":
                reason, windows, sidecar = audit.selection_gap(forecast)
                row["gap"] = dict(reason=reason, windows=windows, sidecar=sidecar)
        if receipt:
            reserved, observed = receipt["reserved"], receipt["observed"]
            if ((reserved is not None and (type(reserved) is not int or not 0 <= reserved <= audit.schedule.LIMIT))
                    or (observed is not None and (type(observed) is not int or reserved is None
                                                  or not 0 <= observed <= reserved))):
                raise ValueError("invalid byte accounting")
            row.update(intent_delay_s=receipt["start"] - tick,
                       reserved_bytes=reserved, observed_bytes=observed)
        if call["status"] != "no_invocation_record":
            start = watch.load(journal / f"start-{tick}.json")
            row["call_delay_s"] = start["started"] - tick
            if forecast and start["environment_sha256"] != forecast["environment"]:
                raise ValueError("invocation environment changed")
        # A receipt without a terminal can be historical or interrupted.
        if row["comparison"] in ("matched_execution", "matched_calibration"):
            if (not call.get("intent_present") or call.get("requires_review", True)
                    or call["status"] != receipt["status"]):
                row["comparison"] = "unconfirmed_invocation"
        counts[row["comparison"]] += 1
        rows.append(row)
    return dict(schema="cfip.dispatch.evidence.v1", day=datetime.fromtimestamp(now, watch.BEIJING).date().isoformat(),
                rows=rows, counts=dict(counts), apply=False, migration_authorized=False,
                scheduler_wake_verified=False, production_samples=0)


if __name__ == "__main__":
    try:
        print(json.dumps(report(watch.rotation.HOME, int(time.time())), sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, IndexError):
        raise SystemExit("CFIP_DISPATCH_EVIDENCE=BLOCKED missing or conflicting evidence") from None
