import base64
import concurrent.futures
import gzip
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import cfip_tls_check as tls
import cfip_path_shape as shape
from test_cfip_qualification import ENV, NOW, SLOTS

DELTA_ERRORS = (
    "OUTBOUND_TRANSITION", "OUTBOUND_SAME_PEER_CONFLICT", "OUTBOUND_IDENTITY_REUSED",
    "OUTBOUND_BASELINE_LOST", "OUTBOUND_OTHER_ADDED", "OUTBOUND_NO_NEW_EDGE",
    "OUTBOUND_POST_UNREADABLE", "OUTBOUND_FINAL_UNREADABLE", "OUTBOUND_FINAL_CHANGED",
)

CURRENT = dict(ENV, executor=shape.EXECUTOR)
PIN = shape.review.fingerprint(CURRENT)
FLAGS = dict.fromkeys(sorted(shape.FLAGS), True)


def reply(flags: dict) -> bytes:
    return json.dumps(flags, separators=(",", ":")).encode() + b"\n"


def receive_exact(peer: socket.socket, length: int) -> bytes:
    data = bytearray()
    while len(data) < length:
        chunk = peer.recv(length - len(data))
        if not chunk:
            raise EOFError("short test record")
        data.extend(chunk)
    return bytes(data)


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

    def test_receiver_flags_are_optional_redacted_and_never_authoritative(self):
        reader = self.mocks["_read_bytes"]
        base = dict(FLAGS, **dict.fromkeys(shape.RECEIVER_FLAGS, False))
        for suffix in ("workers_suffix", "pages_suffix", "same_sni", "same_dial_name"):
            reader.return_value = b"SAME\n" + reply(dict(base, **{suffix: True}))
            report = shape.audit(PIN, receiver=True)
            self.assertEqual(report["projection"], FLAGS)
            self.assertTrue(report["receiver"][suffix])
            self.assertFalse(report["receiver"]["deployment_verified"] or
                             report["receiver"]["request_binding_verified"] or
                             report["production_samples"] or report["apply"])
            with self.assertRaises(ValueError):
                shape.audit(PIN)
        for flags in (FLAGS, dict(base, same_sni=1), dict(base, peer="unwanted"),
                      dict(base, pages_suffix=True, workers_suffix=True),
                      dict(base, same_download_host=True), dict(base, workers_suffix=True, same_dial_name=True)):
            reader.return_value = b"SAME\n" + reply(flags)
            with self.assertRaises(ValueError):
                shape.audit(PIN, receiver=True)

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

    def test_socket_observation_never_carries_request_authority(self):
        spec = json.loads((shape.DIAG.parents[1]/"config/dependencies.json").read_text("utf8"))["optional_socket_audit"]
        self.assertEqual(spec["source_sha256"], shape.DIAG_SOURCE)
        self.assertEqual(spec["artifact_sha256"], shape.DIAG_ARTIFACT)
        self.assertEqual(spec["shell_sha256"], shape.SOCKET_AUDIT_SHA)
        self.assertEqual(spec["counter_sha256"], shape.COUNTER_SHA)
        self.assertEqual(spec["tls_client_sha256"], shape.TLS_CHECK_SHA)
        self.assertIn(shape.DIAG_ARTIFACT, shape.SOCKET_AUDIT.read_text("ascii"))
        image = b"fixture"
        digest = shape.rotation.inv.digest(image)
        with patch.object(shape, "DIAG_ARTIFACT", digest):
            for status in ("SOCKET_OBSERVED", "MARK_ABSENT", "MARK_MISMATCH", "INCONCLUSIVE"):
                self.mocks["_read_bytes"].side_effect = [
                    b"SAME\n"+reply(FLAGS), image, (status+"\n").encode()]
                result = shape.audit(PIN, observe_socket=True)
                check = result["socket_capability"]
                self.assertTrue(check["cleanup_verified"])
                self.assertEqual(check["cookie_and_mark_observed"], status == "SOCKET_OBSERVED")
                self.assertFalse(check["request_binding_verified"] or check["egress_verified"]
                                 or check["production_samples"] or result["apply"] or result["production_authorized"])
                self.assertNotIn(SLOTS["auto"], str(result))
                payload = self.mocks["_read_bytes"].call_args.kwargs["payload"]
                data = payload.split(b"<<'CFIP_IMAGE'\n")[1].split(b"CFIP_IMAGE\n")[0]
                self.assertEqual(gzip.decompress(base64.b64decode(data)), image)
                for denied in (b"curl ", b"xray run", b"sysctl ", b"opkg ", b"apk ", b"nft "):
                    self.assertNotIn(denied, payload)

    def test_socket_reject_unpinned_image_unexpected_reply_or_schedule(self):
        reader = self.mocks["_read_bytes"]
        with patch.object(shape, "DIAG_SOURCE", "0"*64), self.assertRaises(ValueError):
            shape.diag_artifact()
        reader.assert_not_called()
        with self.assertRaisesRegex(ValueError, "diagnostic artifact"):
            shape.diag_artifact()
        with self.assertRaisesRegex(ValueError, "socket parameters"):
            shape.socket_capability(SLOTS["auto"], CURRENT, b"unverified")
        with patch.object(shape, "DIAG_ARTIFACT", shape.rotation.inv.digest(b"fixture")):
            for bad in (b"", b"SOCKET_OBSERVED\n1 2 3 4\n", b"SOCKET_OBSERVED", b"failed\n"):
                reader.return_value = bad
                with self.assertRaisesRegex(ValueError, "socket receipt"):
                    shape.socket_capability(SLOTS["auto"], CURRENT, b"fixture")
            reader.side_effect = [b"SAME\n"+reply(FLAGS), b"fixture"]
            with patch.object(shape.rotation.schedule, "windows_task", return_value="candidate"), \
                    self.assertRaisesRegex(ValueError, "protected window"):
                shape.audit(PIN, observe_socket=True)

    def test_tuple_receipt_cannot_be_substituted_or_promoted(self):
        reader = self.mocks["_read_bytes"]
        image = b"test"
        with patch.object(shape, "DIAG_ARTIFACT", shape.rotation.inv.digest(image)):
            for raw, observed in ((b"LOCAL_TUPLE_OBSERVED\n", True), (b"INCONCLUSIVE\n", None),
                                  (b"MARK_ABSENT\n", None), (b"MARK_MISMATCH\n", None)):
                reader.side_effect = [b"SAME\n"+reply(FLAGS), image, raw]
                result = shape.audit(PIN, observe_local_tuple=True)
                self.assertIn(b" local_tuple", reader.call_args.kwargs["payload"])
                check = result["socket_capability"]
                self.assertIs(check["local_reverse_tuple_matched"], observed)
                self.assertFalse(check["request_binding_verified"] or check["egress_verified"]
                                 or result["production_samples"] or result["apply"] or result["production_authorized"])
            for flag, raw in ((False, b"LOCAL_TUPLE_OBSERVED\n"), (True, b"SOCKET_OBSERVED\n")):
                reader.side_effect = [raw]
                with self.assertRaisesRegex(ValueError, "socket receipt"):
                    shape.socket_capability(SLOTS["auto"], CURRENT, image, local_tuple=flag)

    def test_loopback_greeting_cannot_attest_a_dial(self):
        reader = self.mocks["_read_bytes"]
        image = b"test"
        with patch.object(shape, "DIAG_ARTIFACT", shape.rotation.inv.digest(image)):
            for raw in (b"LOCAL_GREETING_OBSERVED\n", b"INGRESS_LOCK_UNAVAILABLE\n", b"INCONCLUSIVE\n"):
                reader.side_effect = [b"SAME\n"+reply(FLAGS), image, raw]
                report = shape.audit(PIN, observe_ingress=True)
                check = report["socket_capability"]
                self.assertIn(b" ingress", reader.call_args.kwargs["payload"])
                self.assertEqual(check["caller_and_inbound_verified"], raw == b"LOCAL_GREETING_OBSERVED\n")
                self.assertFalse(check["request_binding_verified"] or check["egress_verified"]
                                 or check["connect_requested"] or report["production_authorized"]
                                 or report["production_samples"] or report["apply"])
            for raw in (b"LOCAL_TUPLE_OBSERVED\n", b"SOCKET_OBSERVED\n", b"LOCAL_GREETING_OBSERVED\n1\n"):
                reader.side_effect = [raw]
                with self.assertRaises(ValueError):
                    shape.socket_capability(SLOTS["auto"], CURRENT, image, ingress=True)
            with self.assertRaises(ValueError):
                shape.audit(PIN, observe_ingress=True, observe_local_tuple=True)
            reader.side_effect = [b"SAME\n"+reply(FLAGS), image]
            with patch.object(shape.rotation.schedule, "protected_time", return_value=True), \
                    self.assertRaisesRegex(ValueError, "protected window"):
                shape.audit(PIN, observe_ingress=True)

    def test_counter_mode_is_pinned_exclusive_and_loopback_only(self):
        image = b"test"
        reader = self.mocks["_read_bytes"]
        with patch.object(shape, "DIAG_ARTIFACT", shape.rotation.inv.digest(image)):
            for raw in (b"LOCAL_COUNTER_OBSERVED\n", b"LOCAL_COUNTER_MISSING\n", b"INCONCLUSIVE\n",
                        b"INGRESS_LOCK_UNAVAILABLE\n", b"HEALTH_WINDOW_UNAVAILABLE\n",
                        b"LOCAL_COUNTER_TIMEOUT\n", b"LOCAL_COUNTER_REJECTED\n", b"LOCAL_COUNTER_READ_FAILED\n"):
                reader.side_effect = [b"CLEAN\n", b"CLEAN\n", b"SAME\n"+reply(FLAGS), image, b"READY\n", raw,
                                      b"CLEAN\n", b"CLEAN\n"]
                report = shape.audit(PIN, observe_counter=True, align_health=True)
                check = report["socket_capability"]
                self.assertEqual(report["resource_recheck"], "clean")
                self.assertIn(b"cfip_counter_rows()", reader.call_args_list[-3].kwargs["payload"])
                self.assertEqual(check["loopback_live_verified"], raw == b"LOCAL_COUNTER_OBSERVED\n")
                self.assertEqual(check["cleanup_verified"], b"UNAVAILABLE" not in raw)
                self.assertFalse(check["final_verified"] or check["request_binding_verified"] or
                                 check["egress_verified"] or check["connect_requested"] or report["production_samples"])
            for raw in (b"LOCAL_GREETING_OBSERVED\n", b"LOCAL_COUNTER_OBSERVED\nextra\n"):
                reader.side_effect = [raw]
                with self.assertRaises(ValueError):
                    shape.socket_capability(SLOTS["auto"], CURRENT, image, counter=True)
            with patch.object(shape, "COUNTER_SHA", "0"*64), self.assertRaisesRegex(ValueError, "unreviewed"):
                shape.socket_capability(SLOTS["auto"], CURRENT, image, counter=True)
            with self.assertRaises(ValueError):
                shape.audit(PIN, observe_counter=True, observe_tls=True)

    def test_counter_resources_block_dirty_start_and_recheck_even_after_failure(self):
        reader = self.mocks["_read_bytes"]
        reader.side_effect = [b"CLEAN\n", b"UNKNOWN\n"]
        with self.assertRaisesRegex(ValueError, "resource"):
            shape.audit(PIN, observe_counter=True)
        self.mocks["preflight"].assert_not_called()
        for observed, final in ((ValueError("transport"), b"CLEAN\n"), (b"LOCAL_COUNTER_OBSERVED\n", b"")):
            reader.side_effect = [b"CLEAN\n", b"CLEAN\n", b"SAME\n"+reply(FLAGS), b"test", observed,
                                  b"CLEAN\n", final]
            with patch.object(shape, "DIAG_ARTIFACT", shape.rotation.inv.digest(b"test")), self.assertRaises(ValueError):
                shape.audit(PIN, observe_counter=True)
            last = reader.call_args.kwargs["payload"]
            self.assertIn(b"flock -n", last)
            self.assertNotIn(b"rm ", last)

    def test_connect_delta_is_opt_in_and_never_promotes(self):
        reader = self.mocks["_read_bytes"]
        image = b"test"
        with patch.object(shape, "DIAG_ARTIFACT", shape.rotation.inv.digest(image)):
            for status in ("LOCAL_CONNECT_DELTA_OBSERVED", "INGRESS_LOCK_UNAVAILABLE", "INCONCLUSIVE",
                           "PRECONNECT_UNSTABLE", "CONNECT_UNCONFIRMED", "OUTBOUND_DELTA_AMBIGUOUS",
                           "OUTBOUND_TUPLE_UNCONFIRMED", "OPEN_COUNT_AMBIGUOUS"):
                reader.side_effect = [b"SAME\n"+reply(FLAGS), image, (status+"\n").encode()]
                report = shape.audit(PIN, observe_connect=True)
                check = report["socket_capability"]
                self.assertEqual(report["status"], "DIAGNOSTIC_ONLY")
                self.assertEqual(check["local_connect_delta"], status == "LOCAL_CONNECT_DELTA_OBSERVED")
                self.assertEqual(check["http_scope"], "inner_target")
                self.assertFalse(check["http_requested"] or check["request_binding_verified"] or
                                 check["egress_verified"] or report["production_samples"] or
                                 report["production_authorized"] or report["apply"])
                self.assertNotIn(SLOTS["auto"], str(report))
            for raw in (b"LOCAL_GREETING_OBSERVED\n", b"LOCAL_TUPLE_OBSERVED\n",
                        b"LOCAL_CONNECT_DELTA_OBSERVED\nextra\n"):
                reader.side_effect = [raw]
                with self.assertRaises(ValueError):
                    shape.socket_capability(SLOTS["auto"], CURRENT, image, connect=True)
            for option in ("observe_ingress", "observe_socket", "observe_local_tuple"):
                with self.assertRaises(ValueError):
                    shape.audit(PIN, observe_connect=True, **{option: True})
            reader.side_effect = [b"SAME\n"+reply(FLAGS), image]
            with patch.object(shape.rotation.schedule, "windows_task", return_value="calibrate"), \
                    self.assertRaisesRegex(ValueError, "protected window"):
                shape.audit(PIN, observe_connect=True)

    def test_tls_only_accepts_consistent_receipts_and_never_promotes(self):
        reader = self.mocks["_read_bytes"]
        image = b"test"
        with patch.object(shape, "DIAG_ARTIFACT", shape.rotation.inv.digest(image)):
            for mark, status in ((True, b"LOCAL_TLS_DELTA_OBSERVED"), (True, b"OPEN_COUNT_AMBIGUOUS"),
                                 (True, b"OUTBOUND_EARLY_CONFLICT"), (True, b"OUTBOUND_EARLY_UNCONFIRMED"),
                                 *((True, b"OUTBOUND_EARLY_" + reason) for reason in (
                                     b"TRANSITION", b"IDENTITY_REUSED", b"BASELINE_LOST", b"OTHER_ADDED",
                                     b"NO_NEW_EDGE", b"UNREADABLE", b"SOCKET_UNCONFIRMED")),
                                 (True, b"OUTBOUND_HANDSHAKE_CHANGED"), (False, b"PREHELLO_UNSTABLE"),
                                 *((True, name.encode("ascii")) for name in DELTA_ERRORS),
                                 (True, b"OUTBOUND_DELTA_AMBIGUOUS"), (False, b"TLS_UNCONFIRMED"),
                                 (True, b"OUTBOUND_TUPLE_UNCONFIRMED"), (False, b"TLS_CODEC_UNAVAILABLE"),
                                 (False, b"INGRESS_LOCK_UNAVAILABLE"), (False, b"HEALTH_WINDOW_UNAVAILABLE")):
                raw = (b"TLS_CLIENT_VERIFIED " if mark else b"") + status + b"\n"
                if mark:
                    with patch.object(tls, "handshake", return_value=True):
                        self.assertEqual(tls.observe(io.BytesIO(b"TLS_READY\n"+status+b"\n"), io.BytesIO()), raw)
                reader.side_effect = [b"SAME\n"+reply(FLAGS), image, raw]
                report = shape.audit(PIN, observe_tls=True)
                check = report["socket_capability"]
                self.assertEqual(check["client_tls_verified"], mark)
                if status == b"TLS_CODEC_UNAVAILABLE":
                    self.assertFalse(check["cleanup_verified"])
                    writer = io.BytesIO()
                    self.assertEqual(tls.observe(io.BytesIO(raw), writer), raw)
                    self.assertEqual(writer.getvalue(), b"")
                self.assertFalse(check["peer_acceptance_verified"])
                self.assertEqual(check["local_connect_delta"], status == b"LOCAL_TLS_DELTA_OBSERVED")
                self.assertEqual(check["http_scope"], "inner_target")
                self.assertFalse(check["http_requested"] or check["request_binding_verified"] or
                                 check["egress_verified"] or report["production_authorized"] or report["apply"])
                payload = reader.call_args.kwargs["payload"]
                self.assertTrue(payload.startswith(b"exec timeout "))
                self.assertEqual(payload.count(b"3<&0"), 1)
                self.assertIn(shape.rotation.inv.digest(payload), reader.call_args.args[0])
            for raw in (b"LOCAL_TLS_DELTA_OBSERVED\n", b"TLS_CLIENT_VERIFIED TLS_UNCONFIRMED\n",
                        *((name+"\n").encode("ascii") for name in DELTA_ERRORS),
                        b"TLS_CLIENT_VERIFIED OUTBOUND_UNKNOWN\n", b"TLS_CLIENT_VERIFIED PREHELLO_UNSTABLE\n",
                        b"TLS_CLIENT_VERIFIED TLS_CODEC_UNAVAILABLE\n",
                        b"TLS_HANDSHAKE_VERIFIED LOCAL_TLS_DELTA_OBSERVED\n",
                        b"LOCAL_CONNECT_DELTA_OBSERVED\n", b"TLS_UNCONFIRMED\nextra\n"):
                reader.side_effect = [raw]
                with self.assertRaisesRegex(ValueError, "TLS receipt"):
                    shape.socket_capability(SLOTS["auto"], CURRENT, image, tls=True)
            with self.assertRaises(ValueError):
                shape.audit(PIN, observe_tls=True, observe_connect=True)
            reader.side_effect = [b"SAME\n"+reply(FLAGS), image]
            with patch.object(shape.rotation.schedule, "protected_time", return_value=True), \
                    self.assertRaisesRegex(ValueError, "protected window"):
                shape.audit(PIN, observe_tls=True)

    def test_alignment_is_passive_bounded_and_never_retries_busy(self):
        reader = self.mocks["_read_bytes"]
        with self.assertRaisesRegex(ValueError, "requires TLS"):
            shape.audit(PIN, align_health=True)
        reader.assert_not_called()
        image = b"test"
        prefix = [b"SAME\n"+reply(FLAGS), image]
        with patch.object(shape, "DIAG_ARTIFACT", shape.rotation.inv.digest(image)):
            for raw in (b"SKIP\n", b"READY\n", b"READY\nREADY\n", b""):
                reader.reset_mock()
                reader.side_effect = [*prefix, raw, b"INGRESS_LOCK_UNAVAILABLE\n"]
                if raw not in (b"READY\n", b"SKIP\n"):
                    with self.assertRaisesRegex(ValueError, "phase receipt"):
                        shape.audit(PIN, observe_tls=True, align_health=True)
                    self.assertEqual(reader.call_count, 3)
                    continue
                result = shape.audit(PIN, observe_tls=True, align_health=True)
                phase = reader.call_args_list[2].kwargs["payload"]
                self.assertTrue(phase.startswith(b"exec timeout 66 "))
                self.assertNotIn(b"CFIP_IMAGE", phase)
                self.assertFalse(result["apply"] or result["production_samples"] or result["production_authorized"])
                if raw == b"SKIP\n":
                    self.assertEqual(result["health_phase"], "skipped")
                    self.assertNotIn("socket_capability", result)
                    self.assertEqual(reader.call_count, 3)
                else:
                    self.assertEqual(result["health_phase"], "ready")
                    self.assertEqual(result["socket_capability"]["status"], "INGRESS_LOCK_UNAVAILABLE")
                    self.assertEqual(reader.call_count, 4)

    def test_window_boundaries_and_redacted_errors(self):
        tick = NOW // 86400 * 86400 + 2 * 3600 + 40 * 60  # 10:40 Beijing
        for offset in (-121, 650):
            self.mocks["time"].return_value = tick + offset
            shape.check_window()
        for offset in (-120, 0, 299, 649):
            self.mocks["time"].return_value = tick + offset
            with self.assertRaises(ValueError) as err:
                shape.check_window()
            self.assertEqual(shape.blocked_reason(err.exception), "protected_window")
        self.mocks["_read_bytes"].assert_not_called()
        for error in (ValueError("private remote output"), OSError("environment"), KeyError("executor")):
            self.assertEqual(shape.blocked_reason(error), "unconfirmed")
        for detail, code in (("environment", "environment_mismatch"), ("unstable snapshot", "unstable_snapshot")):
            self.assertEqual(shape.blocked_reason(ValueError(detail)), code)

    def test_alignment_rechecks_window_and_snapshot_age_before_staging(self):
        reader = self.mocks["_read_bytes"]
        with patch.object(shape, "DIAG_ARTIFACT", shape.rotation.inv.digest(b"test")):
            for end in (NOW-1, NOW+121, NOW+72):
                reader.reset_mock()
                reader.side_effect = [b"SAME\n"+reply(FLAGS), b"test", b"READY\n"]
                self.mocks["time"].side_effect = [NOW+12, end]
                with patch.object(shape.rotation.schedule, "protected_time", side_effect=lambda t: t >= NOW+192), \
                        self.assertRaisesRegex(ValueError, "protected window") as err:
                    shape.audit(PIN, observe_tls=True, align_health=True)
                self.assertEqual(shape.blocked_reason(err.exception),
                                 "protected_window" if end == NOW+72 else "stale_snapshot")
                self.assertEqual(reader.call_count, 3)

    def test_program_drift_stops_before_transfer(self):
        image = b"test"
        for name in ("SOCKET_AUDIT_SHA", "TLS_CHECK_SHA"):
            with patch.object(shape, name, "a"*64), \
                    patch.object(shape, "DIAG_ARTIFACT", shape.rotation.inv.digest(image)), \
                    self.assertRaisesRegex(ValueError, "unreviewed diagnostic"):
                shape.socket_capability(SLOTS["auto"], CURRENT, image, tls=True)
        self.mocks["_read_bytes"].assert_not_called()

    def test_tls_cannot_claim_success_after_bad_terminal_response(self):
        for trailing in (b"", b"RECORD 23 YQ==\n", b"LOCAL_CONNECT_DELTA_OBSERVED\n", b"OUTBOUND_UNKNOWN\n"):
            with patch.object(tls, "handshake", return_value=True), self.assertRaises(ValueError):
                tls.observe(io.BytesIO(b"TLS_READY\n"+trailing), io.BytesIO())
        with patch.object(tls, "handshake", return_value=True):
            self.assertEqual(tls.observe(io.BytesIO(b"TLS_READY\nTLS_UNCONFIRMED\n"), io.BytesIO()),
                             b"TLS_UNCONFIRMED\n")

    def test_tls_abort_rejects_lost_or_substituted_terminal_response(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        for bad in (b"", b"RECORD 23 !!\n", b"RECORD 25 YQ==\n", b"RECORD 23 YQ==\n"):
            incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
            client = context.wrap_bio(incoming, outgoing, server_hostname=tls.HOST)
            with patch.object(tls, "tls_client", return_value=(client, incoming, outgoing)):
                with self.assertRaisesRegex(ValueError, "unconfirmed abort"):
                    tls.observe(io.BytesIO(b"TLS_READY\n"+bad+b"LOCAL_TLS_DELTA_OBSERVED\n"), io.BytesIO())

    def test_shared_diagnostic_never_qualifies_or_exports_connections(self):
        header = ("\n".join(shape.PASSWALL.values()) + "\n").encode()
        for counts in (b"53 39 0\n51 37 2\n", b"0 0 0\n0 0 0\n"):
            self.mocks["_read_bytes"].side_effect = [
                b"SAME\n" + reply(FLAGS), header + b"11 22\n" + counts + b"14 27\n"]
            report = shape.audit(PIN, observe_shared=True)
            observed = report["shared_baseline"]
            self.assertEqual(observed["status"], "DIAGNOSTIC_ONLY")
            self.assertEqual(observed["verified_files"], 4)
            self.assertEqual(observed["passwall_release"], "26.12.26-1")
            self.assertEqual(observed["first"]["same_peer"], int(counts.split()[1]))
            self.assertEqual((observed["namespace_active_opens"], observed["namespace_passive_opens"]), (3, 5))
            self.assertFalse(observed["request_binding_verified"] or observed["egress_verified"]
                             or observed["production_samples"] or report["production_authorized"] or report["apply"])
            self.assertNotIn(SLOTS["auto"], str(report))
            payload = self.mocks["_read_bytes"].call_args.kwargs["payload"]
            for denied in (b"curl ", b"run_socks", b"url_test_node", b"xray run", b"opkg ", b"apk "):
                self.assertNotIn(denied, payload)
            self.assertIn(b"/proc/net/tcp6", payload)

    def test_direct_release_requires_matching_file_set(self):
        def response(files):
            return ("\n".join(files.values()) + "\n11 22\n53 39 0\n51 37 2\n14 27\n").encode()

        read = self.mocks["_read_bytes"]
        read.return_value = response(shape.PASSWALL_27)
        self.assertEqual(shape.shared_baseline(SLOTS["auto"])["passwall_release"], "27.1.1-1")
        for path, digest in shape.PASSWALL.items():
            if shape.PASSWALL_27[path] != digest:
                read.return_value = response({**shape.PASSWALL_27, path: digest})
                with self.assertRaisesRegex(ValueError, "unreviewed passwall"):
                    shape.shared_baseline(SLOTS["auto"])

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

    def test_accounting_is_optional_and_diagnostic_only(self):
        header = ("\n".join(shape.PASSWALL.values()) + "\n").encode()
        valid = header + b"11 22\n53 39 0\n51 37 2\n35 6 2 0 0 0\n14 27\n"
        self.mocks["_read_bytes"].side_effect = [b"SAME\n"+reply(FLAGS), valid]
        report = shape.audit(PIN, observe_accounting=True)
        baseline = report["shared_baseline"]
        self.assertEqual(baseline["accounting"], dict(complete=True, warmup_gaps=[2, 0], missing=[0, 0],
                                                       common=35, moving=6, appeared=2,
                                                       disappeared=4, cookie_verified=False))
        self.assertFalse(baseline["request_binding_verified"] or baseline["egress_verified"]
                         or report["production_samples"] or report["apply"] or report["production_authorized"])
        self.assertNotIn(SLOTS["auto"], str(report))
        payload = self.mocks["_read_bytes"].call_args.kwargs["payload"]
        self.assertIn(b"/proc/net/nf_conntrack", payload)
        for denied in (b"curl ", b"xray run", b"sysctl ", b"opkg ", b"apk "):
            self.assertNotIn(denied, payload)
        self.mocks["_read_bytes"].side_effect = None
        self.mocks["_read_bytes"].return_value = valid.replace(b"35 6 2 0 0 0", b"35 0 2 0 1 0")
        gap = shape.shared_baseline(SLOTS["auto"], accounting=True)["accounting"]
        self.assertFalse(gap["complete"])
        self.assertIsNone(gap["moving"])
        for bad in (b"38 0", b"34 35", b"0 1", b"2", b"-1 1", b"1 1\n0 0"):
            self.mocks["_read_bytes"].return_value = valid.replace(b"35 6", bad)
            with self.assertRaises(ValueError):
                shape.shared_baseline(SLOTS["auto"], accounting=True)

    def test_reject_ambiguous_unsigned_fields(self):
        for raw in (reply(dict(FLAGS, unknown=True)), reply({}), reply(FLAGS)*2,
                    b'{"native_dial":false,' + reply(FLAGS)[1:],
                    b"extra\n" + reply(FLAGS), b"[" + reply(FLAGS)[:-1] + b"]\n",
                    *(reply(dict(FLAGS, **{key: value})) for key in FLAGS for value in (1, False, None))):
            self.mocks["_read_bytes"].return_value = b"SAME\n" + raw
            with self.assertRaises(ValueError):
                shape.audit(PIN)


class SocketAudit(unittest.TestCase):
    def test_fragmented_hello_and_premature_eof(self):
        from unittest.mock import Mock
        peer = Mock(spec=socket.socket)
        peer.recv.side_effect = [b"a"*1438, b"b"*71, b"c", b""]
        self.assertEqual(receive_exact(peer, 1509), b"a"*1438+b"b"*71)
        self.assertEqual(peer.recv.call_args.args, (71,))
        with self.assertRaises(EOFError):
            receive_exact(peer, 5)

    @unittest.skipUnless(sys.platform == "linux", "Linux pipe cleanup")
    def test_tls_finish_requires_bounded_exit_and_clean_eof(self):
        for command, error in (("exit 0", None), ("exit 1", ValueError),
                               ("printf extra", ValueError), ("exec sleep 10", subprocess.TimeoutExpired)):
            with subprocess.Popen(["sh", "-c", "echo done; "+command],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
                try:
                    self.assertEqual(proc.stdout.readline(), b"done\n")
                    if error:
                        with self.assertRaises(error):
                            tls.finish(proc, timeout=0.5)
                    else:
                        tls.finish(proc)
                finally:
                    if proc.poll() is None:
                        proc.kill()
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, "rb") as pipe, os.fdopen(write_fd, "wb"), \
                subprocess.Popen(["true"], stdin=subprocess.PIPE) as proc:
            proc.stdout = pipe
            with self.assertRaisesRegex(ValueError, "channel close"):
                tls.finish(proc)

    @unittest.skipUnless(sys.platform == "linux", "TLS fixture uses Linux process and socket identity")
    def test_tls_same_socks_stream_validates_name_and_sends_no_http(self):
        with tempfile.TemporaryDirectory() as work, socket.socket() as listener:
            subprocess.run(["cc", "-Wall", "-Werror", "-O2", str(shape.DIAG), "-o", work+"/diag"],
                           timeout=15, check=True)
            cert, key = work+"/test.crt", work+"/test.key"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-keyout", key, "-out", cert, "-subj", "/CN=fixture.invalid",
                            "-addext", "subjectAltName=DNS:"+tls.HOST], capture_output=True, timeout=10, check=True)
            server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server.load_cert_chain(cert, key)
            server.set_alpn_protocols(["http/1.1"])
            # Keep the zero-HTTP EOF check independent of unread TLS 1.3 tickets.
            server.num_tickets = 0
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(5)
            port = listener.getsockname()[1]
            code = shape.SOCKET_AUDIT.read_text("ascii").replace("1070", str(port)).replace("042E", f"{port:04X}")
            digest = shape.rotation.inv.digest(Path(work, "diag").read_bytes())
            code += f'\nwork="{work}" pid={os.getpid()} artifact={digest} generation=fixed mode=tls'
            code += r"""
identity() { echo fixed; }
edge=020200C0:01BB
open_counts() {
    if [[ -n ${final:-} ]]; then echo "$counts"
    elif [[ $trial == fleeting && -n ${line:-} ]]; then echo '11 12'
    else echo '10 12'; fi
}
owned_tcp() {
    echo '3 7 010200C0:1111 020200C0:01BB 01'
    if [[ -n ${baseline:-} && $trial != absent && ($trial == premature || -n ${n:-} || -n $early_sample) ]]; then
        if [[ $trial == changed && -n $early_sample ]]; then
            echo '5 9 010200C0:3333 020200C0:01BB 01'
        else
            echo '4 8 010200C0:2222 020200C0:01BB 01'
        fi
        if [[ $trial == conflict || ($trial == late && -n $early_sample) ]]; then
            echo '6 10 010200C0:4444 020200C0:01BB 01'
        fi
    fi
}
check_edge_tuple() {
    if [[ ${2:-} == early ]]; then echo '8 100 2 3'; else [[ $trial != missing ]]; fi
}
rc=0
check_ingress || rc=$?
socket_receipt "$mode" "$rc"
"""
            for case, expected in (("ok", b"TLS_CLIENT_VERIFIED LOCAL_TLS_DELTA_OBSERVED\n"),
                                   ("premature", b"PREHELLO_UNSTABLE\n"),
                                   ("fleeting", b"PREHELLO_UNSTABLE\n"),
                                   ("extra", b"TLS_CLIENT_VERIFIED OPEN_COUNT_AMBIGUOUS\n"),
                                   ("absent", b"TLS_CLIENT_VERIFIED OUTBOUND_EARLY_NO_NEW_EDGE\n"),
                                   ("conflict", b"TLS_CLIENT_VERIFIED OUTBOUND_EARLY_CONFLICT\n"),
                                   ("late", b"TLS_CLIENT_VERIFIED OUTBOUND_SAME_PEER_CONFLICT\n"),
                                   ("changed", b"TLS_CLIENT_VERIFIED OUTBOUND_HANDSHAKE_CHANGED\n"),
                                   ("missing", b"TLS_CLIENT_VERIFIED OUTBOUND_TUPLE_UNCONFIRMED\n"),
                                   ("wrong_name", b"TLS_UNCONFIRMED\n"), ("truncated", b"TLS_UNCONFIRMED\n")):
                counts = "12 12" if case == "extra" else "11 12"
                name = "wrong.invalid" if case == "wrong_name" else tls.HOST
                # Exercise the same sh -s to exec transition as the maintenance helper.
                shell = f"exec timeout 12 /bin/bash -c {shlex.quote(code)} 3<&0 <<'CFIP_IMAGE'\nCFIP_IMAGE\n"
                with self.subTest(case=case), patch.object(tls, "CA", cert), patch.object(tls, "HOST", name), \
                        subprocess.Popen(["sh", "-s"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, env=dict(os.environ, counts=counts, trial=case)) as proc, \
                        concurrent.futures.ThreadPoolExecutor(1) as pool:
                    proc.stdin.write(shell.encode())
                    proc.stdin.flush()
                    result = pool.submit(tls.observe, proc.stdout, proc.stdin)
                    with listener.accept()[0] as peer:
                        peer.settimeout(5)
                        self.assertEqual(receive_exact(peer, 3), b"\x05\x01\x00")
                        peer.sendall(b"\x05\x00")
                        req = b"\x05\x01\x00\x03\x1egreentrace-speedtest.pages.dev\x01\xbb"
                        self.assertEqual(receive_exact(peer, len(req)), req)
                        peer.sendall(bytes.fromhex("05 00 00 01 7f 00 00 01 04 2e"))
                        if case in ("premature", "fleeting"):
                            self.assertEqual(peer.recv(1), b"")
                        elif case == "truncated":
                            header = receive_exact(peer, 5)
                            self.assertEqual(header[0], 22)
                            size = int.from_bytes(header[3:], "big")
                            self.assertTrue(4 < size <= 2043)
                            hello = receive_exact(peer, size)
                            self.assertEqual(hello[:4], b"\x01" + (size-4).to_bytes(3, "big"))
                            peer.sendall(b"\x16\x03\x03\x00\x20\x00")
                            peer.shutdown(socket.SHUT_WR)
                            self.assertEqual(peer.recv(1), b"")
                        elif case == "wrong_name":
                            with self.assertRaises((ssl.SSLError, ConnectionResetError)):
                                server.wrap_socket(peer, server_side=True)
                        else:
                            with server.wrap_socket(peer, server_side=True) as channel:
                                self.assertEqual(channel.recv(1), b"")
                    self.assertEqual(result.result(timeout=5), expected)
                    self.assertEqual(proc.wait(timeout=5), 0, proc.stderr.read())
                    self.assertEqual(proc.stdout.read(), b"")

    def shell(self, program, data=""):
        bash = shutil.which("bash") if sys.platform == "linux" else r"C:\Program Files\Git\bin\bash.exe"
        return subprocess.run([bash, "-c", 'source "$1" || exit 1\nshift\n' + program,
                               "socket-test", shape.SOCKET_AUDIT.as_posix()],
                              text=isinstance(data, str), input=data, timeout=10, capture_output=True)

    def test_counter_failure_and_changed_caller_never_leak_or_pass(self):
        result = self.shell(r"""
sport=52000
ingress_frame() { return "$changed"; }
cfip_counter_diagnose() {
    [[ $* == 'live 127.0.0.1 52000 127.0.0.1 1' ]] || return 2
    echo "counter_v2 live $row"
    return "$code"
}
run() {
    local row=$1 code=$2 changed=$3 rc=0
    counter_greeting || rc=$?
    socket_receipt counter "$rc"
}
good='observed ok established ok established 190'
run "$good" 0 0
run "$good" 0 1
run "$good extra" 0 0
run "rejected timeout" 1 0
run "rejected missing unknown missing unknown -" 1 0
run "rejected read_failed" 1 0
run "rejected duplicate unknown ok established -" 1 0
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["LOCAL_COUNTER_OBSERVED", "INCONCLUSIVE", "INCONCLUSIVE",
                         "LOCAL_COUNTER_TIMEOUT", "LOCAL_COUNTER_MISSING", "LOCAL_COUNTER_READ_FAILED",
                         "LOCAL_COUNTER_REJECTED"])

    def test_codec_self_check_does_not_write_to_open_client(self):
        result = self.shell(r"""
exec 37>&1
client=37 tls_sent=0
tls_codec_check
[[ $tls_sent == 0 ]]
tls_flight YWFhYWFh "$client" >/dev/null
[[ $tls_sent == 6 ]]
""")
        self.assertEqual((result.returncode, result.stdout), (0, "aaaaaa"), result.stderr)

    def test_tls_flight_bounds_before_writing(self):
        program = r"""
client=37 tls_sent=42
tls_codec_check || exit 2
[[ $client == 37 && $tls_sent == 42 ]] || exit 4
tls_sent=0
while IFS= read -r data; do
    tls_flight "$data" 1 || exit 3
done
printf '\n%s\n' "$tls_sent"
"""
        sizes = (6, 7, 70, 517, 1536, 2047, 2048)
        lines = [base64.b64encode(b"a"*n) for n in sizes]
        good = self.shell(program, b"\n".join(lines)+b"\n")
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertEqual(good.stdout, b"a"*sum(sizes)+f"\n{sum(sizes)}\n".encode("ascii"))
        for bad in (b"", b"YWFhYWE=", b"YWFhYWFh\r", b"YWFhYWFh!", b"YWFhYWFhYQ", b"YWFhYWFhYR==",
                    b"YWFh=WFh", b"YWFh YWF", b"A"*2732, b"A"*2736):
            result = self.shell(program, bad+b"\n")
            self.assertEqual((result.returncode, result.stdout), (3, b""), bad[:12])

    def test_tls_codec_failure_stops_before_lock_and_staging(self):
        result = self.shell(r"""
uname() { if [[ $1 == -m ]]; then echo x86_64; else echo 6.12.94; fi; }
base64() { return 1; }
lock_ingress() { echo unexpected; return 1; }
run_socket_audit """ + shape.DIAG_ARTIFACT + " a b c d tls")
        self.assertEqual((result.returncode, result.stdout), (0, "TLS_CODEC_UNAVAILABLE\n"), result.stderr)

    def test_same_inode_and_cookie_with_monotonic_counters(self):
        for row in ("17 18446744073709551614 51 500", "17 18446744073709551614 50 400"):
            self.assertEqual(self.shell(f"compare_samples 17 '17 18446744073709551614 50 400' '{row}'").returncode, 0)
        for row in ("17 22 1 0", "17 22 0 1", "17 23 10 10", "18 22 10 10", "17 22 10 10 extra",
                    "17 022 10 10", "17 22 -1 10", "17 22 10 18446744073709551616", ""):
            result = self.shell(f"compare_samples 17 '17 22 1 1' '{row}'")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
        for cookie in ("0", "18446744073709551615", "18446744073709551616", "99999999999999999999"):
            row = f"17 {cookie} 1 1"
            self.assertNotEqual(self.shell(f"compare_samples 17 '{row}' '{row}'").returncode, 0)

    @unittest.skipUnless(sys.platform == "linux", "Linux TCP identity and process ownership")
    def test_loopback_greeting_never_sends_destination(self):
        with tempfile.TemporaryDirectory() as work, socket.socket() as listener:
            subprocess.run(["cc", "-Wall", "-Werror", "-O2", str(shape.DIAG), "-o", work+"/diag"],
                           timeout=15, check=True)
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(4)
            port = listener.getsockname()[1]
            code = shape.SOCKET_AUDIT.read_text("ascii").replace("1070", str(port)).replace("042E", f"{port:04X}")
            digest = shape.rotation.inv.digest(Path(work, "diag").read_bytes())
            code += f'\nwork="{work}" pid={os.getpid()} artifact={digest} generation=fixed'
            code += '\nidentity() { echo fixed; }\ncheck_ingress'
            for response in (b"\x05\x00", b"\x05\xff", b"\x04\x00", b"\x05", b""):
                with subprocess.Popen(["bash", "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                    with listener.accept()[0] as peer:
                        peer.settimeout(4)
                        self.assertEqual(peer.recv(3, socket.MSG_WAITALL), b"\x05\x01\x00")
                        peer.sendall(response)
                        if response != b"\x05\x00":
                            peer.shutdown(socket.SHUT_WR)
                        self.assertEqual(peer.recv(1), b"")
                    out, err = proc.communicate(timeout=5)
                    self.assertEqual(proc.returncode == 0, response == b"\x05\x00", err)
                    self.assertEqual(out, b"")

    def test_connect_needs_a_unique_new_outbound_without_replacing_background(self):
        previous = "3 7 010200C0:1111 020200C0:01BB 01"
        new = "4 8 010200C0:2222 020200C0:01BB 01"
        def check(post):
            return self.shell(f"edge=020200C0:01BB\none_new_edge '{previous}' '{post}'")
        good = check(new+"\n"+previous)
        self.assertEqual((good.returncode, good.stdout), (0, "4 8 010200C0 2222\n"), good.stderr)
        for other in (new.replace("4 8", "3 8"), new.replace("4 8", "4 7"),
                      new.replace("020200C0", "030200C0"), new.replace("01BB", "01BC"),
                      new[:-1]+"2", new+"\n"+new.replace("4 8", "5 9")):
            self.assertNotEqual(check(previous+"\n"+other).returncode, 0)
        for bad in (previous, new, "", previous+"\n"+previous+"\n"+new):
            self.assertNotEqual(check(bad).returncode, 0)

    def test_only_delayed_connect_acks_can_settle_once(self):
        result = self.shell(r"""
client_pid=123 client=9 caller=7 inode=8 work=fixed artifact=fixed sport=39000
still_owned() { return 0; }
check_file() { return 0; }
readlink() { echo 'socket:[7]'; }
timeout() {
    if [[ $4 == 39000 ]]; then echo "$outgoing"; else echo "$incoming"; fi
}
sleep() { waits=$((waits+1)); outgoing=$after_local incoming=$after_peer; }
run() {
    local local_acks=1 server_acks=0 initial_local='7 20 4 2' initial_server='8 21 2 3'
    local outgoing=$1 incoming=$2 after_local=${3:-'7 20 41 12'} after_peer=${4:-'8 21 12 40'}
    local rc=0 waits=0
    connect_frame || rc=$?
    echo "$rc $waits"
}
run '7 20 41 12' '8 21 12 40'
run '7 20 41 12' '8 21 2 40'
run '7 20 4 12' '8 21 12 40'
run '7 20 41 12' '8 21 2 40' '7 20 41 12' '8 21 2 40'
run '7 20 4 12' '8 21 12 40' '7 22 41 12'
run '7 20 4 11' '8 21 12 40'
run '7 20 42 12' '8 21 12 40'
run '7 20 41 12' '8 21 12 39'
run '7 20 41 12' '8 22 2 40'
run '7 20 41 12' '8 21 1 40'
run '' '8 21 2 40'
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["0 0", "0 1", "0 1", "1 1", "1 1"] + ["1 0"]*6)

    def test_prehello_rejects_unrelated_dials_and_read_errors(self):
        result = self.shell(r"""
first='3 7 010200C0:1111 020200C0:01BB 01'
second='4 8 010200C0:2222 020200C0:01BB 01'
baseline="$first"$'\n'"$second"
start='1 2' counts='1 2' failure=0
owned_tcp() { printf '%s\n' "$fixture_rows"; return "$failure"; }
open_counts() { echo "$counts"; }
fixture_rows="$second"$'\n'"$first"
before_hello || exit 1
for counts in '1 3' '2 2' ''; do before_hello && exit 1; done
counts=$start failure=20
before_hello && exit 1
failure=0
for fixture_rows in "$first" "$first"$'\n'"$first" "$baseline"$'\n'"$second" "${baseline/4 8/4 9}"; do
    before_hello && exit 1
done
exit 0
""")
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_early_socket_continuity(self):
        result = self.shell(r"""
mode=tls baseline=initial
edge_snapshot() { echo '4 8 010200C0 2222'; return "$fixture_status"; }
local_tuple() { echo '1 1 1 1'; }
sample_socket() { echo "$sample"; }
fixture_status=0
for sample in '8 100 1 13' '8 100 12 0' '8 100 0 0'; do
    outcome=0
    early_checkpoint || outcome=$?
    [[ $outcome == 38 ]] || exit 1
done
sample='8 100 12 13'
for fixture_status in 20 21 22 23 24 25 26 12 99 0; do
    outcome=0
    early_checkpoint || outcome=$?
    socket_receipt tls "$outcome"
done
for sample in '8 100 12 14' '8 101 12 14' '8 100 11 14' '8 100 13 12' '7 100 12 14'; do
    outcome=0
    check_edge_tuple "$early_edge" || outcome=$?
    echo "$outcome"
done
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = ["OUTBOUND_EARLY_"+name for name in (
            "TRANSITION", "CONFLICT", "IDENTITY_REUSED", "BASELINE_LOST", "OTHER_ADDED",
            "NO_NEW_EDGE", "UNREADABLE", "UNCONFIRMED", "UNCONFIRMED")]
        self.assertEqual(result.stdout.splitlines(), expected + ["LOCAL_TLS_DELTA_OBSERVED", "0", "1", "1", "1", "1"])

    def test_tls_outbound_refusals_emit_one_reason_and_no_rows(self):
        program = r"""
edge=020200C0:01BB
previous='3 7 010200C0:1111 020200C0:01BB 01'
new='4 8 010200C0:2222 020200C0:01BB 01'
other='5 9 010200C0:3333 020200C0:01BB 01'
open_counts() { echo '10 12'; }
ingress_frame() { return 0; }
tls_handshake() { early_rc=0 early_edge='4 8 010200C0 2222'; }
timeout() { printf '\x05\x00\x00\x01\x7f\x00\x00\x01\x04\x2e'; }
sleep() { return 0; }
check_edge_tuple() { [[ $1 == '4 8 010200C0 2222' ]]; }
owned_tcp() {
    if [[ -z ${baseline:-} ]]; then echo "$previous"; return; fi
    case $trial in
        transition) echo "$previous"; return 20 ;;
        conflict) printf '%s\n' "$previous" "$new" "$other" ;;
        reused) echo "${new/4 8/3 8}" ;;
        lost) echo "$new" ;;
        unexpected) printf '%s\n' "$previous" "$new" "${other/020200C0/030200C0}" ;;
        absent) echo "$previous" ;;
        post) return 124 ;;
        final) if [[ -n ${selected:-} ]]; then return 1; fi; printf '%s\n' "$previous" "$new" ;;
        changed) if [[ -n ${selected:-} ]]; then printf '%s\n' "$previous" "$other"; return; fi
                 printf '%s\n' "$previous" "$new" ;;
        malformed) printf '%s\n' "$previous" "$new" "$new" ;;
    esac
}
exec 37<>/dev/null
client=37
"""
        # Bound each Git Bash invocation, including on slow Windows runners.
        trials = ("transition conflict reused lost unexpected", "absent post final changed malformed")
        batches = [f"mode={mode}\nfor trial in {group}; do" + r"""
    rc=0
    check_connect || rc=$?
    socket_receipt "$mode" "$rc"
