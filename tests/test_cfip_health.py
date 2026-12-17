import sys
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
        blobs, manifest = release.package("e8d4c110388c848a9b69e2521214d66c673924db")
        for failure in ("none", "start", "drift", "rehearse", "drain", "partial"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                app = root / "cfip-health"
                app.mkdir()
                for name, data in old.items():
                    (app / name).write_bytes(data)
                (app / "manifest").write_text(initial)
                if failure == "drift":
                    (app / "health-loop.sh").write_bytes(b"drift")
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
    echo "schema=cfip.health.v1 epoch=$(date +%s) path=direct_head apply=false action=observe auto=ok/1 auto1=ok/1 auto2=ok/1 auto3=ok/1 auto4=ok/1" > "$latest"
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
                    payload = payload.replace('replace_loop "$stage"', 'cp -p "$stage/health-loop.sh" health-loop.sh\nexit 1')
                result = subprocess.run(["sh"], input=payload, text=True, capture_output=True, timeout=10)
                self.assertEqual(result.returncode == 0, failure in ("none", "drain", "rehearse"), result.stderr)
                self.assertEqual((app / "manifest").read_text(), manifest if failure in ("none", "drain") else initial)
                if failure in ("start", "partial"):
                    self.assertIn("HEALTH_FAILURE=" + ("start" if failure == "start" else "replace"), result.stdout)
                    self.assertIn("HEALTH_ROLLBACK=restored", result.stdout)
                    self.assertEqual((app / "health-loop.sh").read_bytes(), old["health-loop.sh"])
                if failure == "drift":
                    self.assertEqual((app / "health-loop.sh").read_bytes(), b"drift")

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
