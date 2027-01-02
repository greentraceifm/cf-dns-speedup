"""Session-scoped observation for the disconnected native Xray experiment."""
from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

SCHEMA = "cfip.flow.v2"
BODY = 20 * 1024**2
Endpoint = tuple[str, int]
Connection = tuple[Endpoint, Endpoint]


@dataclass(frozen=True)
class Socket:
    inode: int
    cookie: int
    acked: int
    received: int


@dataclass(frozen=True)
class Binding:
    task: str
    environment: str
    session: str
    generation: tuple[int, int]
    ingress: Connection  # Caller -> listener
    dial: Connection


@dataclass(frozen=True)
class Frame:
    stamp: int
    generation: tuple[int, int]
    ingress: Socket
    dial: Socket
    opens: int
    binding: Binding


@dataclass(frozen=True)
class DeviceSample:
    """Per-tuple counters on the disconnected client's veth and negative controls."""
    binding: Binding
    cookie: int
    ifindex: int
    stamp: int
    sent: int
    received: int
    wrong_device: int
    wrong_port: int


def _clean_counts(row: tuple[int, int, int, int]) -> bool:
    return (len(row) == 4 and row[2:] == (0, 0)
            and all(type(n) is int and 0 <= n <= 100000 for n in row))


def verify_paused_link(start: tuple[int, int, int, int], end: tuple[int, int, int, int]) -> None:
    """The same-address background transfers must not advance the paused test flow."""
    if not _clean_counts(start) or not _clean_counts(end) or start != end:
        raise ValueError("paused_link_changed")


def verify_link_counts(samples: list[tuple[int, int, int, int]]) -> None:
    """Independent packet presence check, not a byte, session or HTTP receipt."""
    if len(samples) != 3 or not all(map(_clean_counts, samples)):
        raise ValueError("link_counts")
    start, block, end = samples
    if not (start[0] < block[0] <= end[0] and start[1] < block[1] < end[1]):
        raise ValueError("link_progress")


def verify_device(first: Frame, last: Frame, samples: list[DeviceSample], ifindex: int) -> None:
    """Check the held socket before GET, at the first block and after EOF.

    The last counters outlive the socket. The independent peer must also
    confirm that the tuple was used by exactly one request in the entire run.
    """
    if (len(samples) != 3 or type(ifindex) is not int or ifindex <= 0
            or first.binding != last.binding or first.generation != first.binding.generation
            or last.generation != first.generation or first.dial.inode != last.dial.inode
            or first.dial.cookie != last.dial.cookie
            or not first.stamp < samples[0].stamp < last.stamp < samples[1].stamp < samples[2].stamp):
        raise ValueError("device_window")
    for row in samples:
        if (row.binding != first.binding or row.cookie != first.dial.cookie or row.ifindex != ifindex
                or any(type(n) is not int or not 0 <= n < 2**64 for n in
                       (row.stamp, row.cookie, row.ifindex, row.sent, row.received, row.wrong_device, row.wrong_port))
                or not 0 < row.cookie < 2**64 - 1 or row.wrong_device or row.wrong_port):
            raise ValueError("device_identity")
    start, block, end = samples
    if (not start.sent < block.sent <= end.sent or not start.received < block.received <= end.received
            or end.received - start.received < BODY):
        raise ValueError("device_progress")


class PendingAck(ValueError):
    """Only a lagging local TCP acknowledgement is eligible for another observation."""


def verify_live_body(before: Frame, block: Frame, held: Frame, peer: Endpoint, *,
                     http: int, received: int, digest: str, expected: str,
                     prior: tuple[Frame, ...] = ()) -> dict:
    """Lab-only pre-close checkpoint. The caller still owes EOF and the independent receipt."""
    proof = verify(before.binding, held.binding, [before, block, *prior, held], peer,
                   http=http, received=received, digest=digest, expected=expected)
    if before.dial.received >= block.dial.received or before.ingress.acked >= block.ingress.acked:
        raise ValueError("missing_first_block_progress")
    if block.dial.received >= held.dial.received or proof["dial_progress"] < BODY:
        raise ValueError("incomplete_live_dial")
    if proof["ingress_progress"] < BODY:
        raise PendingAck("incomplete_live_ack")
    if block.ingress.acked >= held.ingress.acked:
        raise ValueError("missing_final_ack_progress")
    return proof


