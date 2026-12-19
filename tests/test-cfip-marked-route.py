"""Two disconnected CI namespaces. Only the client can inspect SO_MARK."""
import concurrent.futures
import contextlib
import hashlib
import json
import os
from pathlib import Path
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import uuid

import cfip_flow_v2 as flow
import native_lab as lab

CLIENT = "192.0.2.1"
EDGE = ("192.0.2.2", lab.UPSTREAM_PORT)
PORT = 24444
REDIRECT = lab.ORDINARY_PORT + 1
UDP = lab.ORDINARY_PORT + 2
MARK = 73
CERT = "/lab/cert.pem"
IDENTITY = str(uuid.uuid5(uuid.NAMESPACE_DNS, "cfip.fixture.invalid"))
WIRE = dict(method="ws", wsSettings=dict(host=lab.WS_HOST, path=lab.WS_PATH), security="tls")


def check_interfaces(role: str, topology: str) -> dict[str, int]:
    expected = {("peer", "direct"): {"lo", "cfip1"},
                ("client", "direct"): {"lo", "cfip0"},
                ("client", "bridge"): {"lo", "cfip0", "cfipport"}}[role, topology]
    interfaces = {name: index for index, name in socket.if_nameindex()}
    if interfaces.keys() != expected:
        raise lab.EvidenceError("unexpected network layout")
    return interfaces


def nft(*args: str, rules: str = "") -> bytes:
    loader = "/lab/curl/ld-linux-x86-64.so.2"
    return subprocess.run([loader, "--library-path", "/lab/curl", "/lab/curl/nft", *args],
                          input=rules.encode("ascii"), stdout=subprocess.PIPE, check=True, timeout=2).stdout


class DeviceWitness:
    """Counters only, inside the disposable client's disconnected network namespace."""
    def __init__(self, stack: contextlib.ExitStack, topology: str):
        self.stack = stack
        self.topology = topology
        self.interfaces = check_interfaces("client", topology)
        self.index = self.interfaces["cfip0"]
        self.samples: list[flow.DeviceSample] = []
        self.counter = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET))
        self.counter.settimeout(3)
        self.counts = []

    def begin(self, frame: flow.Frame) -> None:
        (addr, port), peer_addr = frame.binding.dial
        if (self.samples or addr != CLIENT or peer_addr != EDGE or type(port) is not int
                or not 0 < port < 65536 or check_interfaces("client", self.topology) != self.interfaces):
            raise lab.EvidenceError("unexpected device scope")
        remote, target = EDGE
        self.counter.connect(b"\0cfip.lab.count.v1")
        self.counter.sendall(struct.pack("!H", port))
        if self.counter.recv(2) != b"R":
            raise lab.EvidenceError("link observer unavailable")
        outgoing = f"ip saddr {CLIENT} ip daddr {remote} tcp sport {port} tcp dport"
        incoming = f"ip saddr {remote} ip daddr {CLIENT} tcp sport {target} tcp dport {port}"
        nft("-f", "-", rules=f"""
create table netdev cfip_lab
add counter netdev cfip_lab cf_tx
add counter netdev cfip_lab cf_rx
add counter netdev cfip_lab cf_loop
add counter netdev cfip_lab cf_other
add chain netdev cfip_lab tx_out {{ type filter hook egress device "cfip0" priority 0; }}
add chain netdev cfip_lab rx_in {{ type filter hook ingress device "cfip0" priority 0; }}
add chain netdev cfip_lab loop_out {{ type filter hook egress device "lo" priority 0; }}
add rule netdev cfip_lab tx_out {outgoing} {target} counter name "cf_tx"
add rule netdev cfip_lab rx_in {incoming} counter name "cf_rx"
add rule netdev cfip_lab loop_out {outgoing} {target} counter name "cf_loop"
add rule netdev cfip_lab tx_out {outgoing} {target+1} counter name "cf_other"
""")
        self.stack.callback(nft, "delete", "table", "netdev", "cfip_lab")
        self.sample(frame)

    def link_sample(self, closed: bool = False) -> tuple[int, int, int, int]:
        self.counter.sendall(b"E" if closed else b"S")
        return struct.unpack("!4I", self.counter.recv(17))

    def device_counts(self) -> tuple[int, int, int, int]:
        items = json.loads(nft("-j", "list", "table", "netdev", "cfip_lab"))["nftables"]
        counters = {}
        for obj in items:
            if "counter" in obj:
                c = obj["counter"]
                if c["family"] != "netdev" or c["table"] != "cfip_lab" or c["name"] in counters:
                    raise lab.EvidenceError("ambiguous interface counters")
                counters[c["name"]] = c["bytes"]
        if (set(counters) != {"cf_tx", "cf_rx", "cf_loop", "cf_other"}
                or any(type(n) is not int or not 0 <= n < 2**64 for n in counters.values())):
            raise lab.EvidenceError("missing interface counters")
        return counters["cf_tx"], counters["cf_rx"], counters["cf_loop"], counters["cf_other"]

    def sample(self, frame: flow.Frame, *, closed: bool = False) -> None:
        if check_interfaces("client", self.topology) != self.interfaces:
            raise lab.EvidenceError("interface changed")
        self.counts.append(self.link_sample(closed))
        counters = self.device_counts()
        if not closed:
            now = flow.observe(frame.binding, lab.tcp_stamp, required_mark=MARK)
            if any((a.cookie, a.inode) != (b.cookie, b.inode)
                   for a, b in ((frame.ingress, now.ingress), (frame.dial, now.dial))):
                raise lab.EvidenceError("socket changed during counter read")
        self.samples.append(flow.DeviceSample(frame.binding, frame.dial.cookie, socket.if_nametoindex("cfip0"),
                                              time.monotonic_ns(), *counters))

    def finish(self, before: flow.Frame, first_block: flow.Frame) -> None:
        self.sample(first_block, closed=True)
        if len(self.samples) not in (3, 4) or len(self.counts) != len(self.samples):
            raise lab.EvidenceError("unexpected device sample count")
        if len(self.samples) == 4:
            held, final = self.samples[2:]
            if (held.stamp >= final.stamp or final.received < held.received or final.sent < held.sent
                    or any(a > b for a, b in zip(*self.counts[2:], strict=True))):
                raise lab.EvidenceError("device regression after close")
        flow.verify_device(before, first_block, [*self.samples[:2], self.samples[-1]], self.index)
        flow.verify_link_counts([*self.counts[:2], self.counts[-1]])

    def held_body(self, before: flow.Frame, first_block: flow.Frame, held: flow.Frame) -> None:
        self.sample(held)
        flow.verify_device(before, first_block, self.samples, self.index)
        flow.verify_link_counts(self.counts)
        if self.samples[-1].stamp <= held.stamp:
            raise lab.EvidenceError("invalid live device checkpoint")


