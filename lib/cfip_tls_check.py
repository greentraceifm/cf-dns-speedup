"""One TLS 1.3 handshake on the fixed VM36 diagnostic connection, without HTTP."""
import base64
import hashlib
import os
import ssl
import subprocess
import sys
from typing import BinaryIO

HOST = "greentrace-speedtest.pages.dev"
VM36 = "/home/ubuntu/.openclaw/tools/cfip-vm36-ssh.sh"
CA = "/etc/ssl/certs/ca-certificates.crt"


def tls_client() -> tuple[ssl.SSLObject, ssl.MemoryBIO, ssl.MemoryBIO]:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=CA)
    context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
    context.set_alpn_protocols(["http/1.1"])
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    return context.wrap_bio(incoming, outgoing, server_hostname=HOST), incoming, outgoing


def flight(stream: BinaryIO, kind: bytes, data: bytes) -> None:
    if not 5 < len(data) <= 2048:
        raise ValueError("flight size")
    stream.write(kind + b" " + base64.b64encode(data) + b"\n")
    stream.flush()


def handshake(reader: BinaryIO, writer: BinaryIO) -> bool | None:
    """None means VM36 declined to forward the first client flight."""
    client, incoming, outgoing = tls_client()
    try:
        client.do_handshake()
    except ssl.SSLWantReadError:
        flight(writer, b"HELLO", outgoing.read())
    else:
        raise ValueError("initial state")
    total = 0
    for index in range(12):
        line = reader.readline(23000)
        if index == 0 and line == b"PREHELLO_UNSTABLE\n":
            return None
        if line == b"TLS_UNCONFIRMED\n":
            return False
        if not line.endswith(b"\n"):
            raise ValueError("record framing")
        tag, kind, encoded = line[:-1].split(b" ")
        if tag != b"RECORD" or kind not in (b"20", b"22", b"23"):
            raise ValueError("record type")
        body = base64.b64decode(encoded, validate=True)
        total += 5 + len(body)
        if not 0 < len(body) <= 16640 or total > 49152:
            raise ValueError("record size")
        incoming.write(bytes([int(kind), 3, 3]) + len(body).to_bytes(2, "big") + body)
        try:
            client.do_handshake()
        except ssl.SSLWantReadError:
            # Do not support renegotiation or a second ClientHello.
            if outgoing.pending:
                raise ValueError("extra flight")
            writer.write(b"MORE\n")
            writer.flush()
            continue
        if client.version() != "TLSv1.3" or client.selected_alpn_protocol() != "http/1.1":
            raise ValueError("negotiation")
        flight(writer, b"FINISH", outgoing.read())
        return True
    raise ValueError("record count")


def observe(reader: BinaryIO, writer: BinaryIO) -> bytes:
    first = reader.readline(80)
    if first != b"TLS_READY\n":
        if first not in (b"INCONCLUSIVE\n", b"TLS_CODEC_UNAVAILABLE\n",
                         b"INGRESS_LOCK_UNAVAILABLE\n", b"HEALTH_WINDOW_UNAVAILABLE\n",
                         b"PRECONNECT_UNSTABLE\n", b"CONNECT_UNCONFIRMED\n"):
            raise ValueError("unexpected start")
        return first
    try:
        completed = handshake(reader, writer)
        if completed is None:
            return b"PREHELLO_UNSTABLE\n"
        if not completed:
            return b"TLS_UNCONFIRMED\n"
    except (ValueError, ssl.SSLError):
        writer.write(b"STOP\n")
        writer.flush()
        if reader.readline(80) != b"TLS_UNCONFIRMED\n":
            raise ValueError("unconfirmed abort") from None
        return b"TLS_UNCONFIRMED\n"
    result = reader.readline(80)
    if result == b"TLS_UNCONFIRMED\n":
        return result
    if result not in (b"LOCAL_TLS_DELTA_OBSERVED\n", b"OUTBOUND_DELTA_AMBIGUOUS\n",
                      b"OUTBOUND_TRANSITION\n", b"OUTBOUND_SAME_PEER_CONFLICT\n",
                      b"OUTBOUND_IDENTITY_REUSED\n", b"OUTBOUND_BASELINE_LOST\n",
                      b"OUTBOUND_OTHER_ADDED\n", b"OUTBOUND_NO_NEW_EDGE\n",
                      b"OUTBOUND_POST_UNREADABLE\n", b"OUTBOUND_FINAL_UNREADABLE\n",
                      b"OUTBOUND_FINAL_CHANGED\n",
                      b"OUTBOUND_EARLY_CONFLICT\n", b"OUTBOUND_EARLY_UNCONFIRMED\n",
                      b"OUTBOUND_EARLY_TRANSITION\n", b"OUTBOUND_EARLY_IDENTITY_REUSED\n",
                      b"OUTBOUND_EARLY_BASELINE_LOST\n", b"OUTBOUND_EARLY_OTHER_ADDED\n",
                      b"OUTBOUND_EARLY_NO_NEW_EDGE\n", b"OUTBOUND_EARLY_UNREADABLE\n",
                      b"OUTBOUND_EARLY_SOCKET_UNCONFIRMED\n",
                      b"OUTBOUND_HANDSHAKE_CHANGED\n",
                      b"OUTBOUND_TUPLE_UNCONFIRMED\n", b"OPEN_COUNT_AMBIGUOUS\n"):
        raise ValueError("unexpected result")
    # No authenticated server response to our Finished was read.
    return b"TLS_CLIENT_VERIFIED " + result


def finish(proc: subprocess.Popen, timeout: float = 5) -> None:
    proc.stdin.close()
    if proc.wait(timeout=timeout):
        raise ValueError("incomplete cleanup")
    # An inherited pipe can outlive the wrapper. Require EOF, including any
    # bytes buffered by readline, without waiting on another process.
    os.set_blocking(proc.stdout.fileno(), False)
    if proc.stdout.read(1) != b"":
        raise ValueError("unconfirmed channel close")


def main() -> None:
    payload = sys.stdin.buffer.read(1024 * 1024)
    if (len(sys.argv) != 2 or hashlib.sha256(payload).hexdigest() != sys.argv[1]
            or not payload.startswith(b"exec timeout ") or not payload.endswith(b"\nCFIP_IMAGE\n")):
        raise ValueError("diagnostic framing")
    with subprocess.Popen([VM36, "--stdin"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin", "HOME": os.environ["HOME"]}) as proc:
        try:
            proc.stdin.write(payload)
            proc.stdin.flush()
            result = observe(proc.stdout, proc.stdin)
            finish(proc)
        finally:
            if proc.poll() is None:
                proc.kill()
    sys.stdout.buffer.write(result)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError):
        raise SystemExit("TLS diagnostic unavailable") from None
