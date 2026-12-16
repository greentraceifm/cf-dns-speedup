"""Read Sidecar cycle and VM36 occupancy via the fixed Windows -> OpenClaw route."""
import base64
import re
import runpy
import subprocess
from dataclasses import dataclass
from ipaddress import IPv4Address
from pathlib import Path


HOP = "ubuntu@192.168.1.140"
SIDECAR = ("ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes -o UpdateHostKeys=no "
           "-o ForwardAgent=no -o ClearAllForwardings=yes -o ConnectTimeout=8 ollama-server ")
STATUS = (SIDECAR + "systemctl show cfip-sidecar.service -p InvocationID -p ExecMainStartTimestamp "
          "-p ExecMainExitTimestamp -p ExecMainStatus -p Result -p ActiveState --timestamp=unix")
AUDIT = "/home/ubuntu/.openclaw/tools/cfip-maintenance-readonly.sh"
VM36 = "/home/ubuntu/.openclaw/tools/cfip-vm36-ssh.sh"
# Use the exact production exporter policy without duplicating its CIDRs.
NETWORKS = runpy.run_path(str(Path(__file__).resolve().parents[1] / "sidecar/export-candidates.py"))["CLOUDFLARE_V4"]


def project_ip(value):
    ip = IPv4Address(value)
    if not any(ip in network for network in NETWORKS):
        raise ValueError("address outside Sidecar IPv4 ranges")
    return ip


@dataclass(frozen=True)
class CycleAudit:
    invocation: str
    start: int
    exit: int
    report_rows: int
    export_rows: int


def _read_bytes(command, *, timeout=90, payload=None):
    ssh = Path.home() / ".ssh"
    args = ["ssh.exe", "-F", "NUL", "-T", "-i", str(ssh / "openclaw_ubuntu_20261003"),
            "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "BatchMode=yes",
            "-o", "PreferredAuthentications=publickey", "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={ssh / 'known_hosts'}", "-o", "GlobalKnownHostsFile=NUL",
            "-o", "UpdateHostKeys=no", "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes",
            "-o", "ConnectTimeout=10", HOP, command]
    try:
        stream = {"stdin": subprocess.DEVNULL} if payload is None else {"input": payload}
        data = subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=timeout, **stream)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("fixed maintenance read failed or timed out") from None
    if len(data) > 1024 * 1024:
        raise ValueError("oversized maintenance response")
    return data


def _read(command):
    return _read_bytes(command).decode("utf-8", errors="replace").splitlines()


def read_live_slots():
    if _read(VM36 + " --check") != ["VM36_KEY_AUTH=PASS"]:
        raise ValueError("VM36 maintenance check failed")
    helper = Path(__file__).with_name("audit-vm36-slots.sh").read_text(encoding="ascii")
    wire = "set -eu\nexport LC_ALL=C\n" + helper + "\naudit_queue_slots\n"
    encoded = base64.b64encode(wire.encode("ascii")).decode("ascii")
    lines = _read(f"printf '%s' '{encoded}' | base64 -d | {VM36} --stdin")
    stamp = re.fullmatch(r"VM36_SNAPSHOT=([0-9]{10}) ([0-9]{10})", lines[0]) if len(lines) == 6 else None
    if not stamp or not 0 <= int(stamp[2]) - int(stamp[1]) <= 90:
        raise ValueError("missing or inconsistent VM36 snapshot")
    slots = {}
    for slot, line in zip(("auto", "auto1", "auto2", "auto3", "auto4"), lines[1:]):
        match = re.fullmatch(rf"DNS {slot}\.greentraceifm\.top \| 127\.0\.0\.1=([0-9.]+)"
                             r" \| 192\.168\.1\.1=\1 \| 1\.1\.1\.1=\1", line)
        if not match:
            raise ValueError(f"missing or conflicting DNS for {slot}")
        ip = project_ip(match[1])
        if ip in slots.values():
            raise ValueError("invalid or duplicate VM36 slot")
        slots[slot] = ip
    return int(stamp[1]), int(stamp[2]), slots


def _fields(lines, patterns):
    found = {}
    for line in lines:
        key, _, value = line.partition("=")
        if key not in patterns:
            continue
        if key in found or not re.fullmatch(patterns[key], value):
            raise ValueError(f"invalid or duplicate Sidecar field {key}")
        found[key] = value
    if found.keys() != patterns.keys():
        raise ValueError("incomplete Sidecar status or audit")
    return found


def _status():
    return _fields(_read(STATUS), {
        "Result": "success", "ActiveState": "inactive", "ExecMainStatus": "0",
        "InvocationID": "[0-9a-f]{32}", "ExecMainStartTimestamp": "@[0-9]{10}",
        "ExecMainExitTimestamp": "@[0-9]{10}",
    })


def read_latest():
    before = _status()
    invocation = before["InvocationID"]
    start, exit_time = (int(before[f"ExecMain{field}Timestamp"][1:]) for field in ("Start", "Exit"))
    if not 0 < exit_time - start <= 75 * 60:
        raise ValueError("invalid Sidecar service interval")
    journal = _read(SIDECAR + "journalctl --no-pager -o cat -u cfip-sidecar.service "
                    f"_SYSTEMD_INVOCATION_ID={invocation}")
    audit = _fields(_read(AUDIT), {
        "SERVICE": "success", "SERVICE_STATUS": "inactive",
        "REPORT_PRESENT": "1", "REPORT_ROWS": "[1-9][0-9]?|100",
        "EXPORT_PRESENT": "1", "EXPORT_ROWS": "[0-3]",
    })
    if _status() != before:
        raise ValueError("Sidecar invocation changed during audit")
    return CycleAudit(invocation, start, exit_time, int(audit["REPORT_ROWS"]), int(audit["EXPORT_ROWS"])), journal
