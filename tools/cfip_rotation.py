"""One fixed, budgeted VM36 shadow retest. No production qualification or writes."""
import argparse
import csv
from datetime import datetime
import io
import json
from pathlib import Path
import re
import runpy
import time

import collect_cfip_inventory as collector
import cfip_schedule as schedule
import cfip_qualification as qualification
from collect_cfip_inventory import inv, shadow, source

HOME = Path.home() / "CFIP-110"
TOOLS = Path(__file__).resolve().parent
OBSERVER = TOOLS.parent / "lib/cfip-observer-v1.sh"
GATE = "fac40e6cfb99bbbc85758fab14a2e115cc9f5e685be063de27f4527cb98b92c4"
ORDER = ("incumbent", "candidate", "candidate", "incumbent")
CAL_ORDER = ("production", "incumbent", "incumbent", "production")
BYTE_ISSUE = (
    r"frame_lost|few_frames|counter_read|counter_range|port|progress|pair|size|identity|"
    r"counter_(?:live|final)_(?:missing|duplicate|reverse|untracked|format|zero|range|ambiguous|timeout|killed|read)"
)
DNS_FAILURE = re.compile(
    r"slot=(auto[1-4]?) resolver=(127\.0\.0\.1|192\.168\.1\.1|1\.1\.1\.1) "
    r"attempt=([123]) reason=(timeout|NXDOMAIN|SERVFAIL|invalid_or_failed)")
TRANSFER_FAILURE = re.compile(
    r"leg=([1-4]) mode=(isolated_fixed_incumbent|isolated_fixed_candidate|production_socks_1070) transfer=rejected "
    r"rc=([0-9]{1,3}) http=([0-9]{3}) bytes=([0-9]{1,8}) file_bytes=([0-9]{1,8}) "
    r"elapsed=([0-9]{1,3}\.[0-9]{6}) ")
TRANSFER_PHASES = re.compile(
    r"leg=([1-4]) mode=(isolated_fixed_incumbent|isolated_fixed_candidate|production_socks_1070) "
    r"transfer=(complete|rejected) rc=([0-9]{1,3}) http=([0-9]{3}) bytes=([0-9]{1,8}) "
    r"file_bytes=([0-9]{1,8}) elapsed=([0-9]{1,2}\.[0-9]{6}) "
    r"tls_ready_s=([0-9]{1,2}\.[0-9]{6}) ttfb_s=([0-9]{1,2}\.[0-9]{6}) "
    r"after_tls_s=([0-9]{1,2}\.[0-9]{6}) response_s=([0-9]{1,2}\.[0-9]{6}) "
    r"response_MiBps=([0-9]{1,8}\.[0-9]{3})")


class PreflightError(ValueError):
    """Only fixed codes may reach the CLI. Never echo a remote diagnostic."""


def production_status():
    script = (TOOLS / "audit-vm36-stable-live.sh").read_text(encoding="ascii")
    lines = source._read_bytes(source.VM36 + " --stdin", payload=script.encode(), timeout=115).decode().splitlines()
    if len(lines) == 4 and lines[0] == "STABLE_LIVE_ATTEMPT=1 unknown reason=api_dns":
        lines = lines[1:]
        attempt = 2
    else:
        attempt = 1
    if len(lines) != 3:
        raise PreflightError("audit_format")
    if lines[2] != "PAIR_LAYOUT=absent inbounds=3 vmess=1 api=false probe_ports=0":
        raise PreflightError("layout_unverified")
    unknown = re.fullmatch(rf"STABLE_LIVE_ATTEMPT={attempt} unknown reason="
                           r"(api_dns|consumer_failed|unreviewed_loader|occupancy_unknown|invalid_evidence)", lines[0])
    if unknown and lines[1] == "STABLE_LIVE=unknown":
        raise PreflightError("audit_"+unknown[1])
    if (lines[1] != "STABLE_LIVE=verified"
            or not lines[0].startswith(f"STABLE_LIVE_ATTEMPT={attempt} verified occupancy_known=1 ")):
        raise PreflightError("audit_unverified")
    fields = {}
    for token in lines[0].split()[2:]:
        match = re.fullmatch(r"([a-z][a-z0-9_]*)=([0-9]{1,8})", token)
        if not match or match[1] in fields:
            raise PreflightError("audit_format")
        fields[match[1]] = match[2]
    return dict(layout="absent", **{key: shadow.replay.uint(fields[key]) for key in (
        "real_header_verified_format", "real_path_id_valid", "real_profile_format_valid",
        "real_qualified", "real_stale_timestamp", "final")})


def candidates(archive, slots, now, *, collect_missing=False):
    trigger = collector.timer_epoch()
    audit, journal = source.read_latest()
    cycle = collector.natural_cycle(trigger, audit, journal)
    day = datetime.fromtimestamp(now, shadow.LOCAL).date()
    # The latest scheduled cycle spans midnight. Never fall back to yesterday
    # once a new discovery can start, even if its timer has not fired yet.
    cycle_age = (day - datetime.fromtimestamp(trigger, shadow.LOCAL).date()).days
    overnight = cycle_age == 1 and (now+28800) % shadow.DAY + schedule.FINISH < schedule.DISCOVERY
    if not 0 <= now - audit.exit < shadow.DAY or (cycle_age != 0 and not overnight):
        raise PreflightError("inventory_cycle_stale")
    history = collector.verified_history(archive, now)
    # The last pre-inventory invocation can seed diagnostics only, never a receipt.
    if not history and not overnight and cycle == "20261212-193224":
        reader = runpy.run_path(str(TOOLS / "replay-midrange-supply.py"))["read_journal"]
        _, samples = reader(journal, audit.report_rows, day, {day: set()}, audit=audit)
        rows = [dict(ip=str(source.project_ip(str(s.ip))), minimum=float(s.minimum),
                     formal=s.formal == "1", epoch=audit.start)
                for s in samples if s.transfer == "complete" and s.minimum >= 2
                and str(s.ip) not in slots.values()]
        return cycle, "journal_only", rows
    if (collect_missing and not overnight and now-audit.exit < shadow.replay.TTL
            and (not history or history[-1][0]["receipt"]["cycle"] != cycle)):
        collector.collect(archive)
        history = collector.verified_history(archive, int(time.time()))
    if not history:
        raise ValueError("no delivery")
    item, latest = history[-1]
    if (item["receipt"]["cycle"], item["triggered"], item["invocation"], item["start"],
            item["exit"], item["rows"], item["exported"]) != (
            cycle, trigger, audit.invocation, audit.start, audit.exit, audit.report_rows, audit.export_rows):
        raise ValueError("missing current receipt")
    formal = {r["candidate_ip"] for r in csv.DictReader(io.StringIO(latest["formal"]), delimiter="\t")}
    pool = shadow.pool([p["inventory"] for _, p in history], slots, now, dynamic=True)
    return cycle, "inventory", [dict(ip=r["ip"], minimum=r["minimum"], formal=r["ip"] in formal,
                                     rank=r["rank"], epoch=now-r["age_s"]) for r in pool["retained"]]


