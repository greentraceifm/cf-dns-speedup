"""Five-slot shadow health. Fixed HEAD checks never establish forwarding quality."""
import argparse
from collections import Counter
import hashlib
from itertools import combinations
import json
import math
import re
from statistics import median
import time

import cfip_v2_shadow as shadow
import sidecar_cycle as source

NAMES = ("auto", "auto1", "auto2", "auto3", "auto4")


def validated_slots(slots: dict) -> None:
    if set(slots) != set(NAMES) or len(set(slots.values())) != 5:
        raise ValueError("invalid occupancy")
    for ip in slots.values():
        if not isinstance(ip, str) or str(source.project_ip(ip)) != ip:
            raise ValueError("invalid endpoint")


def health(rows: list[dict], now: int) -> str:
    """Per-address, per-path ordered observations. Never mix direct and forwarded data."""
    previous = -1
    for row in rows:
        stamp = row["epoch"]
        if type(stamp) is not int or not previous < stamp <= now:
            raise ValueError("invalid observation clock")
        previous = stamp
        if row["result"] not in ("ok", "failed", "unknown"):
            raise ValueError("invalid result")
        if "speed" in row:
            speed = row["speed"]
            if (row["result"] != "ok" or type(speed) not in (int, float)
                    or not math.isfinite(speed) or speed <= 0 or type(row["full"]) is not bool):
                raise ValueError("invalid throughput")
    if not rows or now - previous > 120 or rows[-1]["result"] == "unknown":
        return "UNKNOWN"
    if rows[-1]["result"] == "failed":
        if (len(rows) >= 3 and previous - rows[-3]["epoch"] <= 30
                and all(r["result"] == "failed" for r in rows[-3:])):
            return "DOWN"
        return "SUSPECT"
    clean = []
    for row in reversed(rows):
        if row["result"] != "ok" or now - row["epoch"] > 1800:
            break
        if "speed" in row:
            clean.append(row)
    if not clean or now - clean[0]["epoch"] > 660:
        return "HEALTHY"
    full = [r for r in clean if r["full"]]
    if (len(full) >= 2 and clean[0] == full[0] and full[0]["epoch"] - full[1]["epoch"] >= 300
            and max(r["speed"] for r in full[:2]) < 1):
        return "CRITICAL"
    for sample in clean[:2]:
        # Center the window on the sample so crossing the hour won't lose a baseline.
        rates = [r["speed"] for r in rows if r.get("full") == sample["full"] and "speed" in r
                 and 3600 <= sample["epoch"] - r["epoch"] <= 7 * 86400
                 and abs((sample["epoch"] - r["epoch"] + 43200) % 86400 - 43200) <= 1800]
        if sample["speed"] >= 1 and (len(rates) < 3 or sample["speed"] > median(rates) / 2):
            return "HEALTHY" if sample == clean[0] else "SUSPECT"
    return "DEGRADED" if len(clean) >= 2 else "SUSPECT"


def report(slots: dict, observations: list[dict], now: int, path: str) -> dict:
    validated_slots(slots)
    if path not in ("direct_head", "forwarded_replay"):
        raise ValueError("invalid path")
    by_slot = {name: [] for name in NAMES}
    for row in observations:
        name = row["slot"]
        if row["ip"] == slots[name] and row["path"] == path:
            by_slot[name].append(row)
    states = {name: health(rows, now) for name, rows in by_slot.items()}
    faults = [name for name, state in states.items() if state not in ("HEALTHY", "UNKNOWN")]
    action = "observe"
    if len(faults) > 1:
        action = "check_shared_upstream"
    elif "UNKNOWN" in states.values():
        action = "check_monitor"
    elif faults:
        action = "verify_forwarding" if path == "direct_head" else "verify_pair"
    return dict(schema="cfip.health.v1", path=path, states=states, action=action,
                epoch=now, apply=False, observations=observations)


