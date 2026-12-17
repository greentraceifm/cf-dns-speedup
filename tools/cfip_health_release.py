"""Stage and verify the independent VM36 HEAD monitor. Never replaces existing files."""
import argparse
import base64
import hashlib
import re
import subprocess

import cfip_reconcile as audit
import sidecar_cycle as source

FILES = ("audit-vm36-slots.sh", "vm36-health.sh", "health-loop.sh", "cfip-health.init")


def package(sha: str) -> tuple[dict, str]:
    blobs = {}
    for name in FILES:
        blob = subprocess.check_output(["git", "show", f"{sha}:tools/{name}"], cwd=audit.ROOT, timeout=10)
        if not blob.startswith(b"#!") or b"\r" in blob or len(blob) > 16384:
            raise ValueError("invalid script")
        blobs[name] = blob
    manifest = "".join(f"{hashlib.sha256(b).hexdigest()}  {n}\n" for n, b in blobs.items())
    return blobs, manifest


def payload(blobs: dict, manifest: str, install: bool) -> bytes:
    script = """set -eu
umask 077
app=/root/cfip-health
init=/etc/init.d/cfip-health
for f in "$app" "$init" /tmp/cfip-health; do
    test ! -e "$f" && test ! -L "$f" || exit 2
done
for cmd in bash timeout ls awk wc flock curl sha256sum base64 logger; do command -v "$cmd" >/dev/null; done
stage=$(mktemp -d /tmp/cfip-check.XXXXXXXX)
cd "$stage"
trap 'rm -f "$stage/audit-vm36-slots.sh" "$stage/vm36-health.sh" "$stage/health-loop.sh" "$stage/cfip-health.init" "$stage/manifest"; rmdir "$stage"' EXIT
"""
    for name, blob in blobs.items():
        script += f"printf '%s' '{base64.b64encode(blob).decode()}' | base64 -d > {name}\n"
    script += "cat >manifest <<'DIGESTS'\n" + manifest + "DIGESTS\n"
    script += """sha256sum -c manifest >/dev/null
for f in *.sh; do bash -n "$f"; done
sh -n cfip-health.init
sample=$(timeout 52 /bin/bash ./vm36-health.sh)
echo "$sample"
case "$sample" in *' action=observe auto=ok/1 auto1=ok/1 auto2=ok/1 auto3=ok/1 auto4=ok/1') ;; *) exit 3;; esac
echo DRILL=PASS
"""
    if install:
        script += """test -x /etc/rc.common
mkdir -m 700 "$app"
cp ./*.sh cfip-health.init manifest "$app/"
(cd "$app" && sha256sum -c manifest >/dev/null)
chmod 700 "$app/cfip-health.init"
ln -s "$app/cfip-health.init" "$init"
"$init" start
echo START_REQUESTED=1
"""
    return script.encode("ascii")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("sha")
    p.add_argument("--install", action="store_true")
    args = p.parse_args()
    if not re.fullmatch("[a-f0-9]{40}", args.sha):
        raise ValueError("full SHA required")
    blobs, manifest = package(args.sha)
    digest = hashlib.sha256(manifest.encode()).hexdigest()
    print("manifest=" + digest, flush=True)
    if args.install:
        entry = audit.registration(args.sha)
        if (entry["record"]["deploy"] != ["vm36"] or entry["record"]["artifacts"]["vm36"] != digest
                or audit.github_status(entry)["state"] != "MATCH"):
            raise ValueError("unverified commit")
    raw = source._read_bytes(source.VM36 + " --stdin", payload=payload(blobs, manifest, args.install), timeout=90)
    lines = raw.decode("ascii").splitlines()
    if lines[1:] != ["DRILL=PASS"] + (["START_REQUESTED=1"] if args.install else []):
        raise ValueError("missing receipt")
    print(*lines, sep="\n")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError, KeyError):
        raise SystemExit("CFIP_HEALTH_RELEASE=BLOCKED inspect before retry") from None