def receipt(request: str, dial: flow.Connection | None) -> str:
    # Background clients confirm only their own random response identifier.
    key = hashlib.sha256(request.encode("ascii")).hexdigest()
    proof = hashlib.sha256(json.dumps([request, dial]).encode("ascii")).hexdigest() if dial else "-"
    return f"{key} {proof}"


def start(stack, config: dict, address: flow.Endpoint) -> int:
    path = Path("/tmp") / (uuid.uuid4().hex + ".json")
    path.write_text(json.dumps(config), encoding="ascii")
    stack.callback(path.unlink)
    pid, _ = lab.start_xray(stack, path, *address)
    return pid


def peer(stack) -> None:
    origin = lab.LabOrigin(PORT, CLIENT)
    origin.allow_pair_head = True
    stack.callback(origin.server_close)
    origin.tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    origin.tls_context.load_cert_chain(CERT, "/key.pem")
    threading.Thread(target=origin.serve_forever, daemon=True).start()
    stack.callback(origin.shutdown)
    tls = dict(alpn=["http/1.1"], certificates=[dict(certificateFile=CERT, keyFile="/key.pem")])
    inbound = dict(listen=EDGE[0], port=EDGE[1], protocol="vmess",
                   settings=dict(clients=[dict(id=IDENTITY)]), streamSettings=dict(WIRE, tlsSettings=tls))
    # A single fixed destination on this peer. Preserve the actual remote
    # endpoint on the accepted stream for the independent origin check.
    # VMess defaults to blocking private destinations after redirect. Only
    # this peer's fixed TCP origin is reachable, even on a routing mistake.
    outbound = dict(protocol="freedom", tag="origin", settings=dict(
        redirect=f"{lab.LOOPBACK}:{PORT}", proxyProtocol=1,
        finalRules=[dict(action="allow", network="tcp", ip=[f"{lab.LOOPBACK}/32"], port=PORT),
                    dict(action="block")]))
    route = dict(type="field", network="tcp", port=PORT, domain=[f"full:{lab.FIXED_HOST}"],
                 outboundTag="origin")
    pid = start(stack, dict(inbounds=[inbound], outbounds=[dict(protocol="blackhole", tag="deny"), outbound],
                            routing=dict(rules=[route])), EDGE)
    generation = lab.tcp_stamp(pid).generation
    streams = {}
    target = (lab.LOOPBACK, PORT)

    def checkpoint(session, upstream, local, stage):
        binding = flow.Binding(session, "lab-peer", session, generation, (upstream, EDGE), (local, target))
        frame = flow.observe(binding, lab.tcp_stamp)
        with origin.arrival_lock:
            frames = streams.setdefault(session, [])
            if len(frames) >= 3 or stage != ("head", "block", "finish")[len(frames)]:
                raise lab.EvidenceError("invalid peer observation order")
            frames.append(frame)

    origin.pair_checkpoint = checkpoint
    print("READY", flush=True)
    # A completed origin write can still be buffered in either proxy. The
    # controller signals only after the client verified every body and EOF.
    deadline = time.monotonic() + 60
    drained = Path("/tmp/client-verified")
    while not origin.handler_failed.is_set():
        if drained.is_file() and len(origin.tls_outcomes) >= 14:
            break
        if time.monotonic() >= deadline:
            raise lab.EvidenceError("missing client verification or peer completion")
        time.sleep(.05)
    with origin.arrival_lock:
        if (origin.handler_failed.is_set() or len(origin.arrivals) != 11 or len(origin.tls_outcomes) != 14
                or len({src for src, _ in origin.tls_outcomes}) != 14
                or {src for src, n in origin.tls_outcomes if n > 0}
                != {a.upstream_source for _, a in origin.arrivals}
                or sum(n == 0 for _, n in origin.tls_outcomes) != 3):
            raise lab.EvidenceError("missing independent peer receipts")
        flow.verify_peer_pair(streams, CLIENT, EDGE, target)
        for request, frames in streams.items():
            arrival, = [a for key, a in origin.arrivals if key == request]
            if (arrival.upstream_source, arrival.origin_source) != (
                    frames[0].binding.ingress[0], frames[0].binding.dial[0]):
                raise lab.EvidenceError("different accepted stream")
        for request, arrival in origin.arrivals:
            print(receipt(request, (arrival.upstream_source, EDGE)))