def executor_digest() -> str:
    return inv.digest(inv.encode([inv.digest(p.read_bytes()) for p in (
        TOOLS / "rehearse-vm36-probe-profile.sh", TOOLS.parent / "lib/shadow-budget-v1.sh",
        OBSERVER, Path(__file__))]))


def previous_runs(state, now):
    verified = {item["start"]: item for item in qualification.history(state, now)} if state.exists() else {}
    executor = executor_digest()
    attempts = []
    for path in state.glob("attempt-*.json"):
        entry = json.loads(inv.bounded(path))
        key = entry["start"] // 1800
        if path.name != f"attempt-{key}.json":
            raise ValueError("rotation identity mismatch")
        if now - entry["start"] > 5*shadow.DAY:
            continue
        mode = entry.get("mode", "isolated")
        if mode not in ("isolated", "calibration"):
            raise ValueError("unknown rotation mode")
        attempt = dict(start=entry["start"], ip=entry["ip"], status="unconfirmed", mode=mode)
        record = state / f"result-{key}.json"
        if record.exists():
            report = json.loads(inv.bounded(record))
            if (any(report[k] != entry[k] for k in ("start", "ip", "cycle", "source"))
                    or report["mode"] != mode or report["production_samples"] != 0):
                raise ValueError("mismatched retest result")
            if report["status"] == "cleanup_failed":
                raise ValueError("unresolved cleanup")
            attempt["status"] = report["status"]
            # A confirmed pre-reservation skip consumes the interval, not the old sample.
            if (report["status"] in ("busy", "budget") and report.get("reservation_seen") is False
                    and report.get("drill_rc") in (1, 75) and report.get("complete_legs") == 0
                    and "observed_bytes" not in report and "samples" not in report):
                attempt["untested"] = True
            if (mode == "isolated" and report["status"] == "transfer_failed"
                    and report.get("failed_leg") == 1 and report.get("role") == "incumbent"
                    and report.get("complete_legs") == 0 and report.get("observed_legs") == 1):
                attempt["untested"] = True
            renewal = entry.get("renewal", False)
            if renewal != report.get("renewal", False):
                raise ValueError("rotation intent mismatch")
            if report["status"] in ("isolated_complete", "candidate_only", "renewed"):
                if renewal != (report["status"] == "renewed") or (renewal and (
                        report.get("reserved_bytes") != schedule.GROUP or report.get("observed_bytes") != schedule.GROUP
                        or report.get("observed_legs") != 2 or entry["ip"] in entry["slots"].values())):
                    raise ValueError("invalid renewal evidence")
                samples = report["samples"]
                expected = ORDER if report["status"] == "isolated_complete" else ORDER[1:3]
                if (mode != "isolated" or tuple(s["role"] for s in samples) != expected
                        or any(s["peer"] != (entry["ip"] if s["role"] == "candidate" else entry["slots"]["auto"])
                               or s["received"] != 20971520 or s["http"] != 200 or s["sha256"] != shadow.BODY
                               for s in samples)):
                    raise ValueError("inconsistent isolated evidence")
                attempt["floor"] = min(s["MiBps"] for s in samples if s["role"] == "candidate")
                item = verified.get(entry["start"])
                if item and item["source_sha256"] != inv.digest(inv.encode([entry, report])):
                    raise ValueError("changed rotation evidence")
                if item and item["status"] == "isolated_complete" and item["environment"]["executor"] == executor:
                    attempt.update(floor=item["floor"], renewal_environment=item["environment"],
                                   renewal_parent=item["source_sha256"])
        attempts.append(attempt)
    return attempts


def latest_attempts(attempts: list[dict], now: int) -> dict:
    last = {}
    for attempt in attempts:
        stamp = attempt["start"]
        if type(stamp) is not int or stamp > now:
            raise ValueError("invalid rotation clock")
        ip = str(source.project_ip(attempt["ip"]))
        if attempt.get("mode") == "calibration" or attempt.get("untested"):
            continue
        if ip not in last or last[ip]["start"] < stamp:
            last[ip] = attempt
    return last


def shortlist(rows: list[dict], slots: dict, attempts: list[dict], now: int) -> dict:
    latest = latest_attempts(attempts, now)
    free = {r["ip"] for r in rows if 0 <= now-r["epoch"] < 2*shadow.DAY} - set(slots.values())
    ranked = sorted((a for ip, a in latest.items() if ip in free and now-a["start"] < shadow.replay.TTL
                     and a.get("floor", 0) >= 2), key=lambda a: (-a["floor"], -a["start"], a["ip"]))
    return dict(apply=False, source="isolated", counts={str(limit): sum(a["floor"] >= limit for a in ranked)
                for limit in (2, 3.5, 4.0, 6.5)}, candidates=[
                    dict(ip=a["ip"], minimum_MiBps=a["floor"], expires=a["start"]+shadow.replay.TTL)
                    for a in ranked])


def queue(rows, attempts, now, *, dynamic=False):
    last = latest_attempts(attempts, now)
    if any(now - a["start"] < 1800 for a in attempts):
        return []
    def due(row):
        prior = last.get(row["ip"], {})
        delay = 1800 if prior.get("status") in ("busy", "budget") else 6*3600
        if dynamic and prior.get("floor", 0) >= 2:
            delay = shadow.replay.TTL - schedule.WINDOW
            remaining = prior["start"] + shadow.replay.TTL - now
            if 0 < remaining <= schedule.FINISH:
                return False
        return 0 <= now-row["epoch"] < 2*shadow.DAY-schedule.FINISH and now-prior.get("start", 0) >= delay

    def priority(row):
        prior = last.get(row["ip"], {})
        previous = prior.get("start", 0)
        today = (now+28800)//shadow.DAY
        carry = prior.get("floor", 0) >= 3.5 and (previous+28800)//shadow.DAY in (today-1, today)
        # Reserve alternate time slots for discovery, even with a full carry-over queue.
        revisit = datetime.fromtimestamp(now, shadow.LOCAL).hour % 2 == 0
        if dynamic:
            expiry = previous + shadow.replay.TTL
            revisit_due = prior.get("floor", 0) >= 2 and now < expiry
            deadline = min(expiry, row["epoch"]+2*shadow.DAY)
            return (not renewal_expiry(prior, now), not revisit_due,
                    deadline if revisit_due else 0, expiry if revisit_due else 0, not (revisit and carry),
                    bool(previous), row.get("rank", 26), previous, row["ip"])
        return (not (revisit and carry), bool(previous), -prior.get("floor", 0),
                row["minimum"] < 3.5, row["formal"], -row["minimum"], previous, row["ip"])
    return sorted(filter(due, rows), key=priority)


def renewal_expiry(prior: dict, now: int) -> int:
    """Only a reconciled four-leg observation may seed a two-leg shadow trial."""
    if (prior.get("status") != "isolated_complete" or prior.get("floor", 0) < 2
            or not qualification.calibration.valid_environment(prior.get("renewal_environment"))
            or not qualification.HASH.fullmatch(prior.get("renewal_parent", ""))):
        return 0
    expiry = prior["start"] + shadow.replay.TTL
    return expiry if expiry > now else 0