def held_pair(before: list[Frame], block: list[Frame], capture: Callable[[], list[Frame]],
              peer: Endpoint, bodies: dict[int, dict], expected: str) -> tuple[list[Frame], list[dict]]:
    """Clients are parked after their only GET. Recheck both bindings on every read."""
    if len(before) != 2 or len(block) != 2 or bodies.keys() != {0, 1}:
        raise ValueError("held_pair_scope")
    deadline = time.monotonic() + 1
    history: list[list[Frame]] = [[], []]
    while True:
        held = capture()
        proofs = []
        for i, (start, first, current) in enumerate(zip(before, block, held, strict=True)):
            try:
                proofs.append(verify_live_body(start, first, current, peer, prior=tuple(history[i]),
                                               expected=expected, **bodies[i]))
            except PendingAck:
                pass
            history[i].append(current)
        if time.monotonic() >= deadline:
            raise ValueError("held_capture_timeout")
        if len(proofs) == 2:
            return held, proofs
        time.sleep(.01)
        if time.monotonic() >= deadline:
            raise ValueError("held_ack_timeout")


def shared_checkpoint(frame: Frame, initial: tuple[int, int], current: tuple[int, int],
                      flows: frozenset[tuple[str, Endpoint, Endpoint]],
                      witnessed: tuple[Connection, Socket] | None = None) -> None:
    """Loopback lab only. Account for one independently held, SOCKS-only caller.

    The initial binding must already have passed the strict pre-GET check.
    Each TCP open in this disconnected fixture increments both counters.
    Never subtract unexplained opens, even when both snapshots look identical.
    """
    binding = frame.binding
    original = {(str(frame.ingress.inode), *binding.ingress[::-1]),
                (str(frame.dial.inode), *binding.dial)}
    if (len(original) != 2 or frame.generation != binding.generation or current[0] != frame.opens
            or any(type(n) is not int or n < 0 for n in (*initial, *current))):
        raise ValueError("binding_changed")
    expected = initial
    if witnessed is not None:
        (caller, listener), accepted = witnessed
        if (listener != binding.ingress[1] or caller[0] != "127.0.0.1" or caller == binding.ingress[0]
                or not 0 < accepted.cookie < 2**64-1 or accepted.inode <= 0
                or any(accepted.inode == s.inode or accepted.cookie == s.cookie
                       for s in (frame.ingress, frame.dial))):
            raise ValueError("unverified_open")
        original.add((str(accepted.inode), listener, caller))
        expected = initial[0]+1, initial[1]+1
    if current != expected or flows != original:
        raise ValueError("unaccounted_activity")


def private_dial(ingress: Connection, peer: Endpoint, sockets: set[Connection]) -> Connection:
    """Only for a fresh, single-request lab child. Never infer ownership on a shared PID."""
    inbound = ingress[::-1]
    if inbound not in sockets or len(sockets) != 2:
        raise ValueError("private_scope")
    dial, = sockets - {inbound}
    if dial[1] != peer:
        raise ValueError("peer")
    return dial


@dataclass(frozen=True)
class Ambient:
    """Unpaired sockets in the disconnected veth fixture, never request bindings."""
    generation: tuple[int, int]
    opens: tuple[int, int]
    sockets: dict[Connection, Socket]
    listeners: frozenset[Endpoint]


def background_callers(prior: Ambient, owned: set[Connection], ports: list[int],
                       redirect: tuple[int, int] | None) -> set[Connection]:
    """Recover only the two controlled lab callers for substitution tests, never a dial."""
    local = "127.0.0.1"
    if redirect:
        original, translated = redirect
        if (ports.count(original) != 1 or (local, original) in prior.listeners
                or (local, translated) not in prior.listeners or translated in ports):
            raise ValueError("redirect_scope")
    accepted = {conn for conn in prior.sockets if conn[0] in prior.listeners}
    if len(prior.sockets) != 4 or len(accepted) != 2:
        raise ValueError("missing_background")
    callers = set()
    for listener, src in accepted:
        if src[0] != local or listener[0] != local:
            raise ValueError("nonlocal_background")
        dst = (local, original) if redirect and listener[1] == translated else listener
        callers.add((src, dst))
    if (len(callers) != 2 or not callers <= owned
            or sorted(dst[1] for _, dst in callers) != sorted(ports)):
        raise ValueError("background_caller")
    return callers


