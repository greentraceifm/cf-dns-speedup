"""Read one natural Sidecar cycle through the fixed maintenance client."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
import re
import tempfile
import time

import cfip_v2_shadow as shadow
import sidecar_cycle as source

TIMER = (source.SIDECAR + "env LC_ALL=C TZ=UTC systemctl show cfip-sidecar.timer "
         "-p LastTriggerUSec -p Unit -p ActiveState -p UnitFileState")
READ = "/home/ubuntu/.openclaw/tools/cfip-110-maintenance-on-openclaw.sh --read-inventory"
inv = shadow.inventory


def timer_epoch():
    fields = source._fields(source._read(TIMER), {
        "LastTriggerUSec": r"[A-Za-z]{3} \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC",
        "Unit": r"cfip-sidecar\.service", "ActiveState": "active", "UnitFileState": "enabled",
    })
    # The remote host reports UTC, independent of the workstation locale.
    stamp = datetime.fromisoformat(fields["LastTriggerUSec"][4:-4]).replace(tzinfo=timezone.utc)
    return int(stamp.timestamp())


def scheduled(trigger, start):
    local = datetime.fromtimestamp(trigger, shadow.LOCAL)
    return local.hour == 3 and 30 <= local.minute <= 36 and 0 <= start - trigger <= 30


def natural_cycle(trigger, audit, journal):
    matches = [m[1] for line in journal if (m := re.search(
        r"observation complete: report=/var/lib/cfip-sidecar/observations/"
        r"sidecar-observation-(\d{8}-\d{6})\.tsv; no DNS or champion-pool update was attempted$", line))]
    if len(matches) != 1 or not scheduled(trigger, audit.start):
        raise ValueError("timer and service do not identify a single scheduled run")
    start = datetime.strptime(matches[0], "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)
    if not audit.start <= start.timestamp() <= audit.exit:
        raise ValueError("observation outside service invocation")
    return matches[0]


def collect(archive):
    if not archive.is_dir() or archive.is_symlink() or archive.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("pre-create a private archive directory")
    trigger = timer_epoch()
    audit, journal = source.read_latest()
    cycle = natural_cycle(trigger, audit, journal)
    raw = source._read_bytes(READ)
    received = int(time.time())
    after = source._status()
    if (timer_epoch() != trigger or after["InvocationID"] != audit.invocation
            or after["ExecMainStartTimestamp"] != f"@{audit.start}"
            or after["ExecMainExitTimestamp"] != f"@{audit.exit}"):
        raise ValueError("Sidecar changed during transfer")
    with tempfile.TemporaryDirectory(dir=archive) as tmp:
        incoming = Path(tmp) / "incoming.json"
        incoming.write_bytes(raw)
        _, package = shadow.read_package(incoming)
        manifest = inv.verify(package["inventory"], received)
        if (manifest["offset_seconds"] != 0 or manifest["count"] != audit.report_rows
                or not audit.start <= manifest["started"] <= manifest["completed"] <= audit.exit <= received
                or len(package["formal"].splitlines()) != audit.export_rows + 1):
            raise ValueError("inventory does not match independent audit")
        shadow.receive(incoming, cycle, archive, received)
    receipt = dict(trigger="cfip-sidecar.timer", cycle=cycle, received=received, sha256=inv.digest(raw))
    evidence = dict(receipt=receipt, triggered=trigger, invocation=audit.invocation,
                    start=audit.start, exit=audit.exit, rows=audit.report_rows, exported=audit.export_rows)
    path = archive / f"receipt-{cycle}.json"
    try:
        inv.save(path, evidence)
    except FileExistsError:
        previous = json.loads(inv.bounded(path))
        first = previous["receipt"]["received"]
        if type(first) is not int or not audit.exit <= first <= received:
            raise ValueError("invalid previous receipt")
        receipt["received"] = first
        if previous != evidence:
            raise ValueError("conflicting receipt")
    return evidence


def verified_history(archive, now, days_back=5):
    days = {}
    invocations = set()
    for path in archive.glob("receipt-????????-??????.json"):
        item = json.loads(inv.bounded(path))
        r = item["receipt"]
        day = datetime.fromtimestamp(item["triggered"], shadow.LOCAL).date()
        if not 0 <= (datetime.fromtimestamp(now, shadow.LOCAL).date() - day).days < days_back:
            continue
        if (not re.fullmatch(r"[0-9]{8}-[0-9]{6}", r["cycle"]) or path.name != f"receipt-{r['cycle']}.json"
                or day in days or not re.fullmatch("[0-9a-f]{32}", item["invocation"])
                or item["invocation"] in invocations):
            raise ValueError("ambiguous daily receipt")
        raw, package = shadow.read_package(archive / f"delivery-{r['cycle']}.json")
        m = package["inventory"]
        if (r["trigger"] != "cfip-sidecar.timer" or inv.digest(raw) != r["sha256"]
                or m["offset_seconds"] != 0 or not scheduled(item["triggered"], item["start"])
                or not 0 < item["exit"] - item["start"] <= 4500
                or not item["start"] <= m["started"] <= m["completed"] <= item["exit"] <= r["received"] <= now
                or not m["count"] or item["rows"] != m["count"]
                or len(package["formal"].splitlines()) != item["exported"] + 1):
            raise ValueError("inconsistent archive")
        shadow.check_exports([m], r["received"], r["cycle"], package["formal"].encode(), package["reserve"].encode())
        days[day] = (item, package)
        invocations.add(item["invocation"])
    return [days[d] for d in sorted(days)]


def consecutive(archive, now):
    receipts = [item["receipt"] for item, _ in verified_history(archive, now, 3)]
    if len(receipts) == 3:
        shadow.audit_daily_deliveries(archive, receipts, now)
    return receipts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    try:
        result = collect(args.archive)
        receipts = consecutive(args.archive, int(time.time()))
        print(json.dumps(dict(cycle=result["receipt"]["cycle"], rows=result["rows"],
                              exported=result["exported"], receipts=receipts,
                              status="PASS" if len(receipts) == 3 else "PARTIAL")))
    except (OSError, ValueError, TypeError, KeyError, OverflowError, AttributeError):
        raise SystemExit("CFIP_INVENTORY_COLLECTION=BLOCKED") from None