def wire(ip, *, calibration=False, window=False, renewal=False, environment=None, inspect_env=False,
         single_pair=False, scheduled_env=None):
    ip = str(source.project_ip(ip))
    if (window or inspect_env) and (not calibration or (window and inspect_env)):
        raise ValueError("window requires calibration guard")
    mode = "--calibrate-active" if calibration else "--measure-retest"
    if single_pair:
        if not calibration or window or inspect_env or renewal:
            raise ValueError("invalid calibration layout")
        mode = "--calibrate-pair"
    binding = ""
    if renewal:
        if (calibration or not qualification.calibration.valid_environment(environment)
                or environment["executor"] != executor_digest()):
            raise ValueError("invalid calibration mode")
        expected = " ".join(environment[k] for k in ("passwall", "xray", "dependencies", "binary", "profile"))
        binding = f"readonly cfip_renew_env='{expected}'\n"
        mode = "--measure-renew"
    if window:
        mode = "--calibration-window"
    if inspect_env:
        mode = "--calibration-environment"
    guard = monitor_guard() if calibration and not (window or inspect_env) else ""
    if guard:
        binding = "readonly cfip_phase_wait=${CFIP_PHASE_WAIT:?}\n"
    if scheduled_env is not None:
        if (not qualification.calibration.valid_environment(scheduled_env)
                or scheduled_env["executor"] != executor_digest()
                or renewal and environment != scheduled_env):
            raise ValueError("scheduled environment changed")
        expected = " ".join(scheduled_env[k] for k in ("passwall", "xray", "dependencies", "binary", "profile"))
        binding += f"readonly cfip_scheduled_env='{expected}'\n"
    observer = OBSERVER.read_text(encoding="ascii")
    budget = (TOOLS.parent / "lib/shadow-budget-v1.sh").read_text(encoding="ascii")
    drill = (TOOLS / "rehearse-vm36-probe-profile.sh").read_text(encoding="utf8")
    return (f"""set -eu
[ "$(sha256sum </root/cf-dns-speedup/router-candidate-gate.sh | cut -d' ' -f1)" = {GATE} ] || exit 1
{guard}rc=0
bash -s -- {ip} {mode} <<'CFIP_RETEST' 2>&1 || rc=$?
{binding}{budget}
{observer}
{drill}
CFIP_RETEST
echo DRILL_RC=$rc
""").encode()


def monitor_guard() -> str:
    # Leave half the minute to prepare a calibration. A late start can
    # suppress the next health tick even if the drill never downloads.
    # This is only a scheduling hint. Never trust the file to grant a lock.
    return """monitor=/root/cfip-health/vm36-health.sh
latest=/tmp/cfip-health/latest
phase=0
waited=0
if [ -e "$monitor" ] || [ -L "$monitor" ]; then
    [ -f "$monitor" ] && [ ! -L "$monitor" ] || exit 1
    while [ "$phase" -lt 52 ] && [ -f "$latest" ] && [ ! -L "$latest" ]; do
        read -r schema stamp rest <"$latest" || break
        [ "$schema" = schema=cfip.health.v1 ] || break
        case "$stamp" in epoch=[1-9]?????????) stamp=${stamp#epoch=} ;; *) break ;; esac
        case "$stamp" in *[!0-9]*) break ;; esac
        now=$(date +%s) || exit 1
        age=$((now-stamp))
        [ "$age" -ge 30 ] && [ "$age" -le 112 ] || break
        sleep 1 || exit 1
        phase=$((phase+1))
    done
    if [ "$phase" -eq 52 ]; then
        echo "CAL_WAIT=$phase 0"
        echo 'health monitor busy'
        echo DRILL_RC=75
        exit 0
    fi
    exec 8<"$monitor"
    while ! flock -n 8; do
        if [ "$waited" -ge 20 ] || [ "$((phase+waited))" -ge 52 ]; then
            echo "CAL_WAIT=$phase $waited"
            echo 'health monitor busy'
            echo DRILL_RC=75
            exit 0
        fi
        sleep 1 || exit 1
        waited=$((waited+1))
    done
fi
export CFIP_PHASE_WAIT=$((phase+waited))
echo "CAL_WAIT=$phase $waited"
"""


class ReceiptError(ValueError):
    """Only fixed codes and bounded counters may cross the redaction boundary."""
    def __init__(self, code, leg=None, role=None):
        super().__init__(code)
        self.details = {"receipt_error": code}
        if leg is not None:
            self.details.update(failed_leg=leg, role=role)


def parse(lines, incumbent, candidate, start, end, *, calibration=False, failed=0, renewal=False,
          single_pair=False):
    timing = "active_calibration_v1" if calibration else "retest_v1"
    if failed:
        if calibration or failed not in (1, 4):
            raise ReceiptError("fallback_mode")
        timing = "candidate_only_v1"
    reserved = "CALIBRATION_RESERVED=83886080" if calibration else "RETEST_RESERVED=83886080"
    if single_pair:
        if not calibration or incumbent != candidate or failed or renewal:
            raise ReceiptError("pair_mode")
        timing, reserved = "active_pair_v1", f"CAL_PAIR_RESERVED={schedule.GROUP}"
    if renewal:
        if calibration or failed:
            raise ReceiptError("renewal_mode")
        timing = "renew_v1"
        reserved = f"RENEW_RESERVED={schedule.GROUP}"
    receipt = (f"VM36_PROFILE_DRILL=PASS auto_A_record={incumbent} candidate={candidate} parsed=3 "
               "malformed_rejected=1 staged_copy_restored=byte_exact test_listeners_after=0 "
               f"live_pid_unchanged=1 production_candidate_samples=0 timing={timing}")
    terminals = [s for s in lines if s.startswith(("VM36_PROFILE_DRILL=", "DRILL_RC="))]
    if lines[-2:] != [receipt, "DRILL_RC=0"] or terminals != lines[-2:]:
        raise ReceiptError("terminal")
    if [s for s in lines if "_RESERVED=" in s] != [reserved]:
        raise ReceiptError("reservation")
    if incumbent == candidate and not calibration:
        raise ReceiptError("occupied")
    if not 0 <= end-start <= 350:
        raise ReceiptError("group_window")
    rows = [s for s in lines if s.startswith("sample=")]
    order = CAL_ORDER if calibration else ORDER
    if single_pair:
        order = CAL_ORDER[:2]
    if renewal:
        order = ORDER[1:3]
        events = [s for s in lines if s.startswith(("leg=", "sample=", "RENEW_RESERVED="))]
        if (len(events) != 5 or events[0] != reserved or events[2::2] != rows
                or any(not line.startswith(f"leg={i} mode=isolated_fixed_candidate transfer=complete "
                                           "rc=0 http=200 bytes=20971520 file_bytes=20971520 ")
                       for i, line in enumerate(events[1::2], 1))):
            raise ReceiptError("renewal_transfers")
    if failed:
        order = ORDER[1:3] if failed == 1 else ORDER[:3]
    if len(rows) != len(order):
        raise ReceiptError("sample_count")
    if lines.index(reserved) > lines.index(rows[0]):
        raise ReceiptError("reservation")
    samples = []
    last_end = start-5
    for leg, (role, line) in enumerate(zip(order, rows, strict=True), 2 if failed == 1 else 1):
        expected = candidate if role == "candidate" else incumbent
        path = rf"isolated_fixed_{role} peer={re.escape(expected)}:443 local=redacted"
        extra = ""
        if role == "production":
            path = "production_socks_1070 peer=unknown local=unknown"
            extra = (rf"corroborated_peer={re.escape(expected)}:443 socket_delta=1 "
                     r"active_delta=2 passive_delta=1 matching_frames=(?:[2-9]|[1-9]\d{1,4}) continuous=1 ")
        match = re.fullmatch(
            rf"sample=(\d{{10}}) mode={path} "
            rf"http=200 bytes=20971520 elapsed=(\d{{1,2}}\.\d{{6}}) MiBps=(\d{{1,8}}\.\d{{3}}) "
            rf"body_sha256={shadow.BODY} {extra}(.+)", line, re.ASCII)
        if not match:
            raise ReceiptError("sample_identity_or_body", leg, role)
        proof = re.fullmatch(r"byte_check=consistent byte_frames=([0-9]{1,5}) edge_reply_bytes=([0-9]{1,12})", match[4])
        if not proof:
            issue = re.fullmatch(r"byte_check=unknown byte_frames=[0-9]{1,5} byte_issue="
                                 rf"({BYTE_ISSUE})", match[4])
            raise ReceiptError("byte_" + issue[1] if issue else "byte_evidence", leg, role)
        epoch, elapsed, speed = int(match[1]), float(match[2]), float(match[3])
        if epoch < last_end or not 0 < elapsed <= 35 or epoch + elapsed > end + 5:
            raise ReceiptError("leg_window", leg, role)
        if abs(20/elapsed-speed) > .000501:
            raise ReceiptError("rate", leg, role)
        if int(proof[1]) < 2 or not 20971520 <= int(proof[2]) <= 26214400:
            raise ReceiptError("byte_range", leg, role)
        # Use the same end time as the immutable ledger and calibration review.
        # Reject uncertain ordering here, before publishing a successful terminal.
        last_end = epoch + elapsed
        samples.append(dict(epoch=epoch, role=role, peer=expected, seconds=elapsed, MiBps=speed,
                            http=200, received=20971520, sha256=shadow.BODY, frames=int(proof[1]),
                            reply_bytes=int(proof[2])))
    windows = (len(samples)-2,) if failed or renewal or single_pair else (0, 2)
    if any(samples[i+1]["epoch"]+samples[i+1]["seconds"]-samples[i]["epoch"] > 120 for i in windows):
        raise ReceiptError("pair_window")
    return samples[-2:] if failed else samples