def verify_rejected_close(before: Ambient, after: Ambient) -> None:
    """A rejected SOCKS call, its dial and a short local control preceded this baseline."""
    if (before.generation != after.generation or before.listeners != after.listeners
            or len(before.opens) != 2 or any(type(n) is not int or n < 0 for n in (*before.opens, *after.opens))
            or after.opens != (before.opens[0]+3, before.opens[1]+2)
            or len(before.sockets) != 4 or before.sockets.keys() != after.sockets.keys()):
        raise ValueError("unexpected_activity_after_rejection")
    for conn, original in before.sockets.items():
        current = after.sockets[conn]
        if (original.inode != current.inode or original.cookie != current.cookie
                or original.acked > current.acked or original.received > current.received):
            raise ValueError("background_changed_after_rejection")


def ambient_dial(base: Ambient, current: Ambient, ingress: Connection, peer: Endpoint) -> Connection:
    """Identify one new handshake for a subsequent independent peer check.

    This fixture has pinned local listeners, no multiplexing and a single remote edge.
    An old socket may move bytes but cannot disappear or change identity.
    Neither the counters nor the set difference alone prove attribution.
    """
    if (base.generation != current.generation or len(base.opens) != 2
            or any(type(n) is not int or not 0 <= n < 2**64 for n in (*base.opens, *current.opens))
            or current.opens != (base.opens[0]+2, base.opens[1]+1)):
        raise ValueError("unexpected_opens")
    old, now = base.sockets, current.sockets
    if not old or not old.keys() <= now.keys():
        raise ValueError("lost_baseline")
    listeners = base.listeners
    if (listeners != current.listeners or ingress[1] not in listeners
            or any(ip != "127.0.0.1" or type(port) is not int or not 0 < port < 65536
                   for ip, port in listeners)
            or ingress[0] in listeners or peer in listeners):
        raise ValueError("listener_scope")
    if (sum(src in listeners for src, _ in old)*2 != len(old)
            or any((src in listeners) == (dst == peer) or dst in listeners
                   or (src in listeners and dst[0] != "127.0.0.1") for src, dst in old)):
        raise ValueError("unknown_background")
    for attr in ("inode", "cookie"):
        if len({getattr(s, attr) for s in now.values()}) != len(now):
            raise ValueError("duplicate_identity")
    for conn, sock in now.items():
        if (any(type(n) is not int or not 0 <= n < 2**64 for n in vars(sock).values())
                or not sock.inode or not 0 < sock.cookie < 2**64-1):
            raise ValueError("invalid_socket")
        prior = old.get(conn)
        if prior and (prior.inode != sock.inode or prior.cookie != sock.cookie
                      or prior.acked > sock.acked or prior.received > sock.received):
            raise ValueError("background_changed")
    dial = private_dial(ingress, peer, now.keys() - old.keys())
    if dial[0] in listeners:
        raise ValueError("listener_scope")
    return dial