def probe(slots: dict) -> list[dict]:
    validated_slots(slots)
    # Only canonical addresses from the double-checked live five-slot snapshot.
    command = """set -eu
export LC_ALL=C
command -v curl >/dev/null
for ip in %s; do
    rc=0
    info=$(curl -q -4 -sI --noproxy '*' --connect-timeout 2 --max-time 4 \
        --resolve "greentrace-speedtest.pages.dev:443:$ip" -o /dev/null \
        -w '%%{remote_ip}|%%{http_code}|%%{time_connect}|%%{time_appconnect}' \
        '%s') || rc=$?
    printf '%%s|%%s|%%s|%%s\\n' "$(date +%%s)" "$ip" "$rc" "$info"
done
""" % (" ".join(slots[name] for name in NAMES), shadow.OBJECT)
    raw = source._read_bytes(source.VM36 + " --stdin", payload=command.encode(), timeout=45)
    rows = []
    for name, line in zip(NAMES, raw.decode("ascii").splitlines(), strict=True):
        stamp, ip, rc, peer, http, tcp, tls = line.split("|")
        if ip != slots[name] or not all(math.isfinite(float(t)) and 0 <= float(t) <= 5 for t in (tcp, tls)):
            raise ValueError("invalid response")
        result = "unknown"
        if rc == "0" and ip == peer and http == "200" and float(tls) > 0:
            result = "ok"
        elif rc in ("7", "28", "35") and peer in ("", ip):
            result = "failed"
        rows.append(dict(epoch=int(stamp), slot=name, ip=ip, path="direct_head",
                         result=result, http=int(http), rc=int(rc), tcp_s=float(tcp), tls_s=float(tls)))
    return rows


def live() -> dict:
    _, start, before = source.read_live_slots()
    slots = {name: str(ip) for name, ip in before.items()}
    rows = probe(slots)
    _, end, after = source.read_live_slots()
    if (before != after or not 0 <= end-start <= 90 or abs(time.time()-end) > 90
            or any(not start <= row["epoch"] <= end for row in rows)):
        raise ValueError("unstable snapshot")
    return report(slots, rows, end, "direct_head")


def slot_id(ip: str) -> str:
    return hashlib.sha256(ip.encode("ascii")).hexdigest()[:16]


def parse_attempt(raw: str, epoch: int) -> tuple[int, str, str, str]:
    stamp, rc, http, tcp, tls, first, total, phase, pop = raw.split(",")
    if (not re.fullmatch(r"[0-9]{10}", stamp) or not epoch <= int(stamp) < epoch+55
            or not re.fullmatch(r"0|[1-9][0-9]{0,2}", rc) or int(rc) > 255
            or not re.fullmatch(r"[0-9]{3}", http) or not re.fullmatch(r"-|[A-Z]{3}", pop)
            or phase != "ok" and pop != "-"):
        raise ValueError("invalid attempt")
    times = [tcp, tls, first, total]
    if phase == "unmeasured":
        if http != "000" or times != ["-"]*4:
            raise ValueError("invalid missing measurement")
    elif not all(re.fullmatch(r"[0-9]{1,2}\.[0-9]{6}", t) for t in times):
        raise ValueError("invalid timing")
    elif phase not in ("peer", "unknown"):
        milestones = [float(t) for t in times]
        if any(t > milestones[-1] for t in milestones[:-1]) or any(
                b and (not a or a > b) for a, b in zip(milestones[:2], milestones[1:3])):
            raise ValueError("inconsistent timing")
        if rc == "28":
            expected = ("before_tcp" if not float(tcp) else "before_tls" if not float(tls)
                        else "before_reply" if not float(first) else "after_reply")
        else:
            expected = {"7": "connect", "35": "tls", "0": "ok" if http == "200" else "http"}.get(rc)
        if phase != expected or (phase == "ok" and not 0 < float(tcp) <= float(tls) <= float(first) <= float(total)):
            raise ValueError("inconsistent phase")
    return int(stamp), rc, phase, pop