def transfer_phases(lines: list[str], order: tuple[str, ...]) -> list[dict]:
    """Keep timings separate from qualification. Response starts at the first header byte."""
    if len(lines) > len(order):
        return []
    phases = []
    for leg, line in enumerate(lines, 1):
        m = TRANSFER_PHASES.fullmatch(line)
        if not m:
            continue
        role = order[leg-1]
        mode = "production_socks_1070" if role == "production" else "isolated_fixed_"+role
        rc, http, received, size = map(int, m.group(4, 5, 6, 7))
        elapsed, tls, first, wait, response, rate = map(float, m.group(8, 9, 10, 11, 12, 13))
        if (int(m[1]) != leg or m[2] != mode or not 0 < received <= 20971520 or size != received
                or not 0 < tls <= first < elapsed <= 36 or response <= 0
                or abs(first-tls-wait) > 1e-8 or abs(elapsed-first-response) > 1e-8
                or abs(received/1048576/response-rate) > .000501
                or m[3] == "complete" and (rc != 0 or http != 200 or received != 20971520)):
            continue
        phases.append(dict(leg=leg, role=role, transfer=m[3], received=received, seconds=elapsed,
                           tls_ready_s=tls, ttfb_s=first, after_tls_s=wait, response_s=response,
                           response_MiBps=rate))
    return phases


def failed_transfer(lines, completed, order=ORDER):
    failures = [line for line in lines if "transfer=rejected" in line]
    if len(failures) != 1 or completed >= len(order):
        return {}
    match = TRANSFER_FAILURE.match(failures[0])
    role = order[completed]
    mode = "production_socks_1070" if role == "production" else "isolated_fixed_"+role
    if not match or int(match[1]) != completed+1 or match[2] != mode:
        return {}
    curl_rc, http, received, size = map(int, match.group(3, 4, 5, 6))
    if curl_rc == 28:
        reason = "curl_timeout"
    elif curl_rc:
        reason = "curl_failed"
    elif http != 200:
        reason = "http_status"
    elif received != 20971520 or size != received:
        reason = "byte_count"
    else:
        reason = "body_digest"
    return dict(reason=reason, failed_leg=completed+1, role=role, curl_rc=curl_rc, http=http,
                received=received, file_bytes=size, seconds=float(match[7]))


def fallback_evidence(lines: list[str], result: dict) -> dict:
    markers = [s for s in lines if s.startswith("INCUMBENT_FAILED=")]
    if markers not in (["INCUMBENT_FAILED=1"], ["INCUMBENT_FAILED=4"]):
        raise ReceiptError("fallback_marker")
    leg = int(markers[0][-1])
    info = failed_transfer(lines, leg-1)
    count = 3 if leg == 1 else 4
    if (not info or info["curl_rc"] not in {6, 7, 28, 35, 52, 55, 56}
            or info["http"] not in (0, 200) or info["received"] != info["file_bytes"]
            or info["received"] >= 20971520 or not 0 <= info["seconds"] <= 36
            or result.get("observed_legs") != count
            or result.get("observed_bytes") != (count-1)*20971520 + info["received"]):
        raise ReceiptError("fallback_transfer")
    events = [s for s in lines if s.startswith(("leg=", "sample=", "INCUMBENT_FAILED=", "RETEST_RESERVED="))]
    if not events or events.pop(0) != "RETEST_RESERVED=83886080" or len(events) != count*2:
        raise ReceiptError("fallback_order")
    for index in range(1, count+1):
        transfer, event = events[2*index-2:2*index]
        if index == leg:
            if "transfer=rejected" not in transfer or event != markers[0]:
                raise ReceiptError("fallback_order")
        elif ("transfer=complete rc=0 http=200 bytes=20971520 file_bytes=20971520 " not in transfer
              or not event.startswith("sample=")):
            raise ReceiptError("fallback_order")
    return info