def verify_socks_stage(base: Ambient, accepted: Ambient, ready: Ambient, ingress: Connection,
                       peer: Endpoint, caller: Socket, established: Socket,
                       *, request_inode: int) -> Connection:
    """Disconnected fixture only. Bracket SOCKS CONNECT with observations of both local ends."""
    inbound = ingress[::-1]
    for sock in (caller, established, *accepted.sockets.values()):
        if (any(type(n) is not int or not 0 <= n < 2**64 for n in vars(sock).values())
                or not 0 < sock.inode < 2**32 or not 0 < sock.cookie < 2**64-1):
            raise ValueError("invalid_socket")
    if (accepted.generation != base.generation or accepted.listeners != base.listeners or len(base.opens) != 2
            or any(type(n) is not int for n in accepted.opens)
            or accepted.opens != (base.opens[0]+1, base.opens[1]+1)
            or inbound in base.sockets or accepted.sockets.keys() != base.sockets.keys() | {inbound}
            or any(ip != "127.0.0.1" for ip, _ in ingress)):
        raise ValueError("unconfirmed_accept")
    dial = ambient_dial(base, ready, ingress, peer)
    if (type(request_inode) is not int or caller.inode != request_inode
            or any(caller.inode == s.inode or caller.cookie == s.cookie for s in ready.sockets.values())):
        raise ValueError("caller_identity")
    for conn, previous in accepted.sockets.items():
        current = ready.sockets[conn]
        if conn in base.sockets:
            prior = base.sockets[conn]
            if prior.acked > previous.acked or prior.received > previous.received:
                raise ValueError("background_changed")
        if ((previous.inode, previous.cookie) != (current.inode, current.cookie)
                or previous.acked > current.acked or previous.received > current.received):
            raise ValueError("socket_changed")
    for initial, final in ((caller, established), (accepted.sockets[inbound], ready.sockets[inbound])):
        if ((initial.inode, initial.cookie) != (final.inode, final.cookie)
                or not 0 < initial.acked < final.acked or not 0 < initial.received < final.received):
            raise ValueError("socks_progress")
    return dial


def new_local_pair(prior: set[Connection], current: set[Connection], endpoints: dict[Connection, Socket]) -> None:
    """The lab owns both descriptors. An older pair cannot explain a later short open."""
    if len(endpoints) != 2 or not prior <= current or current - prior != endpoints.keys():
        raise ValueError("local_pair")
    left, right = endpoints
    if (len(left) != 2 or left != right[::-1]
            or any(addr != "127.0.0.1" or type(port) is not int or not 0 < port < 65536 for addr, port in left)):
        raise ValueError("local_pair")


def verify_local_open(bound: Frame, before: Ambient, after: Ambient, endpoints: dict[Connection, Socket],
                      prior: set[Connection], current: set[Connection]) -> None:
    """Lab only. Account for a separate loopback pair held across an already bound transfer."""
    binding = bound.binding
    if (before.generation != binding.generation or after.generation != before.generation
            or before.listeners != after.listeners or binding.ingress[1] not in before.listeners
            or bound.generation != binding.generation or before.sockets.keys() != after.sockets.keys()
            or len(before.opens) != 2 or len(after.opens) != 2
            or any(type(n) is not int or n < 0 for n in (*before.opens, *after.opens))
            or before.opens[0] != bound.opens or after.opens != (before.opens[0]+1, before.opens[1]+1)):
        raise ValueError("unaccounted_activity")
    new_local_pair(prior, current, endpoints)
    if set(next(iter(endpoints))).intersection(ep for conn in before.sockets for ep in conn):
        raise ValueError("local_pair")
    all_sockets = [*endpoints.values(), *after.sockets.values()]
    if (any(type(s.inode) is not int or not 0 < s.inode < 2**32
            or type(s.cookie) is not int or not 0 < s.cookie < 2**64-1 for s in all_sockets)
            or len({s.inode for s in all_sockets}) != len(all_sockets)
            or len({s.cookie for s in all_sockets}) != len(all_sockets)):
        raise ValueError("local_identity")
    for conn, original in ((binding.ingress[::-1], bound.ingress), (binding.dial, bound.dial),
                           *before.sockets.items()):
        observed = after.sockets.get(conn)
        if (not observed or original.inode != observed.inode or original.cookie != observed.cookie
                or original.acked > observed.acked or original.received > observed.received):
            raise ValueError("proxy_changed")