def phase_summary(lines: list[str], slots: dict, now: int) -> dict:
    """Compare the current slot set within serial rounds; never impute a missing suffix."""
    validated_slots(slots)
    phases = {k: Counter() for k in NAMES}
    pops = {k: Counter() for k in NAMES}
    pairs = {f"{a}/{b}": Counter(both_marked=0, same_marker=0, both_failed=0)
             for a, b in combinations(NAMES, 2)}
    prior = matched = last = 0
    for line in lines:
        schema, stamp, *fields = line.split()
        if schema != "schema=cfip.head.v1" or not re.fullmatch(r"epoch=[0-9]{10}", stamp):
            raise ValueError("invalid header")
        epoch = int(stamp[6:])
        if not last < epoch <= now+5:
            raise ValueError("invalid clock")
        prior = epoch
        outcomes = {}
        current = True
        last = epoch
        for name, field in zip(NAMES, fields, strict=True):
            tag, raw = field.split(":")
            if not re.fullmatch(name+r"=[a-f0-9]{16}", tag):
                raise ValueError("invalid slot")
            current &= tag == name+"="+slot_id(slots[name])
            attempts = [parse_attempt(item, epoch) for item in raw.split(";")]
            if not 1 <= len(attempts) <= 3:
                raise ValueError("invalid count")
            for i, (start, rc, phase, _) in enumerate(attempts):
                if start < last + (2 if i else 0) or start > now+5:
                    raise ValueError("inconsistent times")
                last = start
                retry = rc in ("7", "28", "35") and phase not in ("peer", "unknown")
                if i < 2 and retry != (i < len(attempts)-1):
                    raise ValueError("invalid retry")
            outcomes[name] = attempts
        if not current:
            continue
        matched += 1
        for name, attempts in outcomes.items():
            phases[name].update(a[2] for a in attempts)
            pops[name][attempts[-1][-1]] += 1
        for a, b in combinations(NAMES, 2):
            pair = pairs[f"{a}/{b}"]
            left, right = outcomes[a][-1], outcomes[b][-1]
            if "-" not in (left[-1], right[-1]):
                pair["both_marked"] += 1
                pair["same_marker"] += int(left[-1] == right[-1])
            if all(len(outcomes[k]) == 3 and outcomes[k][-1][2] in (
                    "connect", "tls", "before_tcp", "before_tls", "before_reply", "after_reply") for k in (a, b)):
                pair["both_failed"] += 1
    if not matched or not current or now-prior > 120:
        raise ValueError("no current measurement")
    return dict(schema="cfip.head.summary.v1", path="direct_head", apply=False, epoch=prior,
                rounds=matched, excluded=len(lines)-matched, phases=phases, markers=pops, pairs=pairs)


def read_phases() -> dict:
    _, start, before = source.read_live_slots()
    raw = source._read_bytes(source.VM36+" --stdin", timeout=15, payload=b"""set -eu
[ ! -L /tmp/cfip-health ] || exit 1
cd /tmp/cfip-health
[ -f phases ] && [ ! -L phases ] && [ ! -L phases.previous ] || exit 1
if [ -f phases.previous ]; then
    tail -n 360 phases.previous
fi
tail -n 360 phases
""")
    _, end, after = source.read_live_slots()
    if before != after or not 0 <= end-start <= 90 or abs(time.time()-end) > 90 or not raw.endswith(b"\n"):
        raise ValueError("unstable history")
    return phase_summary(raw.decode("ascii").splitlines()[-360:], {k: str(v) for k, v in after.items()}, end)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live-head", action="store_true")
    mode.add_argument("--phases", action="store_true", help="summarize existing samples without sending HEAD")
    args = parser.parse_args()
    try:
        data = read_phases() if args.phases else live()
    except (ValueError, KeyError, OSError, TypeError, OverflowError):
        raise SystemExit("CFIP_HEALTH=BLOCKED unverified snapshot or probe") from None
    print(json.dumps(data, sort_keys=True))
    if args.live_head and data["action"] != "observe":
        raise SystemExit(1)
