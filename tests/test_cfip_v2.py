import csv
import json
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_replay_emergency_decision import NOW, PROFILE, cycle, pair, streak
import cfip_v2_shadow as v2
import cfip_retest as retest
import collect_cfip_inventory as collector
import cfip_rotation as rotation
import cfip_dynamic as dynamic
import audit_vm36_reserve as reserve_audit
from cfip_v2_shadow import inventory as inv


SLOTS = {name: f"192.0.2.{n}" for n, name in enumerate(v2.replay.slot_names("auto"), 1)}
IP = "104.17.1.1"


def observer(rows):
    lanes = {}
    connections = {}
    dest = "tcp:greentrace-speedtest.pages.dev:443"
    for i, row in enumerate(rows):
        role = row["role"]
        port = 29080 + int(role == "candidate")
        lanes[role] = dict(port=port, inbound=role, outbound="out-"+role, dialer="dial-"+role)
        caller = 31000+i
        host, local = row["outbound_local"].split(":")
        ip = row["peer_ip"]
        peer = f"tcp:{ip}:443"
        messages = [f"proxy/socks: TCP Connect request to {dest}",
                    f"app/dispatcher: taking detour [out-{role}] for [{dest}]",
                    f"transport/internet/websocket: creating connection to {peer}",
                    f"transport/internet: redirecting request {peer} to dial-{role}",
                    f"proxy/freedom: connection opened to {peer}, local endpoint {host}:{local}, remote endpoint {ip}:443"]
        connections[row["connection_id"]] = dict(
            generation="pid-1", generation_after="pid-1", observed_epoch=int(row["observed_epoch"]),
            task_id=row["task_id"], role=role, caller_port=caller,
            established=[[["127.0.0.1", port], ["127.0.0.1", caller]], [[host, int(local)], [ip, 443]]],
            access=[f"127.0.0.1:{caller} accepted {dest} [{role} -> out-{role}]"],
            info=[f"[{i+1}] {msg}" for msg in messages])
    return dict(lanes=lanes, connections=connections)