def verify_peer_pair(streams: dict[str, list[Frame]], source: str, edge: Endpoint, origin: Endpoint) -> None:
    """Lab peer only: verify both sides of the address-preserving forwarder, not a tunnel."""
    if len(streams) != 2 or origin[0] != "127.0.0.1":
        raise ValueError("peer_scope")
    generations, cookies, inodes, connections = set(), set(), set(), set()
    for session, frames in streams.items():
        if len(frames) != 3 or not re.fullmatch("[0-9a-f]{32}", session):
            raise ValueError("peer_checkpoints")
        first, block, end = frames
        binding = first.binding
        if (session != binding.session or binding.ingress[0][0] != source or binding.ingress[1] != edge
                or binding.dial[0][0] != origin[0] or binding.dial[1] != origin):
            raise ValueError("peer_path")
        generations.add(binding.generation)
        connections.update((binding.ingress, binding.dial))
        for frame in frames:
            if frame.binding != binding or frame.generation != binding.generation:
                raise ValueError("peer_identity")
            for sock in (frame.ingress, frame.dial):
                if (any(type(n) is not int or not 0 <= n < 2**64 for n in vars(sock).values())
                        or not 0 < sock.cookie < 2**64-1 or not sock.inode):
                    raise ValueError("peer_socket")
                cookies.add(sock.cookie)
                inodes.add(sock.inode)
        for a, b in ((first, block), (block, end)):
            if (not a.stamp < b.stamp or a.opens > b.opens
                    or a.ingress.received >= b.ingress.received or a.dial.received >= b.dial.received
                    or a.ingress.acked > b.ingress.acked or a.dial.acked > b.dial.acked):
                raise ValueError("peer_progress")
            for left, right in ((a.ingress, b.ingress), (a.dial, b.dial)):
                if (left.inode, left.cookie) != (right.inode, right.cookie):
                    raise ValueError("peer_reuse")
        if end.dial.received-first.dial.received < BODY or end.ingress.acked <= first.ingress.acked:
            raise ValueError("peer_body")
    if len(generations) != 1 or any(len(values) != 4 for values in (cookies, inodes, connections)):
        raise ValueError("peer_shared_or_restarted")


def peer_bindings(replies: list[tuple[Connection, list[str], list[str]]],
                  tasks: dict[Connection, str], environment: str, generation: tuple[int, int],
                  source: str, peer: Endpoint, owned: set[Connection]) -> dict[Connection, Binding]:
    """Disconnected lab only: two simultaneous callers with address-preserving TLS receipts.

    Each reply is read on its own caller before GET, not inferred from open
    order. The peer's independent completion log must still match both IDs.
    """
    if (len(replies) != 2 or len(tasks) != 2 or len(set(tasks.values())) != 2
            or not all(tasks.values()) or not environment or len(generation) != 2
            or any(type(n) is not int or n <= 0 for n in generation)):
        raise ValueError("pair_scope")
    bindings = {}
    ids = set()
    expected = set()
    for ingress, tokens, sources in replies:
        if (ingress not in tasks or ingress in bindings or ingress[0][0] != "127.0.0.1"
                or ingress[1][0] != "127.0.0.1" or len(tokens) != 1 or len(sources) != 1
                or not re.fullmatch("[0-9a-f]{32}", tokens[0]) or tokens[0] in ids):
            raise ValueError("pair_receipt")
        match = re.fullmatch(re.escape(source) + r":([1-9][0-9]{0,4})", sources[0])
        if not match or int(match[1]) > 65535:
            raise ValueError("pair_source")
        dial = ((source, int(match[1])), peer)
        bindings[ingress] = Binding(tasks[ingress], environment, tokens[0], generation, ingress, dial)
        expected.update((ingress[::-1], dial))
        ids.add(tokens[0])
    if len(expected) != 4 or owned != expected:
        raise ValueError("pair_sockets")
    return bindings


