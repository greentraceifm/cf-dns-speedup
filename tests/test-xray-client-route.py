"""Offline IPv4/TCP evidence contract for the pinned native Xray fixture.

One SOCKS CONNECT and one HTTP GET per fresh nonce. The logical SOCKS name is
<nonce>.route.test. Both VMess servers deliver only to the same loopback origin.
Hold after the first block. Join the caller's socket and nonce to native access,
the SOCKS session, and (lab route only) that session's established Freedom dial.
Independently join the PROXY v1 source on the HTTP stream to both owners' live
TCP tuples. Require unique evidence and HTTP 200, exact length, EOF and digest.
The local check identifies the immediate TCP peer for raw+TLS or WS+TLS.
The independent receipt requires address preservation, a trusted upstream and
origin, one process generation, no mux, and simultaneous live sockets. Missing
or conflicting evidence raises EvidenceError. An attempted dial never qualifies.
Raw observations stay inside the temporary container. Stdout is aggregate only.

The fixed-target experiment uses the same SOCKS destination and identical GET
bytes on every lane. fixed_peer_evidence() is its local-only verifier. A nonce
in the origin's response is used solely for the offline cross-check.
"""

import concurrent.futures
import contextlib
from dataclasses import dataclass, replace
import hashlib
import http.client
import http.server
import json
import os
from pathlib import Path
import re
import socket
import ssl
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
ORDINARY_PORT, TEST_PORT = 21070, 29080
LOOPBACK = "127.0.0.1"
WS_HOST, WS_PATH = "upgrade.route.test", "/fixture/transport"
FIXED_HOST = "object.route.test"


class EvidenceError(AssertionError):
    pass


class MissingSessionDial(EvidenceError):
    pass


def only(items, description):
    if len(items) != 1:
        raise EvidenceError(f"missing or ambiguous {description}")
    return items[0]


@dataclass(frozen=True)
class Arrival:
    upstream_source: tuple
    origin_source: tuple


class LabOrigin(http.server.ThreadingHTTPServer):
    def __init__(self, port=0, upstream_ip=LOOPBACK):
        super().__init__((LOOPBACK, port), Origin)
        self.upstream_ip = upstream_ip
        self.arrivals = []
        self.arrival_lock = threading.Lock()
        self.body_gates = {}
        self.fixed_gate = None
        self.midpoint = None
        self.tls_context = None
        self.tls_outcomes = []
        self.allow_pair_head = False
        self.pair_checkpoint = None
        self.curl_expected = False
        self.handler_failed = threading.Event()

    def received(self, request):
        with self.arrival_lock:
            return [arrival for rid, arrival in self.arrivals if rid == request]

    def handle_error(self, request, client_address):
        self.handler_failed.set()


