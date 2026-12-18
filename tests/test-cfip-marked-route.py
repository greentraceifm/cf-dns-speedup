"""Two disconnected CI namespaces. Only the client can inspect SO_MARK."""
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
    deadline = time.monotonic() + 55
    while len(origin.tls_outcomes) < 2 and time.monotonic() < deadline and not origin.handler_failed.is_set():
        time.sleep(.05)
    with origin.arrival_lock:
        if (origin.handler_failed.is_set() or len(origin.arrivals) != 2 or len(origin.tls_outcomes) != 2
                or len({a.upstream_source for _, a in origin.arrivals}) != 2
                or any(n <= 0 for _, n in origin.tls_outcomes)):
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
