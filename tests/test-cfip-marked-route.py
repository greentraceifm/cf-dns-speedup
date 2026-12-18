"""Two disconnected CI namespaces. Only the client can inspect SO_MARK."""
import concurrent.futures
import contextlib
import hashlib
import json
import os
from pathlib import Path
import socket
import ssl
import sys
import threading
import time
import uuid

import cfip_flow_v2 as flow
import native_lab as lab

CLIENT = "192.0.2.1"
EDGE = ("192.0.2.2", lab.UPSTREAM_PORT)
PORT = 24444
MARK = 73
CERT = "/lab/cert.pem"
IDENTITY = str(uuid.uuid5(uuid.NAMESPACE_DNS, "cfip.fixture.invalid"))
WIRE = dict(method="ws", wsSettings=dict(host=lab.WS_HOST, path=lab.WS_PATH), security="tls")


def receipt(request: str, dial: flow.Connection) -> str:
    return hashlib.sha256(json.dumps([request, dial]).encode("ascii")).hexdigest()


def start(stack, config: dict, address: flow.Endpoint) -> int:
    path = Path("/tmp") / (uuid.uuid4().hex + ".json")
    path.write_text(json.dumps(config), encoding="ascii")
    stack.callback(path.unlink)
    pid, _ = lab.start_xray(stack, path, *address)
    return pid


def peer(stack) -> None:
    origin = lab.LabOrigin(PORT, CLIENT)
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
    start(stack, dict(inbounds=[inbound], outbounds=[dict(protocol="blackhole", tag="deny"), outbound],
                      routing=dict(rules=[route])), EDGE)
    print("READY", flush=True)
    # A completed origin write can still be buffered in either proxy. The
    # controller signals only after the client verified every body and EOF.
    deadline = time.monotonic() + 60
    drained = Path("/tmp/client-verified")
    while not origin.handler_failed.is_set():
        if drained.is_file() and len(origin.tls_outcomes) >= 6:
            break
        if time.monotonic() >= deadline:
            raise lab.EvidenceError("missing client verification or peer completion")
        time.sleep(.05)
    with origin.arrival_lock:
        if (origin.handler_failed.is_set() or len(origin.arrivals) != 4 or len(origin.tls_outcomes) != 6
                or len({src for src, _ in origin.tls_outcomes}) != 6
                or {src for src, n in origin.tls_outcomes if n > 0}
                != {a.upstream_source for _, a in origin.arrivals}
                or sum(n == 0 for _, n in origin.tls_outcomes) != 2):
            raise lab.EvidenceError("missing independent peer receipts")
        for request, arrival in origin.arrivals:
            print(receipt(request, (arrival.upstream_source, EDGE)))


def client() -> None:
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
            exercise(stack, config, password)
    for race in (True, False):
        with contextlib.ExitStack() as stack:
            shared(stack, profiles[0], race)


def shared(stack, config: dict, race: bool) -> None:
    """Hold both callers inside their TLS tunnels, on a single unmodified listener."""
    port = config["inbounds"][0]["port"]
    pid = start(stack, config, (lab.LOOPBACK, port))
    deadline = time.monotonic()+2
    while lab.owned_tcp(pid, "08") and time.monotonic() < deadline:
        time.sleep(.01)
    base = lab.quiet_frame(pid, baseline=True)
    if base.flows:
        raise lab.EvidenceError("unknown prior session")
    profile = hashlib.sha256(json.dumps(config, sort_keys=True).encode("ascii")).hexdigest()
    pre, callers, seen = [], [], []
    gate = threading.Barrier(3, timeout=10)
    paused = threading.Event()
    resume = threading.Event()
    permit = False

    def pause(ingress):
        callers.append(ingress)
        paused.set()
        gate.wait()
        if not resume.wait(10):
            raise lab.EvidenceError("missing shared decision")
        return permit

    def checkpoint() -> list[flow.Frame]:
        frames = [flow.observe(f.binding, lab.tcp_stamp, required_mark=MARK) for f in pre]
        snap = lab.quiet_frame(pid)
        if (snap.stamp.generation != base.stamp.generation
                or lab.owned_tcp(os.getpid()) != {f.binding.ingress for f in pre}):
            raise lab.EvidenceError("shared caller or process changed")
        flow.marked_checkpoint((base.stamp.active, base.stamp.passive),
                               (snap.stamp.active, snap.stamp.passive), snap.flows, pre, frames)
        return frames

    def admit(ingress):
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
        checkpoint()
        return True

    def transfer():
        return lab.download(port, PORT, lab.LOOPBACK, None, first_block=pause,
                            tls_context=ssl.create_default_context(cafile=CERT), before_get=admit)

    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        try:
            first = pool.submit(transfer)
            if not race:
                if not paused.wait(6):
                    raise lab.EvidenceError("missing first shared body")
                seen = checkpoint()
            second = pool.submit(transfer)
            gate.wait()
            if race:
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
        finally:
            resume.set()
        requests = [first.result(), second.result()]
    if race:
        if requests != [None, None]:
            raise lab.EvidenceError("ambiguous request reached HTTP")
        return
    if lab.tcp_stamp(pid) != final or len(set(requests)) != 2 or not all(requests):
        raise lab.EvidenceError("unexpected activity during final transfer")
    for i, request in enumerate(requests):
        initial, end = pre[i], latest[i]
        frames = [initial, *(seen if i == 0 else []), end]
        result = flow.verify(initial.binding, end.binding, frames, EDGE, http=200,
                             received=len(lab.OBJECT), digest=lab.OBJECT_SHA, expected=lab.OBJECT_SHA)
        if (result["status"] != "LAB_ONLY" or result["production_samples"] or result["apply"]
                or result["opens_delta"] != (2 if i == 0 else 0)):
            raise lab.EvidenceError("unexpected shared observation")
        print(receipt(request, initial.binding.dial))


def exercise(stack, config: dict, password: str | None) -> None:
    port = config["inbounds"][0]["port"]
    pid = start(stack, config, (lab.LOOPBACK, port))
    profile = hashlib.sha256(json.dumps(config, sort_keys=True).encode("ascii")).hexdigest()
    generation = lab.tcp_stamp(pid).generation
    frames = []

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
        return True

    task = uuid.uuid4().hex
    request = lab.download(port, PORT, lab.LOOPBACK, None, first_block=check, password=password,
                           tls_context=ssl.create_default_context(cafile=CERT), before_get=check)
    first, last = frames
    result = flow.verify(first.binding, last.binding, frames, EDGE, http=200,
                         received=len(lab.OBJECT), digest=lab.OBJECT_SHA, expected=lab.OBJECT_SHA)
    if not request or result["status"] != "LAB_ONLY" or result["production_samples"] or result["apply"]:
        raise lab.EvidenceError("unexpected marked observation")
    print(receipt(request, first.binding.dial))


if __name__ == "__main__":
    role, = sys.argv[1:]
    iface = {"peer": "cfip1", "client": "cfip0"}[role]
    if ({name for _, name in socket.if_nameindex()} != {"lo", iface}
            or hashlib.sha256(lab.XRAY.read_bytes()).hexdigest() != lab.XRAY_SHA):
        raise SystemExit("unexpected topology or binary")
    if role == "peer":
        with contextlib.ExitStack() as resources:
            peer(resources)
    else:
        client()
