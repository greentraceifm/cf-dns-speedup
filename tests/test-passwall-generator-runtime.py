"""Private container entry point for test-passwall-generator.py."""

from contextlib import ExitStack
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import runpy
import socket
import ssl
import struct
import subprocess
import threading
import time
from types import SimpleNamespace
import uuid


WORK = Path("/tmp/etc/passwall")
CONFIG = WORK / "fixture-runtime.json"
UCI = Path("/etc/config/passwall")
SILENT = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}


def require(condition, description):
    if not condition:
        raise AssertionError(description)


def synthetic_uci(lab, identity, ca_pin):
    # Both the shell CLI and the package's unmodified LuCI cursor read this.
    sections = f"""
config global
    option enabled '0'
config global_app
    option xray_file '/lab/xray'
config nodes 'node_a'
    option type 'Xray'
    option remarks 'fixture'
    option protocol 'vmess'
    option address '{lab.NORMAL}'
    option port '{lab.UPSTREAM_PORT}'
    option uuid '{identity}'
    option security 'auto'
    option mux '0'
    option transport 'ws'
    option ws_host '{lab.WS_HOST}'
    option ws_path '{lab.WS_PATH}'
    option tls '1'
    option tls_serverName 'cfip.test'
    option tls_pinSHA256 '{ca_pin}'
    option tls_CertByName 'cfip.test'
    option alpn 'http/1.1'
"""
    subprocess.run(["uci", "import", "passwall"], input=sections.encode(), check=True, **SILENT)
    subprocess.run(["uci", "commit", "passwall"], check=True, **SILENT)


def start_cursor(stack):
    for daemon in ("/sbin/ubusd", "/sbin/rpcd"):
        proc = subprocess.Popen([daemon], **SILENT)
        stack.callback(proc.wait, 5)
        stack.callback(proc.terminate)
        for _ in range(80):
            probe = (["ubus", "list"] if daemon.endswith("/ubusd") else
                     ["lua", "-e", 'assert(require("luci.passwall.api").uci:get('
                      '"passwall","node_a","protocol") == "vmess")'])
            if subprocess.run(probe, timeout=3, **SILENT).returncode == 0:
                break
            require(proc.poll() is None, "fixture UCI daemon exited")
            time.sleep(0.05)
        else:
            raise RuntimeError("native LuCI/UCI cursor unavailable")


def generate(lab, identity):
    result = subprocess.run(["sh", "-x", "/usr/share/passwall/app.sh", "run_socks", "flag=fixture",
                             "node=node_a", "bind=127.0.0.1", f"socks_port={lab.ORDINARY_PORT}",
                             f"config_file={CONFIG.name}", "no_run=1"], capture_output=True, timeout=20)
    # This CLI's tail can return 1 after successful no_run generation. Only
    # inspect execution markers, never emit the trace or its JSON arguments.
    for marker in (rb"run_xray ", rb"lua /usr/lib/lua/luci/passwall/util_xray\.lua gen_config "):
        require(len(re.findall(rb"(?m)^\++ " + marker, result.stderr)) == 1,
                "missing or duplicate native generator invocation")
    require(result.returncode in (0, 1) and CONFIG.is_file(), "missing generator output")
    config = json.loads(CONFIG.read_bytes())
    vmess, = [out for out in config["outbounds"] if out["protocol"] == "vmess"]
    stream = vmess["streamSettings"]
    require(vmess["settings"]["address"] == lab.NORMAL and vmess["settings"]["port"] == lab.UPSTREAM_PORT
            and vmess["settings"]["id"] == identity and vmess["mux"]["enabled"] is False
            and stream["method"] == "ws" and stream["security"] == "tls"
            and stream["wsSettings"]["path"] == lab.WS_PATH and stream["wsSettings"]["host"] == lab.WS_HOST
            and stream["tlsSettings"]["serverName"] == "cfip.test", "unexpected generated VMess transport")
    ordinary, = config["inbounds"]
    require((ordinary["listen"], ordinary["port"], ordinary["protocol"]) ==
            (lab.LOOPBACK, lab.ORDINARY_PORT, "socks"), "unexpected generated inbound")
    require(config["routing"]["rules"][-1]["outboundTag"] == vmess["tag"], "ordinary default route differs")
    return config, vmess


