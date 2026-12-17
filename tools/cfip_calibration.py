"""Offline review of same-address calibration pairs. Never grants eligibility."""
import argparse
from ipaddress import IPv4Address
import json
import math
from pathlib import Path
import re
from statistics import median
import sys

from cfip_v2_shadow import BODY


def review_input(records: list[dict], now: int) -> dict:
    """Convert complete ABBA receipts to pending review pairs without attesting their source."""
    pairs = []
    seen = set()
    profile = None
    previous = 0
    for report in sorted(records, key=lambda r: r["start"]):
        if report["status"] != "calibration_complete":
            continue
        env = report["environment"]
        digest = report["response_sha256"]
        rows = report["samples"]
        if (report["mode"] != "calibration" or report["equivalence_reviewed"] is not False
                or report["production_samples"] != 0 or report["drill_rc"] != 0
                or not re.fullmatch("[a-f0-9]{64}", digest) or digest in seen
                or env["executor"] != report["executor"] or profile is not None and profile != env
                or not 0 <= report["end"]-report["start"] <= 350 or report["end"] > now
                or [r["role"] for r in rows] != ["production", "incumbent", "incumbent", "production"]):
            raise ValueError("inconsistent calibration")
        seen.add(digest)
        profile = env
        legs = []
        for i, row in enumerate(rows):
            epoch, seconds = row["epoch"], row["seconds"]
            if (row["peer"] != report["incumbent"] or row["frames"] < 2
                    or not 20971520 <= row["reply_bytes"] <= 26214400
                    or row["received"] != 20971520 or row["http"] != 200 or row["sha256"] != BODY
                    or not 0 < seconds <= 35 or not 0 <= now-epoch < 7*86400
                    or epoch < max(previous, report["start"]-5) or epoch+seconds > report["end"]+5):
                raise ValueError("invalid leg")
            previous = epoch+seconds
            legs.append(dict(observation=f"{digest}:{i}", peer=row["peer"], start=epoch,
                             role="production" if i in (0, 3) else "isolated", seconds=seconds,
                             http=200, bytes=row["received"], sha256=BODY, unique=False))
        for live, shadow in ((0, 1), (3, 2)):
            first, last = sorted((legs[live], legs[shadow]), key=lambda r: r["start"])
            if last["start"] + last["seconds"] - first["start"] > 120:
                raise ValueError("pair window")
            pairs.append(dict(active_ip=report["incumbent"], profile=env["profile"], environment=env,
                              equivalence_reviewed=False, live=legs[live], shadow=legs[shadow]))
    return dict(status="PENDING", pairs=pairs, count=len(pairs), production_samples=0, apply=False)


def evaluate(pairs: list, expected: dict, current: dict, now: int) -> dict:
    result = dict(status="BLOCKED", apply=False, production_samples=0)
    keys = {"passwall", "xray", "binary", "profile", "executor", "dependencies"}
    if (set(expected) != keys or expected != current or
            not all(re.fullmatch("[a-f0-9]{64}", value) for value in expected.values())):
        return dict(result, reason="compatibility")
    seen, periods, deviations = set(), set(), []
    last = 0
    for pair in pairs:
        if (pair.get("environment") != current or pair["profile"] != current["profile"]
                or pair["equivalence_reviewed"] is not True):
            return dict(result, reason="path")
        live, shadow = pair["live"], pair["shadow"]
        try:
            address = IPv4Address(pair.get("active_ip"))
        except ValueError:
            return dict(result, reason="peer")
        if (str(address) != pair["active_ip"] or address.is_unspecified or address.is_multicast
                or live["peer"] != shadow["peer"] or live["peer"] != str(address)
                or {live["role"], shadow["role"]} != {"production", "isolated"}
                or live["role"] != "production"):
            return dict(result, reason="peer")
        for leg in (live, shadow):
            if (not isinstance(leg["observation"], str) or not leg["observation"].strip()
                    or leg["observation"] in seen or leg["unique"] is not True
                    or leg["http"] != 200 or leg["bytes"] != 20971520 or leg["sha256"] != BODY
                    or type(leg["start"]) is not int or not 0 <= now-leg["start"] < 7*86400
                    or type(leg["seconds"]) not in (int, float) or not 0 < leg["seconds"] <= 120):
                return dict(result, reason="evidence")
            seen.add(leg["observation"])
        start = min(live["start"], shadow["start"])
        end = max(x["start"] + x["seconds"] for x in (live, shadow))
        if (start < last or end > now or end-start > 120
                or min(x["start"] + x["seconds"] for x in (live, shadow))
                > max(live["start"], shadow["start"])):
            return dict(result, reason="window")
        last = end
        hour = (start//3600 + 8) % 24
        periods.add("peak" if 18 <= hour < 23 else "morning" if 6 <= hour < 12
                    else "afternoon" if 12 <= hour < 18 else "night")
        deviations.append(live["seconds"]/shadow["seconds"] - 1)
    if len(pairs) < 20 or len(periods) < 3 or "peak" not in periods:
        return dict(result, reason="coverage", count=len(pairs))
    errors = sorted(map(abs, deviations))
    p90 = errors[math.ceil(.9*len(errors))-1]
    biased = max(sum(sign*d > 0 for d in deviations) for sign in (-1, 1)) >= .9*len(pairs)
    ok = median(errors) <= .15 and p90 <= .30 and not biased
    return dict(result, status="REVIEW_ONLY" if ok else "BLOCKED",
                median=median(errors), p90=p90, directional_bias=biased, count=len(errors))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    parser.add_argument("--receipts", action="store_true", help="prepare unreviewed ABBA receipts")
    args = parser.parse_args()
    try:
        payload = json.loads(args.report.read_text("utf8"))
        report = review_input(**payload) if args.receipts else evaluate(**payload)
    except (TypeError, KeyError, OSError, ValueError, OverflowError, AttributeError):
        sys.exit("BLOCKED invalid calibration report")
    print(json.dumps(report))
    sys.exit(int(report["status"] == "BLOCKED"))