done
""" for mode in ("tls", "connect") for group in trials]
        batches.append(r"""
mode=tls
trial=malformed
one_new_edge() {
    echo '4 8 010200C0 2222'
    [[ -z ${selected:-} ]] || return 99
}
rc=0
check_connect || rc=$?
socket_receipt "$mode" "$rc"
""")
        rows = []
        for batch in batches:
            result = self.shell(program + batch)
            self.assertEqual(result.returncode, 0, result.stderr)
            rows.extend(result.stdout.splitlines())
        self.assertEqual(rows, [*DELTA_ERRORS, *(["OUTBOUND_DELTA_AMBIGUOUS"] * 12)])

    @unittest.skipUnless(sys.platform == "linux", "Linux local SOCKS fixture")
    def test_connect_exact_target_no_payload_and_unobserved_dials(self):
        with tempfile.TemporaryDirectory() as work, socket.socket() as listener:
            subprocess.run(["cc", "-Wall", "-Werror", "-O2", str(shape.DIAG), "-o", work+"/diag"],
                           timeout=15, check=True)
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(4)
            port = listener.getsockname()[1]
            code = shape.SOCKET_AUDIT.read_text("ascii").replace("1070", str(port)).replace("042E", f"{port:04X}")
            digest = shape.rotation.inv.digest(Path(work, "diag").read_bytes())
            code += f'\nwork="{work}" pid={os.getpid()} artifact={digest} generation=fixed mode=connect'
            # Inspect the real accepted socket. Only the external link is synthetic.
            code += r"""
