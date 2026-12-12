"""Private guest probe. The host entry point is test-passwall-generator-fullsystem.py."""

import sys

sys.dont_write_bytecode = True
import hashlib
from pathlib import Path
import subprocess


def isolation_guard():
    seed = Path("/tmp/seed")
    shell = seed / "test-passwall-generator-fullsystem-guest.sh"
    probe = seed / "test-passwall-generator-fullsystem-guest.py"
    try:
        product = b"PWGen-OpenWrt-Offline-25.12.5\n"
        if Path("/sys/class/dmi/id/product_name").read_bytes() != product:
            return False
        if Path(__file__).resolve() != probe or not Path("/dev/vdb").is_block_device():
            return False
        rows = [line.split() for line in Path("/proc/self/mountinfo").read_text().splitlines()]
        mounts = [row for row in rows if row[4] == str(seed)]
        if len(mounts) != 1:
            return False
        row = mounts[0]
        if (row[2] != Path("/sys/block/vdb/dev").read_text().strip() or row[3] != "/" or
                "ro" not in row[5].split(",") or row[-3:-1] != ["ext4", "/dev/vdb"] or
                "ro" not in row[-1].split(",") or Path("/sys/block/vdb/ro").read_text().strip() != "1"):
            return False
        if (seed / ".fixture").read_bytes() != product:
            return False
        manifest = (seed / "pinned").read_text().splitlines()
        for script in (shell, probe):
            if script.resolve() != script or not script.is_file():
                return False
            expected = hashlib.sha256(script.read_bytes()).hexdigest() + "  " + script.name
            if manifest.count(expected) != 1:
                return False
        # Recheck the boot, network and package invariants before touching UCI.
        return subprocess.run(["/bin/sh", shell, "--guard-only"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except (OSError, UnicodeError, IndexError, RuntimeError):
        return False


if not isolation_guard():
    raise SystemExit(64)


from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import ExitStack
import json
import re
import runpy
import socket
import threading
import time
from types import SimpleNamespace
import uuid


SEED = Path("/tmp/seed")
UCI = Path("/etc/config/passwall")
EXTRA = 29080
lab = SimpleNamespace(**runpy.run_path("/lab/test-xray-client-route.py"))
runtime = runpy.run_path(str(SEED / "test-passwall-generator-runtime.py"))


def check(condition, reason):
    if not condition:
        raise AssertionError(reason)


def cmd(*args):
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, text=True, timeout=180)


def listening(port):
    try:
        with socket.create_connection((lab.LOOPBACK, port), timeout=.5):
            return True
    except OSError:
        return False


def owner():
    for _ in range(60):
        for proc in Path("/proc").glob("[0-9]*"):
            try:
                args = (proc / "cmdline").read_bytes().decode().strip("\0").split("\0")
            except (OSError, UnicodeError):
                continue
            if "-c" in args and "xray" in args[0] and args[-1].startswith("/tmp/etc/passwall/"):
                path = Path(args[-1])
                if path.is_file() and ((lab.LOOPBACK, lab.ORDINARY_PORT), ("0.0.0.0", 0)) in lab.owned_tcp(int(proc.name), "0A"):
                    return int(proc.name), path
        time.sleep(.25)
    raise AssertionError("init_xray_listener_missing")


def rules():
    return cmd("nft", "-s", "list", "table", "inet", "passwall")


def table_state(text):
    # nft lists independent named sets in creation order. Compare their full
    # definitions by name. Preserve every other line, including chain order.
    sets = {}

    def index(match):
        name = match[1]
        check(name not in sets, "duplicate_named_set")
        sets[name] = match[0].rstrip("\n")
        return ""

    remainder = re.sub(r"^\tset (\w+) \{\n(?:^\t\t[^\n]*\n)*^\t\}\n(?:\n)?", index, text, flags=re.M)
    check(sets and "\tset " not in remainder, "unparsed_named_set")
    return sets, remainder


def generated_files():
    root = Path("/tmp/etc/passwall")
    return {path.relative_to(root) for path in root.rglob("*.json") if path.is_file()}


def objects(origin, *ports):
    for port in ports:
        receipt = lab.download(port, origin.server_port, None, None)
        check(len(origin.received(receipt)) == 1, "missing_fixed_object_receipt")


class BodyGate(threading.Event):
    def wait(self, timeout=None):
        # The ordinary fixture's short timeout targets its hot-reload test.
        check(super().wait(220), "origin_gate_expired")
        return True


def cross_reload(origin, phase):
    """One ordinary stream, held at both ends. No retries or reconnections."""
    first = threading.Event()
    resume = threading.Event()
    gate = BodyGate()
    origin.fixed_gate = gate

    def first_block(_):
        first.set()
        check(resume.wait(210), "client_gate_expired")

    with ThreadPoolExecutor(max_workers=1) as pool:
        old = pool.submit(lab.download, lab.ORDINARY_PORT, origin.server_port, None, None, first_block)
        try:
            check(first.wait(15), "ordinary_first_block_missing")
            check(not old.done() and not gate.is_set(), "download_not_in_flight")
            cmd("/etc/init.d/passwall", "reload")
            resume.set()
            # Observe the old socket while the origin still withholds all
            # remaining bytes. A short observation timeout is inconclusive.
            done, _ = wait([old], timeout=1)
            cut_while_held = bool(done)
        finally:
            resume.set()
            gate.set()
            origin.fixed_gate = None
        try:
            receipt = old.result(timeout=45)
            check(len(origin.received(receipt)) == 1, "held_object_receipt_missing")
            result = "complete_sha256"
        except ConnectionError as exc:
            if isinstance(exc, ConnectionResetError):
                result = "reset"
            elif str(exc) == "early end of stream":
                result = "eof"
            else:
                raise
        print(f"LAB_OK phase={phase} first_bytes={len(lab.CHUNK)} old_connection={result} "
              f"ended_before_body_release={int(cut_while_held)}")


def run():
    work = Path("/tmp/pw-lab-evidence")
    work.mkdir()
    runtime["make_test_ca"].__globals__["WORK"] = work
    identity = str(uuid.uuid4())
    cmd("uci", "set", f"passwall.node_a.uuid={identity}")
    cmd("uci", "set", "passwall.node_a.tls_pinSHA256=" + runtime["make_test_ca"]())
    cmd("uci", "set", "passwall.node_a.tls_CertByName=cfip.test")
    cmd("uci", "commit", "passwall")
    cmd("uci", "add_list", "dhcp.@dnsmasq[0].server=127.0.0.1#19153")
    cmd("uci", "commit", "dhcp")
    saved = UCI.read_bytes()
    with ExitStack() as stack:
        origin = lab.LabOrigin()
        stack.callback(origin.server_close)
        threading.Thread(target=origin.serve_forever, daemon=True).start()
        stack.callback(origin.shutdown)
        runtime["serve_edge"](lab, stack, identity, origin)
        cmd("/etc/init.d/passwall", "start")
        p1, path = owner()
        original = json.loads(path.read_bytes())
        base_files = generated_files()
        r1 = rules()
        fw4 = cmd("nft", "-s", "list", "table", "inet", "fw4")
        check("PSW_" in r1 and "18980" in r1 and "18981" not in r1, "baseline_firewall")
        check(not listening(EXTRA), "baseline_extra_open")
        objects(origin, lab.ORDINARY_PORT)
        print("LAB_OK baseline_init_wss ordinary_object_sha256 baseline_firewall")
        UCI.write_bytes(saved + b"\nconfig socks 'fixture_extra'\n option enabled '1'\n option node 'node_a'\n"
                        b" option bind_local '1'\n option port '29080'\n option log '0'\n")
        cmd("uci", "set", "passwall.base.socks_enabled=1")
        cmd("uci", "set", "passwall.@global_forwarding[0].tcp_redir_ports=18981")
        cmd("uci", "commit", "passwall")
        cross_reload(origin, "enhance")
        p2, _ = owner()
        r2 = rules()
        check(p2 != p1 and "18981" in r2 and "18980" not in r2, "changed_pid_or_firewall")
        check(bool(generated_files() - base_files), "extra_generated_file_missing")
        objects(origin, lab.ORDINARY_PORT, EXTRA)
        print("LAB_OK enhanced_pid_changed firewall_changed ordinary_and_extra_sha256")
        UCI.write_bytes(saved)
        cross_reload(origin, "restore")
        p3, path3 = owner()
        check(p3 != p2 and path3 == path, "restored_owner")
        objects(origin, lab.ORDINARY_PORT)
        print("LAB_OK restored_pid_changed ordinary_object_sha256")
        check(not listening(EXTRA), "extra_listener_still_open")
        check(UCI.read_bytes() == saved, "uci_bytes_differ")
        check(json.loads(path3.read_bytes()) == original, "generated_json_differs")
        check(generated_files() == base_files, "generated_file_inventory_differs")
        r3 = rules()
        check(table_state(r3) == table_state(r1), "stateless_nft_differs")
        check(cmd("nft", "-s", "list", "table", "inet", "fw4") == fw4, "fw4_stateless_text_differs")
        print("LAB_OK restored_uci_bytes generated_json files_equal passwall_nft extra_closed fw4_equal "
              f"passwall_nft_text_equal={int(r1 == r3)}")


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        # Never include a subprocess's arguments, service logs or fixture IDs.
        where = exc.__traceback__
        while where.tb_next:
            where = where.tb_next
        label = str(exc) if type(exc) is AssertionError and str(exc).isidentifier() else type(exc).__name__
        print(f"LAB_FAIL {label} at={Path(where.tb_frame.f_code.co_filename).name}:{where.tb_lineno}")
        raise SystemExit(1)
