"""Read one completed Sidecar invocation via the fixed Windows -> OpenClaw route."""
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path


HOP = "ubuntu@192.168.1.140"
SIDECAR = ("ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes -o UpdateHostKeys=no "
           "-o ForwardAgent=no -o ClearAllForwardings=yes -o ConnectTimeout=8 ollama-server ")
STATUS = (SIDECAR + "systemctl show cfip-sidecar.service -p InvocationID -p ExecMainStartTimestamp "
          "-p ExecMainExitTimestamp -p ExecMainStatus -p Result -p ActiveState --timestamp=unix")
AUDIT = "/home/ubuntu/.openclaw/tools/cfip-maintenance-readonly.sh"


@dataclass(frozen=True)
class CycleAudit:
    invocation: str
    start: int
    exit: int
    report_rows: int
    export_rows: int


def _read(command):
    ssh = Path.home() / ".ssh"
    args = ["ssh.exe", "-F", "NUL", "-T", "-i", str(ssh / "openclaw_ubuntu_20261003"),
            "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "BatchMode=yes",
            "-o", "PreferredAuthentications=publickey", "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={ssh / 'known_hosts'}", "-o", "GlobalKnownHostsFile=NUL",
            "-o", "UpdateHostKeys=no", "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes",
            "-o", "ConnectTimeout=10", HOP, command]
    try:
        data = subprocess.check_output(args, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("fixed Sidecar read failed or timed out") from None
    if len(data) > 1024 * 1024:
        raise ValueError("oversized Sidecar response")
    return data.decode("utf-8", errors="replace").splitlines()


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