def client(topology: str, layout: str) -> None:
    lab.verify_wss_listener(EDGE[0], CERT)
    tls = dict(serverName="cfip.test", alpn=["http/1.1"], disableSystemRoot=True,
               certificates=[dict(usage="verify", certificateFile=CERT)])
    outbound = dict(tag="normal", protocol="vmess", mux=dict(enabled=False),
                    settings=dict(address=EDGE[0], port=EDGE[1], id=IDENTITY),
                    streamSettings=dict(WIRE, tlsSettings=tls))
    entry = dict(listen=lab.LOOPBACK, port=lab.ORDINARY_PORT, protocol="socks", tag="ordinary")
    secret = uuid.uuid4().hex
    profiles = lab.restricted_pair(dict(inbounds=[entry], outbounds=[outbound]), PORT, secret,
                                   edge=EDGE[0], mark=MARK)
    for config, password in zip(profiles, (None, secret)):
        with contextlib.ExitStack() as stack:
            exercise(stack, config, password, topology)
    for race in (True, False):
        with contextlib.ExitStack() as stack:
            shared(stack, profiles[0], race)
    ordinary = profiles[0]["inbounds"][0]
    listeners = [ordinary]
    if layout == "triple":
        listeners += [dict(ordinary, tag=f"background-{i}", port=ordinary["port"] + i) for i in (1, 2)]
    with contextlib.ExitStack() as stack:
        if layout == "mixed":
            for network, port, mode in (("tcp", REDIRECT, "redirect"), ("udp", UDP, "tproxy")):
                listeners.append(dict(ordinary, tag=f"background-{network}", protocol="tunnel", port=port,
                                      settings=dict(network=network, followRedirect=True),
                                      streamSettings=dict(sockopt=dict(tproxy=mode))))
            # Only the fixed loopback origin in this network-none client. No host rules.
            nft("-f", "-", rules=f"""
create table ip cfip_redirect
add chain ip cfip_redirect output {{ type nat hook output priority dstnat; }}
add rule ip cfip_redirect output oifname "lo" ip daddr {lab.LOOPBACK} tcp dport {PORT} redirect to :{REDIRECT}
""")
            stack.callback(nft, "delete", "table", "ip", "cfip_redirect")
        config = dict(profiles[0], inbounds=listeners)
        with contextlib.ExitStack() as session:
            simultaneous(session, config, topology)
        with contextlib.ExitStack() as session:
            shared(session, config, False, retire=True)
        ambient(stack, config, topology)


def listener_ids(pid: int, tcp: frozenset[flow.Endpoint], udp: frozenset[flow.Endpoint]) -> tuple:
    ids = []
    for protocol, state, expected in (("tcp", "0A", tcp), ("udp", "07", udp)):
        sockets = lab.owned_ipv4(pid, protocol, state)
        if sockets.keys() != {(addr, ("0.0.0.0", 0)) for addr in expected}:
            raise lab.EvidenceError("unexpected inbound scope")
        ids.extend((protocol, addr, inode) for (addr, _), inode in sockets.items())
    return tuple(sorted(ids))


def snapshot(pid: int, expected: frozenset[flow.Endpoint], udp: frozenset[flow.Endpoint],
             pinned: tuple, *, baseline: bool = False) -> flow.Ambient:
    initial = lab.quiet_frame(pid, baseline=baseline)
    if listener_ids(pid, expected, udp) != pinned:
        raise lab.EvidenceError("inbound replaced")
    sockets = {}
    for inode, src, dst in initial.flows:
        sock = flow.lookup((src, dst), required_mark=MARK if dst == EDGE else None)
        if str(sock.inode) != inode or (src, dst) in sockets:
            raise lab.EvidenceError("unstable ambient socket")
        sockets[src, dst] = sock
    if lab.quiet_frame(pid) != initial or listener_ids(pid, expected, udp) != pinned:
        raise lab.EvidenceError("changed ambient snapshot")
    stamp = initial.stamp
    return flow.Ambient(stamp.generation, (stamp.active, stamp.passive), sockets, expected)


