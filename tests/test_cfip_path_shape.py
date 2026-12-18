import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cfip_path_shape as shape
from test_cfip_qualification import ENV, NOW, SLOTS

CURRENT = dict(ENV, executor=shape.EXECUTOR)
PIN = shape.review.fingerprint(CURRENT)
FLAGS = dict.fromkeys(sorted(shape.FLAGS), True)


def reply(flags: dict) -> bytes:
    return json.dumps(flags, separators=(",", ":")).encode() + b"\n"


class PathShape(unittest.TestCase):
    def setUp(self):
        rot = shape.rotation
        self.mocks = {}
        for obj, name, value in (
                (rot, "preflight", ({}, NOW, SLOTS)), (rot, "executor_digest", shape.EXECUTOR),
                (rot, "current_environment", CURRENT), (rot.source, "_read_bytes", b"SAME\n" + reply(FLAGS)),
                (rot.source, "read_live_slots", (None, NOW+10, SLOTS)), (shape.time, "time", NOW+12)):
            mock = patch.object(obj, name, return_value=value)
            self.mocks[name] = mock.start()
            self.addCleanup(mock.stop)

    def test_static_only(self):
        report = shape.audit(PIN)
        self.assertEqual(report["status"], "STATIC_ONLY")
        self.assertEqual(report["projection"], FLAGS)
        self.assertEqual(report["marked_vs_unmarked_lookup"], "SAME")
        self.assertFalse(report["production_samples"] or report["apply"] or report["production_authorized"])
        self.assertNotIn(SLOTS["auto"], str(report))
        self.assertEqual(self.mocks["_read_bytes"].call_count, 1)
        payload = self.mocks["_read_bytes"].call_args.kwargs["payload"]
        self.assertNotIn(b"xray run", payload)
        self.assertNotIn(b"curl ", payload)
        self.mocks["_read_bytes"].return_value = b"DIFFERENT\n" + reply(FLAGS)
        self.assertEqual(shape.audit(PIN)["marked_vs_unmarked_lookup"], "DIFFERENT")
        self.mocks["_read_bytes"].return_value = b"UNKNOWN\n" + reply(FLAGS)
        with self.assertRaises(ValueError):
            shape.audit(PIN)

    def test_drift(self):
        with self.assertRaises(ValueError):
            shape.audit("e"*64)
        self.mocks["_read_bytes"].assert_not_called()
        for name, effect in (
                ("current_environment", [CURRENT, dict(CURRENT, profile="f"*64)]),
                ("executor_digest", [shape.EXECUTOR, "f"*64]),
                ("read_live_slots", [(None, NOW+10, dict(SLOTS, auto=SLOTS["auto1"]))]),
                ("read_live_slots", [(None, NOW-1, SLOTS)]),
                ("time", [NOW+101])):
            with self.subTest(name=name):
                self.mocks[name].side_effect = effect
                with self.assertRaises(ValueError):
                    shape.audit(PIN)
                self.mocks[name].side_effect = None

    def test_shared_diagnostic_never_qualifies_or_exports_connections(self):
        header = ("\n".join(shape.PASSWALL.values()) + "\n").encode()
        for counts in (b"53 39 0\n51 37 2\n", b"0 0 0\n0 0 0\n"):
            self.mocks["_read_bytes"].side_effect = [
                b"SAME\n" + reply(FLAGS), header + b"11 22\n" + counts + b"14 27\n"]
            report = shape.audit(PIN, observe_shared=True)
            observed = report["shared_baseline"]
            self.assertEqual(observed["status"], "DIAGNOSTIC_ONLY")
            self.assertEqual(observed["verified_files"], 3)
            self.assertEqual(observed["first"]["same_peer"], int(counts.split()[1]))
            self.assertEqual((observed["namespace_active_opens"], observed["namespace_passive_opens"]), (3, 5))
            self.assertFalse(observed["request_binding_verified"] or observed["egress_verified"]
                             or observed["production_samples"] or report["production_authorized"] or report["apply"])
            self.assertNotIn(SLOTS["auto"], str(report))
            payload = self.mocks["_read_bytes"].call_args.kwargs["payload"]
            for denied in (b"curl ", b"run_socks", b"url_test_node", b"xray run", b"opkg ", b"apk "):
                self.assertNotIn(denied, payload)
            self.assertIn(b"/proc/net/tcp6", payload)

    def test_shared_rejects_drift_missing_rows_and_counter_reset(self):
        header = ("\n".join(shape.PASSWALL.values()) + "\n").encode()
        valid = header + b"11 22\n53 39 0\n51 37 2\n14 27\n"
        for bad in (valid[1:], valid[:-1], valid+b"\n", valid.replace(b"53", b"37"),
                    valid.replace(b"51", b"-1"), valid.replace(b"14", b"10"),
                    valid.replace(b"27", b"18446744073709551616"), valid.replace(b" 2\n", b"\n"),
                    valid.replace(b"11", b"011"), valid.replace(b"39", b"39 0")):
            self.mocks["_read_bytes"].return_value = bad
            with self.assertRaises(ValueError):
                shape.shared_baseline(SLOTS["auto"])

    def test_reject_ambiguous_unsigned_fields(self):
        for raw in (reply(dict(FLAGS, unknown=True)), reply({}), reply(FLAGS)*2,
                    b'{"native_dial":false,' + reply(FLAGS)[1:],
                    b"extra\n" + reply(FLAGS), b"[" + reply(FLAGS)[:-1] + b"]\n",
                    *(reply(dict(FLAGS, **{key: value})) for key in FLAGS for value in (1, False, None))):
            self.mocks["_read_bytes"].return_value = b"SAME\n" + raw
            with self.assertRaises(ValueError):
                shape.audit(PIN)