def frame_counts(lines: list[str]) -> dict:
    details = {}
    edge = {s.removeprefix("EDGE_REJECT=") for s in lines if s.startswith("EDGE_REJECT=")}
    if edge and edge <= {"state", "owner", "counter", "duplicate", "invalid", "activity",
                         "snapshot", "reuse", "opening", "closing", "competing", "lost"}:
        details["edge_issues"] = sorted(edge)
    gaps = [s for s in lines if s.startswith("EDGE_GAPS=")]
    if (edge == {"counter"} and len(gaps) == 1
            and re.fullmatch(r"EDGE_GAPS=[0-9]{1,3}(?: [0-9]{1,3}){5}", gaps[0])):
        total, *missing, both = map(int, gaps[0].split("=")[1].split())
        third, fourth = missing[2:]
        if (max(missing) <= total <= 512 and (third or fourth)
                and both <= min(third, fourth) and third+fourth-both <= total):
            details["edge_gaps"] = dict(total=total, missing=missing, missing_both_final=both)
    for prefix, key, allowed in (
        ("CAL_TRANSIENT=", "transient_state", {"opening", "closing", "other"}),
        ("CAL_INVALID=", "invalid_frame", {"header", "baseline", "format", "owner_missing", "other_owner", "duplicate"}),
    ):
        values = [s[len(prefix):] for s in lines if s.startswith(prefix)]
        if len(values) == 1 and values[0] in allowed:
            details[key] = values[0]
    frames = [s for s in lines if s.startswith("ordinary_frame ")]
    fields = ("invalid", "transient", "unexpected", "lost", "outbound", "caller", "inbound")
    pattern = "ordinary_frame " + " ".join(key + r"=([0-9]{1,6})" for key in fields)
    if len(frames) == 1 and (match := re.fullmatch(pattern, frames[0])):
        details["frame_counts"] = dict(zip(fields, map(int, match.groups())))
        dials = [s for s in lines if s.startswith("CAL_DIALS=")]
        if len(dials) == 1 and (parts := re.fullmatch(r"CAL_DIALS=target:([0-9]{1,6}) other:([0-9]{1,6})", dials[0])):
            target, other = map(int, parts.groups())
            if (target+other == details["frame_counts"]["outbound"]
                    and other == details["frame_counts"]["unexpected"]):
                details["dial_counts"] = dict(target=target, other=other)
        scope = [s for s in lines if s.startswith("CAL_SCOPE=")]
        if len(scope) == 1 and (parts := re.fullmatch(
                r"CAL_SCOPE=edge:([0-9]{1,6}) inlet:([0-9]{1,6}) other:([0-9]{1,6})", scope[0])):
            counts = dict(zip(("edge", "inlet", "other"), map(int, parts.groups())))
            if sum(counts.values()) == details["frame_counts"]["transient"]:
                details["transient_scope"] = counts
    return details


def quiet_history(lines: list[str]) -> tuple[list[dict], list[str]]:
    """Consume only complete, bounded, pre-transfer diagnostic blocks."""
    history = []
    start = 0
    for index, line in enumerate(lines):
        if not line.startswith("CAL_RETRY="):
            continue
        match = re.fullmatch(r"CAL_RETRY=([1-8]) (frame|counters|tcp_change|socket_change|edge_change|edge_activity)", line)
        block = lines[start:index]
        details = frame_counts(block)
        fields = {"EDGE_REJECT=": "edge_issues", "EDGE_GAPS=": "edge_gaps", "CAL_INVALID=": "invalid_frame",
                  "CAL_TRANSIENT=": "transient_state", "CAL_SCOPE=": "transient_scope",
                  "CAL_DIALS=": "dial_counts", "ordinary_frame ": "frame_counts"}
        if (not match or int(match[1]) != len(history)+1 or len(block) > 10
                or any(not any(row.startswith(p) and k in details for p, k in fields.items()) for row in block)):
            raise ReceiptError("window_history")
        history.append(dict(reason=match[2], **details))
        start = index+1
    return history, lines[start:]


def busy_reason(lines: list[str]) -> str:
    for line in lines:
        match = re.search(r"production baseline busy before reservation reason="
                          r"(frame|socket_change|tcp_change|counters|edge_change|edge_activity)$", line)
        if match:
            return match[1]
        if line.endswith("production edge busy before reservation reason=window_changed"):
            return "window_changed"
        if line == "health monitor busy":
            return "health_lock"
        if line.endswith("project busy or unexpected lock"):
            return "project_lock"
        if line.endswith("system busy"):
            return "load"
    return "busy"


def without_notice(lines: list[str]) -> list[str]:
    if lines and re.fullmatch(
            r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} using PassWall runtime JSON fallback: global\.json",
            lines[0]):
        return lines[1:]
    return lines


def calibration_prefix(lines: list[str]) -> tuple[list[dict], list[str]]:
    """A successful lookup can follow one timeout per slot/resolver, in drill order."""
    rest = without_notice(lines)
    retries = []
    previous = -1
    resolvers = ("127.0.0.1", "192.168.1.1", "1.1.1.1")
    for line in rest:
        if not line.startswith("slot="):
            break
        match = DNS_FAILURE.fullmatch(line)
        if not match or match.groups()[2:] != ("1", "timeout"):
            raise ReceiptError("dns_lookup")
        slot, resolver = match[1], match[2]
        index = int(slot[4:] or 0)*3 + resolvers.index(resolver)
        if index <= previous:
            raise ReceiptError("dns_order")
        previous = index
        retries.append(dict(slot=slot, resolver=resolver))
    return retries, rest[len(retries):]


def parse_environment(lines: list[str], executor: str) -> dict:
    if len(lines) != 1 or not re.fullmatch(r"CAL_ENV=[a-f0-9]{64}( [a-f0-9]{64}){4}", lines[0]):
        raise ReceiptError("environment")
    return dict(zip(("passwall", "xray", "dependencies", "binary", "profile"),
                    lines[0][8:].split(), strict=True), executor=executor)


def current_environment(ip: str) -> dict:
    executor = executor_digest()
    payload = wire(ip, calibration=True, inspect_env=True)
    raw = source._read_bytes(source.VM36 + " --stdin", payload=payload, timeout=90)
    _, lines = calibration_prefix(raw.decode().splitlines())
    if len(lines) != 2 or lines[-1] != "DRILL_RC=0" or executor_digest() != executor:
        raise ValueError("unverified environment")
    return parse_environment(lines[:-1], executor)


def precheck_opens(lines: list[str], report: dict) -> list[str]:
    if not any(line.startswith("CAL_PRE_OPENS=") for line in lines):
        return lines
    counts = re.fullmatch(r"CAL_PRE_OPENS=([0-9]{1,10}) ([0-9]{1,10})", lines[0])
    if (not counts or any(line.startswith("CAL_PRE_OPENS=") for line in lines[1:])
            or not (int(counts[1]) or int(counts[2]))):
        raise ReceiptError("precheck_opens")
    report["precheck_opens"] = dict(active=int(counts[1]), passive=int(counts[2]))
    return lines[1:]


def window_result(lines: list[str]) -> dict:
    retries, lines = calibration_prefix(lines)
    history, lines = quiet_history(lines)
    extra = {"rejected_windows": history} if history else {}
    lines = precheck_opens(lines, extra)
    if retries:
        extra["dns_retries"] = retries
    if lines == ["CAL_WINDOW=quiet reserved=0 observed=0 qualified=0", "DRILL_RC=0"]:
        if len(history) >= 8 or any(item["reason"] == "counters" for item in history):
            raise ReceiptError("window_history")
        return dict(status="plan", window="quiet", production_samples=0, **extra)
    if (lines and lines[-1] in ("DRILL_RC=1", "DRILL_RC=75")
            and any("busy" in line for line in lines)):
        if history:
            extra.update({k: v for k, v in history[-1].items() if k != "reason"})
        extra.update(frame_counts(lines))
        return dict(status="busy", window="busy", reason=busy_reason(lines),
                    production_samples=0, **extra)
    raise ValueError("unverified window")