def local_control(stack: contextlib.ExitStack) -> dict[flow.Connection, flow.Socket]:
    listener = stack.enter_context(socket.socket())
    listener.settimeout(2)
    listener.bind((lab.LOOPBACK, 0))
    listener.listen(1)
    caller = stack.enter_context(socket.create_connection(listener.getsockname(), timeout=2))
    accepted = stack.enter_context(listener.accept()[0])
    extra = {}
    for sock in (caller, accepted):
        conn = sock.getsockname(), sock.getpeername()
        extra[conn] = flow.lookup(conn)
        if extra[conn].inode != os.fstat(sock.fileno()).st_ino:
            raise lab.EvidenceError("wrong control owner")
    return extra


def listener_scope(config: dict) -> tuple[frozenset[flow.Endpoint], frozenset[flow.Endpoint]]:
    def endpoints(network):
        return frozenset((item["listen"], item["port"]) for item in config["inbounds"]
                         if item.get("settings", {}).get("network", "tcp") == network)
    return endpoints("tcp"), endpoints("udp")


def ambient(stack, config: dict, topology: str) -> None:
    """Observe only after two unknown same-edge transfers have started."""
    port = config["inbounds"][0]["port"]
    expected, udp = listener_scope(config)
    background_ports = [item["port"] for item in config["inbounds"][1:] if item["protocol"] == "socks"]
    if udp:
        if udp != {(lab.LOOPBACK, UDP)} or expected != {(lab.LOOPBACK, port), (lab.LOOPBACK, REDIRECT)}:
            raise lab.EvidenceError("invalid mixed fixture")
        background_ports = [port, PORT]
    if not background_ports:
        background_ports = [port, port]
    if (len(background_ports) != 2 or len(expected)+len(udp) != len(config["inbounds"])
            or len(config["outbounds"]) != 1):
        raise lab.EvidenceError("unexpected ambient profile")
    pid = start(stack, config, (lab.LOOPBACK, port))
    pinned = listener_ids(pid, expected, udp)
    profile = hashlib.sha256(json.dumps(config, sort_keys=True).encode("ascii")).hexdigest()
    gates = threading.Barrier(3, timeout=10)
    move, finish = threading.Event(), threading.Event()

    def hold(event):
        gates.wait()
        if not event.wait(12):
            raise lab.EvidenceError("background gate timeout")

    def capture():
        return snapshot(pid, expected, udp, pinned)

    def fetch(before, first=None, middle=None, observe=None, *, entry=port):
        return lab.download(entry, PORT, lab.LOOPBACK, None, first_block=first, mid_body=middle,
                            tls_context=ssl.create_default_context(cafile=CERT), before_get=before,
                            observe_caller=observe, redirected=entry == PORT)

    def background(entry):
        return fetch(lambda _: True, lambda _: hold(move), lambda: hold(finish), entry=entry)

    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        background_tasks = [pool.submit(background, entry) for entry in background_ports]
        try:
            gates.wait()
            prior_control = local_control(stack)
            prior = capture()
            # REDIRECT changes the accepted endpoint, not getpeername() on the client.
            callers = flow.background_callers(prior, lab.owned_tcp(os.getpid()), background_ports,
                                              (PORT, REDIRECT) if udp else None)

            stages = []

            def observe_caller(sock):
                conn = sock.getsockname(), sock.getpeername()
                inode = os.fstat(sock.fileno()).st_ino
                caller = flow.lookup(conn)
                if caller.inode != inode or inode != os.fstat(sock.fileno()).st_ino:
                    raise lab.EvidenceError("wrong request descriptor")
                # Snapshot the proxy before the caller sends the SOCKS destination.
                if conn[1] != (lab.LOOPBACK, port):
                    raise lab.EvidenceError("probe reached a background listener")
                stages.append((conn, inode, caller, capture() if not stages else None))

            def staged_dial(start, current, ingress, substitute=None):
                (original, inode, caller, accepted), (final, last_inode, established, _) = stages
                if original != ingress or final != ingress or inode != last_inode:
                    raise lab.EvidenceError("changed request descriptor")
                if substitute is not None:
                    caller = established = substitute
                return flow.verify_socks_stage(start, accepted, current, ingress, EDGE, caller, established,
                                               request_inode=inode)

            def reject_hidden(ingress):
                before = capture()
                staged_dial(prior, before, ingress)
                for other in callers:
                    try:
                        staged_dial(prior, before, ingress, flow.lookup(other))
                    except ValueError as exc:
                        if str(exc) != "caller_identity":
                            raise
                    else:
                        raise lab.EvidenceError("substituted SOCKS caller accepted")
                # An older held pair and a vanished short connection must not
                # be mistaken for a newly witnessed independent pair.
                prior_local = lab.owned_tcp(os.getpid())
                with socket.socket() as listener:
                    listener.bind((lab.LOOPBACK, 0))
                    listener.listen(1)
                    listener.settimeout(2)
                    with socket.create_connection(listener.getsockname(), timeout=2):
                        listener.accept()[0].close()
                current_local = lab.owned_tcp(os.getpid())
                if not prior_control.keys() <= prior_local or prior_local != current_local:
                    raise lab.EvidenceError("unstable negative control")
                try:
                    flow.new_local_pair(prior_local, current_local, prior_control)
                except ValueError as exc:
                    if str(exc) != "local_pair":
                        raise
                else:
                    raise lab.EvidenceError("old control accepted")
                now = capture()
                if (before.generation != now.generation or now.opens != tuple(n+1 for n in before.opens)
                        or len(now.sockets) != 6 or now.sockets.keys() != before.sockets.keys()
                        or any((s.inode, s.cookie) != (now.sockets[c].inode, now.sockets[c].cookie)
                               for c, s in before.sockets.items())):
                    raise lab.EvidenceError("hidden-open control changed topology")
                try:
                    staged_dial(prior, now, ingress)
                except ValueError as exc:
                    if str(exc) == "unexpected_opens":
                        return False
                    raise
                raise lab.EvidenceError("hidden open accepted")

            if fetch(reject_hidden, observe=observe_caller) is not None:
                raise lab.EvidenceError("rejected handshake reached HTTP")
            stages.clear()
            until = time.monotonic()+2
            while (len(lab.owned_tcp(pid)) > 4 or lab.owned_tcp(pid, "08")) and time.monotonic() < until:
                time.sleep(.01)
            # A stale fd may disappear before the next caller starts. Discard
            # the incomplete preflight only, then check the entire interval.
            base = snapshot(pid, expected, udp, pinned, baseline=True)
            flow.verify_rejected_close(prior, base)
            frames = []
            extra = {}
            device = DeviceWitness(stack, topology)
            task, session = uuid.uuid4().hex, uuid.uuid4().hex

            def inspect(ingress):
                current = capture()
                dial = flow.ambient_dial(base, current, ingress, EDGE)
                if dial[0][0] != CLIENT or ingress not in lab.owned_tcp(os.getpid()):
                    raise lab.EvidenceError("wrong caller or egress")
                binding = flow.Binding(task, profile, session, base.generation, ingress, dial)
                frame = flow.observe(binding, lab.tcp_stamp, required_mark=MARK)
                for conn, observed in ((ingress[::-1], frame.ingress), (dial, frame.dial)):
                    saved = current.sockets[conn]
                    if (observed.inode, observed.cookie) != (saved.inode, saved.cookie):
                        raise lab.EvidenceError("socket changed during observation")
                if frame.opens != current.opens[0] or (frames and frames[0].binding != binding):
                    raise lab.EvidenceError("changed probe")
                frames.append(frame)
                return current

            def admit(ingress):
                before = inspect(ingress)
                if staged_dial(base, before, ingress) != frames[-1].binding.dial:
                    raise lab.EvidenceError("SOCKS caller changed")
                # Let the target handshake's final ACK drain before the negative control.
                time.sleep(.2)
                device.begin(frames[-1])
                paused = capture()
                if staged_dial(base, paused, ingress) != frames[-1].binding.dial:
                    raise lab.EvidenceError("SOCKS dial changed")
                move.set()
                gates.wait()
                after = inspect(ingress)
                for conn in base.sockets:
                    a, b = paused.sockets[conn], after.sockets[conn]
                    if (b.received <= a.received if conn[1] == EDGE else b.acked <= a.acked):
                        raise lab.EvidenceError("background made no progress")
                flow.verify_paused_link(device.counts[0], device.link_sample())
                start = device.samples[0]
                if device.device_counts() != (start.sent, start.received, 0, 0):
                    raise lab.EvidenceError("background changed paused device counters")
                return True

            def first_block(ingress):
                before = inspect(ingress)
                device.sample(frames[-1])
                # Keep both ends outside Xray and alive until the HTTP body is verified.
                prior_local = lab.owned_tcp(os.getpid())
                extra.update(local_control(stack))
                after = capture()
                flow.verify_local_open(frames[-1], before, after, extra, prior_local, lab.owned_tcp(os.getpid()))
                frames.append(flow.observe(frames[-1].binding, lab.tcp_stamp, required_mark=MARK))

            def midpoint():
                frame = flow.observe(frames[-1].binding, lab.tcp_stamp, required_mark=MARK)
                if (frame.ingress.acked <= frames[-1].ingress.acked
                        or frame.dial.received <= frames[-1].dial.received
                        or frame.opens != frames[-1].opens):
                    raise lab.EvidenceError("missing mid-body progression")
                for conn, sock in extra.items():
                    seen = flow.lookup(conn)
                    if (seen.inode, seen.cookie) != (sock.inode, sock.cookie):
                        raise lab.EvidenceError("control pair changed")
                frames.append(frame)

            request = fetch(admit, first_block, midpoint, observe_caller)
            device.finish(frames[0], frames[2])
            final = lab.tcp_stamp(pid)
            if (listener_ids(pid, expected, udp) != pinned or not request or len(frames) != 5
                    or final.generation != base.generation
                    or (final.active, final.passive) != (base.opens[0]+3, base.opens[1]+2)):
                raise lab.EvidenceError("unexpected activity during probe")
            result = flow.verify(frames[0].binding, frames[-1].binding, frames, EDGE, http=200,
                                 received=len(lab.OBJECT), digest=lab.OBJECT_SHA, expected=lab.OBJECT_SHA)
            if (result["status"] != "LAB_ONLY" or result["production_samples"] or result["apply"]
                    or result["global_quiet"] or result["opens_delta"] != 1):
                raise lab.EvidenceError("invalid ambient observation")
            print(receipt(request, frames[0].binding.dial))
        finally:
            move.set()
            finish.set()
        for job in background_tasks:
            print(receipt(job.result(), None))


