"""Replay Sidecar cycles and plan fixed-budget VM36 shadow queues. Offline unless --live-cycle is set."""
import argparse
import csv
import hashlib
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from ipaddress import IPv4Address
from pathlib import Path


OBS_FIELDS = "beijing_day ip min_MiBps avg_MiBps occupied_before_sync formal_top3 http1 http2 bytes1 bytes2".split()
SLOT_FIELDS = "beijing_day auto auto1 auto2 auto3 auto4".split()
RESULT_FIELDS = "probe_day available_day ip path_mode status min_MiBps http1 http2 bytes1 bytes2".split()
DRILL_FIELDS = "probe_day available_day daily_count filename sha256".split()
DRILL_INDEX = "midrange-drills.tsv"
MINIMUM, EXCELLENT = Decimal("3.5"), Decimal("6.5")
ROUND_BYTES = 20 * 1024 * 1024
MAX_AGE = 2  # Beijing calendar days after an actual, eligible measurement
PASS_DAYS = 3
PASS_WINDOW = 5  # number of preceding Beijing dates used for shadow follow-up
ONE_DAY = timedelta(days=1)
BEIJING = timezone(timedelta(hours=8))
OBJECT_SHA = "ae07013a948fc3b2bbe699e25522e6d6e20e0bc298fceb051a755f3a860b32f3"


def rows(path, headers):
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, delimiter="\t", strict=True)
        if reader.fieldnames not in headers:
            raise ValueError(f"{path}: unexpected TSV header")
        for row in reader:
            if None in row or any(value in (None, "") for value in row.values()):
                raise ValueError(f"{path}:{reader.line_num}: incomplete or extra fields")
            yield row


def speed(value):
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"invalid speed {value!r}") from exc
    if not number.is_finite() or number < 0:
        raise ValueError(f"invalid speed {value!r}")
    return number


def transfer(row):
    expected = ("200", "200", str(ROUND_BYTES), str(ROUND_BYTES))
    values = tuple(row[k] for k in ("http1", "http2", "bytes1", "bytes2"))
    for i, value in enumerate(values):
        if value != "unknown" and not (value.isascii() and value.isdigit()
                                       and (i >= 2 or len(value) == 3)):
            raise ValueError(f"malformed transfer field {value!r}")
    if any(v not in ("unknown", want) for v, want in zip(values, expected)):
        return "failed"
    return "complete" if values == expected else "unknown"


@dataclass(frozen=True)
class Sample:
    ip: IPv4Address
    minimum: Decimal
    average: Decimal
    occupied: bool
    formal: str
    http_failed: bool
    transfer: str
    available: date

    def rank(self):
        return -self.minimum, -self.average, self.ip

    def free_mid(self):
        return not self.occupied and self.transfer != "failed" and MINIMUM <= self.minimum < EXCELLENT


def read_cycles(path):
    cycles = defaultdict(list)
    seen = set()
    for row in rows(path, [OBS_FIELDS, OBS_FIELDS + ["available_day"]]):
        day = date.fromisoformat(row["beijing_day"])
        available = date.fromisoformat(row.get("available_day", row["beijing_day"]))
        ip = IPv4Address(row["ip"])
        minimum, average = (speed(row[k]) for k in ("min_MiBps", "avg_MiBps"))
        if minimum > average or available < day:
            raise ValueError(f"inconsistent speed or availability for {ip} on {day}")
        if row["occupied_before_sync"] not in {"0", "1"} or row["formal_top3"] not in {"0", "1", "unknown"}:
            raise ValueError(f"incomplete snapshot or malformed export evidence for {ip}")
        if (day, ip) in seen:
            raise ValueError(f"duplicate sample for {ip} on {day}")
        seen.add((day, ip))
        if cycles[day] and cycles[day][0].available != available:
            raise ValueError(f"partial cycle availability on {day}")
        http_failed = any(row[k] not in ("200", "unknown") for k in ("http1", "http2"))
        cycles[day].append(Sample(ip, minimum, average, row["occupied_before_sync"] == "1",
                                  row["formal_top3"], http_failed, transfer(row), available))
    return cycles


