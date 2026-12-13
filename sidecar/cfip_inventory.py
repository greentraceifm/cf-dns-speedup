#!/usr/bin/env python3
"""Versioned, private, offline-only handoff of all sidecar observations."""
import argparse
import csv
import hashlib
import io
import json
import os
import re
import runpy
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

reserve = runpy.run_path(str(Path(__file__).with_name("export-reserve-candidates.py")))
SCHEMA = "cfip-shadow-inventory-v1"
LIMIT = reserve["MAX_SOURCE_BYTES"]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def bounded(path):
    if not path.is_file() or path.is_symlink() or path.stat().st_size > LIMIT:
        raise ValueError("missing or oversized input")
    return path.read_bytes()


def grade(speed):
    for floor, letter in (("6.5", "S"), ("4", "A"), ("3.5", "B"), ("2", "C")):
        if speed >= Decimal(floor):
            return letter
    return "D"


def classify(row):
    minimum = min(Decimal(row[f"round{i}_MBps"]) for i in (1, 2))
    if minimum != Decimal(row["min_MBps"]):
        raise ValueError("inconsistent minimum")
    if row["http1"] != "200" or row["http2"] != "200":
        return "http_failed"
    if min(int(row["bytes1"]), int(row["bytes2"])) < reserve["MIN_COMPLETE_BYTES"]:
        return "short_transfer"
    if minimum < 2:
        return "below_floor"
    return "observed" if row["status"] == "observation" else "source_failed"


def make(source, cycle, formal, emergency, now):
    local_start = datetime.strptime(cycle, "%Y%m%d-%H%M%S").astimezone()
    started = int(local_start.timestamp())
    if not 0 <= now - started <= 4500:
        raise ValueError("cycle timing mismatch")
    reader = csv.DictReader(io.StringIO(bounded(source).decode()), delimiter="\t")
    if reader.fieldnames != reserve["SOURCE_FIELDS"]:
        raise ValueError("bad observation header")
    rows = []
    for i, row in enumerate(reader, 2):
        if i > reserve["MAX_SOURCE_ROWS"] + 1:
            raise ValueError("too many observations")
        reserve["validate_row"](row, i)
        epoch = int(datetime.strptime(row["observed_at"], "%Y-%m-%d %H:%M:%S").timestamp())
        rows.append(dict(row, epoch=epoch, reason=classify(row)))
    payload = dict(schema=SCHEMA, cycle=cycle, started=started, completed=now, count=len(rows),
                   offset_seconds=int(local_start.utcoffset().total_seconds()),
                   rows=rows, formal_sha256=digest(bounded(formal)), reserve_sha256=digest(bounded(emergency)))
    manifest = dict(payload, sha256=digest(encode(payload)))
    verify(manifest, now)
    return manifest


def verify(manifest, now, *, formal=None, emergency=None):
    data = dict(manifest)
    if set(data) != {"schema", "cycle", "started", "completed", "count", "offset_seconds",
                     "rows", "formal_sha256", "reserve_sha256", "sha256"} or any(
            type(data[k]) is not int for k in ("started", "completed", "count", "offset_seconds")):
        raise ValueError("invalid inventory metadata")
    if data.pop("sha256") != digest(encode(data)) or data["schema"] != SCHEMA:
        raise ValueError("inventory integrity failure")
    for key, file in (("formal_sha256", formal), ("reserve_sha256", emergency)):
        if not re.fullmatch("[a-f0-9]{64}", data[key]) or (file and digest(bounded(file)) != data[key]):
            raise ValueError("mixed export cycles")
    zone = timezone(timedelta(seconds=data["offset_seconds"]))
    if data["cycle"] != datetime.fromtimestamp(data["started"], zone).strftime("%Y%m%d-%H%M%S") or not (
            0 <= data["completed"] - data["started"] <= 4500 and data["completed"] <= now
            and len(data["rows"]) == data["count"] <= reserve["MAX_SOURCE_ROWS"]):
        raise ValueError("invalid cycle")
    seen = set()
    for i, row in enumerate(data["rows"], 2):
        if set(row) != set(reserve["SOURCE_FIELDS"]) | {"epoch", "reason"}:
            raise ValueError("invalid observation fields")
        reserve["validate_row"](row, i)
        if (not data["started"] <= row["epoch"] <= data["completed"]
                or row["observed_at"] != datetime.fromtimestamp(row["epoch"], zone).strftime("%Y-%m-%d %H:%M:%S")
                or row["candidate_ip"] in seen or row["reason"] != classify(row)):
            raise ValueError("mixed or conflicting observations")
        seen.add(row["candidate_ip"])
    return data


def save(destination, manifest):
    body = encode(manifest) + b"\n"
    if len(body) > LIMIT:
        raise ValueError("oversized delivery")
    fd, tmp = tempfile.mkstemp(dir=destination.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        # Publish once. Never replace an existing cycle, even on a rerun.
        os.link(tmp, destination)
    finally:
        os.unlink(tmp)


def bundle(manifest, formal, emergency, now):
    exports = {"formal": bounded(formal).decode(), "reserve": bounded(emergency).decode()}
    verified = verify(manifest, now)
    for name, text in exports.items():
        if digest(text.encode()) != verified[name + "_sha256"]:
            raise ValueError("export changed during collection")
    return dict(schema="cfip-delivery-v1", inventory=manifest, **exports)


def latest_delivery(directory, now):
    # A newer observation invalidates the previous delivery even if export failed.
    def latest():
        return max((p.name for p in directory.glob("sidecar-observation-*.tsv")
                    if re.fullmatch(r"sidecar-observation-[0-9]{8}-[0-9]{6}\.tsv", p.name)),
                   default=None)

    name = latest()
    if not name or not (directory / name).is_file() or (directory / name).is_symlink():
        raise ValueError("missing observation")
    cycle = name[len("sidecar-observation-"):-4]
    raw = bounded(directory / f"delivery-{cycle}.json")
    package = json.loads(raw)
    if (set(package) != {"schema", "inventory", "formal", "reserve"}
            or package["schema"] != "cfip-delivery-v1" or raw != encode(package) + b"\n"):
        raise ValueError("invalid delivery")
    manifest = verify(package["inventory"], now)
    if (manifest["cycle"] != cycle or not manifest["count"] or now - manifest["completed"] > 21600
            or any(digest(package[k].encode()) != manifest[k + "_sha256"] for k in ("formal", "reserve"))
            or latest() != name):
        raise ValueError("incomplete or stale delivery")
    return raw


if __name__ == "__main__":
    if sys.argv[1:] == ["--read-latest"]:
        try:
            payload = latest_delivery(Path("/var/lib/cfip-sidecar/observations"), int(time.time()))
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            raise SystemExit("inventory unavailable") from None
        sys.stdout.buffer.write(payload)
        raise SystemExit(0)
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--cycle", required=True)
    ap.add_argument("--formal", required=True, type=Path)
    ap.add_argument("--reserve", required=True, type=Path)
    args = ap.parse_args()
    now = int(time.time())
    manifest = make(args.source, args.cycle, args.formal, args.reserve, now)
    delivery = bundle(manifest, args.formal, args.reserve, now)
    save(args.destination, manifest)
    save(args.destination.with_name(f"delivery-{args.cycle}.json"), delivery)
