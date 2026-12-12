"""Replay completed Sidecar cycles without scheduling any network requests."""
import argparse
import csv
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from ipaddress import IPv4Address
from pathlib import Path


def read_cycles(path):
    cycles = defaultdict(list)
    with path.open(encoding="utf-8", newline="") as source:
        for row in csv.DictReader(source, delimiter="\t"):
            day = date.fromisoformat(row["beijing_day"])
            ip = IPv4Address(row["ip"])
            minimum, average = (Decimal(row[key]) for key in ("min_MiBps", "avg_MiBps"))
            if not (minimum.is_finite() and average.is_finite() and 0 <= minimum <= average):
                raise ValueError(f"invalid speed for {ip}")
            if row["occupied_before_sync"] not in {"0", "1"} or row["formal_top3"] not in {"0", "1", "unknown"}:
                raise ValueError(f"incomplete snapshot or malformed export evidence for {ip}")
            quality = [row[key] for key in ("http1", "http2", "bytes1", "bytes2")]
            complete = quality[:2] == ["200", "200"] and quality[2:] == ["20971520", "20971520"]
            if ip in {item[2] for item in cycles[day]}:
                raise ValueError(f"duplicate sample for {ip} on {day}")
            cycles[day].append((minimum, average, ip, row["occupied_before_sync"] == "1",
                                row["formal_top3"], complete))
    return cycles


def replay(cycles):
    """Compare two choices for the one discovery slot left after two retained probes."""
    all_extra, repeated, confirmed, baseline, alternative = set(), set(), set(), set(), set()
    previous, rediscovered = set(), set()
    previous_day = None
    for day, samples in sorted(cycles.items()):
        ranked = sorted(samples, key=lambda row: (-row[0], -row[1], row[2]))
        flags = {row[4] for row in ranked}
        if "unknown" in flags and len(flags) != 1:
            raise ValueError(f"partial formal export on {day}")
        if flags == {"unknown"}:
            formal = {row[2] for row in ranked[:3] if row[0] >= Decimal("3.5")}
            mode = "rank_model"
        else:
            formal = {row[2] for row in ranked if row[4] == "1"}
            if len(formal) > 3:
                raise ValueError(f"invalid formal export on {day}")
            mode = "observed"
        free = [row for row in ranked if not row[3] and Decimal("3.5") <= row[0] < Decimal("6.5")]
        extras = [row for row in free if row[2] not in formal]
        ids = {row[2] for row in extras}
        if previous_day == day - timedelta(days=1):
            repeated |= previous & ids
            rediscovered |= previous & {row[2] for row in samples}
        previous, previous_day = ids, day
        all_extra |= ids
        confirmed |= {row[2] for row in extras if row[5]}
        first = next((row[2] for row in free if row[2] in formal), None)
        if first is not None:
            baseline.add(first)
        if extras:
            alternative.add(extras[0][2])
        print(day, f"samples={len(samples)}", f"formal={mode}", f"free_mid={len(free)}",
              f"outside_three={len(ids)}", f"extra_pick={extras[0][2] if extras else '-'}")
    print(f"extra_unique={len(all_extra)} extra_consecutive={len(repeated)} "
          f"extra_with_verified_full_download={len(confirmed)} "
          f"discovery_slot_unique_top={len(baseline)} discovery_slot_unique_extra={len(alternative)} "
          f"extra_seen_anywhere_next_day={len(rediscovered)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observations", type=Path)
    replay(read_cycles(parser.parse_args().observations))