def read_journal(stream, count, available, slots, *, audit=None, evidence=None):
    """Read one UTC Sidecar service invocation, using the independent audit row count."""
    if not 1 <= count <= 100:
        raise ValueError("invalid audit report row count")
    samples, exported = {}, []
    start = previous = first_sample = last_sample = export_time = finish = None
    formal_count = reserve_count = None
    epoch = None
    for number, line in enumerate(stream, 1):
        if number > 512 or len(line) > 2048:
            raise ValueError("journal exceeds single-cycle limits")
        line = line.rstrip("\r\n")
        if line.startswith("candidate export row:"):
            row = re.fullmatch(r"candidate export row: epoch=([0-9]{10}) rank=([1-3]) candidate=([0-9.]+)", line)
            if not row or export_time is None or reserve_count is not None or int(row[2]) != len(exported) + 1:
                raise ValueError("invalid formal rank or order")
            if epoch is None:
                epoch = int(row[1])
            if epoch != int(row[1]) or not last_sample.timestamp() <= epoch <= export_time.timestamp():
                raise ValueError("inconsistent formal export epoch")
            exported.append(IPv4Address(row[3]))
            continue
        # Only consume selected fixed messages. Never echo unrelated journal text.
        timestamp, message = line[:19], line[20:]
        if not message.startswith(("path probe passed:", "proxy validation:", "candidate export complete:",
                                   "reserve candidate export complete:", "observation complete:", "ERROR:")):
            continue
        try:
            instant = datetime.strptime(timestamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        except ValueError:
            raise ValueError("invalid Sidecar timestamp") from None
        if line[19:20] != " " or (audit and not audit.start <= instant.timestamp() <= audit.exit):
            raise ValueError("journal outside the audited invocation")
        if finish or (previous and instant < previous) or message.startswith("ERROR:"):
            raise ValueError("failed, mixed or out-of-order Sidecar cycle")
        previous = instant
        if message.startswith("path probe passed:"):
            if start is not None:
                raise ValueError("multiple Sidecar cycles")
            if not re.fullmatch(r"path probe passed: host/sidecar exit relation is (same|different)", message):
                raise ValueError("invalid path probe")
            start = instant
        elif start is None:
            raise ValueError("missing Sidecar start")
        elif message.startswith("proxy validation:"):
            row = re.fullmatch(
                r"proxy validation: candidate=([0-9.]+) min=([0-9]+\.[0-9]{2})MB/s avg=([0-9]+\.[0-9]{2})MB/s "
                r"status=(?:low|pass) http1=(000|200) http2=(000|200) bytes1=([0-9]+) bytes2=([0-9]+)", message)
            if not row or export_time is not None:
                raise ValueError("missing, legacy or misplaced transfer evidence")
            ip = IPv4Address(row[1])
            minimum, average = speed(row[2]), speed(row[3])
            if ip in samples or minimum > average:
                raise ValueError("duplicate candidate or inconsistent rate")
            fields = dict(zip(OBS_FIELDS[-4:], row.groups()[3:]))
            samples[ip] = Sample(ip, minimum, average, False, "unknown", (row[4], row[5]) != ("200", "200"),
                                 transfer(fields), available)
            if evidence is not None:
                evidence.append(dict(ip=str(ip), min_MiBps=row[2], avg_MiBps=row[3], **fields))
            first_sample = first_sample or instant
            last_sample = instant
        elif message.startswith("candidate export complete:"):
            row = re.fullmatch(r"candidate export complete: exported_candidates=([0-3]); "
                               r"destination=/var/lib/cfip-sidecar-export/candidates\.latest\.tsv", message)
            if not row or export_time is not None or len(samples) != count:
                raise ValueError("incomplete observations or invalid formal export")
            export_time, formal_count = instant, int(row[1])
            if audit and formal_count != audit.export_rows:
                raise ValueError("formal export count differs from independent audit")
        elif message.startswith("reserve candidate export complete:"):
            row = re.fullmatch(r"reserve candidate export complete: exported_reserve_candidates=([0-9]+); "
                               r"destination=/var/lib/cfip-sidecar-export/reserve-candidates\.latest\.tsv", message)
            if not row or reserve_count is not None or formal_count != len(exported):
                raise ValueError("missing ranks or invalid reserve export")
            reserve_count = int(row[1])
            # The deployed reserve exporter retains failures below the formal floor.
            if reserve_count != min(12, sum(s.minimum < MINIMUM for s in samples.values())):
                raise ValueError("inconsistent reserve row count")
        else:
            row = re.fullmatch(r"observation complete: report=/var/lib/cfip-sidecar/observations/"
                               r"sidecar-observation-([0-9]{8}-[0-9]{6})\.tsv; "
                               r"no DNS or champion-pool update was attempted", message)
            if not row or reserve_count is None:
                raise ValueError("missing exports or mismatched observation identity")
            run = datetime.strptime(row[1], "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)
            if not start <= run <= first_sample:
                raise ValueError("missing exports or mismatched observation identity")
            finish = instant
    if finish is None or finish - start > timedelta(minutes=75):
        raise ValueError("incomplete or overlong Sidecar cycle")
    day = finish.astimezone(BEIJING).date()
    if start.astimezone(BEIJING).date() != day or day not in slots or available < day:
        raise ValueError("invalid cycle date, visibility or slot snapshot")
    _, expected = formal_top(day, sorted(samples.values(), key=Sample.rank))
    if exported != expected:
        raise ValueError("formal ranks disagree with the three-candidate export policy")
    return day, [replace(s, occupied=s.ip in slots[day], formal="1" if s.ip in exported else "0")
                 for s in samples.values()]


def formal_top(day, ranked):
    flags = {row.formal for row in ranked}
    if flags == {"unknown"}:
        eligible = [row for row in ranked if row.minimum >= MINIMUM and not row.http_failed]
        return "rank_model", [row.ip for row in eligible[:3]]
    if "unknown" in flags:
        raise ValueError(f"partial formal export on {day}")
    exported = [row for row in ranked if row.formal == "1"]
    if len(exported) > 3 or any(row.minimum < MINIMUM or row.http_failed for row in exported):
        raise ValueError(f"invalid formal export on {day}")
    return "observed", [row.ip for row in exported]


def replay(cycles):
    """Original descriptive comparison for the discovery position."""
    all_extra, repeated, confirmed, baseline, alternative = set(), set(), set(), set(), set()
    previous, rediscovered = set(), set()
    previous_day = None
    for day, samples in sorted(cycles.items()):
        ranked = sorted(samples, key=Sample.rank)
        mode, formal = formal_top(day, ranked)
        free = [row for row in ranked if row.free_mid()]
        extras = [row for row in free if row.ip not in formal]
        ids = {row.ip for row in extras}
        if previous_day == day - ONE_DAY:
            repeated |= previous & ids
            rediscovered |= previous & {row.ip for row in samples}
        previous, previous_day = ids, day
        all_extra |= ids
        confirmed |= {row.ip for row in extras if row.transfer == "complete"}
        first = next((row.ip for row in free if row.ip in formal), None)
        if first is not None:
            baseline.add(first)
        if extras:
            alternative.add(extras[0].ip)
        print(day, f"samples={len(samples)}", f"formal={mode}", f"free_mid={len(free)}",
              f"outside_three={len(ids)}", f"extra_pick={extras[0].ip if extras else '-'}")
    print(f"extra_unique={len(all_extra)} extra_consecutive={len(repeated)} "
          f"extra_with_verified_full_download={len(confirmed)} "
          f"discovery_slot_unique_top={len(baseline)} discovery_slot_unique_extra={len(alternative)} "
          f"extra_seen_anywhere_next_day={len(rediscovered)}")


def read_slots(path):
    snapshots = {}
    for row in rows(path, [SLOT_FIELDS]):
        day = date.fromisoformat(row["beijing_day"])
        slots = {IPv4Address(row[k]) for k in SLOT_FIELDS[1:]}
        if len(slots) != 5 or day in snapshots:
            raise ValueError(f"expected one complete, distinct five-slot snapshot on {day}")
        snapshots[day] = slots
    return snapshots


def evidence_digest(report):
    data = [report[key] for key in ("decision_day", "sidecar_audit", "sidecar_samples", "vm36_snapshot")]
    if "drill_evidence" in report:
        data.append(report["drill_evidence"])
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def restore_live_decision(path, cycles, slots):
    """Restore sanitized inputs, never a saved queue's picks or qualification."""
    from sidecar_cycle import project_ip
    if path.stat().st_size > 128 * 1024:
        raise ValueError("oversized prior shadow decision")
    try:
        saved = json.loads(path.read_text(encoding="utf-8-sig"))
        if saved.get("evidence_sha256") != evidence_digest(saved):
            raise ValueError("prior decision evidence changed")
        day = date.fromisoformat(saved["decision_day"])
        audit, snapshot = saved["sidecar_audit"], saved["vm36_snapshot"]
        current = {project_ip(snapshot["slots"][key]) for key in SLOT_FIELDS[1:]}
        previous = {project_ip(ip) for ip in snapshot["prior_ips"]}
        if (saved["mode"] != "shadow" or day in cycles or len(current) != 5 or
                not re.fullmatch("[0-9a-f]{32}", audit["invocation"]) or
                len(previous) not in (0, 5) or len(previous) != len(snapshot["prior_ips"]) or
                (day in slots and slots[day] not in (previous, current)) or
                not 0 < audit["exit"] - audit["start"] <= 4500 or
                not audit["exit"] <= snapshot["started"] <= snapshot["epoch"] <= snapshot["started"] + 90 or
                any(datetime.fromtimestamp(t, BEIJING).date() != day for t in (audit["start"], snapshot["epoch"]))):
            raise ValueError("inconsistent prior shadow decision")
        samples = {}
        for row in saved["sidecar_samples"]:
            ip = project_ip(row["ip"])
            minimum, average = speed(row["min_MiBps"]), speed(row["avg_MiBps"])
            quality = transfer(row)
            if (ip in samples or minimum > average or any(row[k] == "unknown" for k in OBS_FIELDS[-4:])
                    or any(row[k] not in ("200", "000") for k in ("http1", "http2"))):
                raise ValueError("inconsistent prior Sidecar sample")
            failed = (row["http1"], row["http2"]) != ("200", "200")
            samples[ip] = Sample(ip, minimum, average, False, "unknown", failed, quality, day)
        _, top = formal_top(day, sorted(samples.values(), key=Sample.rank))
        if not (1 <= len(samples) == audit["report_rows"] <= 100 and len(top) == audit["export_rows"]):
            raise ValueError("incomplete prior Sidecar evidence")
        slots[day] = previous | current
        cycles[day] = [replace(s, formal="1" if s.ip in top else "0") for s in samples.values()]
        return day, saved
    except (AttributeError, KeyError, TypeError, OverflowError, InvalidOperation) as exc:
        raise ValueError("invalid prior shadow decision") from exc


@dataclass(frozen=True)
class Result:
    available: date
    passed: bool
    review_minimum: Decimal = None


def read_results(path):
    results = defaultdict(dict)
    for row in rows(path, [RESULT_FIELDS]):
        day, available = (date.fromisoformat(row[k]) for k in ("probe_day", "available_day"))
        ip = IPv4Address(row["ip"])
        if available <= day or ip in results[day]:
            raise ValueError(f"invalid first visible decision or duplicate result for {ip} on {day}")
        if row["path_mode"] != "router_isolated_xray" or row["status"] not in {"pass", "low", "fail"}:
            raise ValueError(f"invalid probe path or status for {ip} on {day}")
        quality = transfer(row)
        minimum = speed(row["min_MiBps"])
        passed = row["status"] == "pass" and quality == "complete" and MINIMUM <= minimum < EXCELLENT
        results[day][ip] = Result(available, passed)
    return results


def read_drill(path, available, *, expected_sha=None):
    """Validate a complete, restored VM36 drill before aggregating any day."""
    text = path.read_text(encoding="utf-8-sig")
    if expected_sha is not None and hashlib.sha256(text.encode()).hexdigest() != expected_sha:
        raise ValueError(f"drill digest mismatch: {path.name}")
    lines = text.splitlines()
    if len(lines) != 7:
        raise ValueError("expected six samples and one VM36 drill receipt")
    receipt = re.fullmatch(
        r"VM36_PROFILE_DRILL=PASS auto_A_record=([0-9.]+) candidate=([0-9.]+) parsed=3 "
        r"malformed_rejected=1 staged_copy_restored=byte_exact test_listeners_after=0 "
        r"live_pid_unchanged=1 production_candidate_samples=0( timing=low_speed_v1)?", lines[-1])
    if not receipt:
        raise ValueError("missing isolated drill completion or recovery checks")
    incumbent, ip = map(IPv4Address, receipt.group(1, 2))
    leg_limit, group_limit = (90, 600) if receipt[3] else (35, 300)
    if incumbent == ip:
        raise ValueError("occupied drill candidate")
    ordinary = ("production_socks_1070", "unknown")
    control = ("isolated_fixed_incumbent", f"{incumbent}:443")
    candidate = ("isolated_fixed_candidate", f"{ip}:443")
    times, ends, rates = [], [], []
    for line, expected in zip(lines, (ordinary, control, candidate, candidate, control, ordinary)):
        sample = re.fullmatch(
            r"sample=([0-9]{10}) mode=(\w+) peer=([0-9.:]+|unknown) local=(unknown|redacted|[0-9.]+:[0-9]{1,5}) "
            r"http=200 bytes=20971520 elapsed=([0-9]{1,2}\.[0-9]{6}) MiBps=([0-9]+\.[0-9]{3}) "
            r"body_sha256=" + OBJECT_SHA + r"(?: corroborated_peer=([0-9.]+):443 socket_delta=1)?", line)
        ordinary_delta = (expected == ordinary and sample and
                          (sample[2], sample[3], sample[4]) ==
                          ("production_socks_1070_delta", f"{incumbent}:443", "redacted"))
        if not sample or ((sample[2], sample[3]) != expected and not ordinary_delta):
            raise ValueError("invalid VM36 isolated drill sample or peer order")
        local = sample[4]
        if sample[7] and (expected != ordinary or ordinary_delta or local != "unknown"
                          or sample[7] != str(incumbent)):
            raise ValueError("invalid ordinary drill socket corroboration")
        if local == "unknown" and expected != ordinary:
            raise ValueError("missing isolated drill local endpoint")
        if local not in ("unknown", "redacted"):
            host, port = local.split(":")
            IPv4Address(host)
            if not 1 <= int(port) <= 65535:
                raise ValueError("invalid drill local port")
        start, elapsed = int(sample[1]), Decimal(sample[5])
        # Each recorded second denotes [start, start + 1). Carry fractional
        # time across serial legs so rounding cannot hide overlaps or midnight.
        earliest = max(start, ends[-1]) if ends else start
        if (not 0 < elapsed <= leg_limit or (times and start <= times[-1])
                or earliest >= start + 1):
            raise ValueError("invalid drill elapsed time or sequence")
        times.append(start)
        ends.append(earliest + elapsed)
        rate = Decimal(20) / elapsed
        if abs(rate - Decimal(sample[6])) > Decimal("0.0005"):
            raise ValueError("inconsistent isolated drill speed")
        if expected == candidate:
            rates.append(rate)
    day = datetime.fromtimestamp(times[0], BEIJING).date()
    end = datetime.fromtimestamp(int(ends[-1]), BEIJING)
    if end.date() != day or ends[-1] - times[0] > group_limit or available <= day:
        raise ValueError("invalid VM36 drill window or visibility")
    # Extra time for the two ordinary downloads does not extend comparison
    # windows. A slow diagnostic alone cannot earn a shadow follow-up day.
    comparable = (ends[4] - times[1] <= 300 and
                  ends[2] - times[1] <= 120 and ends[4] - times[3] <= 120)
    return day, incumbent, ip, times[0], ends[-1], min(rates) if comparable else Decimal(0)


def indexed_drills(index):
    """Read the reviewed inventory, including all repeats, before selecting a queue."""
    inventory, files, totals, entries = {}, set(), defaultdict(int), []
    for row in rows(index, [DRILL_FIELDS]):
        day, visible = (date.fromisoformat(row[k]) for k in ("probe_day", "available_day"))
        name, digest = row["filename"], row["sha256"]
        count = int(row["daily_count"])
        path = index.parent / name
        if (not re.fullmatch(rf"midrange-drill-{day:%Y%m%d}(?:-[0-9]{{4}})?-sanitized\.txt", name)
                or name in files or path.is_symlink() or not path.is_file()
                or not re.fullmatch("[0-9a-f]{64}", digest)
                or inventory.setdefault(day, (visible, count)) != (visible, count)):
            raise ValueError("invalid, duplicate or missing indexed drill")
        sample = read_drill(path, visible, expected_sha=digest)
        if sample[0] != day:
            raise ValueError("indexed drill date mismatch")
        files.add(name)
        totals[day] += 1
        entries.append((sample, visible, digest))
    if (not files or files != {p.name for p in index.parent.glob("midrange-drill-*-sanitized.txt")}
            or any(totals[d] != count for d, (_, count) in inventory.items())):
        raise ValueError("incomplete drill inventory")
    return sorted(entries)


def add_drills(results, drills, *, indexed=()):
    """Group disjoint receipts visible at the same decision; never award two days."""
    grouped = defaultdict(list)
    entries = [(read_drill(path, available), available, None) for path, available in drills]
    sealed = {sample[0] for sample, _, _ in indexed}
    if sealed.intersection(results) or any(sample[0] in sealed for sample, _, _ in entries):
        raise ValueError("standalone feedback conflicts with an indexed day")
    # Each drill holds the same VM36 locks, regardless of the candidate IP.
    previous_end = 0
    for sample, available, _ in sorted([*entries, *indexed], key=lambda entry: entry[0][3]):
        day, incumbent, ip, start, end, minimum = sample
        if start < previous_end:
            raise ValueError("overlapping VM36 drills")
        previous_end = end
        if ip in results.get(day, {}):
            raise ValueError("duplicate result for VM36 drill")
        grouped[day, ip].append((incumbent, available, minimum))
    pending = {}
    for (day, ip), samples in grouped.items():
        incumbent, available, _ = samples[0]
        if any(incumbent != control or available != visible for control, visible, _ in samples):
            raise ValueError("conflicting VM36 drill control/visibility")
        minimum = min(sample[-1] for sample in samples)
        pending[day, ip] = Result(available, MINIMUM <= minimum < EXCELLENT,
                                  minimum if minimum >= EXCELLENT else None)
    for (day, ip), result in pending.items():
        results.setdefault(day, {})[ip] = result


def add_drill(results, path, available):
    add_drills(results, [(path, available)])


def bind_drill_evidence(reports, indexed):
    """Match visible measurements to issued slots. Never credit an unplanned IP."""
    issued = {r["decision_day"]: {c["ip"] for c in r["queue"]} for r in reports}
    for report in reports:
        evidence = []
        for (day, _, ip, _, _, _), visible, digest in indexed:
            if str(visible) > report["decision_day"]:
                continue
            if str(ip) not in issued.get(str(day), ()):
                raise ValueError("indexed drill does not match historical queue")
            evidence.append([str(day), str(visible), str(ip), digest])
        report["drill_evidence"] = evidence


@dataclass
class Candidate:
    known_since: date
    latest: date
    sample: Sample
    pass_days: list = field(default_factory=list)
    last_plan: date = None

    def fresh_on(self, day):
        measured = max(self.latest, self.pass_days[-1]) if self.pass_days else self.latest
        return (day - measured).days <= MAX_AGE


def candidates_at(decision, cycles, slots, issued, results):
    """Rebuild in measurement order using only inputs visible at this decision."""
    pool, reviews = {}, {}
    for day in sorted(d for d in cycles.keys() | slots.keys() if d <= decision):
        pool = {ip: c for ip, c in pool.items() if c.fresh_on(day)}
        blocked = set(slots.get(day, ()))
        samples, formal = cycles.get(day, ([], []))
        if samples and samples[0].available <= decision:
            for row in samples:
                if row.ip in formal or not row.free_mid():
                    blocked.add(row.ip)
                elif row.ip in pool:
                    pool[row.ip].known_since = min(pool[row.ip].known_since, row.available)
                    pool[row.ip].latest, pool[row.ip].sample = day, row
                else:
                    pool[row.ip] = Candidate(row.available, day, row)
        for ip in blocked:
            pool.pop(ip, None)
            reviews.pop(ip, None)
        for ip in issued.get(day, ()):
            if ip in blocked:
                continue
            candidate = pool.get(ip)
            if candidate is not None:
                candidate.last_plan = day
            result = results.get(day, {}).get(ip)
            if result is None or result.available > decision:
                continue
            # Late feedback can end a seed retroactively, but cannot undo
            # an already issued later probe. Review only its latest evidence.
            if result.review_minimum is not None:
                reviews[ip] = (day, result)
            else:
                reviews.pop(ip, None)
            if not result.passed:
                pool.pop(ip, None)
            elif candidate is not None:
                candidate.pass_days.append(day)
    for candidate in pool.values():
        candidate.pass_days = [d for d in candidate.pass_days if (decision - d).days <= PASS_WINDOW]
    return pool, sorted((day, ip, result) for ip, (day, result) in reviews.items())


def queue_row(role, candidate):
    if candidate is None:
        return {"role": role, "ip": None}
    return {"role": role, "ip": str(candidate.sample.ip), "sidecar_day": str(candidate.latest),
            "sidecar_min_MiBps": str(candidate.sample.minimum), "sidecar_transfer": candidate.sample.transfer,
            "previous_plan_day": str(candidate.last_plan) if candidate.last_plan else None,
            "verified_probe_days": [str(d) for d in candidate.pass_days]}


def shadow_queues(observations, slots, results, through=None):
    if through is not None and through not in slots:
        raise ValueError(f"missing decision-day five-slot snapshot for {through}")
    cycles, exports = {}, {}
    for day, samples in observations.items():
        if through is not None and samples[0].available > through:
            continue
        ranked = sorted(samples, key=Sample.rank)
        mode, top = formal_top(day, ranked)
        cycles[day] = ranked, set(top)
        exports[day] = {"mode": mode, "ips": [str(ip) for ip in top]}

    issued = {}
    previous_decision = date.min
    for day in sorted(slots):
        if through is not None and day > through:
            break
        pool, reviews = candidates_at(day, cycles, slots, issued, results)
        complete = sorted(ip for ip, c in pool.items() if len(c.pass_days) >= PASS_DAYS)
        eligible = [c for ip, c in pool.items() if ip not in complete]
        # Today's first VM36 selection is the discovery. Reserve it before ranking retests.
        discoveries = [c for c in eligible if c.sample.available == day and c.last_plan is None]
        discovery = min(discoveries, default=None, key=lambda c: (-c.latest.toordinal(), c.sample.rank()))
        retained = [c for c in eligible if c.known_since < day and c is not discovery]
        # Follow yesterday's queue even when feedback is missing, until the seed expires.
        retained.sort(key=lambda c: (-len(c.pass_days), c.last_plan is None,
                                     -c.latest.toordinal(), c.sample.rank()))
        picks = retained[:2]
        queue = [queue_row("retest", c) for c in picks + [None] * (2 - len(picks))]
        queue.append(queue_row("discovery", discovery))
        if discovery:
            picks.append(discovery)
        issued[day] = {c.sample.ip for c in picks}
        rounds = 2 * len(picks)
        current = observations.get(day)
        formal = exports[day] if current and current[0].available <= day else None
        # Report newly visible matched receipts separately from follow-up credit.
        pending = [
            {"ip": str(ip), "probe_day": str(probe_day), "available_day": str(result.available),
             "min_MiBps": f"{result.review_minimum:.6f}"}
            for probe_day, ip, result in reviews
            if previous_decision < result.available and (day - probe_day).days <= MAX_AGE
        ]
        previous_decision = day
        yield {"decision_day": str(day), "mode": "shadow",
               "formal_top3": formal, "isolated_pending_review": pending,
               "queue": queue, "three_verified_days": [str(ip) for ip in complete],
               "candidate_budget": 3, "round_budget": 6, "byte_budget": 6 * ROUND_BYTES,
               "planned_candidates": len(picks), "planned_rounds": rounds,
               "planned_bytes": rounds * ROUND_BYTES}


HELP = """\
Without --slots, print the original discovery comparison. With --slots, print one
shadow JSON object per supplied decision day. --queue-day prints just that queue.
Keep earlier snapshots and results in the inputs to reproduce prior selections.

Each snapshot is the five distinct occupied IPv4s at that day's pre-probe decision
(beijing_day, auto, auto1, auto2, auto3, auto4; tab separated). Each observation
day is one completed Sidecar cycle. Append an optional available_day column for
the first decision that had the whole cycle, especially for a late delivery.
Without it, the input declares the cycle was available at its own day's decision.

--journal FILE ROWS AVAILABLE_DAY adds one completed UTC Sidecar journal
(-o cat, FILE=- for stdin) with per-round HTTP and byte counts, actual formal
ranks and both export events. ROWS is REPORT_ROWS from that cycle's independent
audit. Include the Beijing pre-sync snapshot for the measurement day. Repeat
for later cycles. Older journal formats require historical TSV inputs.

--live-cycle reads the latest completed .110 invocation and VM36's current
three-resolver slot snapshot through the fixed Windows/OpenClaw route.
Supply earlier slot snapshots. Today's optional snapshot excludes previously
occupied addresses as well. Only today's cycle and decision are accepted.
No raw journal is printed or saved. Use --journal for delayed inputs.
Retain each trusted JSON result and pass it with --prior-live FILE at later
decisions, along with the same historical inputs and receipts. The planner
rebuilds each earlier queue from the measurements and both occupancy sets.
Missing inputs that change an issued decision stop the replay. Live and
prior decisions load midrange-drills.tsv next to the observation TSV when
it or any sanitized receipt is present. Use --indexed-drills to require
the inventory explicitly, including for offline runs. Each receipt is
hashed as UTF-8 with LF newlines and no BOM. Register every completed
repeat before issuing the next decision. The inventory is trusted input.
Standalone --drill and --results can add feedback for other days.

One discovery takes a previously unplanned IP from a newly available cycle.
Two retests draw from seeds already known before today, including IPs absent
from today's scan. Seeds expire after age two in Beijing calendar days from a
Sidecar seed or matched verified probe. A plan or delivery never refreshes age.
Occupied IPs, formal selections, and known Sidecar transfer failures remove
seeds. Unknown Sidecar bytes allow measurement. Empty positions have a null IP.
Budget covers candidate probes only.

Optional sanitized VM36 result TSV columns in order:
  probe_day available_day ip path_mode status min_MiBps http1 http2 bytes1 bytes2
Use the actual probe's Beijing day and the first later decision that received its
result. Supply one row per day/IP, router_isolated_xray and pass/low/fail. Only a
matching queued IP with two HTTP 200/full 20971520-byte rounds in the midrange
earns one verified day. An unsuccessful or incomplete returned probe ends that
seed's follow-up. Three distinct passing dates in the preceding five Beijing days
finish shadow follow-up. Plans and Sidecar observations alone earn zero days.

--drill FILE YYYY-MM-DD adds the six sample lines and final PASS receipt from
rehearse-vm36-probe-profile.sh --measure-isolated (35 s per leg, 300 s total)
or --measure-low-speed (90 s per leg, 600 s total, timing=low_speed_v1).
Both modes require each isolated pair within 120 s and ABBA within
300 s. Ordinary legs with unknown peer and local may append
corroborated_peer=<auto_A_record>:443 socket_delta=1 after the body digest.
This and legacy production_socks_1070_delta are diagnostic only.
Isolated local= must be IPv4:port or redacted. A matched comparable drill
with both candidate rounds >=6.5 MiB/s ends midrange follow-up. Only the
latest visible matched result can appear in isolated_pending_review, once,
within two Beijing days of measurement. Occupancy, formal selection or
ineligible Sidecar observations invalidate it. This advisory earns no
verified days and grants no production eligibility.
Supply the first later decision date. The transfer day comes from the samples.
The receipt is a trusted operator input, never proof of a production path.
Supply all completed same-day repeats together. All VM36 drills must be
disjoint, including across IPs. Repeats for one IP must share the same
control and visibility date. The lowest round
sets the day's result; an out-of-window pair invalidates the day.
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=HELP,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("observations", type=Path)
    parser.add_argument("--slots", type=Path, help="dated pre-probe five-slot TSV")
    parser.add_argument("--journal", nargs=3, action="append", metavar=("FILE", "ROWS", "AVAILABLE_DAY"),
                        help="completed Sidecar cycle, audited row count and first visible Beijing day")
    parser.add_argument("--live-cycle", action="store_true",
                        help="read the current Beijing day's .110 cycle and print today's shadow queue")
    parser.add_argument("--prior-live", action="append", type=Path,
                        help="replay a previous --live-cycle JSON decision, repeat once per day")
    parser.add_argument("--results", type=Path, help="optional sanitized shadow probe results TSV")
    parser.add_argument("--drill", nargs=2, action="append", metavar=("FILE", "AVAILABLE_DAY"),
                        help="completed isolated drill and its first visible decision date")
    parser.add_argument("--indexed-drills", action="store_true", help="replay the reviewed drill inventory")
    parser.add_argument("--queue-day", type=date.fromisoformat, help="Beijing decision date YYYY-MM-DD")
    args = parser.parse_args()
    live = args.live_cycle or args.prior_live
    if (args.queue_day or args.results or args.drill or args.journal or live or args.indexed_drills) and not args.slots:
        parser.error("queue, feedback and live modes require --slots")
    if args.live_cycle:
        today = datetime.now(BEIJING).date()
        if not args.slots or args.queue_day not in (None, today):
            parser.error("--live-cycle requires --slots and today's Beijing decision")
        args.queue_day = today
    try:
        cycles = read_cycles(args.observations)
        if args.slots:
            slots = read_slots(args.slots)
            index = args.observations.resolve().with_name(DRILL_INDEX)
            use_index = args.indexed_drills or (live and (
                index.exists() or any(index.parent.glob("midrange-drill-*-sanitized.txt"))))
            indexed = indexed_drills(index) if use_index else []
            prior = {}
            for path in args.prior_live or ():
                day, saved = restore_live_decision(path, cycles, slots)
                if saved.get("drill_evidence") and not indexed:
                    raise ValueError("missing drill inventory for prior decision")
                if args.queue_day and day > args.queue_day:
                    raise ValueError("prior decision is later than requested queue")
                prior[str(day)] = saved
            if args.live_cycle:
                from sidecar_cycle import project_ip, read_latest, read_live_slots
                audit, journal = read_latest()
                # Journal eligibility is independent of occupancy. Combine both
                # snapshots only at today's decision, never in earlier queues.
                evidence = []
                day, samples = read_journal(journal, audit.report_rows, today, {today: set()},
                                            audit=audit, evidence=evidence)
                if (day != today or datetime.now(BEIJING).date() != today or
                        datetime.fromtimestamp(audit.start, BEIJING).date() != today):
                    raise ValueError("latest invocation is not for today's Beijing decision")
                if day in cycles:
                    raise ValueError(f"duplicate observation cycle on {day}")
                cycles[day] = samples
            for source, count, visible in args.journal or ():
                params = int(count), date.fromisoformat(visible), slots
                if source == "-":
                    day, samples = read_journal(sys.stdin, *params)
                else:
                    with Path(source).open(encoding="utf-8-sig") as stream:
                        day, samples = read_journal(stream, *params)
                if day in cycles:
                    raise ValueError(f"duplicate observation cycle on {day}")
                cycles[day] = samples
            results = read_results(args.results) if args.results else {}
            add_drills(results, [(Path(path), date.fromisoformat(available))
                                 for path, available in args.drill or ()], indexed=indexed)
            if args.live_cycle:
                for samples in cycles.values():
                    for sample in samples:
                        project_ip(sample.ip)
                previous = [str(project_ip(ip)) for ip in sorted(slots.get(today, ()))]
                started, finished, current = read_live_slots()
                now = datetime.now(BEIJING)
                if (started < audit.exit or now.date() != today or
                        not 0 <= int(now.timestamp()) - finished <= 90):
                    raise ValueError("stale or inconsistent live slot snapshot")
                slots.setdefault(today, set()).update(current.values())
            reports = list(shadow_queues(cycles, slots, results, args.queue_day))
            if use_index:
                bind_drill_evidence(reports, indexed)
            for report in reports:
                saved = prior.get(report["decision_day"])
                if saved and any(saved.get(key) != value for key, value in report.items()):
                    raise ValueError("prior decision does not match replayed inputs")
            for report in reports:
                if args.queue_day is None or report["decision_day"] == str(args.queue_day):
                    if args.live_cycle:
                        report["sidecar_audit"] = vars(audit)
                        report["sidecar_samples"] = evidence
                        report["vm36_snapshot"] = {"started": started, "epoch": finished, "prior_ips": previous,
                                                   "slots": {k: str(v) for k, v in current.items()}}
                        report["evidence_sha256"] = evidence_digest(report)
                    print(json.dumps(report))
        else:
            replay(cycles)
    except (ValueError, OSError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