def check_config(lab, path):
    subprocess.run([lab.XRAY, "run", "-test", "-c", path], check=True, timeout=10, **SILENT)


def make_test_ca():
    def openssl(*args):
        subprocess.run(["openssl", *args], cwd=WORK, check=True, timeout=15, **SILENT)

    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=fixture CA",
            "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign",
            "-keyout", "ca.key", "-out", "ca.pem")
    openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=cfip.test", "-addext",
            "subjectAltName=DNS:cfip.test", "-keyout", "key.pem", "-out", "edge.csr")
    openssl("x509", "-req", "-in", "edge.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-days", "1",
            "-copy_extensions", "copy", "-out", "leaf.pem")
    ca = (WORK / "ca.pem").read_bytes()
    (WORK / "chain.pem").write_bytes((WORK / "leaf.pem").read_bytes() + ca)
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(ca.decode())).hexdigest()


def serve_edge(lab, stack, identity, origin, *, split=False):
    server = {
        "inbounds": [{"listen": lab.NORMAL, "port": lab.UPSTREAM_PORT, "protocol": "vmess",
                      "settings": {"clients": [{"id": identity}]}, "streamSettings": {
                          "method": "ws", "wsSettings": {"host": lab.WS_HOST, "path": lab.WS_PATH},
                          "security": "tls", "tlsSettings": {"alpn": ["http/1.1"], "certificates": [
                              {"certificateFile": str(WORK / "chain.pem"), "keyFile": str(WORK / "key.pem")}]}}}],
        "outbounds": [{"tag": "deny", "protocol": "blackhole"},
                      {"tag": "object", "protocol": "freedom", "sendThrough": lab.NORMAL, "settings": {
                          "redirect": f"{lab.LOOPBACK}:{origin.server_port}", "proxyProtocol": 1,
                          "finalRules": [{"action": "allow", "network": "tcp", "ip": [lab.LOOPBACK + "/32"],
                                          "port": origin.server_port}, {"action": "block"}]}}],
        "routing": {"rules": [{"type": "field", "domain": ["full:" + lab.FIXED_HOST], "network": "tcp",
                               "port": origin.server_port, "outboundTag": "object"}]},
    }
    if split:
        # Use the same process, transport and origin. Only the TCP peer and
        # the origin-visible source address differ for the second edge.
        inbound = deepcopy(server["inbounds"][0])
        inbound.update(listen=lab.CANDIDATE, tag="second-edge")
        server["inbounds"].append(inbound)
        outbound = deepcopy(server["outbounds"][1])
        outbound.update(tag="second-object", sendThrough=lab.CANDIDATE)
        server["outbounds"].append(outbound)
        rule = deepcopy(server["routing"]["rules"][0])
        rule.update(inboundTag=["second-edge"], outboundTag="second-object")
        server["routing"]["rules"].insert(0, rule)
    path = WORK / "edge.json"
    path.write_text(json.dumps(server))
    check_config(lab, path)
    pid, _ = lab.start_xray(stack, path, lab.NORMAL, lab.UPSTREAM_PORT)
    lab.verify_wss_listener(lab.NORMAL, WORK / "ca.pem")
    if split:
        lab.verify_wss_listener(lab.CANDIDATE, WORK / "ca.pem")
    return pid