identity() { echo fixed; }
edge=020200C0:01BB
open_counts() {
    if [[ -z ${final:-} ]]; then echo '10 12'; else echo "$counts"; fi
}
owned_tcp() {
    echo '3 7 010200C0:1111 020200C0:01BB 01'
    if [[ -n ${baseline:-} && $outcome != absent ]]; then echo '4 8 010200C0:2222 020200C0:01BB 01'; fi
}
check_edge_tuple() { [[ $outcome != missing ]]; }
"""
            reply_ok = bytes.fromhex("05 00 00 01 7f 00 00 01 04 2e")
            for case, response, opens, rc in (
                    ("ok", reply_ok, "11 12", 0), ("hidden", reply_ok, "12 12", 14),
                    ("absent", reply_ok, "11 12", 12), ("missing", reply_ok, "11 12", 13),
                    ("failed", b"\x05\x01"+reply_ok[2:], "10 12", 11),
                    ("short", reply_ok[:-1], "10 12", 11)):
                with self.subTest(case=case), subprocess.Popen(
                        ["bash", "-c", code+f"\noutcome={case} counts='{opens}'\ncheck_ingress"],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                    with listener.accept()[0] as peer:
                        peer.settimeout(4)
                        self.assertEqual(peer.recv(3, socket.MSG_WAITALL), b"\x05\x01\x00")
                        peer.sendall(b"\x05\x00")
                        request = b"\x05\x01\x00\x03\x1egreentrace-speedtest.pages.dev\x01\xbb"
                        self.assertEqual(peer.recv(len(request), socket.MSG_WAITALL), request)
                        peer.sendall(response)
                        if case == "short":
                            peer.shutdown(socket.SHUT_WR)
                        self.assertEqual(peer.recv(1), b"")
                    out, err = proc.communicate(timeout=5)
                    self.assertEqual((proc.returncode, out), (rc, b""), err)

    def test_local_reverse_tuple_is_unique_and_exact(self):
        program = """PATH=/usr/bin:$PATH