@unittest.skipUnless(sys.platform == "linux", "Linux jq projection")
class NativeFilter(unittest.TestCase):
    def setUp(self):
        self.base = dict(
            env={"XRAY_LOCATION_ASSET": "/lab"}, version={"min": "26.11.9"},
            policy={"levels": {"0": {"connIdle": 60}}},
            inbounds=[dict(port=1070, protocol="socks", sniffing=dict(enabled=True, destOverride=["tls"]))],
            outbounds=[dict(tag="main", protocol="vmess", settings=dict(address="edge.invalid", port=443),
                            mux=dict(enabled=False),
                            streamSettings=dict(method="ws", security="tls", wsSettings=dict(host="ws.invalid"),
                                                tlsSettings=dict(serverName="server.invalid"),
                                                sockopt=dict(mark=1024, domainStrategy="UseIP")))],
            routing=dict(domainStrategy="AsIs", rules=[dict(ruleTag="r", network="tcp", outboundTag="main")]))

    def project(self, mutation: str = ".") -> subprocess.CompletedProcess:
        source = shape.FILTER.read_text("ascii")
        spec = '{source:1070,port:19170,target_port:443,host:"test.invalid",ip:"192.0.2.2",account:{}}'
        return subprocess.run(["jq", "-ce", source + mutation + " | cfip_shape(" + spec + ")"],
                              input=json.dumps(self.base), text=True, capture_output=True, timeout=5)

    def test_native_shape_and_unsupported_variants(self):
        result = self.project()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.encode(), reply(json.loads(result.stdout)))
        self.assertEqual(json.loads(result.stdout), FLAGS)
        for change in ('.api={}', '.env.OTHER="x"', '.outbounds[0].mux.enabled=true',
                       '.outbounds[0].streamSettings.sockopt.dialerProxy="forward"',
                       '.outbounds[0].streamSettings.tlsSettings.allowInsecure=true',
                       '.inbounds+=.inbounds', '.inbounds[0].sniffing.routeOnly=true',
                       'del(.policy)', '.routing.rules[0].inboundTag=["other"]',
                       '.routing.rules[0].outboundTag="other"'):
            with self.subTest(change=change):
                denied = self.project(change)
                self.assertNotEqual(denied.returncode, 0)
                self.assertEqual(denied.stdout, "")
        unmarked = self.project(".outbounds[0].streamSettings.sockopt.mark=0")
        self.assertEqual(json.loads(unmarked.stdout), dict(FLAGS, mark_present=False))


if __name__ == "__main__":
    unittest.main()