def write_table(file, fields, rows):
    with file.open("w", encoding="utf8", newline="") as stream:
        writer = csv.DictWriter(stream, fields, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


class TestV2(unittest.TestCase):
    def test_reserve_live_lookup(self):
        source = reserve_audit.source
        slots = {name: source.project_ip(f"104.17.1.{i}") for i, name in enumerate(SLOTS, 1)}
        lines = [f"slot={name}.greentraceifm.top" for name in slots] + list(map(str, slots.values()))
        for response, after, end, valid in (
            (lines, slots, 120, True),
            (lines[:-1], slots, 120, False),
            (lines[:4] + lines[3:], slots, 120, False),
            (lines[:5] + lines[5:][::-1], slots, 120, False),
            (lines, {}, 120, False),
            (lines, slots, 221, False),
        ):
            with (patch.object(source, "read_live_slots", side_effect=[(100, 103, slots), (110, end, after)]),
                  patch.object(source, "_read", return_value=response)):
                if valid:
                    reserve_audit.check()
                else:
                    with self.assertRaises(ValueError):
                        reserve_audit.check()

    def test_preflight_descriptor_race(self):
        lab = v2.runpy.run_path(str(Path(__file__).with_name("test-xray-client-route.py")))
        frame = lab["quiet_frame"]
        with patch.dict(frame.__globals__, tcp_stamp=lambda pid: 1):
            with patch.dict(frame.__globals__, held_sockets=unittest.mock.Mock(
                    side_effect=[FileNotFoundError(), frozenset({"complete"})])):
                self.assertEqual(frame(1, baseline=True).flows, {"complete"})
            for baseline, attempts in ((False, 1), (True, 3)):
                sockets = unittest.mock.Mock(side_effect=FileNotFoundError())
                with patch.dict(frame.__globals__, held_sockets=sockets), self.assertRaises(lab["EvidenceError"]):
                    frame(1, baseline=baseline)
                self.assertEqual(sockets.call_count, attempts)
        with patch.dict(frame.__globals__, tcp_stamp=unittest.mock.Mock(side_effect=[1, 2]),
                        held_sockets=unittest.mock.Mock(side_effect=FileNotFoundError())), \
                self.assertRaises(lab["EvidenceError"]):
            frame(1, baseline=True)

    def test_daily_bridge(self):
        stamp = datetime.fromtimestamp(NOW, v2.LOCAL).strftime("%Y-%m-%d %H:%M:%S")
        q = dict(zip(retest.QUALIFIED, [IP, "6", "6", "4.22", "4.48", stamp,
                                      "competition_qualified", "router_isolated_xray"]))
        row = dict(zip(retest.HISTORY, [stamp, IP, str(NOW-60), "4.49", "4.24", "4.24", "4.37",
                                        "200", "200", "20971520", "20971520", "pass", q["path_mode"]]))
        write_table(self.formal, retest.QUALIFIED, [q])
        write_table(self.source, retest.HISTORY, [row])
        q, = retest.table(self.formal.read_bytes(), retest.QUALIFIED)
        row, = retest.table(self.source.read_bytes(), retest.HISTORY)
        with self.assertRaises(ValueError):
            retest.table(self.formal.read_bytes(), retest.HISTORY)
        def run(sample=row, slots=SLOTS, export=NOW-60):
            return retest.queue([q], [sample], slots, NOW, export)
        self.assertEqual(run()["retest"][0]["ip"], IP)
        self.assertEqual(run()["hot"], [])
        self.assertFalse(run(slots=dict(SLOTS, auto3=IP))["retest"])
        self.assertFalse(run(export=NOW-1)["retest"])
        for failure in (dict(bytes1="1"), dict(status="fail"), dict(http2="500"), dict(path_mode="legacy")):
            self.assertFalse(run(dict(row, **failure))["retest"])
        with self.assertRaises(ValueError):
            retest.queue([q], [row, row], SLOTS, NOW, NOW-60)
        with self.assertRaises(ValueError):
            retest.queue([q], [row], SLOTS, NOW+21601, NOW-60)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.source = self.path / "source"
        self.formal = self.path / "formal"
        self.reserve = self.path / "reserve"
        self.formal.write_bytes(b"formal")
        self.reserve.write_bytes(b"reserve")

    def manifest(self, rates, now=NOW, **override):
        stamp = datetime.fromtimestamp(now)
        rows = []
        for n, rate in enumerate(rates, 1):
            values = [stamp.strftime("%Y-%m-%d %H:%M:%S"), f"104.17.1.{n}", 10,
                      rate, rate, rate, rate, 200, 200, 20971520, 20971520, "observation"]
            rows.append({**dict(zip(inv.reserve["SOURCE_FIELDS"], values)), **override})
        write_table(self.source, inv.reserve["SOURCE_FIELDS"], rows)
        return inv.make(self.source, stamp.strftime("%Y%m%d-%H%M%S"), self.formal, self.reserve, now)

    def test_dynamic_stock(self):
        slots = {key: f"104.18.2.{n}" for n, key in enumerate(SLOTS, 1)}
        def assess(rates, elapsed=0, attempts=()):
            return dynamic.snapshot([self.manifest(rates)], slots, NOW+elapsed, attempts)
        self.assertEqual(assess([3]*7)["minimum_gap"], 3)
        self.assertEqual(assess([3]*20)["target_gap"], 0)
        result = assess([1.9]*12)
        self.assertEqual((len(result["watch"]), result["minimum_gap"]), (10, 10))
        result = assess([2]*29+[6.5])
        self.assertEqual(len(result["retained"]), 25)
        self.assertEqual(result["retained"][0]["tier"], "S")
        self.assertEqual(len(result["excluded"]), 5)
        self.assertFalse(assess([4], 172800)["retained"])
        attempt = dict(ip="104.17.1.1", start=NOW, floor=4)
        self.assertFalse(assess([4], 600, [attempt])["queue"])
        self.assertEqual(assess([4, 6.5], 18000, [attempt])["queue"][0]["reason"], "test")
        env = dict.fromkeys(("passwall", "xray", "binary", "profile", "executor", "dependencies"), "a"*64)
        verified = dict(attempt, status="isolated_complete", renewal_environment=env, renewal_parent="a"*64)
        renewal = assess([4, 6.5], 18000, [verified])
        self.assertEqual(renewal["queue"][0]["reason"], "renew")
        self.assertEqual(renewal["queue"][0]["ip"], attempt["ip"])
        self.assertEqual(assess([4], 21600, [verified])["queue"][0]["reason"], "test")
        self.assertFalse(assess([4, 6.5], 600, [attempt])["queue"])
        self.assertFalse(assess([4], 17999, [attempt])["queue"])
        self.assertEqual(assess([4], 21600, [attempt])["queue"][0]["reason"], "test")
        self.assertFalse(assess([4], 172501)["queue"])
        self.assertFalse(assess([4], 18000, [dict(attempt, floor=1.9)])["queue"])
        self.assertIsNone(renewal["production_qualified"])
        self.assertFalse(assess([4], 21600, [attempt])["isolated"])
        self.assertEqual(dynamic.budget(80, 3)["renewal_gap_MiB"], 600)
        self.assertEqual(dynamic.budget(40, 3)["renewal_gap_MiB"], 0)

    def test_shared_tick_recomputes_expiry_and_cooldown(self):
        slots = {key: f"104.18.2.{n}" for n, key in enumerate(SLOTS, 1)}
        day = (NOW+28800)//86400*86400-28800
        tick = next(day+h*3600+2400 for h in range(6, 22, 3) if day+h*3600+2400 > NOW+1800)
        history = [self.manifest([4])]
        attempt = dict(ip=slots["auto"], mode="calibration", start=tick-1800)
        projected = dynamic.common_tick(history, slots, [attempt], tick-1700, 1024)
        self.assertEqual((projected["now"], projected["reserved"]), (tick, 1024))
        self.assertEqual(projected["due"][0]["task_id"], f"l2:{tick//1800}:104.17.1.1")
        attempt["start"] += 1
        self.assertFalse(dynamic.common_tick(history, slots, [attempt], tick-1700, 0)["due"])
        self.assertFalse(dynamic.common_tick(history, slots, [], tick+172800-1, 0)["due"])
        self.assertIsNone(dynamic.common_tick(history, slots, [], day+22*3600, 0))

    def test_grades_and_cap(self):
        m = self.manifest([2, 3.5, 4, 6.5, 1.9])
        result = v2.pool([m], SLOTS, NOW)
        self.assertEqual([r["tier"] for r in result["retained"]], list("SABC"))
        self.assertEqual(result["observations"]["below_floor"], 1)
        self.assertEqual(result["hot"], [])
        self.assertEqual(len(v2.pool([self.manifest([4] * 30)], SLOTS, NOW)["retained"]), 25)

    def test_verify_and_publish_once(self):
        m = self.manifest([4] * 12)
        dest = self.path / "manifest"
        inv.save(dest, m)
        with self.assertRaises(FileExistsError):
            inv.save(dest, m)
        self.assertEqual(len(v2.pool([json.loads(dest.read_bytes())], SLOTS, NOW)["retained"]), 12)
        self.reserve.write_bytes(b"other")
        with self.assertRaises(ValueError):
            inv.verify(m, NOW, formal=self.formal, emergency=self.reserve)
        with self.assertRaises(ValueError):
            v2.pool([m, m], SLOTS, NOW)
        altered = dict(m, cycle="20200101-100000")
        del altered["sha256"]
        altered["sha256"] = inv.digest(inv.encode(altered))
        with self.assertRaises(ValueError):
            inv.verify(altered, NOW)
        m["rows"][0]["bytes2"] = "1"
        with self.assertRaises(ValueError):
            inv.verify(m, NOW)

    def test_failure_overrides_history_and_empty_never_renews(self):
        old = self.manifest([7], NOW - 600)
        for key in (dict(bytes1=0), dict(http2=500), dict(status="failed")):
            bad = self.manifest([7], **key)
            self.assertFalse(v2.pool([old, bad], SLOTS, NOW, [IP])["retained"])
        self.assertFalse(v2.pool([old, self.manifest([])], SLOTS, NOW, [IP])["hot"])
        self.assertFalse(v2.pool([old], SLOTS, NOW + 21601, [IP])["hot"])
        self.assertFalse(v2.pool([old], SLOTS, NOW + 2 * v2.DAY)["retained"])
        self.assertFalse(v2.pool([old], dict(SLOTS, auto=IP), NOW)["retained"])
        with self.assertRaises(ValueError):
            v2.pool([old], dict(SLOTS, auto=SLOTS["auto1"]), NOW)

    def delivery_fixture(self, now=NOW):
        spec = v2.runpy.run_path(str(Path(inv.__file__).with_name("export-candidates.py")))
        row = dict.fromkeys(spec["EXPORT_FIELDS"], "1")
        row.update(schema_version=spec["SCHEMA_VERSION"], exported_epoch=now, candidate_ip=IP)
        write_table(self.formal, spec["EXPORT_FIELDS"], [row])
        write_table(self.reserve, inv.reserve["EXPORT_FIELDS"], [])
        return self.manifest([4], now)

    def test_daily_delivery_receipts(self):
        receipts = []
        for offset in (2, 1, 0):
            stamp = NOW - offset * v2.DAY
            m = self.delivery_fixture(stamp)
            path = self.path / f"delivery-{m['cycle']}.json"
            inv.save(path, inv.bundle(m, self.formal, self.reserve, stamp))
            receipts.append(dict(trigger="cfip-sidecar.timer", cycle=m["cycle"],
                                 received=stamp, sha256=inv.digest(path.read_bytes())))
        audit = v2.audit_daily_deliveries
        self.assertEqual(audit(self.path, receipts, NOW), [r["cycle"] for r in receipts])
        for bad in (receipts[:2], [receipts[0]] * 3, receipts[::-1]):
            with self.assertRaises(ValueError):
                audit(self.path, bad, NOW)
        for change in (dict(trigger="manual"), dict(sha256="0"*64),
                       dict(received=receipts[0]["received"]+21601)):
            with self.assertRaises(ValueError):
                audit(self.path, [dict(receipts[0], **change), *receipts[1:]], NOW)

    def test_latest_delivery_never_falls_back(self):
        m = self.delivery_fixture()
        package = inv.bundle(m, self.formal, self.reserve, NOW)
        path = self.path / f"delivery-{m['cycle']}.json"
        inv.save(path, package)
        with self.assertRaises(ValueError):
            inv.latest_delivery(self.path, NOW)
        (self.path / f"sidecar-observation-{m['cycle']}.tsv").touch()
        self.assertEqual(inv.latest_delivery(self.path, NOW), path.read_bytes())
        with self.assertRaises(ValueError):
            inv.latest_delivery(self.path, NOW+21601)
        (self.path / "sidecar-observation-20990101-000000.tsv").touch()
        with self.assertRaises(ValueError):
            inv.latest_delivery(self.path, NOW)

    def natural_fixture(self, stamp, **overrides):
        from datetime import timezone
        m = self.delivery_fixture(stamp)
        utc = datetime.fromtimestamp(stamp, timezone.utc)
        cycle = utc.strftime("%Y%m%d-%H%M%S")
        row = m["rows"][0]
        row["observed_at"] = utc.strftime("%Y-%m-%d %H:%M:%S")
        m.update(offset_seconds=0, cycle=cycle)
        del m["sha256"]
        m["sha256"] = inv.digest(inv.encode(m))
        body = inv.encode(inv.bundle(m, self.formal, self.reserve, stamp)) + b"\n"
        audit = collector.source.CycleAudit(f"{stamp:032x}", stamp-2, stamp+1, 1, 1)
        journal = [f"observation complete: report=/var/lib/cfip-sidecar/observations/"
                   f"sidecar-observation-{cycle}.tsv; no DNS or champion-pool update was attempted"]
        status = dict(InvocationID=audit.invocation, ExecMainStartTimestamp=f"@{stamp-2}",
                      ExecMainExitTimestamp=f"@{stamp+1}")
        with (patch.object(collector, "timer_epoch", side_effect=[stamp-2, overrides.get("after", stamp-2)]),
              patch.object(collector.source, "read_latest", return_value=(audit, journal)),
              patch.object(collector.source, "_status", return_value=status),
              patch.object(collector.source, "_read_bytes", return_value=overrides.get("raw", body)),
              patch.object(collector.time, "time", return_value=overrides.get("now", stamp+10))):
            return collector.collect(self.path)

    def test_natural_receipts(self):
        stamp = 1797103944
        for day in range(3):
            now = stamp+86400*day
            evidence = self.natural_fixture(now)
            self.assertEqual(evidence, self.natural_fixture(now, now=now+20))
            self.assertEqual(len(collector.consecutive(self.path, now+30)), day+1)
        receipt = self.path / f"receipt-{evidence['receipt']['cycle']}.json"
        evidence["triggered"] -= 120
        receipt.write_bytes(inv.encode(evidence))
        with self.assertRaises(ValueError):
            collector.consecutive(self.path, now+30)
        with self.assertRaises(ValueError):
            self.natural_fixture(now)

    def test_natural_rejects_before_archive(self):
        stamp = 1797103944
        for change in (dict(raw=b"partial"), dict(after=stamp+100), dict(now=stamp+21601)):
            with self.assertRaises(ValueError):
                self.natural_fixture(stamp, **change)
        with self.assertRaises(ValueError):
            self.natural_fixture(stamp+3600)
        self.assertFalse(list(self.path.glob("*.json")))

    def test_rotation_only_uses_matching_current_receipt(self):
        stamp = 1797103944
        for day in range(5):
            now = stamp + day * 86400
            result = self.natural_fixture(now)
        self.assertEqual(len(collector.verified_history(self.path, now+30)), 5)
        self.assertEqual(len(collector.consecutive(self.path, now+30)), 3)
        audit = collector.source.CycleAudit(result["invocation"], now-2, now+1, 1, 1)
        with (patch.object(collector, "timer_epoch", return_value=now-2),
              patch.object(collector.source, "read_latest", return_value=(audit, [])),
              patch.object(collector, "natural_cycle", return_value=result["receipt"]["cycle"])):
            _, origin, rows = rotation.candidates(self.path, SLOTS, now+30)
            self.assertEqual((origin, len(rows)), ("inventory", 1))
            self.assertFalse(rotation.candidates(self.path, dict(SLOTS, auto=rows[0]["ip"]), now+30)[2])
            midnight = ((now+28800)//86400+1)*86400-28800
            cutoff = midnight+rotation.schedule.DISCOVERY-rotation.schedule.FINISH
            for check in (midnight, midnight+2*3600, cutoff-1):
                cycle, origin, retained = rotation.candidates(self.path, SLOTS, check, collect_missing=True)
                self.assertEqual((cycle, origin), (result["receipt"]["cycle"], "inventory"))
                self.assertEqual([r["ip"] for r in retained], [rows[0]["ip"]])
            for check in (cutoff, midnight+210*60, midnight+6*3600):
                with self.assertRaisesRegex(rotation.PreflightError, "inventory_cycle_stale"):
                    rotation.candidates(self.path, SLOTS, check)
            (self.path / f"receipt-{result['receipt']['cycle']}.json").unlink()
            with self.assertRaisesRegex(ValueError, "missing current receipt"):
                rotation.candidates(self.path, SLOTS, midnight, collect_missing=True)
            with self.assertRaisesRegex(ValueError, "missing current receipt"):
                rotation.candidates(self.path, SLOTS, now+30)

    def test_package_atomic_receive(self):
        m = self.delivery_fixture()
        source = self.path / "package"
        package = inv.bundle(m, self.formal, self.reserve, NOW)
        inv.save(source, package)
        def receive(expected=m["cycle"], now=NOW):
            return v2.receive(source, expected, self.path, now)
        before = set(self.path.iterdir())
        with patch.object(inv.os, "link", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            receive()
        self.assertEqual(before, set(self.path.iterdir()))
        for args in [("other", NOW), (m["cycle"], NOW+21601)]:
            with self.assertRaises(ValueError):
                receive(*args)
        for _ in range(2):
            self.assertEqual(receive(), m)
        archived = self.path / f"delivery-{m['cycle']}.json"
        original = archived.read_bytes()
        self.assertEqual(v2.history_manifest(archived), m)
        for invalid in (dict(package, reserve="wrong"), dict(package, inventory=self.manifest([])),
                        dict(package, inventory=self.manifest([5])), dict(package, extra=True)):
            source.write_bytes(inv.encode(invalid) + b"\n")
            with self.assertRaises(ValueError):
                receive()
            self.assertEqual(archived.read_bytes(), original)
        self.formal.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            inv.bundle(m, self.formal, self.reserve, NOW)

    def test_delivery_binds_latest_and_both_exports(self):
        m = self.delivery_fixture()
        def check(expected=m["cycle"], now=NOW):
            return v2.check_delivery([m], now, expected, self.formal, self.reserve)
        self.assertEqual(check(), m["cycle"])
        with self.assertRaises(ValueError):
            check("later")
        with self.assertRaises(ValueError):
            check(now=NOW+21601)
        self.reserve.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            check()
        self.formal.write_bytes(self.formal.read_bytes().splitlines(keepends=True)[0])
        m = self.manifest([4])
        with self.assertRaises(ValueError):
            check()

    def test_strategy_screens_never_grant_qualification(self):
        pool = v2.pool([self.manifest([4, 3.5, 6.5, 2])], SLOTS, NOW)
        rows = pair("sample", NOW, IP, "4", current=SLOTS["auto"])
        groups = v2.strategy_report(pool, rows, NOW, [], "auto")
        self.assertEqual([x["screened"] for x in groups.values()], [1, 2, 3])
        self.assertEqual(groups["B"]["paired_bytes"], 2 * v2.replay.REAL_BYTES)
        self.assertEqual(groups["B"]["minimum"], 4)
        self.assertTrue(all(not x["qualified"] for x in groups.values()))
        self.assertEqual(pool["hot_shortfall"], 3)
        self.assertEqual(pool["inventory_shortfall"], 11)
        self.assertFalse(v2.pool([self.manifest([4]), self.manifest([], NOW+1)], SLOTS, NOW+1)["screens"]["B"])

    def test_independent_screens_keep_real_floor_and_strict_hot_pool(self):
        manifest = self.manifest([6.5, 4, 3.5, 4])
        pool = v2.pool([manifest], SLOTS, NOW)
        ips = [r["candidate_ip"] for r in manifest["rows"]]
        history = [cycle(day, ip, speed) for day in (NOW-v2.DAY, NOW)
                   for ip, speed in zip(ips, ("6.5", "4", "3.5", "4"))]
        rows = [leg for i, ip in enumerate(ips)
                for leg in pair(f"screen-{i}", NOW-i*60, ip, "7" if i < 3 else "6.4")]
        groups = v2.strategy_report(pool, rows, NOW, history, "auto", PROFILE)
        for n, key in enumerate("ABC", 1):
            self.assertEqual(groups[key]["qualified"], ips[:n])
        high = v2.compare(pool, SLOTS, NOW, rows, history, PROFILE)["v2"]["high"]
        self.assertEqual(v2.pool([manifest], SLOTS, NOW, high)["hot"], ips[:1])
        rows[2]["candidate_ip"] = rows[2]["peer_ip"] = "192.0.2.99"
        groups = v2.strategy_report(pool, rows, NOW, history, "auto", PROFILE)
        self.assertEqual(groups["B"]["qualified"], ips[:1])
        rows[0]["path_id"] = "changed"
        self.assertFalse(v2.strategy_report(pool, rows, NOW, history, "auto", PROFILE)["C"]["qualified"])

    def test_hot_capacity(self):
        m = self.manifest([7] * 6)
        for n in (0, 1, 3, 5, 6):
            ips = [r["candidate_ip"] for r in m["rows"]][:n]
            self.assertEqual(len(v2.pool([m], SLOTS, NOW, ips)["hot"]), min(n, 5))

    def test_fresh_and_verified_survive_capacity(self):
        old = self.manifest([8] * 25, NOW - v2.DAY)
        ip = "104.17.1.26"
        fresh = self.manifest([4], candidate_ip=ip)
        self.assertEqual(v2.pool([old, fresh], SLOTS, NOW)["available"], [ip])
        many = self.manifest([8] * 25 + [7])
        initial = v2.pool([many], SLOTS, NOW)
        self.assertNotIn(ip, initial["available"])
        history = [cycle(day, ip, "7") for day in (NOW - v2.DAY, NOW)]
        decision = v2.compare(initial, SLOTS, NOW, pair("hot", NOW, ip, "7"), history, PROFILE)["v2"]
        self.assertEqual(v2.pool([many], SLOTS, NOW, decision["high"])["hot"], [ip])

    def test_gate_from_empty_history(self):
        m = self.manifest([7] * 5)
        pool = v2.pool([m], SLOTS, NOW)
        for n in (0, 1, 3, 5):
            ips = [r["candidate_ip"] for r in m["rows"]][:n]
            pairs = [leg for i, ip in enumerate(ips) for leg in pair(f"hot-{i}", NOW-i*60, ip, "7")]
            history = [cycle(day, ip, "7") for day in (NOW-86400, NOW) for ip in ips]
            decision = v2.compare(pool, SLOTS, NOW, pairs, history, PROFILE)["v2"]
            self.assertEqual(set(v2.pool([m], SLOTS, NOW, decision["high"])["hot"]), set(ips))

    def test_old_incumbent_cannot_promote_hot(self):
        pool = v2.pool([self.manifest([7])], SLOTS, NOW)
        rows = pair("old", NOW, IP, "7", current="192.0.2.99")
        history = [cycle(day, IP, "7") for day in (NOW-86400, NOW)]
        decision = v2.compare(pool, SLOTS, NOW, rows, history, PROFILE)["v2"]
        self.assertFalse(decision["high"])

    def test_shared_upstream_and_other_slot(self):
        pool = v2.pool([self.manifest([4])], SLOTS, NOW)
        rows = streak(ip=IP, current=SLOTS["auto3"])
        self.assertEqual(v2.compare(pool, SLOTS, NOW, rows, [], PROFILE, "auto3")["v2"]["action"], "plan_enter")
        rows.extend(pair("second", NOW-60, "104.17.1.2"))
        result = v2.compare(pool, SLOTS, NOW, rows, [], PROFILE, "auto3")["v2"]
        self.assertEqual((result["action"], result["reason"]), ("hold", "check_shared_upstream"))

    def test_low_speed_boundaries(self):
        pool = v2.pool([self.manifest([4])], SLOTS, NOW)
        for current, candidate, expected in (
                ("0.28", "2", "plan_enter"), ("0.52", "2", "plan_enter"),
                ("0.80", "2", "hold"), ("3.5", "3.6", "hold"), ("4", "6.5", "hold")):
            with self.subTest(current=current, candidate=candidate):
                rows = streak(ip=IP, old_speed=current, speed=candidate)
                self.assertEqual(v2.compare(pool, SLOTS, NOW, rows, [], PROFILE)["v2"]["action"], expected)

    def test_shadow_download_budget(self):
        day = v2.day_budget(5)
        self.assertEqual(day["planned"], dict(health=1440, screen=240, hot=120, peak_pair=5))
        self.assertLess(day["bytes"], v2.LIMIT)
        self.assertEqual(v2.day_budget(5, used=v2.LIMIT)["planned"], {})
        self.assertEqual(v2.day_budget(5, busy=[0])["skipped"]["busy"], 15)

    def test_evidence_and_gain_comparison(self):
        pairs, cycles, trust = (self.path / name for name in ("pairs", "cycles", "trust"))
        write_table(cycles, v2.replay.CYCLE_FIELDS, [])
        pool = v2.pool([self.manifest([4])], SLOTS, NOW)
        for speed, body, reference, v2_action in (
                ("2", v2.BODY, "hold", "plan_enter"), ("4", v2.BODY, "plan_enter", "plan_enter"),
                ("2", "0" * 64, "hold", "hold")):
            rows = streak(ip=IP, old_speed="0.52", speed=speed)
            for i, row in enumerate(rows):
                row.update(target=v2.OBJECT, protocol="https/http1.1", body_sha256=body, peer_port=443,
                           outbound_local=f"192.0.2.33:{11000+i}")
            write_table(pairs, list(rows[0]), rows)
            trust.write_bytes(inv.encode(dict(source="vm36_production_forwarding", path_id=PROFILE[0],
                             profile_sha256=PROFILE[1], cycles_sha256=inv.digest(cycles.read_bytes()),
                             evidence_sha256=inv.digest(pairs.read_bytes()), **observer(rows))))
            evidence = v2.load_evidence(pairs, cycles, trust, NOW)
            result = v2.compare(pool, SLOTS, NOW, *evidence)
            self.assertEqual(result["reference"]["action"], reference)
            self.assertEqual(result["v2"]["action"], v2_action)
            empty = v2.pool([self.manifest([4], NOW-10), self.manifest([])], SLOTS, NOW)
            self.assertTrue(empty["retained"])
            self.assertEqual(v2.compare(empty, SLOTS, NOW, *evidence)["v2"]["action"], "hold")
        duplicate = dict(rows[-1], task_id="other", connection_id="other", peer_connection_id="other")
        write_table(pairs, list(rows[0]), rows + [duplicate])
        binding = json.loads(trust.read_bytes())
        binding["evidence_sha256"] = inv.digest(pairs.read_bytes())
        trust.write_bytes(inv.encode(binding))
        with self.assertRaisesRegex(ValueError, "ambiguous outbound"):
            v2.load_evidence(pairs, cycles, trust, NOW)
        cycles.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            v2.load_evidence(pairs, cycles, trust, NOW)

    def test_native_observation_rejection(self):
        rows = pair("control", NOW, IP)
        for i, row in enumerate(rows):
            row.update(outbound_local=f"192.0.2.33:{12000+i}")
        v2.verify_connections(rows, observer(rows))
        for change in (dict(generation_after="pid-2"), dict(generation="pid-2", generation_after="pid-2"),
                       dict(established=[]), dict(info=[]),
                       dict(caller_port=31003), dict(task_id="other")):
            binding = observer(rows)
            binding["connections"][rows[1]["connection_id"]].update(change)
            with self.assertRaises(ValueError):
                v2.verify_connections(rows, binding)
        binding = observer(rows)
        binding["lanes"]["candidate"]["outbound"] = "out-incumbent"
        with self.assertRaises(ValueError):
            v2.verify_connections(rows, binding)


if __name__ == "__main__":
    unittest.main()