fixture=$(mktemp)
trap 'rm -f "$fixture"' EXIT
cat >"$fixture"
src=192.0.2.1 port=8000 active=192.0.2.2 local_tuple "$fixture"
"""
        row = LocalAccounting().frame().splitlines()[-1] + "\n"
        unrelated = row.replace("8000", "8001")
        good = self.shell(program, unrelated + row)
        self.assertEqual((good.returncode, good.stdout), (0, "1 10 2 20\n"), good.stderr)
        for data in ("", unrelated, row+row, row.replace("dst=192.0.2.1", "dst=192.0.2.3"),
                     row.replace("src=192.0.2.2", "src=192.0.2.3"), row.replace("zone=0", "zone=1"),
                     row.replace("dport=8000", "dport=8123"), row.replace("sport=443", "sport=444"),
                     row.replace("ESTABLISHED", "TIME_WAIT"), row.replace("[ASSURED]", "[OFFLOAD]"),
                     row.replace("bytes=20", "bytes=0"), row.replace("packets=1", "packets=+1"),
                     row.replace("bytes=20", "bytes=1000000000000000")):
            bad = self.shell(program, data)
            self.assertNotEqual(bad.returncode, 0)
            self.assertEqual(bad.stdout, "")
        self.assertEqual(self.shell("compare_tuples '2 20 3 30' '2 20 4 40'").returncode, 0)
        for bad in ("1 20 4 40", "2 19 4 40", "2 20 2 40", "2 20 3 29", "2 20 3", "2 20 3 30 extra"):
            self.assertNotEqual(self.shell(f"compare_tuples '2 20 3 30' '{bad}'").returncode, 0)

    @unittest.skipUnless(sys.platform == "linux", "Linux staging and signal traps")
    def test_private_staging_cleanup_on_error_signal_and_success(self):
        with tempfile.TemporaryDirectory() as temp:
            data = b"test-only"
            digest = shape.rotation.inv.digest(data)
            source = shape.SOCKET_AUDIT.read_text("ascii")
            # No host /proc reads, no execution of an uploaded program.
            fixture = source.replace(shape.DIAG_ARTIFACT, digest) + f"""
