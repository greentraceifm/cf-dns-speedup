"""Exercise per-inbound routing with the deployed Xray build in a loopback-only Linux container."""

import concurrent.futures
import contextlib
import hashlib
import http.client
import http.server
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import threading
import time
import uuid


XRAY = Path("/lab/xray")
XRAY_SHA = "e87bce586acdb9136aa5b1f1d9c8db9f1ea1d145b6d86368c7f6f662f9f6a66d"
CHUNK = bytes(range(256)) * 256
OBJECT = CHUNK * 320
OBJECT_SHA = hashlib.sha256(OBJECT).hexdigest()
UPSTREAM_PORT = 24443
NORMAL, CANDIDATE = "127.0.0.2", "127.0.0.3"


class LabOrigin(http.server.ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Origin)
        self.arrivals = []
        self.arrival_lock = threading.Lock()
        self.body_gates = {}

    def received(self, request):
        with self.arrival_lock:
            return [peer for rid, peer in self.arrivals if rid == request]


class Origin(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/20MiB":
            self.send_error(404)
            return
        request = self.headers["X-Lab-Request"]
        with self.server.arrival_lock:
            self.server.arrivals.append((request, self.client_address[0]))
        self.send_response(200)
        self.send_header("Content-Length", str(len(OBJECT)))
        self.send_header("X-Lab-Origin-Peer", self.client_address[0])
        self.send_header("X-Lab-Request", request)
        self.end_headers()
        self.wfile.write(CHUNK)
        gate = self.server.body_gates.get(request)
        if gate is not None and not gate.wait(timeout=30):
            return
        self.wfile.write(memoryview(OBJECT)[len(CHUNK):])

    def log_message(self, *_):
        pass


def start_xray(stack, directory, name, config, ip, port):
    path = directory / f"{name}.json"
    path.write_text(json.dumps(config))
    proc = subprocess.Popen([XRAY, "run", "-c", path], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)

    def stop():
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=5)

    stack.callback(stop)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline and proc.poll() is None:
        try:
            with socket.create_connection((ip, port), timeout=0.25):
                return stop
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"{name} listener failed")


def read_exact(stream, length):
    value = stream.read(length)
    if len(value) != length:
        raise ConnectionError("early end of stream")
    return value


def download(port, origin_port, expected_peer, request, first_block=None):
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock, sock.makefile("rb") as stream:
        sock.sendall(b"\x05\x01\x00")
        if read_exact(stream, 2) != b"\x05\x00":
            raise ConnectionError("SOCKS negotiation failed")
        sock.sendall(b"\x05\x01\x00\x01" + socket.inet_aton("127.0.0.1") + struct.pack("!H", origin_port))
        prefix = read_exact(stream, 4)
        if prefix[:3] != b"\x05\x00\x00":
            raise ConnectionError("SOCKS connect failed")
        address_size = {1: 4, 4: 16}.get(prefix[3])
        if address_size is None:
            if prefix[3] != 3:
                raise AssertionError("unexpected SOCKS address type")
            address_size = read_exact(stream, 1)[0]
        read_exact(stream, address_size + 2)
        sock.sendall(f"GET /20MiB HTTP/1.0\r\nHost: localhost\r\nX-Lab-Request: {request}\r\n\r\n".encode())
        status = stream.readline()
        if not status:
            raise ConnectionError("upstream closed")
        if status.split()[:2] != [b"HTTP/1.0", b"200"]:
            raise AssertionError("unexpected HTTP response")
        headers = http.client.parse_headers(stream)
        if (headers["X-Lab-Origin-Peer"] != expected_peer or headers["X-Lab-Request"] != request
                or headers["Content-Length"] != str(len(OBJECT))):
            raise AssertionError("wrong upstream, request or declared length")
        digest = hashlib.sha256(read_exact(stream, len(CHUNK)))
        if first_block:
            sock.settimeout(35)
            first_block()
        received = len(CHUNK)
        while received < len(OBJECT):
            part = read_exact(stream, min(len(CHUNK), len(OBJECT) - received))
            received += len(part)
            digest.update(part)
        if stream.read(1) or digest.hexdigest() != OBJECT_SHA:
            raise AssertionError("wrong body length or digest")