def overlay(lab, config, vmess, origin_port, passwords, *, split=False, quiet=False):
    rules = []
    deny, = [out["tag"] for out in config["outbounds"] if out["protocol"] == "blackhole"]
    for lane in lab.FIXED_LANES:
        peer = lab.CANDIDATE if split and lane == lab.FIXED_LANES[1] else lab.NORMAL
        config["inbounds"].append({"tag": lane.inbound, "listen": lane.listener[0], "port": lane.listener[1],
                                   "protocol": "socks", "settings": {"auth": "password", "udp": False,
                                   "accounts": [{"user": "lab", "pass": passwords[lane.listener[1]]}]}})
        outbound = deepcopy(vmess)
        outbound["tag"] = lane.outbound
        outbound["settings"]["address"] = peer
        outbound["streamSettings"]["sockopt"]["dialerProxy"] = lane.dialer
        config["outbounds"].extend([outbound, {"tag": lane.dialer, "protocol": "freedom", "settings": {
            "finalRules": [{"action": "allow", "network": "tcp", "ip": [peer + "/32"],
                            "port": lab.UPSTREAM_PORT}, {"action": "block"}]}}])
        rules.extend([{"type": "field", "inboundTag": [lane.inbound], "domain": ["full:" + lab.FIXED_HOST],
                       "network": "tcp", "port": origin_port, "outboundTag": lane.outbound},
                      {"type": "field", "inboundTag": [lane.inbound], "outboundTag": deny}])
    config["routing"]["rules"][:0] = rules
    if quiet:
        config["log"] = {"loglevel": "none", "access": "none", "error": "none"}
    else:
        config["log"].update(access=str(WORK / "access"), error=str(WORK / "info"), loglevel="info")
    CONFIG.write_text(json.dumps(config))


def verify_ordinary(lab, upstream, origin, stage):
    log = json.loads(CONFIG.read_bytes())["log"]
    require(log.get("loglevel") in ("none", "error", "warning") and
            all(log.get(key) in (None, "none") for key in ("access", "error")), "unexpected stock logging")
    def log_sizes():
        return [path.stat().st_size if path.exists() else None for path in (WORK / "access", WORK / "info")]

    before = log_sizes()
    check_config(lab, CONFIG)
    with ExitStack() as client:
        pid, _ = lab.start_xray(client, CONFIG, lab.LOOPBACK, lab.ORDINARY_PORT)
        for lane in lab.FIXED_LANES:
            lab.assert_closed(lane.listener[1])
        require({local for local, _ in lab.owned_tcp(pid, "0A")} == {(lab.LOOPBACK, lab.ORDINARY_PORT)},
                "unexpected ordinary client listener")
        lab.ordinary_window(pid, upstream, origin)
    require(log_sizes() == before, "unexpected ordinary log output")
    print(f"LAB_OK ordinary_window stage={stage} no_access_info=1 restricted_listeners=0 "
          "verified=2 oracle_mismatches=0 overlapping_rejected=1 short_between_frames_rejected=1")


def verify_deny(lab, lane, password, host, port, deny="blackhole"):
    # Use only fixed fixture names. Verify the selected deny route even when
    # SOCKS has already acknowledged CONNECT before asynchronous dispatch.
    offset = (WORK / "access").stat().st_size
    with socket.create_connection(lane.listener, timeout=5) as sock, sock.makefile("rb") as stream:
        caller = sock.getsockname()
        require(lab.socks_auth(sock, stream, password) == b"\x01\x00", "fixture authentication failed")
        name = host.encode("ascii")
        sock.sendall(b"\x05\x01\x00\x03" + bytes([len(name)]) + name + struct.pack("!H", port))
        sock.sendall(b"GET /20MiB HTTP/1.0\r\n\r\n")
        try:
            reply = stream.read(128)
        except ConnectionResetError:
            reply = b""
        require(b"HTTP/" not in reply, "out-of-scope object returned")
    with (WORK / "access").open("rb") as records:
        records.seek(offset)
        rows = records.read().decode().splitlines()
    expected = rf"{re.escape(caller[0])}:{caller[1]} accepted tcp:{re.escape(host)}:{port} "
    require(any(re.search(expected + rf"\[{lane.inbound} (?:->|>>) {re.escape(deny)}\]", row) for row in rows),
            "missing scoped deny decision")