uname() {{ if [[ $1 == -m ]]; then echo x86_64; else echo 6.12.94; fi; }}
awk() {{ return 0; }}
mktemp() {{ command mktemp -d '{temp}/test.XXXXXXXX'; }}
"""
            for action, image, expected in (("return 0", data, "SOCKET_OBSERVED\n"),
                                            ("return 8", data, "MARK_ABSENT\n"),
                                            ("return 9", data, "MARK_MISMATCH\n"),
                                            ("return 1", data, "INCONCLUSIVE\n"),
                                            ("kill -TERM $$", data, ""),
                                            ("return 0", b"altered", "")):
                for mode in ("", " local_tuple", " ingress", " connect", " tls", " counter"):
                    reply = expected.replace("SOCKET_OBSERVED", "LOCAL_TUPLE_OBSERVED") if mode else expected
                    if mode == " ingress":
                        reply = expected.replace("SOCKET_OBSERVED", "LOCAL_GREETING_OBSERVED")
                    if mode == " connect":
                        reply = expected.replace("SOCKET_OBSERVED", "LOCAL_CONNECT_DELTA_OBSERVED")
                    if mode == " tls":
                        reply = expected.replace("SOCKET_OBSERVED", "LOCAL_TLS_DELTA_OBSERVED")
                    if mode == " counter":
                        reply = expected.replace("SOCKET_OBSERVED", "LOCAL_COUNTER_OBSERVED")
                    command = fixture + "lock_ingress() { return 0; }\nhealth_window() { return 0; }\n" + \
                        f"audit_socket() {{ {action}; }}\nrun_socket_audit {digest} a b c d{mode}"
                    result = subprocess.run(["bash", "-c", command], input=base64.encodebytes(gzip.compress(image)),
                                            timeout=5, capture_output=True)
                    self.assertEqual(result.stdout.decode(), reply)
                    self.assertEqual(result.returncode == 0, bool(reply))
                    self.assertEqual(list(Path(temp).iterdir()), [])

    def test_phase_hint_stops_on_unhealthy_late_or_missing_update(self):
        program = r"""
