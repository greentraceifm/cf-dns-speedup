import sys
import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cfip_health as h
import cfip_health_release as release

NOW = 1800000000
SLOTS = {key: f"104.17.1.{n}" for n, key in enumerate(h.NAMES, 1)}


class Health(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "linux", "requires Linux flock and shell")
    def test_upgrade_and_recovery(self):
        old, initial = release.package(release.BASELINE)
        blobs, manifest = release.package(release.LOOP)
        self.exercise_upgrade(old, initial, blobs, manifest, "health-loop.sh")

    @unittest.skipUnless(sys.platform == "linux", "requires Linux flock and shell")
    def test_sampler_upgrade_and_recovery(self):
        old, initial = release.package(release.LOOP)
        blobs = {**old, "vm36-health.sh": (release.audit.ROOT / "tools/vm36-health.sh").read_bytes()}
        manifest = "".join(f"{hashlib.sha256(b).hexdigest()}  {n}\n" for n, b in blobs.items())
        self.exercise_upgrade(old, initial, blobs, manifest, "vm36-health.sh")
        with self.assertRaises(ValueError):
            release.upgrade_payload({**blobs, "health-loop.sh": b"drift"}, manifest, True)

    def exercise_upgrade(self, old, initial, blobs, manifest, component):
        cases = ["none", "start", "drift", "rehearse", "drain", "partial"]
        if component == "vm36-health.sh":
            cases += ["missing", "stale", "external"]
        for failure in cases:
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                app = root / "cfip-health"
                app.mkdir()
                for name, data in old.items():
                    (app / name).write_bytes(data)
                (app / "manifest").write_text(initial)
                if failure == "drift":
                    (app / component).write_bytes(b"drift")
                (root / "service").symlink_to(app / "cfip-health.init")
                (root / "latest").write_text("old")
                # Keep the real init script in the digest but never invoke procd.
                payload = release.upgrade_payload(blobs, manifest, failure != "rehearse").decode()
                payload = (payload.replace("/root/", directory+"/")
                           .replace("/etc/init.d/cfip-health", directory+"/service")
                           .replace("/tmp/cfip-health/latest", directory+"/latest")
                           .replace('"$service" status', "echo running")
                           .replace('"$service" stop', "true")
                           .replace('"$service" start', "fake_start"))
                stub = """fake_start() {
    if [[ $fail == start && $(sha256sum <manifest | cut -d' ' -f1) == "$after" ]]; then return 1; fi
    if [[ $fail == external ]]; then printf external > "$component"; return 1; fi
    now=$(date +%s)
    echo "schema=cfip.health.v1 epoch=$now path=direct_head apply=false action=observe auto=ok/1 auto1=ok/1 auto2=ok/1 auto3=ok/1 auto4=ok/1" > "$latest"
    if [[ $fail != missing ]]; then
        if [[ $fail == stale ]]; then now=1; fi
        detail="schema=cfip.head.v1 epoch=$now"
        for slot in auto auto1 auto2 auto3 auto4; do
            detail+=" $slot=ffffffffffffffff:$now,0,200,0.010000,0.020000,0.030000,0.030001,ok,HKG"
        done
        echo "$detail" > "${latest%/*}/phases"
    fi
}
"""
                payload = payload.replace("umask 077", f"umask 077\nfail={failure}\n"+stub)
                if failure == "drain":
                    payload = payload.replace('phase=stop', '''phase=stop
exec 6<health-loop.sh
flock -n 6
sleep 2 &
exec 6<&-''')
                if failure == "partial":
                    payload = payload.replace('replace_loop "$stage"', 'cp -p "$stage/$component" "$component"\nexit 1')
                result = subprocess.run(["sh"], input=payload, text=True, capture_output=True, timeout=10)
                self.assertEqual(result.returncode == 0, failure in ("none", "drain", "rehearse"), result.stderr)
                self.assertEqual((app / "manifest").read_text(), manifest if failure in ("none", "drain", "external") else initial)
                if failure == "external":
                    self.assertIn("HEALTH_ROLLBACK=manual_review", result.stdout)
                    self.assertEqual((app / component).read_bytes(), b"external")
                if failure in ("start", "partial", "missing", "stale"):
                    phase = {"start": "start", "partial": "replace"}.get(failure, "sample")
                    self.assertIn("HEALTH_FAILURE=" + phase, result.stdout)
                    self.assertIn("HEALTH_ROLLBACK=restored", result.stdout)
                    self.assertEqual((app / component).read_bytes(), old[component])
                if failure == "drift":
                    self.assertEqual((app / component).read_bytes(), b"drift")

    def test_phase_summary(self):
        def row(t, fault=False):
            result = f"schema=cfip.head.v1 epoch={t}"
            for name in h.NAMES:
                shared = name in ("auto2", "auto4")
                pop = "SJC" if shared else "HKG"
                attempts = f"{t},0,200,0.010000,0.020000,0.030000,0.030001,ok,{pop}"
                if fault and shared:
                    attempts = ";".join(f"{t+i},28,000,0.010000,0.000000,0.000000,2.000000,before_tls,-"
                                        for i in (0, 4, 8))
                    t += 10
                result += f" {name}={h.slot_id(SLOTS[name])}:{attempts}"
            return result
        ok = row(NOW-60)
        failed = row(NOW-20, True)
        previous = row(NOW-120).replace(h.slot_id(SLOTS["auto"]), "aaaaaaaaaaaaaaaa")
        report = h.phase_summary([previous, ok, failed], SLOTS, NOW)
        self.assertEqual((report["rounds"], report["excluded"], report["apply"]), (2, 1, False))
        self.assertEqual(report["pairs"]["auto2/auto4"], dict(both_marked=1, same_marker=1, both_failed=1))
        self.assertEqual(report["pairs"]["auto/auto4"]["same_marker"], 0)
        self.assertEqual(report["markers"]["auto2"], {"SJC": 1, "-": 1})
        self.assertEqual(report["phases"]["auto4"]["before_tls"], 3)
        for rows in ([], [previous], [ok, ok], [failed, ok], [row(NOW-121)], [failed[:-10]],
                     [failed.replace("before_tls,-", "before_tls,SJC")], [ok.replace("HKG", "raw")],
                     [failed.replace("before_tls", "after_reply")], [ok.replace(",0,200", ",28,200")],
                     [failed.replace("2.000000", "0.000001")],
                     [failed.replace(str(NOW-16), str(NOW-20))]):
            with self.assertRaises(ValueError):
                h.phase_summary(rows, SLOTS, NOW)
        with patch.object(h.source, "read_live_slots", return_value=(NOW, NOW, SLOTS)), \
                patch.object(h.time, "time", return_value=NOW), \
                patch.object(h.source, "_read_bytes", return_value=f"{ok}\n{failed}\n".encode()) as read:
            self.assertEqual(h.read_phases()["rounds"], 2)
            self.assertIn(b"phases.previous", read.call_args.kwargs["payload"])
            self.assertNotIn(b"curl", read.call_args.kwargs["payload"])

    def test_disagreement(self):
        rows = [dict(slot=k, ip=v, path="direct_head", epoch=NOW, result="ok")
                for k, v in SLOTS.items()]
        def assess():
            return h.report(SLOTS, rows, NOW, "direct_head")["action"]
        self.assertEqual(assess(), "observe")
        rows[0]["result"] = "failed"
        self.assertEqual(assess(), "verify_forwarding")
        rows[1]["result"] = "failed"
        self.assertEqual(assess(), "check_shared_upstream")
        rows[1]["ip"] = "104.17.1.11"
        self.assertEqual(assess(), "check_monitor")

    def test_failure_window(self):
        rows = [dict(epoch=NOW-d, result="failed") for d in (30, 15, 0)]
        self.assertEqual(h.health(rows, NOW), "DOWN")
        self.assertEqual(h.health(rows, NOW+121), "UNKNOWN")
        rows[0]["epoch"] -= 1
        self.assertEqual(h.health(rows, NOW), "SUSPECT")
        with self.assertRaises(ValueError):
            h.health(rows + rows, NOW)

    def test_low_and_relative(self):
        rows = [dict(epoch=NOW-d*86400, result="ok", speed=6, full=True) for d in (3, 2, 1)]
        rows += [dict(epoch=NOW-d, result="ok", speed=3, full=True) for d in (300, 0)]
        self.assertEqual(h.health(rows, NOW), "DEGRADED")
        for row in rows[-2:]:
            row["speed"] = .52
        self.assertEqual(h.health(rows, NOW), "CRITICAL")
        rows[-1]["full"] = False
        self.assertNotEqual(h.health(rows, NOW), "CRITICAL")
        rows[-1]["speed"] = float("nan")
        with self.assertRaises(ValueError):
            h.health(rows, NOW)

    def test_fixed_peer(self):
        wire = "".join(f"{NOW}|{ip}|0|{ip}|200|0.1|0.2\n" for ip in SLOTS.values())
        with patch.object(h.source, "_read_bytes", return_value=wire.replace(
                "|0|104.17.1.1|", "|0|104.17.1.9|").encode()) as read:
            self.assertEqual(h.probe(SLOTS)[0]["result"], "unknown")
            self.assertIn(b"-sI", read.call_args.kwargs["payload"])
            with self.assertRaises(ValueError):
                h.probe(dict(SLOTS, auto="127.0.0.1"))
            read.assert_called_once()


if __name__ == "__main__":
    unittest.main()