def simultaneous(stack, config: dict, topology: str) -> None:
    """Both HEAD replies must arrive before either GET. No opening-order inference."""
    port = config["inbounds"][0]["port"]
    pid = start(stack, config, (lab.LOOPBACK, port))
    expected, udp = listener_scope(config)
    pinned = listener_ids(pid, expected, udp)
    profile = hashlib.sha256(json.dumps(config, sort_keys=True).encode("ascii")).hexdigest()
    generation = lab.tcp_stamp(pid).generation
    device = DeviceWitness(stack, topology)
    gate = threading.Barrier(3, timeout=8)
    replies = {}
    bodies = {}
    tasks = [uuid.uuid4().hex for _ in range(2)]

    def fetch(index):
        def reply(ingress, headers):
            replies[index] = (ingress, headers.get_all("X-Lab-Request", []),
                              headers.get_all("X-Lab-Source", []))

        def pause(ingress):
            if ingress != replies[index][0]:
                raise lab.EvidenceError("different caller after HEAD")
            gate.wait()
            gate.wait()
            return True

        def complete(ingress, http, received, digest):
            bodies[index] = dict(http=http, received=received, digest=digest)
            pause(ingress)

        try:
            return lab.download(port, PORT, lab.LOOPBACK, None, pair_head=reply, before_get=pause,
                                first_block=pause, before_close=complete,
                                tls_context=ssl.create_default_context(cafile=CERT))
        except Exception:
            gate.abort()
            raise

    def capture():
        snap = snapshot(pid, expected, udp, pinned)
        callers = {replies[i][0]: tasks[i] for i in range(2)}
        if snap.generation != generation or set(callers) != lab.owned_tcp(os.getpid()):
            raise lab.EvidenceError("changed caller or proxy")
        bound = flow.peer_bindings(list(replies.values()), callers, profile, generation, CLIENT, EDGE,
                                   set(snap.sockets))
        frames = []
        for caller in callers:
            frame = flow.observe(bound[caller], lab.tcp_stamp, required_mark=MARK)
            for conn, sock in ((caller[::-1], frame.ingress), (frame.binding.dial, frame.dial)):
                seen = snap.sockets[conn]
                if (sock.inode, sock.cookie) != (seen.inode, seen.cookie):
                    raise lab.EvidenceError("identity changed during receipt join")
            frames.append(frame)
        if (len({s.cookie for f in frames for s in (f.ingress, f.dial)}) != 4
                or len({s.inode for f in frames for s in (f.ingress, f.dial)}) != 4):
            raise lab.EvidenceError("duplicate live identity")
        return frames

    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(fetch, i) for i in range(2)]
        try:
            gate.wait()
            before = capture()
            device.begin(before[0])
            gate.wait()
            gate.wait()
            block = capture()
            device.sample(block[0])
            gate.wait()
            gate.wait()
            held, proofs = flow.held_pair(before, block, capture, EDGE, bodies, lab.OBJECT_SHA)
            device.held_body(before[0], block[0], held[0])
            gate.wait()
            requests = [job.result(timeout=12) for job in jobs]
        except Exception:
            gate.abort()
            raise
    device.finish(before[0], block[0])
    for start_frame, proof, request in zip(before, proofs, requests, strict=True):
        if (request != start_frame.binding.session or proof["status"] != "LAB_ONLY"
                or proof["production_samples"] or proof["apply"]):
            raise lab.EvidenceError("invalid concurrent receipt")
        print(receipt(request, start_frame.binding.dial), "simultaneous")