lock_ingress() { exit 50; }
mktemp() { exit 51; }
tick=0
sleep() { tick=$((tick+1)); }
date() { echo $((1800000000+tick)); }
healthy_stamp() {
    if ((tick==0)); then echo "$first"; else echo "$next"; fi
}
if await_health_frame; then echo "ready $tick"; else echo "skip $tick"; fi
"""
        for first, following, expected in (
                (1799999975, 0, "ready 0"), (1799999910, 1800000000, "skip 0"),
                (1800000001, 1800000000, "skip 0"), (1799999920, 1799999980, "ready 1"),
                (1799999920, 1799999970, "skip 1"), (1799999920, 1799999919, "skip 1"),
                (1799999974, 1799999974, "skip 60")):
            result = self.shell(f"first={first} next={following}\n"+program)
            self.assertEqual((result.returncode, result.stdout.strip()), (0, expected), result.stderr)

    @unittest.skipUnless(sys.platform == "linux", "Linux flock")
    def test_all_locks_held_until_exit_and_busy_lock_blocks_staging(self):
        import fcntl
        with tempfile.TemporaryDirectory() as temp:
            locks = [Path(temp, name) for name in ("health", "cfip-sidecar-auto-sync.lock",
                     "cfip-candidate-gate.lock", "cf-dns-speedup.lock", "cf-dns-speedup-passwall-node-observe.lock")]
            for path in locks:
                path.touch()
            source = shape.SOCKET_AUDIT.read_text("ascii").replace("/tmp/{", temp+"/{")
            source = source.replace("/root/cfip-health/vm36-health.sh", str(locks[0]))
            program = source + f"""