def marked_checkpoint(baseline: tuple[int, int], current: tuple[int, int],
                      held: frozenset[tuple[str, Endpoint, Endpoint]],
                      first: list[Frame], latest: list[Frame]) -> None:
    """Disconnected veth only, starting empty with one TLS handshake at a time.

    One local TCP accept and two active opens per caller. Each earlier caller
    must already have its own witnessed pre-GET binding. Never infer a pairing
    from an arbitrary set of existing sockets or their byte deltas.
    """
    if (len(first) not in (1, 2) or len(first) != len(latest) or len(baseline) != 2
            or any(type(v) is not int or v < 0 for v in (*baseline, *current))
            or current != (baseline[0]+2*len(first), baseline[1]+len(first))):
        raise ValueError("unexpected_opens")
    base = first[0].binding
    identities, cookies, expected = set(), set(), set()
    previous = 0
    for i, (pre, frame) in enumerate(zip(first, latest), 1):
        b = pre.binding
        if (any(type(n) is not int for n in (pre.opens, frame.opens, pre.stamp, frame.stamp))
                or pre.opens != baseline[0]+2*i or frame.opens != current[0]
                or not previous < pre.stamp <= frame.stamp or frame.stamp < first[-1].stamp
                or pre.generation != base.generation or frame.generation != base.generation
                or pre.binding != frame.binding or b.generation != base.generation
                or not b.task or not b.session or not b.environment or b.environment != base.environment
                or b.ingress[1] != base.ingress[1] or b.dial[1] != base.dial[1]
                or b.dial[0][0] != base.dial[0][0]):
            raise ValueError("binding_changed")
        previous = pre.stamp
        for original, now, conn in ((pre.ingress, frame.ingress, b.ingress[::-1]),
                                    (pre.dial, frame.dial, b.dial)):
            if (any(type(n) is not int or not 0 <= n < 2**64
                    for s in (original, now) for n in vars(s).values())
                    or original.cookie != now.cookie or original.inode != now.inode
                    or not 0 < now.cookie < 2**64-1 or not 0 < now.inode < 2**32
                    or now.inode in identities or now.cookie in cookies
                    or original.received > now.received or original.acked > now.acked):
                raise ValueError("socket_changed")
            identities.add(now.inode)
            cookies.add(now.cookie)
            expected.add((str(now.inode), *conn))
    for values in ((f.binding.task for f in first), (f.binding.session for f in first),
                   (f.binding.ingress for f in first), (f.binding.dial for f in first)):
        if len(set(values)) != len(first):
            raise ValueError("reused_binding")
    if held != expected:
        raise ValueError("unaccounted_activity")


def marked_retirement(baseline: tuple[int, int], first: list[Frame], overlap: list[Frame],
                      prior: frozenset[tuple[str, Endpoint, Endpoint]], completed: Binding,
                      current: tuple[int, int], held: frozenset[tuple[str, Endpoint, Endpoint]],
                      callers: set[Connection], survivor: Frame, *, completed_at: int,
                      prior_survivor: Frame | None = None) -> None:
    """Lab only. One independently completed background request, one held TLS client.

    Both bindings must have been observed together before the close. Never
    infer a mapping by subtracting unobserved sockets from a later snapshot.
    The receiver must still confirm both requests after the experiment.
    """
    if (len(first) != 2 or len(overlap) != 2 or completed != first[0].binding
            or type(completed_at) is not int):
        raise ValueError("unwitnessed_close")
    marked_checkpoint(baseline, current, prior, first, overlap)
    if not first[1].stamp < overlap[0].stamp < overlap[1].stamp < completed_at:
        raise ValueError("close_order")
    previous = overlap[1]
    target = previous.binding
    expected = frozenset({(str(previous.ingress.inode), *target.ingress[::-1]),
                          (str(previous.dial.inode), *target.dial)})
    if held != expected or callers != {target.ingress}:
        raise ValueError("unaccounted_close")
    last_stamp = completed_at
    for frame in ([prior_survivor, survivor] if prior_survivor is not None else [survivor]):
        if (frame.binding != target or frame.generation != target.generation
                or type(frame.opens) is not int or frame.opens != current[0]
                or type(frame.stamp) is not int or frame.stamp <= last_stamp):
            raise ValueError("survivor_changed")
        for old, new in ((previous.ingress, frame.ingress), (previous.dial, frame.dial)):
            if (any(type(n) is not int or not 0 <= n < 2**64 for n in vars(new).values())
                    or old.inode != new.inode or old.cookie != new.cookie
                    or old.acked > new.acked or old.received > new.received):
                raise ValueError("survivor_socket")
        previous, last_stamp = frame, frame.stamp
    if prior_survivor is not None and (survivor.ingress.acked <= prior_survivor.ingress.acked
                                       or survivor.dial.received <= prior_survivor.dial.received):
        raise ValueError("no_survivor_progress")