def record_response(result, raw, end):
    # Store only bounded, allowlisted diagnostics. Remote stderr can contain private data.
    result.update(response_sha256=inv.digest(raw), end=end, status="rejected")
    try:
        lines = raw.decode().splitlines()
    except UnicodeDecodeError:
        result["reason"] = "invalid_encoding"
        return
    terminal = re.fullmatch(r"DRILL_RC=([0-9]{1,3})", lines[-1]) if lines else None
    rc = int(terminal[1]) if terminal else None
    calibration = result.get("mode") == "calibration"
    if calibration and lines and lines[0].startswith("CAL_WAIT="):
        wait = re.fullmatch(r"CAL_WAIT=([0-9]{1,2}) ([0-9]{1,2})", lines.pop(0))
        if (not wait or int(wait[2]) > 20 or int(wait[1])+int(wait[2]) > 52
                or any(line.startswith("CAL_WAIT=") for line in lines)):
            result.update(reason="invalid_monitor_wait")
            if any("cleanup incomplete" in line for line in lines):
                result.update(status="cleanup_failed")
            return
        result.update(health_phase_s=int(wait[1]), health_lock_s=int(wait[2]))
    order = CAL_ORDER if calibration else ORDER
    label = "CALIBRATION_RESERVED" if calibration else "RETEST_RESERVED"
    single_pair = result.get("calibration_layout") == "active_pair_v1"
    if single_pair:
        order, label = CAL_ORDER[:2], "CAL_PAIR_RESERVED"
    renewal = result.get("renewal", False)
    if renewal:
        order, label = ORDER[1:3], "RENEW_RESERVED"
    amount = len(order)*20971520
    result.update(drill_rc=rc, reservation_seen=f"{label}={amount}" in lines,
                  complete_legs=sum(line.startswith("sample=") for line in lines))
    if result["reservation_seen"]:
        result.update(reserved_bytes=amount)
    counters = [line for line in lines if line.startswith("PRIVATE_OPENS=")]
    if counters and not calibration:
        changes = []
        for line in counters:
            entry = re.fullmatch(r"PRIVATE_OPENS=([1-4]) ([0-9]{1,10}) ([0-9]{1,10})", line)
            if not entry or int(entry[1]) != len(changes)+1 or len(changes) >= len(order):
                break
            changes.append(dict(active=int(entry[2]), passive=int(entry[3])))
        if len(changes) == len(counters):
            result["private_opens"] = changes
    if calibration and (rc == 0 or any(line.startswith(("CAL_RETRY=", "CAL_PRE_OPENS=")) for line in lines)):
        try:
            retries, lines = calibration_prefix(lines)
            if retries:
                result["dns_retries"] = retries
            history, rest = quiet_history(lines)
            rest = precheck_opens(rest, result)
            if (rc == 0 or result["reservation_seen"]) and (
                    len(history) >= 8 or any(item["reason"] == "counters" for item in history)):
                raise ReceiptError("window_history")
            if history:
                result["rejected_windows"] = history
            if history and not result["reservation_seen"]:
                result.update({k: v for k, v in history[-1].items() if k != "reason"})
            lines = rest
        except ReceiptError:
            result.update(reason="window_history")
            if any("cleanup incomplete" in line for line in lines):
                result.update(status="cleanup_failed")
            return
    if result["reservation_seen"]:
        transfers = [line for line in lines if line.startswith("leg=")]
        sizes = []
        for index, line in enumerate(transfers[:len(order)]):
            role = order[index]
            mode = "production_socks_1070" if role == "production" else "isolated_fixed_"+role
            counter = re.match(rf"leg={index+1} mode={mode} transfer=(?:complete|rejected) "
                               r"rc=[0-9]{1,3} http=[0-9]{3} bytes=([0-9]{1,8}) ", line)
            if not counter or int(counter[1]) > 20971520:
                break
            sizes.append(int(counter[1]))
        result.update(observed_bytes=sum(sizes), observed_legs=len(sizes))
        aborts = [line for line in lines if line.startswith("CAL_ABORT=")]
        if aborts:
            abort = re.fullmatch(r"CAL_ABORT=([14]) body_min=([0-9]{1,8})", aborts[0])
            if (not calibration or rc == 0 or len(aborts) != 1 or not abort
                    or len(sizes) != len(transfers) or len(sizes) >= len(order)
                    or int(abort[1]) != len(sizes)+1 or order[len(sizes)] != "production"
                    or int(abort[2]) > 20971520 or result["complete_legs"] != len(sizes)
                    or not any(s.endswith("calibration byte attribution rejected") for s in lines)):
                result.update(reason="invalid_abort")
                if rc == 90 or any("cleanup incomplete" in s for s in lines):
                    result.update(status="cleanup_failed")
                return
            result.update(aborted_leg=int(abort[1]), body_min_bytes=int(abort[2]),
                          observed_bytes=sum(sizes)+int(abort[2]), observed_lower_bound=True)
        if len(sizes) == len(transfers):
            phases = transfer_phases(transfers, order)
            if phases:
                result["transfer_phases"] = phases
    fallback = any(s.startswith("INCUMBENT_FAILED=") for s in lines)
    for message, status in (("cleanup incomplete", "cleanup_failed"), ("budget unavailable", "budget"),
                            ("busy", "busy"), ("transfer=rejected", "transfer_failed")):
        if status == "transfer_failed" and fallback and rc == 0:
            continue
        if any(message in line for line in lines):
            result["status"] = status
            if status == "busy":
                result["reason"] = busy_reason(lines)
                result.update(frame_counts(lines))
            if status == "transfer_failed":
                failures = [s for s in lines if "transfer=rejected" in s]
                if fallback and len(failures) == 2 and result.get("observed_legs") in (2, 3):
                    result.update(failed_transfer(failures[-1:], result["observed_legs"]-1, order))
                else:
                    result.update(failed_transfer(lines, result["complete_legs"], order))
            return
    if rc == 1 and len(lines) >= 3 and lines[-2].endswith((" ERROR: slot resolver failed",
                                                           " ERROR: local slot resolver failed")):
        failure = DNS_FAILURE.fullmatch(lines[-3])
        if failure:
            slot, resolver, attempt, reason = failure.groups()
            result.update(reason="dns_"+reason.lower(), slot=slot, resolver=resolver, attempt=int(attempt))
            return
    if rc != 0:
        result["reason"] = "drill_failed" if rc is not None else "missing_terminal"
        if rc == 1 and len(lines) >= 2 and lines[-2].endswith(" ERROR: Xray differs from reviewed binary"):
            result["reason"] = "unreviewed_xray"
            return
        for issue in ("production peer", "isolated peer", "byte attribution", "environment", "flow identity"):
            if any(line.endswith(f"calibration {issue} rejected") for line in lines):
                result["reason"] = "calibration_" + issue.replace(" ", "_")
        if result["reason"] == "calibration_flow_identity":
            result.update(frame_counts(lines))
            notes = [s for s in lines if s.startswith("FLOW_FINAL_REJECT=")]
            if (rc == 1 and len(notes) == 1 and len(lines) >= 3 and lines[-3] == notes[0]
                    and lines[-2].endswith("calibration flow identity rejected")
                    and (match := re.fullmatch(
                        r"FLOW_FINAL_REJECT=([1-4]) (binding|frames|edge|checksum|"
                        r"candidate_(?:endpoint|read|snapshot|competing|duplicate|reuse|state|closing))", notes[0]))):
                leg, issue = int(match[1]), match[2]
                if (leg == result.get("observed_legs") and leg <= len(order)
                        and (not issue.startswith("candidate_") or order[leg-1] == "candidate")
                        and (issue != "edge" or order[leg-1] == "production")):
                    result.update(failed_leg=leg, role=order[leg-1], identity_issue=issue)
        if result["reason"] == "calibration_byte_attribution":
            codes = [s for s in lines if s.startswith("CAL_BYTE_REJECT=")]
            if len(codes) == 1 and (match := re.fullmatch(
                    rf"CAL_BYTE_REJECT=({BYTE_ISSUE}) "
                    r"frames=([0-9]{1,5})", codes[0])):
                result.update(byte_issue=match[1], byte_frames=int(match[2]))
                causes = [s for s in lines if s.startswith("FLOW_REJECT=")]
                if (match[1] == "identity" and len(causes) == 1 and
                        re.fullmatch(r"FLOW_REJECT=(process|socket|owner|edge_activity|reuse|counter|loopback)", causes[0])):
                    result["identity_issue"] = causes[0].split("=")[1]
            result.update(frame_counts(lines))
        if calibration and result["reason"] == "calibration_production_peer":
            codes = [s for s in lines if s.startswith("CAL_PEER_REJECT=")]
            if len(codes) == 1 and codes[0].split("=", 1)[1] in {
                    "counters_unavailable", "frame_ambiguous", "few_frames", "caller_mismatch", "tcp_counts",
                    "scope_unverified"}:
                result["peer_issue"] = codes[0].split("=", 1)[1]
            result.update(frame_counts(lines))
        return
    try:
        failure = fallback_evidence(lines, result) if fallback else {}
        if single_pair and result.get("observer_version") != 1:
            raise ReceiptError("pair_observer")
        samples = parse(lines, result["incumbent"], result["ip"], result["start"], end,
                        calibration=calibration, failed=failure.get("failed_leg", 0), renewal=renewal,
                        single_pair=single_pair)
        if result.get("observer_version") == 1:
            events = [s for s in lines if s.startswith(("leg=", "sample=", "CFIP_FLOW_V1=", "CFIP_LOOP_V1=",
                                                        "INCUMBENT_FAILED="))]
            count = 3 if failure.get("failed_leg") == 1 else len(order)
            for leg in range(1, count+1):
                if not events:
                    raise ReceiptError("missing_transfer")
                transfer = events.pop(0)
                if failure.get("failed_leg") == leg:
                    if not events or events.pop(0) != f"INCUMBENT_FAILED={leg}":
                        raise ReceiptError("fallback_order")
                    continue
                role = order[leg-1]
                if role == "production":
                    loop = re.fullmatch(rf"CFIP_LOOP_V1={leg} ([1-9][0-9]{{0,4}}) ([1-9][0-9]{{0,7}})",
                                        events.pop(0) if events else "")
                    if (not loop or not 2 <= int(loop[1]) <= samples[leg-1]["frames"]
                            or not int(loop[1]) <= int(loop[2]) <= 26214400):
                        raise ReceiptError("loopback_evidence", leg, role)
                    samples[leg-1].update(loop_frames=int(loop[1]), loop_progress_bytes=int(loop[2]))
                if (len(events) < 2 or not events[0].startswith(f"CFIP_FLOW_V1={leg} ")
                        or not events[1].startswith("sample=")):
                    raise ReceiptError("transfer_order")
                mode = "production_socks_1070" if role == "production" else "isolated_fixed_"+role
                timing = re.match(rf"leg={leg} mode={mode} transfer=complete rc=0 http=200 "
                                  r"bytes=20971520 file_bytes=20971520 elapsed=(\d{1,2}\.\d{6}) ", transfer)
                if not timing or f" elapsed={timing[1]} " not in events[1]:
                    raise ReceiptError("transfer_evidence")
                del events[:2]
            if events:
                raise ReceiptError("extra_transfer")
            if not fallback and (result.get("observed_legs") != len(samples)
                                 or result.get("observed_bytes") != len(samples)*20971520):
                raise ReceiptError("transfer_count")
            flows = [line for line in lines if line.startswith("CFIP_FLOW_V1=")]
            if len(flows) != len(samples) + int(failure.get("failed_leg", 0) == 4):
                raise ReceiptError("flow_count")
            if fallback:
                flows = flows[-2:]
            seen = set()
            for n, (line, sample) in enumerate(zip(flows, samples, strict=True), 2 if fallback else 1):
                prefix = f"CFIP_FLOW_V1={n} {sample['peer']} {sample['frames']} "
                digest = line.removeprefix(prefix)
                if not re.fullmatch("[a-f0-9]{64}", digest) or digest in seen:
                    raise ReceiptError("flow_identity")
                seen.add(digest)
                sample["flow_sha256"] = digest
        if calibration or result.get("observer_version") == 1:
            evidence = [line for line in lines if line.startswith("CAL_ENV=")]
            result["environment"] = parse_environment(evidence, result["executor"])
        if renewal:
            result.update(status="renewed", samples=samples, apply=False)
            return
        if fallback:
            result.update(status="candidate_only", samples=samples, incumbent_failure=failure,
                          candidate_floor=min(s["MiBps"] for s in samples), apply=False)
            return
        result.update(samples=samples, observed_bytes=sum(s["received"] for s in samples), observed_legs=len(samples))
    except ReceiptError as exc:
        result["reason"] = "invalid_receipt"
        result.update(exc.details)
        return
    result["status"] = "calibration_complete" if calibration else "isolated_complete"


