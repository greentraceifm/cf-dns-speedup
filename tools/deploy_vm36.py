"""Prepare a VM36 release from Git, or publish an explicitly approved commit."""

import argparse
import base64
import hashlib
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
BASE = "e074e4bf7ea2e15187a384f79078b4caa0c0e7b1"
ACCEPTED_BASE = "6234e8782ae3b7cd637bd66e7c71c3f929e90c5e"
ACCEPTED_OLD = {
    "cf-dns-speedup.sh": "7c7c077d0410ee0bfbcc59e81ffab285582cba52b46bfea4e123c291447e094b",
    "router-candidate-gate.sh": "fac40e6cfb99bbbc85758fab14a2e115cc9f5e685be063de27f4527cb98b92c4",
    "tools/vm36-paired-probe.sh": "aac6a3454d13e53c122d206254ce46d49e81658bcf3f8b9acfebf0b67a10d348",
}
CURRENT_BASE = "ad9de7372bafd3c23d5ea2a7713a4e73ac26439f"
RETENTION_BASE = "a995a090ef4b07cb023c7577d3d8384e5119aca1"
RESERVE_BASE = "b0bd0e6747d47408995971c6b4bcbda0905f3cb0"
HEALTH_BASE = "8ce08275080a5c357be8470c00f02931a8e91484"
HEALTH_OLD = {
    **ACCEPTED_OLD,
    "cf-dns-speedup.sh": "94add91b7a5de8b745e0d18958475eae371f88f90fa5dbd40a94d3ef2f5b8bb3",
}
RESERVE_OLD = {
    **ACCEPTED_OLD,
    "cf-dns-speedup.sh": "4aef6d4f625d795d8644dc8793a9f6c2bcd6dab24d1629e3dbee2214cea2364f",
}
CURRENT_OLD = {
    **ACCEPTED_OLD,
    "cf-dns-speedup.sh": "190254b1af021fc0c888042f76154e91fa8381960a42842e454d47e937edacc3",
}
SYNC_SHA256 = "dbc5ef6f5b4fbb447fef5d6ea5df0f697eaad0ee7eb47c99e152b5e1b109842e"
RETENTION_SHA256 = "d25b045a2916b005d6ace96248ff66067ed5ebc840ee69a411616c1afe96024b"
RETENTION_DRIVER = "70e83795ea3f82e22abf03fc053af5b59432742195c6ec085c8675ec2ab3ad30"
FILES = (
    "cf-dns-speedup.sh",
    "router-candidate-gate.sh",
    "tools/vm36-paired-probe.sh",
)
DRIVER = "tools/vm36-release-transaction.sh"
# Only reviewed transaction implementations may receive a third (baseline) argument.
# Never execute the target commit's shell code to discover its capabilities.
DRIVER_BASELINES = {
    "897ff5cf3d800b6bc1677bcca2d9844ff99f207e7ba5e42ca113dfcdefa46134": (
        ACCEPTED_BASE, CURRENT_BASE, RETENTION_BASE, RESERVE_BASE, HEALTH_BASE),
    "c0e5dda83a214de5bb29037c4925d540220dbda8d19737449d13144ffc7fe6ee": (
        ACCEPTED_BASE, CURRENT_BASE, RETENTION_BASE, RESERVE_BASE),
    "6d5aaad20bf20045249412b7cfd5829253f598880a83cff7e57b0b50f89c1b7d": (ACCEPTED_BASE, CURRENT_BASE, RETENTION_BASE),
    RETENTION_DRIVER: (ACCEPTED_BASE, CURRENT_BASE),
    "0d0136d4760a29832276f54794ead4ed428df5aa2a65b3b8952e058a5339f620": (ACCEPTED_BASE,),
    "26ac7d3ffd55df15234f228a2c56cb3cedc8edb522c8d64c8512ac80231bb511": (ACCEPTED_BASE, CURRENT_BASE),
}
SYNC = "sidecar-auto-sync.sh"
HOP = "ubuntu@192.168.1.140"
ENTRY = "/home/ubuntu/.openclaw/tools/cfip-vm36-ssh.sh"


