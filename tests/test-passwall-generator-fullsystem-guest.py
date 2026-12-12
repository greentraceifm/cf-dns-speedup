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
import threading
import time
from types import SimpleNamespace
import uuid


SEED = Path("/tmp/seed")
UCI = Path("/etc/config/passwall")
EXTRA = 29080
WORK = Path("/tmp/pw-lab-evidence")
lab = SimpleNamespace(**runpy.run_path("/lab/test-xray-client-route.py"))
runtime = runpy.run_path(str(SEED / "test-passwall-generator-runtime.py"))


def check(condition, reason):
    if not condition:
        raise AssertionError(reason)


def cmd(*args):
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, text=True, timeout=180)


def listening(port):
    for family in ("tcp", "tcp6"):
        for line in Path("/proc/net", family).read_text().splitlines()[1:]:
            row = line.split()
            if row[3] == "0A" and int(row[1].split(":")[1], 16) == port:
                return True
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


def exercise_recovery(pid, saved, ports):
    # The short-lived observer lives inside the offline guest, independently
    # of the paired client. Restore the saved UCI after the client exits.
    backup = WORK / "saved-uci"
    backup.write_bytes(saved)
    observer = r"""
set -eu
test -d /proc/"$1"
echo ready
while test -d /proc/"$1"; do sleep 1; done
/etc/init.d/passwall stop
cp "$2" /etc/config/passwall
/etc/init.d/passwall start
"""
    with subprocess.Popen(["/bin/sh", "-ec", observer, "observer", str(pid), str(backup)],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as recovery:
        try:
            check(recovery.stdout.readline() == b"ready\n", "recovery_not_armed")
            check(owner()[0] == pid, "wrong_fixture_owner")
            cmd("kill", "-KILL", str(pid))
            recovery.communicate(timeout=380)
            check(recovery.returncode == 0, "recovery_failed")
        finally:
            if recovery.poll() is None:
                recovery.kill()
    check(not any(listening(port) for port in ports), "restored_lane_open")
    check(owner()[0] != pid, "paired_process_not_replaced")


def exercise_startup(origin, upstream, saved, path, baseline, initial_files, firewall, fw4):
    # This executable exists only in the disposable guest. Feed the original
    # config to Xray if generation changed or validation failed.
    launcher = WORK / "fixture-xray"
    launcher.write_text(r"""#!/bin/sh
set -eu
work=/tmp/pw-lab-evidence
if [ "$#" = 3 ] && [ "$1" = run ] && [ "$2" = -c ] && [ "$3" = "$(cat "$work/path")" ]; then
    umask 077
    if python3 -IB -c 'import json,sys; sys.exit(json.load(open(sys.argv[1])) != json.load(open(sys.argv[2])))' "$3" "$work/original" &&
            /usr/bin/xray run -test -c "$work/pair.json" >/dev/null 2>&1 &&
            cp "$work/pair.json" "$3.pair.json"; then
        echo paired > "$work/decision"
        exec /usr/bin/xray run -c "$3.pair.json"
    fi
    echo fallback > "$work/decision"
fi
exec /usr/bin/xray "$@"
""")
    launcher.chmod(0o700)
    (WORK / "path").write_text(str(path))
    (WORK / "original").write_bytes(path.read_bytes())
    pair = WORK / "pair.json"
    decision = WORK / "decision"
    cmd("/etc/init.d/passwall", "stop")
    cmd("uci", "set", f"passwall.@global_app[0].xray_file={launcher}")
    cmd("uci", "commit", "passwall")
    # A truncated optional profile must not take the ordinary listener down.
    pair.write_bytes(b"{")
    cmd("/etc/init.d/passwall", "start")
    _, fallback_path = owner()
    check(decision.read_text().strip() == "fallback" and fallback_path == path, "startup_fallback_missing")
    check(json.loads(path.read_bytes()) == baseline, "fallback_baseline_differs")
    check(not any(listening(lane.listener[1]) for lane in lab.FIXED_LANES), "fallback_lane_open")
    objects(origin, lab.ORDINARY_PORT)
    print("LAB_OK startup_invalid_profile ordinary_fallback_sha256 restricted_closed")
    cmd("/etc/init.d/passwall", "stop")
    decision.unlink()
    passwords = {lane.listener[1]: uuid.uuid4().hex for lane in lab.FIXED_LANES}
    config = json.loads((WORK / "original").read_bytes())
    vmess, = [out for out in config["outbounds"] if out["protocol"] == "vmess"]
    deny, = [out["tag"] for out in config["outbounds"] if out["protocol"] == "blackhole"]
    runtime["overlay"].__globals__["CONFIG"] = pair
    runtime["overlay"](lab, config, vmess, origin.server_port, passwords, split=True)
    runtime["check_config"](lab, pair)
    print("LAB_OK paired_profile_preflight")
    cmd("/etc/init.d/passwall", "start")
    pid, active = owner()
    check(decision.read_text().strip() == "paired" and active == Path(str(path) + ".pair.json"),
          "paired_startup_missing")
    check(json.loads(path.read_bytes()) == baseline, "generated_config_mutated")
    check(table_state(rules()) == table_state(firewall), "paired_firewall_drift")
    print("LAB_OK paired_owner_and_firewall")
    listeners = {local for local, _ in lab.owned_tcp(pid, "0A")}
    a, b = [lane.listener[1] for lane in lab.FIXED_LANES]
    for lane in lab.FIXED_LANES:
        port = lane.listener[1]
        check({s for s in listeners if s[1] == port} == {lane.listener}, "wrong_listener_binding")
        lab.check_test_auth(port, passwords[b if port == a else a])
        runtime["verify_deny"](lab, lane, passwords[port], "other.route.test", origin.server_port, deny)
        runtime["verify_deny"](lab, lane, passwords[port], lab.FIXED_HOST, 1, deny)
    for extra, expected in (([], (2, 0)), ([b], (1, 2))):
        counts = lab.fixed_window(pid, upstream, WORK, origin, passwords,
                                  [lab.ORDINARY_PORT, a, b] + extra, mutations=not extra, split=True)
        check(counts == expected, "split_window_verdicts")
    check(owner() == (pid, active), "unexpected_paired_process_change")
    print("LAB_OK split_startup same_process=1 distinct_edges=2 verified=3 ambiguous_rejected=2 scope_denials=4")
    cmd("/etc/init.d/passwall", "stop")
    logs = [WORK / name for name in ("access", "info")]
    sizes = [file.stat().st_size for file in logs]
    config = json.loads((WORK / "original").read_bytes())
    runtime["overlay"](lab, config, vmess, origin.server_port, passwords, split=True, quiet=True)
    runtime["check_config"](lab, pair)
    cmd("/etc/init.d/passwall", "start")
    pid, quiet_path = owner()
    check(quiet_path == active and json.loads(quiet_path.read_bytes()) == config, "quiet_config_missing")
    lab.quiet_window(pid, upstream, origin, passwords, split=True)
    lab.existing_traffic_window(pid, upstream, origin, passwords, split=True)
    check(owner() == (pid, active) and [file.stat().st_size for file in logs] == sizes, "quiet_drift")
    exercise_recovery(pid, saved, (a, b))
    _, restored = owner()
    check(restored == path and json.loads(path.read_bytes()) == baseline, "startup_restore_differs")
    check(UCI.read_bytes() == saved and generated_files() == initial_files, "startup_files_differ")
    check(table_state(rules()) == table_state(firewall), "startup_nft_drift")
    check(cmd("nft", "-s", "list", "table", "inet", "fw4") == fw4, "startup_fw4_drift")
    objects(origin, lab.ORDINARY_PORT)
    print("LAB_OK process_exit_recovered ordinary_sha256 restricted_closed uci_json_fw4_equal")


def run():
    WORK.mkdir(mode=0o700)
    runtime["make_test_ca"].__globals__["WORK"] = WORK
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
        upstream = runtime["serve_edge"](lab, stack, identity, origin, split=True)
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
        exercise_startup(origin, upstream, saved, path, original, base_files, r1, fw4)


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