def lookup(connection: Connection, *, required_mark: int | None = None) -> Socket:
    args = [str(v) for endpoint in connection for v in endpoint]
    if required_mark is not None:
        if type(required_mark) is not int or not 0 < required_mark < 2**32:
            raise ValueError("invalid_mark")
        args.append(str(required_mark))
    proc = subprocess.run(["/lab/cfip-diag-v2", *args], timeout=2, capture_output=True)
    if proc.returncode in (8, 9):
        raise ValueError("mark_unavailable" if proc.returncode == 8 else "mark_mismatch")
    if proc.returncode or not re.fullmatch(rb"[1-9]\d{0,9} [1-9]\d{0,19} \d{1,20} \d{1,20}\n", proc.stdout):
        raise ValueError("socket_unavailable")
    return Socket(*map(int, proc.stdout.split()))


def observe(binding: Binding, stamp, *, required_mark: int | None = None) -> Frame:
    """Check both owners around the exact inet_diag queries, including PID reuse."""
    pid = binding.generation[0]

    def owners() -> set[str]:
        links = set()
        for fd in Path(f"/proc/{pid}/fd").iterdir():
            try:
                links.add(os.readlink(fd))
            except FileNotFoundError:
                # An unrelated socket may close. Both required inodes must survive.
                continue
        return links

    before = stamp(pid)
    prior = owners()
    ingress = lookup(binding.ingress[::-1])
    dial = lookup(binding.dial, required_mark=required_mark)
    present = owners() & prior
    after = stamp(pid)
    if (before.generation != binding.generation or after.generation != binding.generation
            or any(f"socket:[{s.inode}]" not in present for s in (ingress, dial))):
        raise ValueError("socket_owner")
    return Frame(time.monotonic_ns(), after.generation, ingress, dial, after.active, binding)


def verify(start: Binding, end: Binding, frames: list[Frame], peer: Endpoint,
           *, http: int, received: int, digest: str, expected: str) -> dict:
    """Bindings must be independently resolved from the entire native log window.

    No heuristic assignment from byte counts. No raw endpoints in the receipt.
    """
    if (start != end or not start.task or not start.session or not start.environment
            or start.dial[1] != peer or start.ingress[0][0] != "127.0.0.1"
            or start.ingress[1][0] != "127.0.0.1" or len(frames) < 2):
        raise ValueError("attribution_unavailable")
    if (type(http) is not int or type(received) is not int or http != 200 or received != BODY
            or not re.fullmatch("[0-9a-f]{64}", expected) or digest != expected):
        raise ValueError("incomplete_body")
    for f in frames:
        if (f.binding != start or f.generation != start.generation or f.ingress.cookie == f.dial.cookie
                or f.ingress.inode == f.dial.inode or type(f.stamp) is not int or f.stamp <= 0
                or type(f.opens) is not int or f.opens < 0):
            raise ValueError("identity")
        for s in (f.ingress, f.dial):
            if (not all(type(v) is int and 0 <= v < 2**64 for v in vars(s).values())
                    or not s.inode or not 0 < s.cookie < 2**64-1):
                raise ValueError("socket")
    for a, b in zip(frames, frames[1:]):
        if a.stamp >= b.stamp or a.opens > b.opens:
            raise ValueError("clock_or_counter")
        for left, right in ((a.ingress, b.ingress), (a.dial, b.dial)):
            if (left.inode != right.inode or left.cookie != right.cookie
                    or left.acked > right.acked or left.received > right.received):
                raise ValueError("reused_or_reset")
    first, last = frames[0], frames[-1]
    progress = (last.ingress.acked-first.ingress.acked, last.dial.received-first.dial.received)
    # First sample follows the first 64 KiB block. Second precedes final close.
    if not all(0 < n <= BODY*5//4 for n in progress):
        raise ValueError("no_progress")
    encoded = json.dumps([vars(start), frames, digest], default=vars, sort_keys=True).encode("ascii")
    return dict(schema=SCHEMA, status="LAB_ONLY", apply=False, production_samples=0,
                global_quiet=last.opens == first.opens,
                flow_sha256=hashlib.sha256(encoded).hexdigest(), frames=len(frames),
                opens_delta=last.opens-first.opens, ingress_progress=progress[0], dial_progress=progress[1])