uname() {{ if [[ $1 == -m ]]; then echo x86_64; else echo 6.12.94; fi; }}
mktemp() {{ exit 5; }}
run_socket_audit {shape.DIAG_ARTIFACT} a b c d ingress
"""
            for path in locks:
                with path.open() as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    for mode in ("ingress", "tls"):
                        result = subprocess.run(["bash", "-c", program.rstrip().removesuffix("ingress")+mode],
                                                timeout=3, capture_output=True)
                        self.assertEqual((result.returncode, result.stdout), (0, b"INGRESS_LOCK_UNAVAILABLE\n"))
            latest = Path(temp, "latest")
            program = program.replace("/tmp/cfip-health/latest", str(latest)).rstrip().removesuffix("ingress")+"tls"
            # Only the VM36 tmpfs assertion is simulated. The five locks are real.
            program = "date() { echo 1800000000; }\nawk() { [[ ${!#} == /proc/mounts ]]; }\n"+program
            frame = "schema=cfip.health.v1 epoch={} path=direct_head apply=false action=observe " \
                    "auto=ok/1 auto1=ok/1 auto2=ok/1 auto3=ok/1 auto4=ok/1\n"
            for sample, ready in (("", False), (frame.format(1800000000), True), (frame.format(1799999971), True),
                                  (frame.format(1799999970), False), (frame.format(1800000001), False),
                                  (frame.format(1800000000).rstrip(), False),
                                  (frame.format(1800000000)+"\n", False),
                                  (frame.format(1800000000)+"extra", False),
                                  (frame.format(1800000000)+"\x00", False),
                                  (frame.format(1800000000)*2, False),
                                  (frame.format(1800000000).replace("auto=ok/1", "auto=ok/2"), False),
                                  (frame.format(1800000000).replace("observe", "check_monitor"), False)):
                latest.write_text(sample, encoding="ascii")
                result = subprocess.run(["bash", "-c", program], timeout=3, capture_output=True)
                self.assertEqual((result.returncode, result.stdout), (5, b"") if ready else
                                 (0, b"HEALTH_WINDOW_UNAVAILABLE\n"), result.stderr)
            held = source + '\nlock_ingress\nfor file in "$@"; do flock -n "$file" true && exit 1; done\nexit 0'
            subprocess.run(["bash", "-c", held, "test", *locks], check=True, timeout=3)
            for path in locks:
                with path.open() as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


class LocalAccounting(unittest.TestCase):
    def run_awk(self, data):
        awk = shutil.which("awk") or r"C:\Program Files\Git\usr\bin\awk.exe"
        return subprocess.run([awk, "-v", "active=192.0.2.2", "-v", "edge=020200C0:01BB",
                               "-f", str(shape.ACCOUNTING)], text=True, input=data,
                              timeout=5, capture_output=True)

    def frame(self, port=8000, inode=17, count=20, mapped=False):
        prefix = "0000000000000000FFFF0000" if mapped else ""
        row = (f"ipv4 2 tcp 6 10 ESTABLISHED src=192.0.2.1 dst=192.0.2.2 sport={port} dport=443 "
               f"packets=1 bytes=10 src=192.0.2.2 dst=192.0.2.1 sport=443 dport={port} "
               f"packets=2 bytes={count} [ASSURED] zone=0\n")
        return (f"CFIP_FRAME\nino: {inode}\nsl local_address rem_address\n"
                f"0: {prefix}010200C0:{port:04X} {prefix}020200C0:01BB 01 0 0 0 0 0 {inode}\n"
                "1: 010200C0:1200 020200C0:01BB 01 0 0 0 0 0 99\n"
                "sl local_address remote_address\n"+("CFIP_TRACK\n"+row)*4)

    def test_progress_and_replacement_are_different(self):
        for second, counts in ((self.frame(), "1 0"), (self.frame(count=25, mapped=True), "1 1"),
                               (self.frame(port=8001, inode=18), "0 0")):
            result = self.run_awk(self.frame()+second)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, f"1 1 0\n1 1 0\n{counts} 0 0 0 0\n")

    def test_partial_reads_report_missing_instead_of_idle(self):
        frame = self.frame(count=25)
        for passes, expected in ((2, "1 1 0 1 0 0"), (3, "1 0 0 1 0 1")):
            partial = frame.replace("dst=192.0.2.2", "dst=192.0.2.3", passes)
            result = self.run_awk(self.frame()+partial)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines()[-1], expected)

    def test_bad_counter_tuple_or_identity_rejects_whole_observation(self):
        frame = self.frame()
        for bad in ("", self.frame(inode=18), self.frame(count=19), self.frame(count=10**16),
                    frame.replace("dport=8000", "dport=8001"), frame.replace("zone=0", "zone=1"),
                    frame.replace("bytes=10", "bytes=x"), frame.replace("CFIP_TRACK\n", "", 1),
                    frame.replace("ESTABLISHED", "TIME_WAIT"), frame.replace("bytes=20", "bytes=21", 1),
                    frame+frame.splitlines()[-1]+"\n", frame+frame):
            result = self.run_awk(frame+bad)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")


@unittest.skipUnless(sys.platform == "linux" or shutil.which("jq"), "jq projection requires jq")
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

    def test_receiver_projection_on_native_jq(self):
        def classify(host, headers=None):
            ws = dict(host=host, path="/private", headers=headers)
            self.base["outbounds"][0]["streamSettings"]["wsSettings"] = ws
            program = shape.profile_filter(shape.FILTER.read_text("ascii"), receiver=True)
            return subprocess.run(["jq", "-ces", "--arg", "ip", "192.0.2.2", program],
                                  input=json.dumps(self.base), text=True, capture_output=True, timeout=5)

        self.base["inbounds"] += [dict(port=1080), dict(port=1081)]
        self.base["outbounds"] += [dict(protocol="freedom"), dict(protocol="blackhole")]
        self.base["outbounds"][0]["settings"]["address"] = "auto.greentraceifm.top"
        longest = ".".join(["a"*63]*3 + ["b"*61])
        for host, true_keys in (("Example.Workers.Dev.", {"workers_suffix"}),
                                (longest + ".", set()), ("1-2.a.pages.dev", {"pages_suffix"}),
                                ("demo.pages.dev", {"pages_suffix"}),
                                ("greentrace-speedtest.pages.dev", {"pages_suffix", "same_download_host"}),
                                ("a.pages.dev.invalid", set()), ("server.invalid", {"same_sni"})):
            result = classify(host)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), dict(FLAGS, **{
                k: k in true_keys for k in shape.RECEIVER_FLAGS}))
        for host, headers in (("ws.invalid", {"hOST": "other.invalid"}), ("bad..pages.dev", None),
                              ("ws.invalid", {"Host": "ws.invalid"}), ("ws.invalid", ["host"]),
                              ("-bad.pages.dev", None), ("a.b-.workers.dev", None),
                              ("a"*64+".pages.dev", None), (longest+"b", None),
                              ("a\u00e9.pages.dev", None), ("a_b.pages.dev", None),
                              ("a.pages.dev..", None), ("a", None), ("a\x00.pages.dev", None),
                              ("host.pages.dev/path", None), ("ws.invalid\n", None)):
            with self.subTest(host=host, headers=headers):
                result = classify(host, headers)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")

    def test_firewall_deny_and_omitted_mux(self):
        self.base["inbounds"] += [dict(port=1041), dict(port=1041)]
        main = self.base["outbounds"][0]
        del main["mux"]
        main["settings"]["address"] = "auto.greentraceifm.top"
        rules = [dict(action="block", delay=0, logLevel="none")]
        self.base["outbounds"] += [
            dict(tag="direct", protocol="freedom", settings=dict(firewall=[dict(action="allow")])),
            dict(tag="blackhole", protocol="freedom", settings=dict(firewall=rules))]
        program = shape.profile_filter(shape.FILTER.read_text("ascii"), receiver=False)

        def run():
            return subprocess.run(["jq", "-ces", "--arg", "ip", "192.0.2.2", program],
                                  input=json.dumps(self.base), text=True, capture_output=True, timeout=5)

        self.assertEqual(json.loads(run().stdout), FLAGS)
        self.base["outbounds"][1]["protocol"] = "direct"
        self.assertNotEqual(run().returncode, 0)
        self.base["outbounds"][2]["protocol"] = "direct"
        self.assertEqual(json.loads(run().stdout), FLAGS)
        rules[0]["action"] = "allow"
        self.assertNotEqual(run().returncode, 0)
        rules[0]["action"] = "block"
        for mux in (None, {}, dict(enabled=True)):
            main["mux"] = mux
            self.assertNotEqual(run().returncode, 0)
        del main["mux"]
        rules.insert(0, dict(action="allow"))
        self.assertNotEqual(run().returncode, 0)
        rules.clear()
        self.assertNotEqual(run().returncode, 0)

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