def git(*args):
    return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=ROOT)


def blob(commit, name):
    entry = git("ls-tree", "-z", commit, "--", name)
    if not entry:
        return None
    metadata, path = entry.removesuffix(b"\0").split(b"\t")
    mode, kind, oid = metadata.split()
    if path != name.encode() or kind != b"blob" or mode not in (b"100644", b"100755"):
        raise ValueError(f"unexpected Git entry for {name}")
    return git("cat-file", "blob", oid.decode())


def build(commit, baseline=None, *, retention_only=False):
    if baseline is None:
        baseline = BASE
    if baseline not in (BASE, ACCEPTED_BASE, CURRENT_BASE, RETENTION_BASE, RESERVE_BASE, HEALTH_BASE):
        raise ValueError("unknown production baseline")
    if not re.fullmatch("[0-9a-f]{40}", commit) or git("cat-file", "-t", commit) != b"commit\n":
        raise ValueError("a full lowercase commit object ID is required")
    git("merge-base", "--is-ancestor", baseline, commit)
    baseline_sync = blob(baseline, SYNC)
    target_sync = blob(commit, SYNC)
    installed_sha = RETENTION_SHA256 if baseline in (RETENTION_BASE, RESERVE_BASE, HEALTH_BASE) else SYNC_SHA256
    if (not baseline_sync or hashlib.sha256(baseline_sync).hexdigest() != installed_sha
            or (not retention_only and baseline_sync != target_sync)):
        raise ValueError(f"target commit must retain {SYNC} from the production baseline")
    if retention_only and (baseline != CURRENT_BASE or commit != RETENTION_BASE or not target_sync
                           or hashlib.sha256(target_sync).hexdigest() != RETENTION_SHA256):
        raise ValueError("retention release requires the exact installed baseline and reviewed sync")
    manifest = []
    payload = {}
    pins = {ACCEPTED_BASE: ACCEPTED_OLD, CURRENT_BASE: CURRENT_OLD,
            RETENTION_BASE: CURRENT_OLD, RESERVE_BASE: RESERVE_OLD, HEALTH_BASE: HEALTH_OLD}.get(baseline)
    for name in FILES:
        old = blob(baseline, name)
        new = blob(commit, name)
        if (old is None) != (baseline == BASE and name == FILES[-1]) or not new or b"\r" in new or b"\0" in new:
            raise ValueError(f"unexpected baseline or missing/non-LF release script: {name}")
        old_sha = hashlib.sha256(old).hexdigest() if old is not None else "absent"
        if pins is not None and old_sha != pins[name]:
            raise ValueError(f"accepted baseline SHA-256 mismatch for {name}")
        if retention_only:
            if new != old:
                raise ValueError(f"retention release must preserve {name}")
            continue
        manifest.append(f"{name}\t{old_sha}\t{hashlib.sha256(new).hexdigest()}\n")
        payload["release/" + name] = new
    if retention_only:
        manifest.append(f"{SYNC}\t{SYNC_SHA256}\t{RETENTION_SHA256}\n")
        payload["release/" + SYNC] = target_sync
    payload["manifest.tsv"] = "".join(manifest).encode()
    driver = blob(commit, DRIVER)
    if not driver or b"\r" in driver or b"\0" in driver:
        raise ValueError(f"missing or non-LF transaction driver in target commit: {DRIVER}")
    driver_sha = hashlib.sha256(driver).hexdigest()
    if retention_only and driver_sha != RETENTION_DRIVER:
        raise ValueError("unverified retention transaction")
    if baseline != BASE and baseline not in DRIVER_BASELINES.get(driver_sha, ()):
        raise ValueError("target transaction driver is not verified for the selected production baseline")
    payload["transaction.sh"] = driver
    lines = [
        "set -eu", "umask 077", 'test "$(id -u)" = 0',
        'stage=$(mktemp -d /tmp/cfip-release.XXXXXXXX)',
        """trap 'rm -rf -- "$stage"' EXIT""",
        "trap 'exit 129' HUP", "trap 'exit 130' INT", "trap 'exit 143' TERM",
        'mkdir -p "$stage/release/tools"',
    ]
    for name, data in payload.items():
        lines.append(f'base64 -d > "$stage/{name}" <<\'CFIP_B64\'')
        lines.extend((base64.encodebytes(data).decode().rstrip(), "CFIP_B64"))
        lines.append(f'test "$(sha256sum < "$stage/{name}")" = "{hashlib.sha256(data).hexdigest()}  -"')
    # Keep the commit point on the last complete input line, including with a truncated upload.
    # Historical target drivers accept exactly two arguments for the original baseline.
    selector = "" if baseline == BASE else f" {baseline}"
    if retention_only:
        selector += ":retention"
    lines.append(f'bash "$stage/transaction.sh" "$stage" {commit}{selector}')
    return "".join(manifest), driver_sha, ("\n".join(lines) + "\n").encode()