def run():
    if os.getuid() == 0 or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise RuntimeError("run unprivileged with Docker --network none")
    with XRAY.open("rb") as binary:
        if hashlib.file_digest(binary, "sha256").hexdigest() != XRAY_SHA:
            raise RuntimeError("binary differs from the VM36 build under review")
    with tempfile.TemporaryDirectory() as work, contextlib.ExitStack() as stack:
        d = Path(work)
        cert, key = d / "cert.pem", d / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=cfip.test", "-addext", "subjectAltName=DNS:cfip.test",
                        "-keyout", key, "-out", cert], check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        identity = str(uuid.uuid4())
        origin = LabOrigin()
        stack.callback(origin.server_close)
        threading.Thread(target=origin.serve_forever, daemon=True).start()
        stack.callback(origin.shutdown)
        origin_port = origin.server_port
        outbounds = []
        for name, ip in (("normal", NORMAL), ("candidate", CANDIDATE)):
            server = {
                "inbounds": [{"listen": ip, "port": UPSTREAM_PORT, "protocol": "vmess",
                              "settings": {"clients": [{"id": identity}]},
                              "streamSettings": {"network": "raw", "security": "tls", "tlsSettings": {
                                  "certificates": [{"certificateFile": str(cert), "keyFile": str(key)}]}}}],
                "outbounds": [{"protocol": "freedom", "sendThrough": ip, "settings": {
                    "finalRules": [{"action": "allow", "network": "tcp", "ip": ["127.0.0.1/32"],
                                    "port": origin_port}, {"action": "block"}]}}],
            }
            stop = start_xray(stack, d, name, server, ip, UPSTREAM_PORT)
            if name == "candidate":
                stop_candidate = stop
                candidate_config = server
            outbounds.append({"tag": name, "protocol": "vmess",
                              "settings": {"address": ip, "port": UPSTREAM_PORT, "id": identity},
                              "streamSettings": {"network": "raw", "security": "tls",
                                                 "tlsSettings": {"serverName": "cfip.test",
                                                                 "disableSystemRoot": True,
                                                                 "certificates": [{"usage": "verify",
                                                                                   "certificateFile": str(cert)}]}}})
        ports = [21070, 29080]
        client = {
            "inbounds": [{"listen": "127.0.0.1", "port": port, "protocol": "socks", "tag": tag}
                         for port, tag in zip(ports, ("ordinary", "lab-only"))],
            "outbounds": outbounds,
            "routing": {"rules": [{"type": "field", "inboundTag": ["lab-only"], "outboundTag": "candidate"}]},
        }
        start_xray(stack, d, "client", client, "127.0.0.1", ports[0])
        requests = [uuid.uuid4().hex for _ in ports]
        release = threading.Event()
        for request in requests:
            origin.body_gates[request] = release
        # The origin withholds both tails until both clients have read a body block.
        overlap = threading.Barrier(2, action=release.set, timeout=8)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            downloads = [pool.submit(download, port, origin_port, peer, request, overlap.wait)
                         for port, peer, request in zip(ports, (NORMAL, CANDIDATE), requests)]
            for future in downloads:
                future.result()
        for request, peer in zip(requests, (NORMAL, CANDIDATE)):
            if origin.received(request) != [peer]:
                raise AssertionError("unexpected origin arrivals during paired download")

        ongoing, outage, recovered = (uuid.uuid4().hex for _ in range(3))
        started, finish = threading.Event(), threading.Event()
        origin.body_gates[ongoing] = finish
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            ordinary = pool.submit(download, ports[0], origin_port, NORMAL, ongoing, started.set)
            try:
                if not started.wait(timeout=8):
                    raise AssertionError("ordinary download did not start before outage")
                stop_candidate()
                try:
                    download(ports[1], origin_port, CANDIDATE, outage)
                except (ConnectionError, TimeoutError):
                    pass
                else:
                    raise AssertionError("candidate request unexpectedly succeeded")
            finally:
                finish.set()
            ordinary.result()
        start_xray(stack, d, "candidate-recovered", candidate_config, CANDIDATE, UPSTREAM_PORT)
        download(ports[1], origin_port, CANDIDATE, recovered)
        if origin.received(outage) or origin.received(ongoing) != [NORMAL] or origin.received(recovered) != [CANDIDATE]:
            raise AssertionError("unexpected origin arrivals during outage or recovery")
        print("lab_routing=pass concurrent_full_downloads=2 candidate_outage_isolated=1 "
              "ordinary_across_outage_bytes=20971520 candidate_recovered_bytes=20971520 production_samples=0")


if __name__ == "__main__":
    run()