class Origin(http.server.BaseHTTPRequestHandler):
    def setup(self):
        # Do not read any of the inner ClientHello into the PROXY header buffer.
        if getattr(self.server, "tls_context", None):
            self.rbufsize = 0
        super().setup()

    def handle(self):
        # Freedom writes its inbound TCP source, then its origin destination.
        # This is read before HTTP on the very same accepted stream.
        header = self.rfile.readline(108)
        source = re.escape(self.server.upstream_ip.encode("ascii"))
        match = re.fullmatch(rb"PROXY TCP4 " + source + rb" 127\.0\.0\.1 (\d{1,5}) (\d{1,5})\r\n", header)
        if not match or int(match[2]) != self.server.server_port or not 0 < int(match[1]) <= 65535:
            return
        self.upstream_source = (self.server.upstream_ip, int(match[1]))
        context = getattr(self.server, "tls_context", None)
        if context:
            self.rfile.close()
            self.wfile.close()
            with context.wrap_socket(self.connection, server_side=True) as tls:
                self.connection = tls
                self.rfile = tls.makefile("rb")
                self.wfile = tls.makefile("wb", buffering=0)
                super().handle()
                with self.server.arrival_lock:
                    self.server.tls_outcomes.append((self.upstream_source, len(self.raw_requestline)))
            return
        super().handle()

    def checkpoint(self, stage):
        if self.server.pair_checkpoint:
            self.server.pair_checkpoint(self.pair_id, self.upstream_source, self.client_address, stage)

    def do_HEAD(self):
        if self.path == "/finish" and getattr(self, "body_sent", False):
            if (self.headers.get_all("Host") != [FIXED_HOST] or self.request_version != "HTTP/1.1"
                    or self.headers.get_all("Connection") != ["close"]
                    or self.headers.get_all("X-Lab-Request") != [self.pair_id]):
                self.send_error(400)
                return
            self.checkpoint("finish")
            self.close_connection = True
            self.send_response(200)
            self.send_header("Connection", "close")
            self.send_header("X-Lab-Request", self.pair_id)
            self.end_headers()
            return
        # Only the disconnected, address-preserving peer is allowed to issue
        # a pre-body receipt. A second HEAD must not reuse this connection.
        if (not self.server.allow_pair_head or not isinstance(self.connection, ssl.SSLSocket)
                or self.path != "/20MiB" or self.headers.get_all("Host") != [FIXED_HOST]
                or self.request_version != "HTTP/1.1" or hasattr(self, "pair_id")):
            self.send_error(400)
            return
        self.pair_id = uuid.uuid4().hex
        self.checkpoint("head")
        self.close_connection = False
        self.send_response(200)
        self.send_header("Connection", "keep-alive")
        self.send_header("Content-Length", str(len(OBJECT)))
        self.send_header("X-Lab-Request", self.pair_id)
        self.send_header("X-Lab-Source", "%s:%d" % self.upstream_source)
        self.end_headers()

    def do_GET(self):
        held = hasattr(self, "pair_id") and self.request_version == "HTTP/1.1"
        if held:
            if (hasattr(self, "body_sent") or self.headers.get_all("Host") != [FIXED_HOST]
                    or self.headers.get_all("X-Lab-Request") or self.headers.get_all("Connection") != ["keep-alive"]):
                self.send_error(400)
                return
            self.close_connection = False
            self.connection.settimeout(12)
        if self.server.curl_expected and (self.request_version != "HTTP/1.1" or
                                          self.headers.get_all("Accept-Encoding") != ["identity"]):
            self.send_error(400)
            return
        if self.path != "/20MiB":
            self.send_error(404)
            return
        request = self.headers["X-Lab-Request"]
        fixed = request is None and self.headers["Host"] == FIXED_HOST
        if fixed:
            request = self.pair_id if hasattr(self, "pair_id") else uuid.uuid4().hex
        if not re.fullmatch("[a-f0-9]{32}", request or ""):
            self.send_error(400)
            return
        with self.server.arrival_lock:
            self.server.arrivals.append((request, Arrival(self.upstream_source, self.client_address)))
        self.send_response(200)
        self.send_header("Content-Length", str(len(OBJECT)))
        self.send_header("X-Lab-Origin-Peer", self.client_address[0])
        if held:
            self.send_header("Connection", "keep-alive")
        self.send_header("X-Lab-Request", request)
        self.end_headers()
        self.wfile.write(CHUNK)
        if held and self.rfile.peek(1)[:1] != b"H":
            # The client starts its pipelined HEAD only after both first-block
            # snapshots. Leave the line buffered for the normal HTTP parser.
            raise EvidenceError("missing held first-block release")
        if held:
            self.checkpoint("block")
        gate = self.server.fixed_gate if fixed else self.server.body_gates.get(request)
        if gate is not None and not gate.wait(timeout=30):
            return
        offset = len(CHUNK)
        if fixed and self.server.midpoint is not None:
            middle, finish = self.server.midpoint
            self.wfile.write(memoryview(OBJECT)[offset:len(OBJECT)//2])
            middle.wait()
            if not finish.wait(timeout=25):
                return
            offset = len(OBJECT)//2
        self.wfile.write(memoryview(OBJECT)[offset:])
        if held:
            self.body_sent = True

    def log_message(self, *_):
        pass


def start_xray(stack, path, ip, port):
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
                return proc.pid, stop
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("fixture listener failed")


def read_exact(stream, length):
    value = stream.read(length)
    if len(value) != length:
        raise ConnectionError("early end of stream")
    return value


def owned_tcp(pid, state="01"):
    return set(owned_ipv4(pid, "tcp", state))


def owned_ipv4(pid, protocol, state):
    if protocol not in {"tcp", "udp"}:
        raise EvidenceError("unexpected socket table")
    inodes = set()
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            target = os.readlink(fd)
        except FileNotFoundError:
            continue
        if target.startswith("socket:["):
            inodes.add(target[8:-1])

    def endpoint(raw):
        address, port = raw.split(":")
        return socket.inet_ntoa(bytes.fromhex(address)[::-1]), int(port, 16)

    flows = {}
    for line in Path("/proc/net", protocol).read_text().splitlines()[1:]:
        row = line.split()
        if row[3] == state and row[9] in inodes:
            conn = endpoint(row[1]), endpoint(row[2])
            if conn in flows:
                raise EvidenceError("ambiguous owned IPv4 socket")
            flows[conn] = row[9]
    return flows


def held_sockets(pid):
    """Keep inode identity so reusing a tuple cannot preserve an old flow."""
    inodes = set()
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        target = os.readlink(fd)
        if target.startswith("socket:["):
            inodes.add(target[8:-1])
    flows = set()
    for table in ("tcp", "tcp6"):
        for line in Path("/proc/net", table).read_text().splitlines()[1:]:
            row = line.split()
            if row[9] not in inodes or row[3] == "0A":
                continue
            if table != "tcp" or row[3] != "01":
                raise EvidenceError("additional or unresolved TCP flow")
            endpoints = []
            for raw in row[1:3]:
                host, port = raw.split(":")
                endpoints.append((socket.inet_ntoa(bytes.fromhex(host)[::-1]), int(port, 16)))
            flows.add((row[9], *endpoints))
    return frozenset(flows)


@dataclass(frozen=True)
class TcpStamp:
    generation: tuple
    active: int
    passive: int


@dataclass(frozen=True)
class QuietFrame:
    stamp: TcpStamp
    flows: frozenset


def tcp_stamp(pid):
    # All three fixture hops share one disconnected Linux network namespace.
    stat = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[-1].split()
    rows = [row.split()[1:] for row in Path("/proc/net/snmp").read_text().splitlines()
            if row.startswith("Tcp:")]
    if len(rows) != 2 or len(rows[0]) != len(rows[1]) or len(stat) < 20 or stat[0] == "Z":
        raise EvidenceError("missing TCP counters or process generation")
    counts = []
    for name in ("ActiveOpens", "PassiveOpens"):
        if rows[0].count(name) != 1 or not rows[1][rows[0].index(name)].isdecimal():
            raise EvidenceError("invalid TCP open counter")
        counts.append(int(rows[1][rows[0].index(name)]))
    return TcpStamp((pid, int(stat[19])), *counts)


def quiet_frame(pid, *, baseline=False):
    before = tcp_stamp(pid)
    # A previous fixture may close an fd between iterdir and readlink.
    # Discard the entire partial frame; never reset the original TCP stamp.
    for attempt in range(3):
        try:
            flows = held_sockets(pid)
            break
        except FileNotFoundError:
            if not baseline or attempt == 2 or tcp_stamp(pid) != before:
                raise EvidenceError("unstable descriptor snapshot") from None
            time.sleep(0.02)
    if tcp_stamp(pid) != before:
        raise EvidenceError("unstable TCP snapshot")
    return QuietFrame(before, flows)


def quiet_listener(lane):
    return (LOOPBACK, ORDINARY_PORT) if lane is None else lane.listener


def quiet_peer(lane, ingress, edge, baseline, first, second, finished):
    """Pure, lab-only verifier. Reject churn through the end of the body."""
    caller, listener = ingress
    if listener != quiet_listener(lane) or caller[0] != LOOPBACK:
        raise EvidenceError("unexpected SOCKS caller")
    if not baseline.flows <= first.flows or any(local in {item.listener for item in FIXED_LANES}
                                                for _, local, _ in baseline.flows):
        raise EvidenceError("baseline changed or restricted lane in use")
    # Compare all inodes and endpoints before projecting to the dial tuple.
    if first.flows != second.flows:
        raise EvidenceError("held socket identity changed")
    added = first.flows - baseline.flows
    if len(added) != 2 or len({inode for inode, _, _ in first.flows}) != len(first.flows):
        raise EvidenceError("busy or missing SOCKS ingress")
    inbound = only([flow for flow in added if flow[1:] == (listener, caller)], "new ingress")
    dial, = added - {inbound}
    if dial[2] != edge:
        raise EvidenceError("wrong actual peer")
    # Caller -> SOCKS, client -> WSS edge, edge -> origin. Every hop has
    # both endpoints on loopback. This budget is specific to the fixture.
    start = baseline.stamp
    expected = TcpStamp(start.generation, start.active + 3, start.passive + 3)
    if not first.stamp == second.stamp == finished == expected:
        raise EvidenceError("unexpected TCP opens or process change")
    return dial[1:]


def short_ordinary_connection():
    # Complete SOCKS negotiation and close without a CONNECT or a new download.
    with socket.create_connection((LOOPBACK, ORDINARY_PORT), timeout=5) as sock, sock.makefile("rb") as stream:
        if socks_auth(sock, stream, None) != b"\x05\x00":
            raise AssertionError("short ordinary handshake failed")
        sock.shutdown(socket.SHUT_WR)
        if stream.read(1):
            raise AssertionError("unexpected short ordinary response")


def held_transfer(pid, upstream_pid, origin, passwords, lane, edge, *, existing, scenario):
    """Capture the two frames while each download is held after its first block."""
    port = quiet_listener(lane)[1]
    ports = [port, ORDINARY_PORT] if scenario == "overlap" else [port]
    gate = origin.fixed_gate = threading.Event()
    old_ready = threading.Event()
    ready = threading.Barrier(len(ports) + 1, timeout=15)
    ingress = {}

    def hold(key, endpoints):
        ingress[key] = endpoints
        ready.wait()

    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        try:
            if existing:
                old = pool.submit(download, ORDINARY_PORT, origin.server_port, None, None, lambda _: old_ready.set())
                if not old_ready.wait(8):
                    raise AssertionError("existing transfer did not start")
            baseline = quiet_frame(pid, baseline=True)
            if len(baseline.flows) != (2 if existing else 0):
                raise EvidenceError("unexpected ordinary baseline")
            # Two ordinary callers share the same listener, never the same request key.
            tasks = [pool.submit(download, p, origin.server_port, None, None,
                                 lambda endpoints, key=i: hold(key, endpoints), passwords.get(p))
                     for i, p in enumerate(ports)]
            ready.wait()
            first = quiet_frame(pid)
            upstream = owned_tcp(upstream_pid)
            if scenario == "short":
                short_ordinary_connection()
            second = quiet_frame(pid)
            if existing and old.done():
                raise AssertionError("ordinary download ended during hold")
        finally:
            gate.set()
            origin.fixed_gate = None
        receipts = [task.result() for task in tasks]
        if existing:
            previous = only(origin.received(old.result()), "ordinary baseline receipt")
            if previous.origin_source[0] != NORMAL or not any(
                    flow[1:] == (previous.upstream_source, (NORMAL, UPSTREAM_PORT)) for flow in baseline.flows):
                raise AssertionError("ordinary baseline dial mismatch")
        finished = tcp_stamp(pid)

    arrival = only(origin.received(receipts[0]), "quiet oracle")
    if arrival.origin_source[0] != edge[0]:
        raise AssertionError("wrong origin source")
    args = (lane, ingress[0], edge, baseline, first, second, finished)
    if scenario == "overlap":
        if len(first.flows - baseline.flows) != 4 or ingress[0] == ingress[1]:
            raise AssertionError("ordinary overlap absent")
        must_reject(quiet_peer, *args)
        return
    if scenario == "short":
        extra = replace(first.stamp, active=first.stamp.active + 1, passive=first.stamp.passive + 1)
        if first.flows != second.flows or second.stamp != extra or finished != extra:
            raise AssertionError("short connection was not confined between frames")
        must_reject(quiet_peer, *args)
        # Removing only the extra open must turn the same two frames into
        # valid evidence. The real window above remains rejected.
        args = (*args[:5], replace(second, stamp=first.stamp), first.stamp)
    dial = quiet_peer(*args)
    if (edge, dial[0]) not in upstream or (arrival.upstream_source, edge) != dial:
        raise AssertionError("dial did not match upstream receipt")
    if scenario == "short":
        return
    if existing:
        must_reject(quiet_peer, *args[:3], replace(baseline, flows=frozenset()), *args[4:])
        # Replace one inode at a time with the same endpoints. Cover the
        # pre-existing sockets and both new sockets independently.
        for flow in second.flows:
            changed = second.flows - {flow} | {("stale", *flow[1:])}
            must_reject(quiet_peer, *args[:5], replace(second, flows=changed), finished)
        must_reject(quiet_peer, *args[:-1], replace(finished, active=finished.active + 1))
        must_reject(quiet_peer, *args[:-1], replace(finished, generation=(pid, -1)))
    else:
        other = (NORMAL if edge[0] == CANDIDATE else CANDIDATE, UPSTREAM_PORT)
        other_lane = next(item for item in FIXED_LANES if item != lane)
        must_reject(quiet_peer, lane, ingress[0], other, *args[3:])
        must_reject(quiet_peer, other_lane, *args[1:])


def ordinary_window(pid, upstream_pid, origin):
    """Stock SOCKS only. No extra listener, dialer, access or info records."""
    for existing, scenario in ((False, "stable"), (True, "stable"), (True, "overlap"), (True, "short")):
        held_transfer(pid, upstream_pid, origin, {}, None, (NORMAL, UPSTREAM_PORT),
                      existing=existing, scenario=scenario)


def existing_traffic_window(pid, upstream_pid, origin, passwords, *, split):
    """Retain an ordinary same-edge socket pair throughout each held transfer."""
    for scenario in ("stable", "overlap", "short"):
        held_transfer(pid, upstream_pid, origin, passwords, FIXED_LANES[0], (NORMAL, UPSTREAM_PORT),
                      existing=True, scenario=scenario)
    if split:
        held_transfer(pid, upstream_pid, origin, passwords, FIXED_LANES[1], (CANDIDATE, UPSTREAM_PORT),
                      existing=True, scenario="stable")
    print(f"LAB_OK existing_traffic same_edge=1 verified={1 + int(split)} overlapping_rejected=1 "
          "stale_inode_rejected=1 new_inode_rejected=2 short_between_frames_rejected=1")


def quiet_window(pid, upstream_pid, origin, passwords, *, split):
    """No Xray logs. Cross-check two held samples with an independent origin."""
    for index, lane in enumerate(FIXED_LANES):
        edge = (CANDIDATE if split and index else NORMAL, UPSTREAM_PORT)
        for scenario in ("stable", "overlap"):
            held_transfer(pid, upstream_pid, origin, passwords, lane, edge, existing=False, scenario=scenario)
    print("LAB_OK quiet_window no_access_info=1 verified=2 busy_rejected=2 wrong_claims_rejected=4")


def socks_auth(sock, stream, password):
    method = b"\x02" if password is not None else b"\x00"
    sock.sendall(b"\x05\x01" + method)
    selected = read_exact(stream, 2)
    if selected != b"\x05" + method or password is None:
        return selected
    value = password.encode("ascii")
    sock.sendall(b"\x01\x03lab" + bytes([len(value)]) + value)
    return read_exact(stream, 2)


def check_test_auth(port=TEST_PORT, wrong_password="wrong"):
    for password, expected in ((None, b"\x05\xff"), (wrong_password, b"\x01\xff")):
        with socket.create_connection((LOOPBACK, port), timeout=5) as sock, sock.makefile("rb") as stream:
            if socks_auth(sock, stream, password) != expected:
                raise AssertionError("test ingress failed to reject unauthorized client")


def download(port, origin_port, expected_peer, request, first_block=None, password=None, on_connect=None,
             tls_context=None, before_get=None, curl_cert=None, mid_body=None, observe_caller=None,
             redirected=False, time_left=None, pair_head=None, before_close=None):
    if before_close and (not pair_head or not first_block):
        raise EvidenceError("live completion requires a witnessed lab pair")
    if pair_head and (not tls_context or not before_get or request is not None or curl_cert or redirected):
        raise EvidenceError("missing fixed TLS preflight")
    if redirected and (port != origin_port or expected_peer != LOOPBACK or request is not None
                       or password is not None or on_connect or observe_caller or curl_cert or not tls_context
                       or not before_get or not first_block or not mid_body):
        raise EvidenceError("redirect is limited to the fixed loopback TLS fixture")
    if observe_caller and (curl_cert or not tls_context or not before_get):
        raise EvidenceError("caller observations require both native socket checkpoints")
    if curl_cert:
        if not tls_context or request is not None or not before_get or not first_block or mid_body:
            raise EvidenceError("libcurl requires fixed HTTPS and both checkpoints")
        return curl_download(port, origin_port, password, curl_cert, before_get, first_block)
    with contextlib.ExitStack() as stack:
        sock = stack.enter_context(socket.create_connection((LOOPBACK, port),
                                   timeout=min(10, time_left()) if time_left else 10))
        stream = stack.enter_context(sock.makefile("rb"))
        if not redirected:
            expected_auth = b"\x01\x00" if password is not None else b"\x05\x00"
            if socks_auth(sock, stream, password) != expected_auth:
                raise ConnectionError("SOCKS negotiation failed")
            if on_connect:
                on_connect(sock.getsockname())
            if observe_caller:
                observe_caller(sock)
            name = (FIXED_HOST if request is None else f"{request}.route.test").encode("ascii")
            sock.sendall(b"\x05\x01\x00\x03" + bytes([len(name)]) + name + struct.pack("!H", origin_port))
            prefix = read_exact(stream, 4)
            if prefix[:3] != b"\x05\x00\x00":
                raise ConnectionError("SOCKS connect failed")
            address_size = {1: 4, 4: 16}.get(prefix[3])
            if address_size is None:
                if prefix[3] != 3:
                    raise AssertionError("unexpected SOCKS address type")
                address_size = read_exact(stream, 1)[0]
            read_exact(stream, address_size + 2)
        if tls_context:
            stream.close()
            sock = stack.enter_context(tls_context.wrap_socket(sock, server_hostname=FIXED_HOST))
            stream = stack.enter_context(sock.makefile("rb"))
            if observe_caller:
                observe_caller(sock)
            if pair_head:
                sock.sendall(f"HEAD /20MiB HTTP/1.1\r\nHost: {FIXED_HOST}\r\n\r\n".encode("ascii"))
                if stream.readline(256) != b"HTTP/1.0 200 OK\r\n":
                    raise EvidenceError("missing lab preflight")
                response = http.client.parse_headers(stream)
                if (response.get_all("Connection") != ["keep-alive"]
                        or response.get_all("Content-Length") != [str(len(OBJECT))]):
                    raise EvidenceError("invalid lab preflight")
                pair_head((sock.getsockname(), sock.getpeername()), response)
            if not before_get((sock.getsockname(), sock.getpeername())):
                return None
        if time_left:
            sock.settimeout(time_left())
        fields = f"Host: {FIXED_HOST}" if request is None else f"Host: localhost\r\nX-Lab-Request: {request}"
        version = "1.1" if before_close else "1.0"
        if before_close:
            fields += "\r\nConnection: keep-alive"
        sock.sendall(f"GET /20MiB HTTP/{version}\r\n{fields}\r\n\r\n".encode("ascii"))
        status = stream.readline()
        if not status:
            raise ConnectionError("upstream closed")
        if status.split()[:2] != [b"HTTP/1.0", b"200"]:
            raise AssertionError("unexpected HTTP response")
        headers = http.client.parse_headers(stream)
        if pair_head and headers.get_all("X-Lab-Request") != response.get_all("X-Lab-Request"):
            raise EvidenceError("preflight did not survive GET")
        if ((request is not None and (headers["X-Lab-Origin-Peer"] != expected_peer
                                      or headers["X-Lab-Request"] != request))
                or headers.get_all("Content-Length") != [str(len(OBJECT))] or "Transfer-Encoding" in headers):
            raise AssertionError("wrong upstream, request or declared length")
        digest = hashlib.sha256(read_exact(stream, len(CHUNK)))
        if first_block:
            sock.settimeout(time_left() if time_left else 35)
            first_block((sock.getsockname(), sock.getpeername()))
        if before_close:
            sock.sendall(b"HEAD /finish HTTP/1.1\r\n")
        received = len(CHUNK)
        while received < len(OBJECT):
            if time_left:
                sock.settimeout(time_left())
            part = read_exact(stream, min(len(CHUNK), len(OBJECT) - received))
            received += len(part)
            digest.update(part)
            if mid_body and received == len(OBJECT)//2:
                mid_body()
        if time_left:
            sock.settimeout(time_left())
        if before_close:
            # Only this controlled fixture holds the same TLS stream until the
            # observer has read the complete body's counters. No timed sleep.
            if (headers.get_all("Connection") != ["keep-alive"] or received != len(OBJECT)
                    or digest.hexdigest() != OBJECT_SHA):
                raise EvidenceError("invalid held body")
            before_close((sock.getsockname(), sock.getpeername()), int(status.split()[1]),
                         received, digest.hexdigest())
            rid = headers["X-Lab-Request"]
            sock.sendall((f"Host: {FIXED_HOST}\r\n"
                          f"X-Lab-Request: {rid}\r\nConnection: close\r\n\r\n").encode("ascii"))
            if stream.readline(256) != b"HTTP/1.0 200 OK\r\n":
                raise EvidenceError("unexpected trailing data or missing finish")
            final = http.client.parse_headers(stream)
            if final.get_all("Connection") != ["close"] or final.get_all("X-Lab-Request") != [rid]:
                raise EvidenceError("unconfirmed finish")
        if stream.read(1) or digest.hexdigest() != OBJECT_SHA:
            raise AssertionError("wrong body length or digest")
        return headers["X-Lab-Request"]


def curl_download(port, origin_port, password, cert, before_get, first_block):
    """Require the actual libcurl callback and an independently owned client socket."""
    args = ["/lab/curl/ld-linux-x86-64.so.2", "--library-path", "/lab/curl", "/lab/curl/client",
            str(port), str(origin_port), str(cert)]
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            proc.stdin.write((password or "").encode("ascii") + b"\n")
            proc.stdin.flush()
            stream = proc.stdout
            raw = stream.readline(8)
            if not re.fullmatch(rb"[1-9]\d{0,4}\n", raw):
                raise EvidenceError("missing libcurl pre-request event")
            connection = ((LOOPBACK, int(raw)), (LOOPBACK, port))
            if owned_tcp(proc.pid) != {connection}:
                raise EvidenceError("wrong libcurl socket owner")
            allowed = before_get(connection)
            proc.stdin.write(b"1" if allowed else b"0")
            proc.stdin.close()
            if not allowed:
                if stream.read(1) or proc.wait(timeout=5) != 42:  # CURLE_ABORTED_BY_CALLBACK
                    raise EvidenceError("libcurl failed to abort before HTTP")
                return None
            if stream.readline(256).split()[:2] != [b"HTTP/1.0", b"200"]:
                raise EvidenceError("unexpected libcurl HTTP status")
            headers = http.client.parse_headers(stream)
            if headers.get_all("Content-Length") != [str(len(OBJECT))]:
                raise EvidenceError("unexpected libcurl content length")
            digest = hashlib.sha256(read_exact(stream, len(CHUNK)))
            first_block(connection)
            for _ in range(len(OBJECT)//len(CHUNK)-1):
                digest.update(read_exact(stream, len(CHUNK)))
            if stream.read(1) or proc.wait(timeout=5) or digest.hexdigest() != OBJECT_SHA:
                raise EvidenceError("incorrect libcurl body or completion")
            return only(headers.get_all("X-Lab-Request", []), "libcurl origin receipt")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


@dataclass(frozen=True)
class Job:
    port: int
    peer: str
    nonce: str

    @classmethod
    def new(cls, port, peer):
        return cls(port, peer, uuid.uuid4().hex)


@dataclass(frozen=True)
class Trace:
    session: str
    dials: tuple


def read_trace(access, logs, job, caller, origin_port):
    target = f"tcp:{job.nonce}.route.test:{origin_port}"
    ingress, outbound = ("ordinary", "normal") if job.port == ORDINARY_PORT else ("lab-only", "candidate")
    # Depending on dispatch, Xray renders the tag separator as -> or >>.
    access_match = re.compile(rf"(?:^| )(?:tcp:)?{re.escape(caller[0])}:{caller[1]} accepted "
                              rf"{re.escape(target)} \[{ingress} (?:->|>>) {outbound}\](?: email: lab)?$")
    records = [line for line in access if f" accepted {target} " in line]
    if not access_match.search(only(records, "native ingress access record")):
        raise EvidenceError("wrong ingress socket or route")
    request_line = re.compile(r"\[(\d+)\] proxy/socks: TCP Connect request to " + re.escape(target) + "$")
    session = only([m[1] for line in logs if (m := request_line.search(line))], "SOCKS session")
    context = [line for line in logs if f"[{session}] " in line]
    only([line for line in context if "proxy/socks: TCP Connect request to " in line], "request in session")
    dials = []
    for line in context:
        if "proxy/freedom: connection opened to " in line:
            endpoints = re.search(r"local endpoint ([0-9.]+):(\d+), remote endpoint ([0-9.]+):(\d+)$", line)
            if not endpoints:
                raise EvidenceError("unrecognized established dial")
            dials.append(((endpoints[1], int(endpoints[2])), (endpoints[3], int(endpoints[4]))))
    return Trace(session, tuple(dials))


def verify_client(job, caller, trace, client):
    if ((LOOPBACK, job.port), caller) not in client:
        raise EvidenceError("missing live client ingress")
    if job.port == ORDINARY_PORT:
        if trace.dials:
            raise EvidenceError("ordinary request used the experimental dialer")
        return None
    if job.port != TEST_PORT:
        raise EvidenceError("unexpected SOCKS listener")
    if not trace.dials:
        raise MissingSessionDial("test session has no established Freedom dial")
    dial = only(trace.dials, "session dial")
    if dial[1] != (job.peer, UPSTREAM_PORT) or dial not in client:
        raise EvidenceError("wrong client TCP peer or owner")
    return dial


def verify_live(job, caller, trace, arrivals, client, servers, origin_port):
    observed = verify_client(job, caller, trace, client)
    arrival = only(arrivals, "origin receipt")
    # Select the upstream from the actual origin connection. Verify its origin
    # leg, and use the PROXY source to find its exact accepted VMess socket.
    server = servers.get(arrival.origin_source[0], set())
    if (arrival.origin_source, (LOOPBACK, origin_port)) not in server:
        raise EvidenceError("missing live upstream-to-origin connection")
    peer = only([local for local, remote in server if remote == arrival.upstream_source
                 and local[1] == UPSTREAM_PORT], "upstream accepted socket")
    dial = (arrival.upstream_source, peer)
    if peer != (job.peer, UPSTREAM_PORT) or dial not in client:
        raise EvidenceError("wrong established transport peer or owner")
    if observed is not None and observed != dial:
        raise EvidenceError("session dial differs from the origin stream")
    return dial


def must_reject(check, *args):
    try:
        check(*args)
    except EvidenceError:
        return
    raise AssertionError("invalid evidence was accepted")


@dataclass(frozen=True)
class FixedLane:
    listener: tuple
    inbound: str
    outbound: str
    dialer: str


@dataclass(frozen=True)
class DirectPeer:
    lane: FixedLane
    ingress: tuple
    session: str
    dial: tuple


FIXED_LANES = (FixedLane((LOOPBACK, TEST_PORT), "test-a", "vmess-a", "dial-a"),
               FixedLane((LOOPBACK, TEST_PORT + 1), "test-b", "vmess-b", "dial-b"))


def fixed_peer_evidence(lane, ingress, target, edge, access, info, established, claim=None):
    """Pure verifier. Return DirectPeer or raise EvidenceError (unknown).

    ingress is the caller-observed (source, listener). target and edge are
    (host, port) and (IPv4, port). established is the client PID's set of
    (local, remote) TCP tuples sampled while the request is held. access and
    info contain the complete native records for one bounded window in one
    configuration/process generation, starting with the lane idle. A claim,
    if supplied, must equal the evidence derived from those trusted inputs.
    """
    caller, listener = ingress
    if listener != lane.listener or only([remote for local, remote in established if local == listener],
                                         "live lane ingress") != caller:
        raise EvidenceError("wrong caller socket")
    dest = f"tcp:{target[0]}:{target[1]}"
    peer = f"tcp:{edge[0]}:{edge[1]}"
    records = [line for line in access if " accepted " in line and
               (f"[{lane.inbound} " in line or f" {lane.outbound}]" in line)]
    accepted = (rf"(?:^| )(?:tcp:)?{re.escape(caller[0])}:{caller[1]} accepted {re.escape(dest)} "
                rf"\[{re.escape(lane.inbound)} (?:->|>>) {re.escape(lane.outbound)}\](?: email: \S+)?$")
    if not re.search(accepted, only(records, "accepted request for lane")):
        raise EvidenceError("wrong access source, target or tags")

    events = [(m[1], m[2]) for line in info if (m := re.search(r"\[(\d+)\] (.+)$", line))]
    routes = [(sid, msg) for sid, msg in events if msg.startswith("app/dispatcher: ")
              and f"detour [{lane.outbound}]" in msg]
    session, dispatch = only(routes, "dispatcher session for outbound tag")
    if dispatch != f"app/dispatcher: taking detour [{lane.outbound}] for [{dest}]":
        raise EvidenceError("wrong dispatcher decision")
    redirects = [(sid, msg) for sid, msg in events if msg.startswith("transport/internet: redirecting request ")
                 and msg.endswith(" to " + lane.dialer)]
    if only(redirects, "use of dialer tag") != (session, f"transport/internet: redirecting request {peer} to {lane.dialer}"):
        raise EvidenceError("wrong session for tagged dialer")

    messages = [msg for sid, msg in events if sid == session]
    decisions = [msg for msg in messages if msg.startswith("app/dispatcher: ") and
                 ("detour [" in msg or "default route" in msg)]
    if only(decisions, "routing decision in session") != dispatch:
        raise EvidenceError("conflicting dispatch in session")
    for prefix, expected in (("proxy/socks: TCP Connect request to ", dest),
                             ("transport/internet/websocket: creating connection to ", peer),
                             ("transport/internet: redirecting request ", f"{peer} to {lane.dialer}")):
        selected = [msg for msg in messages if msg.startswith(prefix)]
        if only(selected, "session " + prefix.rstrip()) != prefix + expected:
            raise EvidenceError("conflicting session events")

    opened = "proxy/freedom: connection opened to "
    line = only([msg for msg in messages if msg.startswith(opened)], "established Freedom dial")
    match = re.fullmatch(re.escape(opened + peer) + r", local endpoint ([0-9.]+):(\d+), remote endpoint ([0-9.]+):(\d+)", line)
    if not match:
        raise EvidenceError("invalid Freedom socket record")
    dial = ((match[1], int(match[2])), (match[3], int(match[4])))
    if dial[1] != edge or dial not in established:
        raise EvidenceError("missing established edge socket")
    suffix = f", local endpoint {match[1]}:{match[2]}, remote endpoint {match[3]}:{match[4]}"
    only([sid for sid, msg in events if msg.startswith(opened) and msg.endswith(suffix)], "session owning dial")
    result = DirectPeer(lane, ingress, session, dial)
    if claim is not None and claim != result:
        raise EvidenceError("claim differs from native request evidence")
    return result


def verify_batch(pid, server_pids, directory, origin, jobs, password, transport, *, shared=False):
    release = threading.Event()
    callers = {}
    ready = threading.Barrier(len(jobs) + 1, timeout=10)
    for job in jobs:
        origin.body_gates[job.nonce] = release

    def first_block(job, connection):
        callers[job] = connection[0]
        ready.wait()

    with concurrent.futures.ThreadPoolExecutor(len(jobs)) as pool:
        downloads = [pool.submit(download, j.port, origin.server_port, j.peer, j.nonce,
                                 lambda caller, job=j: first_block(job, caller),
                                 password if j.port == TEST_PORT else None) for j in jobs]
        try:
            ready.wait()
            access = (directory / "access").read_text().splitlines()
            logs = (directory / "info").read_text().splitlines()
            client = owned_tcp(pid)
            servers = {ip: owned_tcp(p) for ip, p in server_pids.items()}
            traces, dials = {}, {}
            for j in jobs:
                traces[j] = read_trace(access, logs, j, callers[j], origin.server_port)
                marker = f"[{traces[j].session}] transport/internet/websocket: creating connection to "
                ws_targets = [line.partition(marker)[2] for line in logs if marker in line]
                expected = [f"tcp:{j.peer}:{UPSTREAM_PORT}"] if transport == "ws" else []
                if ws_targets != expected:
                    raise EvidenceError("wrong native transport for request")
                dials[j] = verify_live(j, callers[j], traces[j], origin.received(j.nonce),
                                       client, servers, origin.server_port)
            if len(set(dials.values())) != len(jobs) or len({t.session for t in traces.values()}) != len(jobs):
                raise EvidenceError("reused dial or session")
            if shared:
                a, b = [j for j in jobs if j.port == TEST_PORT]
                target = (NORMAL, UPSTREAM_PORT)
                if sum(peer == target for _, peer in client) < len(jobs):
                    raise AssertionError("shared endpoint load was absent")
                receipts = origin.received(a.nonce)
                rest = (client, servers, origin.server_port)
                # Both swapped sockets really exist and have the correct PID,
                # route and remote endpoint. Only the request association differs.
                for dials_in_session in ((), (dials[b],), (dials[a], dials[b]), (dials[a], dials[a])):
                    must_reject(verify_live, a, callers[a], replace(traces[a], dials=dials_in_session),
                                receipts, *rest)
                # A terminating intermediary's source also breaks the join.
                translated = replace(receipts[0], upstream_source=("127.0.0.4", receipts[0].upstream_source[1]))
                for bad_receipts in ([], receipts * 2, origin.received(b.nonce), [translated]):
                    must_reject(verify_live, a, callers[a], traces[a], bad_receipts, *rest)
                must_reject(verify_live, replace(a, peer=CANDIDATE), callers[a], traces[a], receipts, *rest)
                must_reject(read_trace, access, logs, a, callers[b], origin.server_port)
                must_reject(read_trace, access, logs + logs, a, callers[a], origin.server_port)
                must_reject(read_trace, access, logs, replace(a, port=ORDINARY_PORT), callers[a], origin.server_port)
                must_reject(verify_live, a, callers[a], traces[a], receipts, client - {dials[a]},
                            servers, origin.server_port)
        finally:
            release.set()
            for future in downloads:
                future.result()
    access = (directory / "access").read_text().splitlines()
    logs = (directory / "info").read_text().splitlines()
    for job in jobs:
        only(origin.received(job.nonce), "completed origin receipt")
        if read_trace(access, logs, job, callers[job], origin.server_port) != traces[job]:
            raise EvidenceError("session evidence changed before completion")


def assert_closed(port):
    try:
        with socket.create_connection((LOOPBACK, port), timeout=1):
            raise AssertionError("experimental listener survived restoration")
    except ConnectionRefusedError:
        pass


def fixed_window(pid, upstream_pid, directory, origin, passwords, ports, *, late_port=None, mutations=False,
                 split=False, observer=None, direct=False, tls_context=None, curl_cert=None, sibling=None):
    lanes = {lane.listener[1]: lane for lane in FIXED_LANES}
    if sibling is not None and (sibling == pid or not direct or not curl_cert or ports != [TEST_PORT, ORDINARY_PORT]):
        raise EvidenceError("invalid independent direct control")
    if any(local in {lane.listener for lane in FIXED_LANES} for local, _ in owned_tcp(pid)):
        raise AssertionError("fixed-target window started with a busy lane")
    paths = (directory / "access", directory / "info")
    starts = [path.stat() for path in paths]

    def read_window():
        rows = []
        for path, start in zip(paths, starts):
            with path.open("rb") as stream:
                current = os.fstat(stream.fileno())
                if (current.st_dev, current.st_ino) != (start.st_dev, start.st_ino) or current.st_size < start.st_size:
                    raise EvidenceError("log window interrupted")
                stream.seek(start.st_size)
                data = stream.read(current.st_size - start.st_size)
                if data and not data.endswith(b"\n"):
                    raise EvidenceError("partial log window")
                rows.append(data.decode().splitlines())
        return rows

    target = (FIXED_HOST, origin.server_port)
    edges = [(CANDIDATE if split and port == TEST_PORT + 1 else NORMAL, UPSTREAM_PORT) for port in ports]
    ingress = {}
    ready = threading.Barrier(len(ports) + 1, timeout=10)
    release = origin.fixed_gate = threading.Event()
    if observer:
        middle = threading.Barrier(len(ports)+1, timeout=12)
        finish = threading.Event()
        origin.midpoint = middle, finish
        generation = tcp_stamp(pid).generation
        profile = hashlib.sha256((directory / "client.json").read_bytes()).hexdigest()
        task = uuid.uuid4().hex

        def binding(index, proof):
            return observer.Binding(f"{task}:{index}", profile, proof.session, generation, proof.ingress, proof.dial)

    def first_block(index, connection):
        ingress[index] = connection
        ready.wait()

    handshake = threading.Barrier(len(ports)+1, timeout=10)
    decision = threading.Event()
    permit = False

    def before_get(index, connection):
        ingress[index] = connection
        handshake.wait()
        if not decision.wait(timeout=10):
            raise EvidenceError("no pre-request verdict")
        return permit

    def proofs(access, info, window_ports):
        results = {}
        for index, port in enumerate(ports):
            if port not in lanes:
                continue
            args = (lanes[port], ingress[index], target, edges[index], access, info, sockets)
            if direct:
                # The stock direct transport has no established Freedom record.
                # A dedicated child can still be checked against the server oracle.
                must_reject(fixed_peer_evidence, *args)
                if any("proxy/freedom: connection opened" in line or
                       "transport/internet: redirecting request" in line for line in info):
                    raise EvidenceError("direct control used instrumented dialer")
                if sibling is None and len(window_ports) != 1:
                    try:
                        observer.private_dial(ingress[index], edges[index], sockets)
                    except ValueError:
                        continue
                    raise EvidenceError("shared direct connection attributed")
                dial = observer.private_dial(ingress[index], edges[index], sockets)
                results[index] = DirectPeer(lanes[port], ingress[index], "private-child", dial)
            elif window_ports.count(port) > 1:
                must_reject(fixed_peer_evidence, *args)
            else:
                results[index] = fixed_peer_evidence(*args)
        return results

    origin.curl_expected = bool(curl_cert)
    with concurrent.futures.ThreadPoolExecutor(len(ports)) as pool:
        futures = [pool.submit(download, port, origin.server_port, None, None,
                               lambda connection, i=i: first_block(i, connection), passwords.get(port),
                               tls_context=tls_context, before_get=lambda conn, i=i: before_get(i, conn),
                               curl_cert=curl_cert)
                   for i, port in enumerate(ports)]
        try:
            if tls_context:
                handshake.wait()
                sockets = owned_tcp(pid)
                initial = proofs(*read_window(), ports)
                pre = {i: observer.observe(binding(i, p), tcp_stamp) for i, p in initial.items()}
                permit = len(initial) == 1 and 0 in initial
                if sibling is not None:
                    background = owned_tcp(sibling)
                    background_dial = observer.private_dial(ingress[1], edges[1], background)
                    if not permit or background & sockets or background_dial == initial[0].dial:
                        raise EvidenceError("direct children not independent")
                decision.set()
                if not permit:
                    if not direct or len(ports) != 2 or initial:
                        raise EvidenceError("unexpected pre-request rejection")
                    return 0, 1
            ready.wait()
            sockets = owned_tcp(pid)
            if sibling is not None and owned_tcp(sibling) != background:
                raise EvidenceError("background control changed")
            combined = sockets | background if sibling is not None else sockets
            oracle_sockets = owned_tcp(upstream_pid)
            for edge in set(edges):
                if sum(remote == edge for _, remote in combined) != edges.count(edge):
                    raise AssertionError("wrong simultaneous fixed-target dial count")
            access, info = read_window()
            live = proofs(access, info, ports)
            if tls_context and initial != live:
                raise EvidenceError("session changed after TLS handshake")
            if observer:
                first = {i: observer.observe(binding(i, p), tcp_stamp) for i, p in live.items()}
                release.set()
                middle.wait()
                short_ordinary_connection()
                if direct and live and owned_tcp(pid) != sockets:
                    raise EvidenceError("private child changed during transfer")
                second = {i: observer.observe(binding(i, p), tcp_stamp) for i, p in live.items()}
                if not all(second[i].opens > f.opens for i, f in first.items()):
                    raise EvidenceError("unrelated connection was not exercised")
            if mutations:
                a, b = live.values()
                args = (a.lane, a.ingress, target, (NORMAL, UPSTREAM_PORT), access, info, sockets)
                for wrong in (b, replace(a, session=b.session), replace(a, dial=b.dial),
                              replace(a, ingress=b.ingress), replace(a, lane=b.lane)):
                    must_reject(fixed_peer_evidence, *args, wrong)
                # Give A the real Freedom record from B while B still owns it.
                marker_a = f"[{a.session}] proxy/freedom: connection opened"
                marker_b = f"[{b.session}] proxy/freedom: connection opened"
                other_dial = only([row for row in info if marker_b in row], "other session dial")
                crossed = [other_dial.replace(marker_b, marker_a) if marker_a in row else row for row in info]
                must_reject(fixed_peer_evidence, *args[:5], crossed, sockets)
                must_reject(fixed_peer_evidence, a.lane, (b.ingress[0], a.ingress[1]), *args[2:])
                must_reject(fixed_peer_evidence, *args[:3], (CANDIDATE, UPSTREAM_PORT), *args[4:])
                must_reject(fixed_peer_evidence, *args[:4], [], info, sockets)
                must_reject(fixed_peer_evidence, *args[:4], access + access, info, sockets)
                for missing in ("proxy/socks: TCP Connect", "app/dispatcher: taking detour",
                                "transport/internet: redirecting request", "proxy/freedom: connection opened"):
                    reduced = [line for line in info if f"[{a.session}] {missing}" not in line]
                    must_reject(fixed_peer_evidence, *args[:5], reduced, sockets)
                for tag in (a.lane.outbound, a.lane.dialer):
                    changed = [line.replace(tag, "other-tag") if f"[{a.session}]" in line else line for line in info]
                    must_reject(fixed_peer_evidence, *args[:5], changed, sockets)
                must_reject(fixed_peer_evidence, *args[:6], sockets - {a.dial})
                must_reject(fixed_peer_evidence, *args[:6], sockets - {(a.ingress[1], a.ingress[0])})
        finally:
            decision.set()
            release.set()
            if observer:
                finish.set()
                origin.midpoint = None
            receipts = [future.result() for future in futures]
            if tls_context and not permit and any(r is not None for r in receipts):
                raise EvidenceError("refused request received HTTP data")
            origin.fixed_gate = None
            origin.curl_expected = False
    all_ports = list(ports)
    if late_port is not None:
        # This connection never appears in the live snapshot. Its later access
        # and dispatch must still invalidate the earlier result for this tag.
        download(late_port, origin.server_port, None, None, password=passwords[late_port])
        all_ports.append(late_port)
    final = proofs(*read_window(), all_ports)
    if final != {i: proof for i, proof in live.items() if ports[i] != late_port}:
        raise EvidenceError("fixed-target proof changed before window close")
    if observer:
        for i, proof in final.items():
            frames = ([pre[i]] if tls_context else []) + [first[i], second[i]]
            verdict = observer.verify(binding(i, live[i]), binding(i, proof), frames, edges[i],
                                      http=200, received=len(OBJECT), digest=OBJECT_SHA, expected=OBJECT_SHA)
            if verdict["status"] != "LAB_ONLY" or verdict["production_samples"] != 0 or verdict["global_quiet"]:
                raise EvidenceError("unexpected lab qualification")

    # Independent truth, consulted only after the local verdicts. The origin
    # mints the receipt in its response; all callers sent identical GET bytes.
    if len(set(receipts)) != len(ports):
        raise AssertionError("reused oracle receipt")
    oracle = []
    for receipt, edge in zip(receipts, edges):
        arrival = only(origin.received(receipt), "fixed-target oracle receipt")
        if arrival.origin_source[0] != edge[0]:
            raise AssertionError("wrong edge observed at origin")
        dial = (arrival.upstream_source, edge)
        if (edge, arrival.upstream_source) not in oracle_sockets or dial not in combined:
            raise AssertionError("oracle transport socket absent")
        if (arrival.origin_source, (LOOPBACK, origin.server_port)) not in oracle_sockets:
            raise AssertionError("oracle origin socket absent")
        oracle.append(dial)
    if len(set(oracle)) != len(ports) or any(proof.dial != oracle[i] for i, proof in live.items()):
        raise AssertionError("local attribution disagrees with independent receipt")
    if sibling is not None and oracle[1] != background_dial:
        raise EvidenceError("concurrent direct control disagrees with origin")
    return len(final), len(ports) - ports.count(ORDINARY_PORT) - len(final)


def verify_wss_listener(ip, cert):
    ctx = ssl.create_default_context(cafile=str(cert))
    ctx.set_alpn_protocols(["http/1.1"])
    # RFC 6455 handshake example key and response. The mismatched path must
    # fail on the same TLS listener, before any VMess request or origin access.
    for path, status in ((WS_PATH, 101), ("/wrong-path", 404)):
        with socket.create_connection((ip, UPSTREAM_PORT), timeout=5) as tcp:
            with ctx.wrap_socket(tcp, server_hostname="cfip.test") as tls:
                tls.sendall((f"GET {path} HTTP/1.1\r\nHost: {WS_HOST}\r\n"
                             "Connection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\n"
                             "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n").encode("ascii"))
                with http.client.HTTPResponse(tls) as response:
                    response.begin()
                    if tls.selected_alpn_protocol() != "http/1.1" or response.status != status:
                        raise AssertionError("unexpected TLS WebSocket handshake")
                    if status == 101 and response.getheader("Sec-WebSocket-Accept") != "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=":
                        raise AssertionError("wrong WebSocket handshake challenge response")


def restricted_pair(baseline, origin_port, secret, *, edge=NORMAL, mark=0):
    """Synthetic profile only. The original loopback fixture uses no socket mark."""
    ordinary = dict(baseline["inbounds"][0], sniffing=dict(
        enabled=True, destOverride=["http", "tls"], domainsExcluded=["excluded.invalid"]))
    main = baseline["outbounds"][0]
    stream = dict(main["streamSettings"], sockopt=dict(mark=mark, domainStrategy="UseIP"))
    reference = dict(
        log={"loglevel": "none", "access": "none", "error": "none"},
        env={"XRAY_LOCATION_ASSET": "/lab"}, version={"min": "26.11.9"},
        policy={"levels": {"0": {"connIdle": 60, "handshake": 8}}},
        inbounds=[ordinary], outbounds=[dict(main, streamSettings=stream)],
        routing={"domainStrategy": "AsIs", "rules": [
            {"ruleTag": "normal", "network": "tcp,udp", "outboundTag": main["tag"]}]})
    spec = dict(source=ORDINARY_PORT, port=TEST_PORT, ip=edge, host=FIXED_HOST, target_port=origin_port,
                account={"user": "lab", "pass": secret})
    program = Path("/lab/cfip-direct-v1.jq").read_text("ascii") + "\n.spec as $s | .base | cfip_child($s)"
    raw = subprocess.run(["/lab/curl/ld-linux-x86-64.so.2", "--library-path", "/lab/curl",
                          "/lab/curl/jq", "-ce", program], check=True, timeout=5, capture_output=True,
                         input=json.dumps(dict(spec=spec, base=reference)).encode())
    child = json.loads(raw.stdout)
    if (child["outbounds"][1] != dict(reference["outbounds"][0], tag="test-path")
            or child["inbounds"][0]["sniffing"] != ordinary["sniffing"]
            or any(reference[k] != child[k] for k in ("env", "version", "policy", "log"))):
        raise EvidenceError("native child changed the reference profile")
    return reference, child


def shared_native_window(observer, pid, upstream_pid, origin, cert, profile, scenario):
    """One ordinary listener, native direct dial and no access/session logs."""
    edge = (NORMAL, UPSTREAM_PORT)
    # Let the startup listener check close before opening the evidence window.
    deadline = time.monotonic()+2
    while owned_tcp(pid, "08") and time.monotonic() < deadline:
        time.sleep(.01)
    baseline = quiet_frame(pid, baseline=True)
    if baseline.flows or origin.tls_outcomes:
        raise EvidenceError("shared baseline busy")
    competing = scenario == "competing"
    count = 2 if competing else 1
    handshake = threading.Barrier(count+1, timeout=12)
    decision = threading.Event()
    permit = False
    callers = []
    ready = threading.Event()
    release = origin.fixed_gate = threading.Event()
    middle = threading.Barrier(2, timeout=12)
    finish = threading.Event()
    origin.midpoint = middle, finish
    origin.curl_expected = True

    def before_get(connection):
        callers.append(connection)
        handshake.wait()
        if not decision.wait(timeout=10):
            raise EvidenceError("missing shared pre-request verdict")
        return permit

    def first_block(connection):
        if callers != [connection]:
            raise EvidenceError("shared ingress changed")
        ready.set()

    def checkpoint(frame, snapshot, witness=None):
        start, end = initial.stamp, snapshot.stamp
        if start.generation != end.generation:
            raise EvidenceError("shared process changed")
        observer.shared_checkpoint(frame, (start.active, start.passive), (end.active, end.passive),
                                   snapshot.flows, witness)

    with concurrent.futures.ThreadPoolExecutor(count) as pool:
        tasks = [pool.submit(curl_download, ORDINARY_PORT, origin.server_port, None, cert,
                             before_get, first_block) for _ in range(count)]
        try:
            handshake.wait()
            initial = quiet_frame(pid)
            if competing:
                if len(set(callers)) != 2 or sum(dst == edge for _, _, dst in initial.flows) != 2:
                    raise EvidenceError("same-address overlap missing")
                for ingress in callers:
                    must_reject(quiet_peer, None, ingress, edge, baseline, initial, initial, initial.stamp)
            else:
                ingress, = callers
                dial = quiet_peer(None, ingress, edge, baseline, initial, initial, initial.stamp)
                binding = observer.Binding(uuid.uuid4().hex, profile, "shared-tls", initial.stamp.generation,
                                           ingress, dial)
                pre = observer.observe(binding, tcp_stamp)
                if scenario == "witnessed":
                    try:
                        observer.lookup(dial, required_mark=73)
                    except ValueError as exc:
                        if str(exc) != "mark_unavailable":
                            raise
                    else:
                        raise EvidenceError("missing socket mark accepted")
                confirmed = quiet_frame(pid)
                quiet_peer(None, ingress, edge, baseline, initial, confirmed, confirmed.stamp)
                checkpoint(pre, confirmed)
                permit = True
                decision.set()
                if not ready.wait(timeout=10):
                    raise EvidenceError("missing first block")
                first = observer.observe(binding, tcp_stamp)
                checkpoint(first, quiet_frame(pid))
                release.set()
                middle.wait()
                # The unrelated caller negotiates SOCKS on the same PID but
                # never sends CONNECT. Both ends remain held during observation.
                with socket.create_connection(ingress[1], timeout=5) as sock, sock.makefile("rb") as stream:
                    if socks_auth(sock, stream, None) != b"\x05\x00":
                        raise EvidenceError("unrelated negotiation failed")
                    other = (sock.getsockname(), sock.getpeername())
                    caller = observer.lookup(other)
                    accepted = observer.lookup(other[::-1])
                    if caller.inode != os.fstat(sock.fileno()).st_ino:
                        raise EvidenceError("unrelated caller owner")
                    latest = observer.observe(binding, tcp_stamp)
                    snapshot = quiet_frame(pid)
                    checkpoint(latest, snapshot, (other, accepted))
                    if observer.lookup(other[::-1]).cookie != accepted.cookie:
                        raise EvidenceError("unrelated socket replaced")
                    upstream = owned_tcp(upstream_pid)
                    if scenario == "hidden":
                        short_ordinary_connection()
                        extra = observer.observe(binding, tcp_stamp)
                        hidden = quiet_frame(pid)
                        if snapshot.flows != hidden.flows or extra.opens != latest.opens+1:
                            raise EvidenceError("transient control missing")
                        try:
                            checkpoint(extra, hidden, (other, accepted))
                        except ValueError as exc:
                            if str(exc) != "unaccounted_activity":
                                raise
                        else:
                            raise EvidenceError("unknown connection accepted")
        finally:
            decision.set()
            release.set()
            finish.set()
            receipts = [task.result() for task in tasks]
            origin.midpoint = origin.fixed_gate = None
            origin.curl_expected = False
    until = time.monotonic()+5
    while len(origin.tls_outcomes) < count and time.monotonic() < until:
        time.sleep(.01)
    outcomes = list(origin.tls_outcomes)
    if (len(outcomes) != count or len({src for src, _ in outcomes}) != count
            or any((size == 0) != competing for _, size in outcomes)):
        raise EvidenceError("shared pre-request decision disagrees with origin")
    origin.tls_outcomes.clear()
    if competing:
        if receipts != [None, None]:
            raise EvidenceError("competing requests received HTTP bytes")
        return
    if scenario == "hidden":
        return
    if tcp_stamp(pid) != snapshot.stamp:
        raise EvidenceError("shared activity after midpoint")
    verdict = observer.verify(binding, binding, [pre, first, latest], edge, http=200,
                              received=len(OBJECT), digest=OBJECT_SHA, expected=OBJECT_SHA)
    arrival = only(origin.received(receipts[0]), "shared origin")
    if (verdict["opens_delta"] != 1 or verdict["production_samples"] or verdict["status"] != "LAB_ONLY"
            or (arrival.upstream_source, edge) != dial or dial[::-1] not in upstream
            or arrival.origin_source[0] != edge[0]
            or (arrival.origin_source, (LOOPBACK, origin.server_port)) not in upstream):
        raise EvidenceError("shared observation disagrees with independent origin")


def check_target_rejection(pid, password, target_port, context):
    """A fixed TLS target on a wrong port or with a different SNI must not connect."""
    for host, port in (("cfip.test", target_port), (FIXED_HOST, target_port % 65535 + 1)):
        before = tcp_stamp(pid)
        with socket.create_connection((LOOPBACK, TEST_PORT), timeout=5) as sock, sock.makefile("rb") as stream:
            if socks_auth(sock, stream, password) != b"\x01\x00":
                raise EvidenceError("restricted lane authentication failed")
            name = host.encode("ascii")
            sock.sendall(b"\x05\x01\x00\x03" + bytes([len(name)]) + name + struct.pack("!H", port))
            if read_exact(stream, 4) != b"\x05\x00\x00\x01":
                raise EvidenceError("unexpected SOCKS reply")
            read_exact(stream, 6)
            stream.close()
            try:
                with context.wrap_socket(sock, server_hostname=host):
                    raise EvidenceError("restricted lane allowed an unexpected destination")
            except (ConnectionResetError, ssl.SSLEOFError):
                pass
        # The disconnected namespace has no other jobs during these probes.
        # Reject a denial by the upstream instead of by our local test lane.
        after = tcp_stamp(pid)
        if before.generation != after.generation or after.active != before.active + 1:
            raise EvidenceError("unexpected dial during destination rejection")


def exercise_transport(transport, dial_module):
    with tempfile.TemporaryDirectory() as work, contextlib.ExitStack() as stack:
        d = Path(work)
        cert, key = d / "cert.pem", d / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=cfip.test", "-addext", f"subjectAltName=DNS:cfip.test,DNS:{FIXED_HOST}",
                        "-keyout", key, "-out", cert], check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        identity = str(uuid.uuid4())
        origin = LabOrigin()
        stack.callback(origin.server_close)
        threading.Thread(target=origin.serve_forever, daemon=True).start()
        stack.callback(origin.shutdown)
        origin_port = origin.server_port
        upstream_paths = {}
        server_pids = {}
        wire = ({"method": "ws", "wsSettings": {"host": WS_HOST, "path": WS_PATH}}
                if transport == "ws" else {"network": "raw"})
        tls_options = {"alpn": ["http/1.1"]} if transport == "ws" else {}
        for name, ip in (("normal", NORMAL), ("candidate", CANDIDATE)):
            server = {
                "inbounds": [{"listen": ip, "port": UPSTREAM_PORT, "protocol": "vmess",
                              "settings": {"clients": [{"id": identity}]},
                              "streamSettings": {**wire, "security": "tls", "tlsSettings": {**tls_options,
                                  "certificates": [{"certificateFile": str(cert), "keyFile": str(key)}]}}}],
                "outbounds": [{"protocol": "blackhole", "tag": "deny"},
                              {"protocol": "freedom", "tag": "origin", "sendThrough": ip, "settings": {
                    "redirect": f"{LOOPBACK}:{origin_port}", "proxyProtocol": 1,
                    "finalRules": [{"action": "allow", "network": "tcp", "ip": ["127.0.0.1/32"],
                                    "port": origin_port}, {"action": "block"}]}}],
                "routing": {"rules": [{"type": "field", "network": "tcp", "port": origin_port,
                                       "domain": ["domain:route.test"], "outboundTag": "origin"}]},
            }
            upstream_paths[ip] = d / f"{name}.json"
            upstream_paths[ip].write_text(json.dumps(server))
            server_pids[ip], stop = start_xray(stack, upstream_paths[ip], ip, UPSTREAM_PORT)
            if transport == "ws":
                verify_wss_listener(ip, cert)
            if name == "candidate":
                stop_candidate = stop

        normal = {"tag": "normal", "protocol": "vmess",
                  "settings": {"address": NORMAL, "port": UPSTREAM_PORT, "id": identity},
                  "mux": {"enabled": False},
                  "streamSettings": {**wire, "security": "tls",
                                     "tlsSettings": {**tls_options, "serverName": "cfip.test", "disableSystemRoot": True,
                                                     "certificates": [{"usage": "verify",
                                                                       "certificateFile": str(cert)}]}}}
        ordinary_in = {"listen": LOOPBACK, "port": ORDINARY_PORT, "protocol": "socks", "tag": "ordinary"}
        baseline = {
            "log": {"access": str(d / "access"), "error": str(d / "info"), "loglevel": "info"},
            "inbounds": [ordinary_in], "outbounds": [normal],
        }
        path = d / "client.json"
        path.write_text(json.dumps(baseline))
        original = path.read_bytes()
        password = uuid.uuid4().hex

        def batch(pid, jobs, *, shared=False):
            verify_batch(pid, server_pids, d, origin, jobs, password, transport, shared=shared)

        def start_client():
            # Session IDs and socket tuples are scoped to this process lifetime.
            for name in ("access", "info"):
                (d / name).write_text("")
            return start_xray(stack, path, LOOPBACK, ORDINARY_PORT)

        def exercise_normal():
            pid, stop = start_client()
            assert_closed(TEST_PORT)
            assert_closed(FIXED_LANES[1].listener[1])
            if {local for local, _ in owned_tcp(pid, "0A")} != {(LOOPBACK, ORDINARY_PORT)}:
                raise AssertionError("baseline IPv4 listener set differs")
            batch(pid, [Job.new(ORDINARY_PORT, NORMAL)])
            stop()

        def lane_settings(lane, peer, secret):
            candidate = dict(normal, tag=lane.outbound, settings=dict(normal["settings"], address=peer),
                             streamSettings=dict(normal["streamSettings"], sockopt={"dialerProxy": lane.dialer}))
            dial = {"protocol": "freedom", "tag": lane.dialer, "settings": {"finalRules": [
                {"action": "allow", "network": "tcp", "ip": [peer + "/32"], "port": UPSTREAM_PORT},
                {"action": "block"}]}}
            test_in = dict(ordinary_in, tag=lane.inbound, port=lane.listener[1], settings={
                "auth": "password", "accounts": [{"user": "lab", "pass": secret}], "udp": False})
            rule = {"type": "field", "inboundTag": [lane.inbound], "outboundTag": lane.outbound}
            return test_in, candidate, dial, rule

        def activate_lanes(settings):
            config = dict(baseline, inbounds=[ordinary_in], outbounds=[normal], routing={"rules": []})
            for test_in, candidate, dial, rule in settings:
                config["inbounds"].append(test_in)
                config["outbounds"].extend((candidate, dial))
                config["routing"]["rules"].append(rule)
            path.write_text(json.dumps(config))
            return start_client()

        def activate(peer):
            lane = FixedLane((LOOPBACK, TEST_PORT), "lab-only", "candidate", "lab-dial")
            return activate_lanes([lane_settings(lane, peer, password)])

        exercise_normal()
        if transport == "ws":
            import cfip_flow_v2

            a, b = [lane.listener[1] for lane in FIXED_LANES]
            secrets = {port: uuid.uuid4().hex for port in (a, b)}
            # Fresh process per arm. Same authenticated listener, fixed GET,
            # edge, VMess, WS, TLS and origin. Only dialerProxy is toggled.
            for direct, competing in ((True, False), (False, False), (False, True), (True, True)):
                settings = lane_settings(FIXED_LANES[0], NORMAL, secrets[a])
                if direct:
                    del settings[1]["streamSettings"]["sockopt"]
                pid, stop_control = activate_lanes([settings])
                try:
                    control = fixed_window(pid, server_pids[NORMAL], d, origin, secrets,
                                           [a, ORDINARY_PORT] if competing else [a],
                                           observer=cfip_flow_v2, direct=direct)
                    expected = (0, 1) if direct and competing else (1, 0)
                    if control != expected:
                        raise EvidenceError("unexpected same-address control")
                finally:
                    stop_control()
            print("LAB_OK same_target_abba direct_private=1 direct_shared=UNAVAILABLE "
                  "freedom_private=1 freedom_shared=1 global_quiet=0 production_pairs=0")
            # Both lanes finish authenticated end-to-end TLS before either GET.
            # The origin independently counts request bytes on the denied arm.
            origin.tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            origin.tls_context.load_cert_chain(cert, key)
            client_tls = ssl.create_default_context(cafile=str(cert))
            try:
                for scenario in ("competing", "hidden", "witnessed"):
                    reference, _ = restricted_pair(baseline, origin_port, secrets[a])
                    path.write_text(json.dumps(reference))
                    pid, stop_control = start_client()
                    try:
                        shared_native_window(cfip_flow_v2, pid, server_pids[NORMAL], origin, cert,
                                             hashlib.sha256(path.read_bytes()).hexdigest(), scenario)
                    finally:
                        stop_control()
                        assert_closed(ORDINARY_PORT)
                print("LAB_OK shared_native_tls competing_http_bytes=0 witnessed_socks_open=1 "
                      "unknown_open_rejected=1 oracle_mismatches=0 production_pairs=0 missing_mark_rejected=1")
                for direct, curl_cert, separate in ((True, None, False), (False, None, False),
                                                    (True, cert, False), (False, cert, False),
                                                    (True, cert, "plain"), (True, cert, "restricted")):
                    settings = lane_settings(FIXED_LANES[0], NORMAL, secrets[a])
                    if direct:
                        del settings[1]["streamSettings"]["sockopt"]
                    sibling = None
                    if separate:
                        # One fresh, authenticated direct child without access or
                        # session logs. Ordinary traffic runs in another PID.
                        silent = {"loglevel": "none", "access": "none", "error": "none"}
                        peer_path = d / "ordinary.json"
                        peer = dict(baseline, log=silent)
                        child = dict(peer, inbounds=[settings[0]])
                        if separate == "restricted":
                            peer, child = restricted_pair(baseline, origin_port, secrets[a])
                        peer_path.write_text(json.dumps(peer))
                        sibling, stop_sibling = start_xray(stack, peer_path, LOOPBACK, ORDINARY_PORT)
                        path.write_text(json.dumps(child))
                        pid, stop_control = start_xray(stack, path, LOOPBACK, a)
                        if separate == "restricted":
                            check_test_auth(a)
                            check_target_rejection(pid, secrets[a], origin_port, client_tls)
                            if origin.tls_outcomes:
                                raise EvidenceError("unexpected origin traffic during refusal")
                    else:
                        pid, stop_control = activate_lanes([settings])
                    try:
                        result = fixed_window(pid, server_pids[NORMAL], d, origin, secrets, [a, ORDINARY_PORT],
                                              observer=cfip_flow_v2, direct=direct, tls_context=client_tls,
                                              curl_cert=curl_cert, sibling=sibling)
                        until = time.monotonic()+5
                        while len(origin.tls_outcomes) < 2 and time.monotonic() < until:
                            time.sleep(.01)
                        outcomes = list(origin.tls_outcomes)
                        denied = direct and not separate
                        if (result != ((0, 1) if denied else (1, 0)) or len(outcomes) != 2
                                or len({src for src, _ in outcomes}) != 2
                                or any((count == 0) != denied for _, count in outcomes)):
                            raise EvidenceError("TLS pre-request decision disagrees with origin")
                        origin.tls_outcomes.clear()
                    finally:
                        stop_control()
                        if separate:
                            stop_sibling()
                            assert_closed(a)
                            assert_closed(ORDINARY_PORT)
            finally:
                origin.tls_context = None
            print("LAB_OK tls_before_get direct_shared_http_bytes=0 freedom_shared_verified=1 production_pairs=0")
            print("LAB_OK libcurl_socks_tls direct_shared_http_bytes=0 freedom_shared_verified=1 "
                  "body_bytes=20971520 digest_match=1 production_pairs=0")
            print("LAB_OK libcurl_direct_child same_target_other_pid=1 http11_identity=1 "
                  "native_session_logs=0 dialer_proxy=0 oracle_mismatches=0 production_pairs=0")
            print("LAB_OK restricted_direct_child tls_sniff=1 policy=1 same_target_other_pid=1 "
                  "wrong_target_denied=1 wrong_port_denied=1 socket_mark_tested=0 production_pairs=0")
            pid, stop_fixed = activate_lanes([lane_settings(lane, NORMAL, secrets[lane.listener[1]])
                                              for lane in FIXED_LANES])
            check_test_auth(a, secrets[b])
            check_test_auth(b, secrets[a])
            verified = rejected = 0
            scenarios = []
            for extra, late in (([], None), ([a], None), ([b], None), ([], a)):
                ports = [ORDINARY_PORT, a, b, ORDINARY_PORT] + extra
                ok, unknown = fixed_window(pid, server_pids[NORMAL], d, origin, secrets, ports,
                                           late_port=late, mutations=not extra and late is None,
                                           observer=cfip_flow_v2)
                verified += ok
                rejected += unknown
                scenarios.append((ok, unknown))
            if scenarios != [(2, 0), (1, 2), (1, 2), (1, 1)]:
                raise AssertionError("unexpected fixed-window attribution counts")
            stop_fixed()
            print(f"fixed_target=ws+tls local_verified={verified} ambiguous_requests_rejected={rejected} "
                  "observer=cfip.flow.v2 unrelated_open=observed "
                  "oracle_mismatches=0 crossed_claims_rejected=1 after_snapshot_extra_request_rejected=1")
        pid, stop_client = activate(CANDIDATE)
        check_test_auth()
        batch(pid, [Job.new(ORDINARY_PORT, NORMAL), Job.new(TEST_PORT, CANDIDATE)])

        ongoing, outage = (uuid.uuid4().hex for _ in range(2))
        started, finish = threading.Event(), threading.Event()
        origin.body_gates[ongoing] = finish
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            ordinary = pool.submit(download, ORDINARY_PORT, origin_port, NORMAL, ongoing, lambda _: started.set())
            try:
                if not started.wait(timeout=8):
                    raise AssertionError("ordinary download did not start before outage")
                stop_candidate()
                del server_pids[CANDIDATE]
                caller = []
                try:
                    download(TEST_PORT, origin_port, CANDIDATE, outage, password=password, on_connect=caller.append)
                except (ConnectionError, TimeoutError):
                    pass
                else:
                    raise AssertionError("candidate request unexpectedly succeeded")
                logs = (d / "info").read_text().splitlines()
                failed = read_trace((d / "access").read_text().splitlines(), logs, Job(TEST_PORT, CANDIDATE, outage),
                                    only(caller, "authenticated outage caller"), origin_port)
                attempt = (f"[{failed.session}] transport/internet/{dial_module}: "
                           f"dialing TCP to tcp:{CANDIDATE}:{UPSTREAM_PORT}")
                if failed.dials or not any(line.endswith(attempt) for line in logs):
                    raise EvidenceError("outage did not fail during the candidate dial")
                batch(pid, [Job.new(ORDINARY_PORT, NORMAL)])
            finally:
                finish.set()
            ordinary.result()
        server_pids[CANDIDATE], _ = start_xray(stack, upstream_paths[CANDIDATE], CANDIDATE, UPSTREAM_PORT)
        batch(pid, [Job.new(TEST_PORT, CANDIDATE)])
        if origin.received(outage) or only(origin.received(ongoing), "ordinary receipt").origin_source[0] != NORMAL:
            raise AssertionError("unexpected origin arrivals during outage or recovery")
        stop_client()
        pid, stop_client = activate(NORMAL)
        jobs = [Job.new(port, NORMAL) for port in (ORDINARY_PORT, TEST_PORT) * 2]
        batch(pid, jobs, shared=True)
        stop_client()

        # Same outbound tag, TLS endpoint, origin and object, but bypass the
        # instrumented transport. Exercise rollback from this real failure.
        drifted = json.loads(path.read_bytes())
        test_outbound = only([o for o in drifted["outbounds"] if o["tag"] == "candidate"], "test outbound")
        del test_outbound["streamSettings"]["sockopt"]["dialerProxy"]
        path.write_text(json.dumps(drifted))
        try:
            pid, stop_client = start_client()
            try:
                batch(pid, [Job.new(TEST_PORT, NORMAL)])
            except MissingSessionDial:
                pass
            else:
                raise AssertionError("uninstrumented test route was credited")
            finally:
                stop_client()
        finally:
            path.write_bytes(original)
        exercise_normal()
        if path.read_bytes() != original:
            raise AssertionError("client configuration differs after restoration")
        if origin.handler_failed.is_set():
            raise AssertionError("origin handler failed")
    print(f"transport={transport}+tls lab_routing=pass shared_concurrent=4 shared_test_dials_verified=2 "
          "invalid_evidence=rejected test_auth_enforced=1 candidate_outage_isolated=1 candidate_recovered=1 "
          "ordinary_across_outage_bytes=20971520 fresh_ordinary_during_outage=1 "
          "bypassed_dialer_rejected=1 baseline_restored=1 production_samples=0")


def run():
    if os.getuid() == 0 or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise RuntimeError("run unprivileged with Docker --network none")
    with XRAY.open("rb") as binary:
        dial_module = {
            XRAY_SHA: "tcp",
            "1c5640ac2686869b34620ced0677c46482279bd371fb290dc4bade4a5fec7fcd": "raw",
            "ef3092f3fd22a027102a4bada7119a5e4741f8eccc3f182be44d30490cb8d956": "raw",
        }.get(hashlib.file_digest(binary, "sha256").hexdigest())
        if not dial_module:
            raise RuntimeError("binary differs from the VM36 build under review")
    for transport in ("ws", "raw"):
        exercise_transport(transport, dial_module)


if __name__ == "__main__":
    run()
