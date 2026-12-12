"""Read VM36 daily results, producing only an offline retest queue."""
import argparse
import csv
import io
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
import re

from cfip_v2_shadow import LOCAL, inventory, replay

QUALIFIED = ("candidate_ip consecutive_pass_days pass_exports window_min_MBps "
             "window_avg_MBps last_observed_at status path_mode").split()
HISTORY = ("observed_at candidate_ip source_export_epoch round1_MBps round2_MBps "
           "min_MBps avg_MBps http1 http2 bytes1 bytes2 status path_mode").split()


def table(data, fields):
    rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig")), delimiter="\t", strict=True)
    if rows.fieldnames != fields:
        raise ValueError("unexpected daily schema")
    result = list(rows)
    if any(None in row or None in row.values() for row in result):
        raise ValueError("malformed daily row")
    return result


def epoch(value):
    return int(datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=LOCAL).timestamp())


def speed(value):
    if not re.fullmatch(r"[0-9]{1,6}(\.[0-9]{1,4})?", value):
        raise ValueError("invalid measurement")
    return Decimal(value)


def queue(qualified, history, slots, now, export_epoch):
    if not replay.known_slots(slots, replay.slot_names("auto")) or not 0 <= now-export_epoch <= replay.TTL:
        raise ValueError("invalid occupancy or stale export")
    latest = {}
    for row in history:
        ip = replay.address(row["candidate_ip"])
        source = replay.uint(row["source_export_epoch"])
        observed = epoch(row["observed_at"])
        if source > export_epoch or not source <= observed <= now:
            raise ValueError("inconsistent snapshot")
        if ip in latest and observed <= epoch(latest[ip]["observed_at"]):
            raise ValueError("ambiguous history")
        latest[ip] = row
    excluded = {}
    pending = []
    seen = set()
    for record in qualified:
        ip = replay.address(record["candidate_ip"])
        if ip in seen:
            raise ValueError("duplicate qualification")
        seen.add(ip)
        sample = latest.get(ip)
        if ip in slots.values():
            excluded[ip] = "occupied"
        elif not sample or replay.uint(sample["source_export_epoch"]) != export_epoch or (
                record["last_observed_at"] != sample["observed_at"]):
            excluded[ip] = "no_current_match"
        elif (record["status"] != "competition_qualified" or sample["status"] != "pass"
              or not record["path_mode"] == sample["path_mode"] == "router_isolated_xray"
              or any(sample[f"http{i}"] != "200" or replay.uint(sample[f"bytes{i}"]) != replay.REAL_BYTES
                     for i in (1, 2))):
            excluded[ip] = "failed_screen"
        else:
            floor = speed(record["window_min_MBps"])
            days = replay.uint(record["consecutive_pass_days"])
            if (not days or replay.uint(record["pass_exports"]) < days
                    or not Decimal("2") <= floor <= min(speed(sample[f"round{i}_MBps"]) for i in (1, 2))):
                excluded[ip] = "invalid_streak"
                continue
            pending.append(dict(ip=ip, days=days, floor=float(floor), epoch=epoch(sample["observed_at"])))
    pending.sort(key=lambda r: (-r["days"], -r["floor"], -r["epoch"], r["ip"]))
    return dict(mode="isolated_retest_only", apply=False, export_epoch=export_epoch,
                retest=pending, excluded=excluded, hot=[])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qualified", type=Path)
    parser.add_argument("history", type=Path)
    parser.add_argument("slots", type=Path)
    parser.add_argument("--as-of", required=True, type=replay.uint)
    parser.add_argument("--export-epoch", required=True, type=replay.uint)
    args = parser.parse_args()
    print(json.dumps(queue(table(inventory.bounded(args.qualified), QUALIFIED),
                           table(inventory.bounded(args.history), HISTORY),
                           json.loads(inventory.bounded(args.slots)), args.as_of, args.export_epoch)))