def preflight() -> tuple[dict, int, dict]:
    try:
        production = production_status()
    except PreflightError:
        raise
    except (ValueError, OSError, KeyError) as exc:
        raise PreflightError("audit_transport" if str(exc) == "fixed maintenance read failed or timed out"
                             else "audit_input") from None
    try:
        _, stamp, occupied = source.read_live_slots()
    except (ValueError, OSError, KeyError) as exc:
        code = {"fixed maintenance read failed or timed out": "snapshot_transport",
                "VM36 maintenance check failed": "maintenance_check",
                "missing or inconsistent VM36 snapshot": "snapshot_inconsistent",
                "invalid or duplicate VM36 slot": "slot_identity"}.get(str(exc), "snapshot_input")
        if re.fullmatch(r"missing or conflicting DNS for auto[1-4]?", str(exc)):
            code = "slot_dns_"+str(exc).split()[-1]
        raise PreflightError(code) from None
    return production, stamp, {k: str(v) for k, v in occupied.items()}


def read_budget() -> bytes:
    return source._read_bytes(source.VM36 + " --stdin", timeout=15,
        payload=b"""set -eu
f=/root/cf-dns-speedup/shadow-download.budget
[ -f "$f" ] && [ ! -L "$f" ] && [ "$(wc -c <"$f")" -le 24 ] || exit 1
cat "$f"
""")