def shared(stack, config: dict, race: bool, *, retire: bool = False) -> None:
    """Hold both callers inside their TLS tunnels, on a single unmodified listener."""
    port = config["inbounds"][0]["port"]
    pid = start(stack, config, (lab.LOOPBACK, port))
    deadline = time.monotonic()+2
    while lab.owned_tcp(pid, "08") and time.monotonic() < deadline:
        time.sleep(.01)
    base = lab.quiet_frame(pid, baseline=True)
    if base.flows:
        raise lab.EvidenceError("unknown prior session")
    expected, udp = listener_scope(config)
    pinned = listener_ids(pid, expected, udp)
    profile = hashlib.sha256(json.dumps(config, sort_keys=True).encode("ascii")).hexdigest()
    pre, callers, seen = [], [], []
    overlap, surviving = [], []
    prior = frozenset()
    completed_at = None
    gate = threading.Barrier(3, timeout=10)
    paused = threading.Event()
    resume = threading.Event()
    permit = False
    cancelled = threading.Event()
    expires = time.monotonic() + 15

    def time_left():
        remaining = expires - time.monotonic()
        if cancelled.is_set() or remaining <= 0:
            raise lab.EvidenceError("shared transfer cancelled or expired")
        return remaining

    def pause(ingress):
        callers.append(ingress)
        if retire and len(callers) == 2:
            check_survivor()
            return
        paused.set()
        if not retire:
            gate.wait()
        if not resume.wait(time_left() if retire else 10):
            raise lab.EvidenceError("missing shared decision")
        return retire or permit

    def checkpoint() -> list[flow.Frame]:
        nonlocal prior
        frames = [flow.observe(f.binding, lab.tcp_stamp, required_mark=MARK) for f in pre]
        snap = lab.quiet_frame(pid)
        if (snap.stamp.generation != base.stamp.generation or listener_ids(pid, expected, udp) != pinned
                or lab.owned_tcp(os.getpid()) != {f.binding.ingress for f in pre}):
            raise lab.EvidenceError("shared caller or process changed")
        flow.marked_checkpoint((base.stamp.active, base.stamp.passive),
                               (snap.stamp.active, snap.stamp.passive), snap.flows, pre, frames)
        prior = snap.flows
        return frames

    def check_survivor():
        current = flow.observe(pre[1].binding, lab.tcp_stamp, required_mark=MARK)
        snap = lab.quiet_frame(pid)
        if snap.stamp.generation != base.stamp.generation or listener_ids(pid, expected, udp) != pinned:
            raise lab.EvidenceError("changed generation after close")
        flow.marked_retirement((base.stamp.active, base.stamp.passive), pre, overlap, prior,
                               pre[0].binding, (snap.stamp.active, snap.stamp.passive), snap.flows,
                               lab.owned_tcp(os.getpid()), current, completed_at=completed_at,
                               prior_survivor=surviving[0] if surviving else None)
        surviving.append(current)

    def admit(ingress):
        nonlocal completed_at
        if race:
            return pause(ingress)
        # All earlier transfers are held at their first block. Their complete
        # binding and SO_MARK are rechecked before this caller may send GET.
        known = {c for f in pre for c in (f.binding.ingress[::-1], f.binding.dial)}
        dial = flow.private_dial(ingress, EDGE, lab.owned_tcp(pid) - known)
        if dial[0][0] != CLIENT:
            raise lab.EvidenceError("wrong shared egress")
        binding = flow.Binding(uuid.uuid4().hex, profile, uuid.uuid4().hex,
                               base.stamp.generation, ingress, dial)
        pre.append(flow.observe(binding, lab.tcp_stamp, required_mark=MARK))
        present = checkpoint()
        if retire and len(pre) == 2:
            # The second client is held after TLS, before its first HTTP byte.
            overlap.extend(present)
            resume.set()
            if not first.result(timeout=time_left()) or callers != [pre[0].binding.ingress]:
                raise lab.EvidenceError("missing independently completed first caller")
            completed_at = time.monotonic_ns()
            deadline = min(expires, time.monotonic()+2)
            retired_ids = {f"socket:[{s.inode}]" for s in (pre[0].ingress, pre[0].dial)}
            while time.monotonic() < deadline:
                try:
                    held = {os.readlink(fd) for fd in Path(f"/proc/{pid}/fd").iterdir()}
                except FileNotFoundError:
                    held = None
                if held is not None and retired_ids.isdisjoint(held):
                    break
                time.sleep(.01)
            else:
                raise lab.EvidenceError("known descriptors did not close")
            check_survivor()
        return True

    def transfer():
        try:
            return lab.download(port, PORT, lab.LOOPBACK, None, first_block=pause, before_get=admit,
                                tls_context=ssl.create_default_context(cafile=CERT),
                                time_left=time_left if retire else None)
        except Exception:
            cancelled.set()
            resume.set()
            raise

    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        try:
            first = pool.submit(transfer)
            if not race:
                if not paused.wait(min(6, time_left())):
                    if first.done():
                        first.result()
                    raise lab.EvidenceError("missing first shared body")
                seen = checkpoint()
            second = pool.submit(transfer)
            if not retire:
                gate.wait()
            if retire:
                second.result(timeout=time_left())
                if (callers != [f.binding.ingress for f in pre] or len(surviving) != 2
                        or not seen[0].stamp < pre[1].stamp):
                    raise lab.EvidenceError("missing overlap and retirement checkpoints")
                latest = [overlap[0], surviving[-1]]
                final = lab.tcp_stamp(pid)
                if (final.active, final.passive) != (base.stamp.active+4, base.stamp.passive+2):
                    raise lab.EvidenceError("unobserved open after close")
            elif race:
                snap = lab.quiet_frame(pid)
                if len(set(callers)) != 2 or sum(dst == EDGE for _, _, dst in snap.flows) != 2:
                    raise lab.EvidenceError("missing same-address race")
                for ingress in callers:
                    try:
                        flow.private_dial(ingress, EDGE, lab.owned_tcp(pid))
                    except ValueError as exc:
                        if str(exc) != "private_scope":
                            raise
                    else:
                        raise lab.EvidenceError("ambiguous request accepted")
            else:
                if callers != [f.binding.ingress for f in pre]:
                    raise lab.EvidenceError("changed shared caller")
                latest = checkpoint()
                permit = True
                final = lab.tcp_stamp(pid)
        except Exception:
            cancelled.set()
            raise
        finally:
            resume.set()
        requests = [first.result(), second.result()]
    if race:
        if requests != [None, None]:
            raise lab.EvidenceError("ambiguous request reached HTTP")
        return
    if (lab.tcp_stamp(pid) != final or final.generation != base.stamp.generation
            or listener_ids(pid, expected, udp) != pinned or len(set(requests)) != 2 or not all(requests)):
        raise lab.EvidenceError("unexpected activity during final transfer")
    for i, request in enumerate(requests):
        initial, end = pre[i], latest[i]
        middle = seen if i == 0 else [overlap[1], surviving[0]] if retire else []
        frames = [initial, *middle, end]
        result = flow.verify(initial.binding, end.binding, frames, EDGE, http=200,
                             received=len(lab.OBJECT), digest=lab.OBJECT_SHA, expected=lab.OBJECT_SHA)
        if (result["status"] != "LAB_ONLY" or result["production_samples"] or result["apply"]
                or result["opens_delta"] != (2 if i == 0 else 0)):
            raise lab.EvidenceError("unexpected shared observation")
        proof = receipt(request, initial.binding.dial)
        if retire:
            proof += " " + ("completed" if i == 0 else "survivor")
        print(proof)