def publish(commit, wire):
    git("merge-base", "--is-ancestor", commit, "refs/heads/main")
    ssh_dir = Path.home() / ".ssh"
    identity = ssh_dir / "openclaw_ubuntu_20261003"
    known_hosts = ssh_dir / "known_hosts"
    if not all(p.is_file() for p in (identity, known_hosts)):
        raise ValueError("the fixed SSH identity or known_hosts is missing")
    ssh = [
        "ssh.exe", "-F", "NUL", "-T", "-i", str(identity),
        "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "BatchMode=yes",
        "-o", "PreferredAuthentications=publickey", "-o", "PasswordAuthentication=no",
        "-o", "KbdInteractiveAuthentication=no", "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={known_hosts}", "-o", "GlobalKnownHostsFile=NUL",
        "-o", "UpdateHostKeys=no", "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes",
        "-o", "ConnectTimeout=10", "-o", "ConnectionAttempts=1",
        "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2", HOP,
    ]
    check = subprocess.run([*ssh, ENTRY + " --check"], input=b"", stdout=subprocess.PIPE, check=True)
    if check.stdout.splitlines() != [b"VM36_KEY_AUTH=PASS"]:
        raise ValueError("fixed VM36 entry failed authentication preflight")
    # No file is uploaded to the jump host. Keep a nonzero transport status distinct from PASS.
    result = subprocess.run([*ssh, ENTRY + " --stdin"], input=wire, stdout=subprocess.PIPE)
    sys.stdout.buffer.write(result.stdout)
    sys.stdout.buffer.flush()
    result.check_returncode()
    if result.stdout.splitlines()[-1:] != [f"VM36_RELEASE=PASS commit={commit}".encode()]:
        raise ValueError("missing final VM36 release receipt; inspect before retrying")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("commit", help="full target commit (default action is offline)")
    parser.add_argument("--baseline", choices=(BASE, ACCEPTED_BASE, CURRENT_BASE, RETENTION_BASE, RESERVE_BASE, HEALTH_BASE), default=BASE,
                        help="exact installed production commit (default: %(default)s)")
    parser.add_argument("--publish-approved-commit", metavar="SHA", help="explicit main-thread green commit")
    parser.add_argument("--retention-only", action="store_true", help="only the pinned competition retention update")
    args = parser.parse_args()
    if args.publish_approved_commit is not None and args.publish_approved_commit != args.commit:
        parser.error("approved commit must match the requested commit")
    manifest, driver_sha, wire = build(args.commit, args.baseline, retention_only=args.retention_only)
    print(f"baseline={args.baseline}\ntarget={args.commit}\ntransaction_sha256={driver_sha}\n"
          f"file\told_sha256\tnew_sha256\n{manifest}", end="", flush=True)
    if args.publish_approved_commit is not None:
        publish(args.commit, wire)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