def run(execute: bool, *, calibration: bool = False, single_pair: bool = False,
        scheduled: str | None = None) -> dict:
    scheduled_env = None
    if scheduled is not None:
        if calibration or single_pair or not qualification.HASH.fullmatch(scheduled):
            raise ValueError("invalid scheduled invocation")
        triggered = int(time.time())
        task = schedule.windows_task(triggered)
        if task is None:
            return dict(status="skip", reason="off_tick", production_samples=0)
        single_pair = calibration = task == "calibrate"
    if single_pair and not calibration:
        raise ValueError("pair requires calibration")
    archive, state = HOME / "inventory", HOME / "rotation"
    if state.is_symlink() or (not calibration and (not archive.is_dir() or archive.is_symlink())):
        raise ValueError("private archive unavailable")
    production, stamp, slots = preflight()
    if scheduled is not None:
        if production["final"] >= 3:
            return dict(status="skip", reason="reserve_target_met", production=production, production_samples=0)
        scheduled_env = current_environment(slots["auto"])
        if inv.digest(inv.encode(scheduled_env)) != scheduled:
            raise PreflightError("environment_changed")
    if schedule.protected_time(stamp):
        return dict(status="skip", reason="protected", production=production, production_samples=0)
    if calibration:
        cycle, origin, rows = f"active-{stamp//1800}", "live_slots", []
    else:
        cycle, origin, rows = candidates(archive, slots, stamp, collect_missing=execute)
    if scheduled is not None:
        balance = read_budget()
    now = int(time.time())
    if not -5 <= now-stamp <= 90:
        raise ValueError("stale VM36 clock")
    if schedule.protected_time(now):
        return dict(status="skip", reason="protected", production=production, production_samples=0)
    if scheduled is not None and (triggered//1800 != now//1800 or schedule.windows_task(now) != task):
        return dict(status="skip", reason="off_tick", production=production, production_samples=0)
    attempts = previous_runs(state, now)
    pending = queue(rows, attempts, now, dynamic=True)
    days = {}
    for a in attempts:
        if a.get("floor", 0) >= 3.5:
            days.setdefault(a["ip"], set()).add((a["start"]+28800)//shadow.DAY)
    result = dict(cycle=cycle, source=origin, retained=len(rows), pending=len(pending), production=production,
                  minimum_gap=max(0, 10-len(rows)), target_gap=max(0, 20-len(rows)),
                  shadow_before=shortlist(rows, slots, attempts, now),
                  isolated_multi_day=sum(len(dates) >= 2 for dates in days.values()),
                  production_samples=0, mode="isolated", status="plan" if pending else "skip")
    result["executor"] = executor_digest()
    result["observer_version"] = 1
    if calibration:
        pending = [] if any(now-a["start"] < 1800 for a in attempts) else [{"ip": slots["auto"]}]
        if single_pair:
            result["calibration_layout"] = "active_pair_v1"
        result.update(mode="calibration", equivalence_reviewed=False, observer_version=1,
                      pending=len(pending), status="plan" if pending else "skip",
                      retained=None, minimum_gap=None, target_gap=None, shadow_before=None,
                      task_id=f"cal:{now//1800}:{slots['auto']}", task_reason="calibrate")
    if not pending or (not calibration and production["final"] >= 3):
        result["status"] = "skip"
        if not calibration and production["final"] >= 3:
            result["reason"] = "reserve_target_met"
        elif not calibration and not rows:
            result["reason"] = "empty_inventory"
        elif any(now-a["start"] < 1800 for a in attempts):
            result["reason"] = "global_cooldown"
        else:
            result["reason"] = "no_due_candidate"
        return result
    ip = pending[0]["ip"]
    result.update(ip=ip, incumbent=slots["auto"])
    renew = False
    if not calibration:
        prior = latest_attempts(attempts, now).get(ip, {})
        renew = bool(renewal_expiry(prior, now))
        if renew:
            result["renewal_parent"] = prior["renewal_parent"]
        result.update(task_id=f"l2:{now//1800}:{ip}", task_reason="renew" if renew else "test", renewal=renew)
    if scheduled is not None:
        cost = schedule.GROUP if single_pair or renew else 2*schedule.GROUP
        if schedule.ledger(balance, now)+cost > schedule.SHADOW_LIMIT:
            result.update(status="skip", reason="budget")
            return result
    if not execute:
        return result
    payload = wire(ip, calibration=calibration, renewal=renew, single_pair=single_pair,
                   environment=prior["renewal_environment"] if renew else None, scheduled_env=scheduled_env)
    state.mkdir(mode=0o700, exist_ok=True)
    # A lost connection still consumes this half-hour. VM36 enforces the byte cap.
    key = now // 1800
    intent = dict(start=now, ip=ip, cycle=cycle, source=origin, script=inv.digest(payload), slots=slots,
                  mode=result["mode"], task_id=result["task_id"], renewal=renew,
                  executor=result["executor"], observer_version=1)
    if renew:
        intent["renewal_parent"] = result["renewal_parent"]
    if single_pair:
        intent["calibration_layout"] = result["calibration_layout"]
    inv.save(state / f"attempt-{key}.json", intent)
    result.update(start=now, status="transport_unknown")
    try:
        raw = source._read_bytes(source.VM36 + " --stdin", payload=payload, timeout=schedule.FINISH)
        record_response(result, raw, int(time.time()))
        if renew and result["status"] == "renewed":
            if result["end"] >= prior["start"] + shadow.replay.TTL:
                result.update(status="rejected", reason="renewal_parent_expired")
            elif result.get("environment") != prior["renewal_environment"]:
                result.update(status="rejected", reason="renewal_environment_changed")
    finally:
        inv.save(state / f"result-{key}.json", result)
        qualification.publish(state, intent, result)
    if not calibration and result["status"] != "cleanup_failed":
        end = int(time.time())
        result["shadow_after"] = shortlist(rows, slots, previous_runs(state, end), end)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="execute at most one budgeted group")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--calibrate-active", action="store_true", help="compare auto to its isolated copy")
    mode.add_argument("--calibrate-pair", action="store_true", help="one production and one isolated auto leg")
    mode.add_argument("--window", action="store_true", help="check passive calibration conditions only")
    mode.add_argument("--scheduled", metavar="ENV_SHA256", help="select a fixed Beijing slot with a reviewed environment")
    try:
        args = parser.parse_args()
        if args.window and (args.once or args.calibrate_active):
            parser.error("--window is standalone")
        report = run(args.once, calibration=args.calibrate_active or args.window or args.calibrate_pair,
                     single_pair=args.calibrate_pair, scheduled=args.scheduled)
        if args.window and report["status"] == "plan":
            payload = wire(report["ip"], calibration=True, window=True)
            lines = source._read_bytes(source.VM36 + " --stdin", payload=payload, timeout=90).decode().splitlines()
            report = window_result(lines)
    except PreflightError as exc:
        raise SystemExit(f"CFIP_ROTATION=BLOCKED preflight={exc}") from None
    except (OSError, ValueError, TypeError, KeyError, OverflowError, AttributeError) as exc:
        raise SystemExit(f"CFIP_ROTATION=BLOCKED ({type(exc).__name__})") from None
    print(json.dumps(report, sort_keys=True))
    if report["status"] not in {"plan", "skip", "busy", "budget", "isolated_complete", "calibration_complete",
                                "candidate_only", "renewed"}:
        raise SystemExit(1)