def exercise(stack, config: dict, password: str | None, topology: str) -> None:
    port = config["inbounds"][0]["port"]
    pid = start(stack, config, (lab.LOOPBACK, port))
    profile = hashlib.sha256(json.dumps(config, sort_keys=True).encode("ascii")).hexdigest()
    generation = lab.tcp_stamp(pid).generation
    frames = []
    device = DeviceWitness(stack, topology)

    def check(ingress: flow.Connection) -> bool:
        dial = flow.private_dial(ingress, EDGE, lab.owned_tcp(pid))
        if dial[0][0] != CLIENT or ingress not in lab.owned_tcp(os.getpid()):
            raise lab.EvidenceError("wrong caller or egress")
        binding = flow.Binding(task, profile, "single-request", generation, ingress, dial)
        frames.append(flow.observe(binding, lab.tcp_stamp, required_mark=MARK))
        if len(frames) == 1:
            try:
                flow.lookup(dial, required_mark=MARK+1)
            except ValueError as exc:
                if str(exc) != "mark_mismatch":
                    raise
            else:
                raise lab.EvidenceError("wrong mark accepted")
            device.begin(frames[-1])
        else:
            device.sample(frames[-1])
        return True

    task = uuid.uuid4().hex
    request = lab.download(port, PORT, lab.LOOPBACK, None, first_block=check, password=password,
                           tls_context=ssl.create_default_context(cafile=CERT), before_get=check)
    first, last = frames
    device.finish(first, last)
    result = flow.verify(first.binding, last.binding, frames, EDGE, http=200,
                         received=len(lab.OBJECT), digest=lab.OBJECT_SHA, expected=lab.OBJECT_SHA)
    if not request or result["status"] != "LAB_ONLY" or result["production_samples"] or result["apply"]:
        raise lab.EvidenceError("unexpected marked observation")
    print(receipt(request, first.binding.dial))


if __name__ == "__main__":
    role, topology, layout = ("peer", "direct", "single") if sys.argv[1:] == ["peer"] else sys.argv[1:]
    if layout not in {"single", "triple", "mixed"}:
        raise SystemExit("unknown inbound layout")
    check_interfaces(role, topology)
    if hashlib.sha256(lab.XRAY.read_bytes()).hexdigest() != lab.XRAY_SHA:
        raise SystemExit("unexpected topology or binary")
    if role == "peer":
        with contextlib.ExitStack() as resources:
            peer(resources)
    else:
        client(topology, layout)