def verify_enhanced(lab, upstream, origin, passwords, ordinary_in, ordinary_out):
    check_config(lab, CONFIG)
    a, b = [lane.listener[1] for lane in lab.FIXED_LANES]
    with ExitStack() as client:
        pid, _ = lab.start_xray(client, CONFIG, lab.LOOPBACK, lab.ORDINARY_PORT)
        lab.check_test_auth(a, passwords[b])
        lab.check_test_auth(b, passwords[a])
        for lane in lab.FIXED_LANES:
            verify_deny(lab, lane, passwords[lane.listener[1]], "other.route.test", origin.server_port)
            verify_deny(lab, lane, passwords[lane.listener[1]], lab.FIXED_HOST, 1)
        ordinary = lab.ORDINARY_PORT
        for extra, late, expected in (([], None, (2, 0)), ([a], None, (1, 2)),
                                      ([b], None, (1, 2)), ([], a, (1, 1))):
            access = WORK / "access"
            offset = access.stat().st_size
            counts = lab.fixed_window(pid, upstream, WORK, origin, passwords, [ordinary, a, b, ordinary] + extra,
                                      late_port=late, mutations=expected == (2, 0))
            require(counts == expected, "fixed-target lane verdict mismatch")
            with access.open("rb") as records:
                records.seek(offset)
                rows = [row for row in records.read().decode().splitlines() if f"[{ordinary_in} " in row]
            target = re.escape(f"tcp:{lab.FIXED_HOST}:{origin.server_port}")
            normal = rf" accepted {target} \[{re.escape(ordinary_in)} (?:->|>>) {re.escape(ordinary_out)}\]$"
            require(len(rows) == 2 and all(re.search(normal, row) for row in rows),
                    "ordinary SOCKS traffic left its generated route")


def run():
    require(Path("/.dockerenv").is_file() and {n for _, n in socket.if_nameindex()} == {"lo"}
            and not UCI.exists() and not CONFIG.exists(), "requires fresh offline fixture container")
    lab = SimpleNamespace(**runpy.run_path("/lab/test-xray-client-route.py"))
    identity = str(uuid.uuid4())
    passwords = {lane.listener[1]: uuid.uuid4().hex for lane in lab.FIXED_LANES}
    synthetic_uci(lab, identity, make_test_ca())
    original_uci = UCI.read_bytes()
    with ExitStack() as stack:
        start_cursor(stack)
        origin = lab.LabOrigin()
        stack.callback(origin.server_close)
        threading.Thread(target=origin.serve_forever, daemon=True).start()
        stack.callback(origin.shutdown)
        upstream = serve_edge(lab, stack, identity, origin)
        baseline, _ = generate(lab, identity)
        original_bytes = CONFIG.read_bytes()
        verify_ordinary(lab, upstream, origin, "original")
        print("generator=stock stage=original xray_test=pass ordinary_object=pass")
        CONFIG.unlink()
        generated, vmess = generate(lab, identity)
        require(generated == baseline, "second native generation differs")
        try:
            private = deepcopy(baseline)
            overlay(lab, private, vmess, origin.server_port, passwords, quiet=True)
            check_config(lab, CONFIG)
            with ExitStack() as quiet_client:
                pid, _ = lab.start_xray(quiet_client, CONFIG, lab.LOOPBACK, lab.ORDINARY_PORT)
                lab.quiet_window(pid, upstream, origin, passwords, split=False)
                lab.existing_traffic_window(pid, upstream, origin, passwords, split=False)
            require(not any((WORK / path).exists() for path in ("access", "info")), "unexpected logs")
            overlay(lab, generated, vmess, origin.server_port, passwords)
            verify_enhanced(lab, upstream, origin, passwords, baseline["inbounds"][0]["tag"], vmess["tag"])
            print("stage=enhanced mode=ws+tls local_verified=5 ambiguous_rejected=5 "
                  "oracle_mismatches=0 mutations=rejected scope_denials=4 ordinary_routes_verified=8")
        finally:
            # Generate over the same runtime path while it contains the overlay.
            restored, _ = generate(lab, identity)
            require(restored == baseline and UCI.read_bytes() == original_uci, "regeneration drift")
            verify_ordinary(lab, upstream, origin, "regenerated")
            require(not origin.handler_failed.is_set(), "fixture origin failed")
            print("stage=regenerated json_equal=1 bytes_equal=%d restricted_listeners=0 ordinary_object=pass"
                  % (CONFIG.read_bytes() == original_bytes))


if __name__ == "__main__":
    run()
