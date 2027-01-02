"""Reproduce the VM36 package and independently verify the installed layout."""
import hashlib
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
ENTRY = "/usr/local/sbin/cfip-vm36-paired-probe-v1"
# Git path, archive name, installed path (relative to the version directory).
FILES = (
    ("router-candidate-gate.sh", "router-candidate-gate.sh", "router-candidate-gate.sh"),
    ("tools/vm36-paired-probe.sh", "tools/vm36-paired-probe.sh", "tools/vm36-paired-probe.sh"),
    ("tools/vm36-paired-probe-entry.sh", "vm36-paired-probe-entry.sh", ENTRY),
    ("lib/cfip-observer-v1.sh", "lib/cfip-observer-v1.sh", "lib/cfip-observer-v1.sh"),
)


def package(sha: str) -> tuple[str, dict[str, str]]:
    if not re.fullmatch("[a-f0-9]{40}", sha):
        raise ValueError("invalid commit")
    lines = []
    installed = {}
    for source, archive, path in FILES:
        data = subprocess.check_output(["git", "cat-file", "blob", f"{sha}:{source}"],
                                       cwd=ROOT, timeout=15, stderr=subprocess.DEVNULL)
        installed[path] = hashlib.sha256(data).hexdigest()
        lines.append(f"{installed[path]}  {archive}\n")
    return hashlib.sha256("".join(lines).encode("ascii")).hexdigest(), installed


def correction(source: dict, amendment: dict) -> dict:
    change = amendment["record"]["correction"]
    original = source["record"]["artifacts"]["vm36"]
    digest, _ = package(source["sha"])
    expected = dict(id=source["id"], sha=source["sha"], target="vm36",
                    layout="vm36-probe-v1", original=original, corrected=digest)
    if (change != expected or original == digest or "vm36" not in source["record"]["deploy"]
            or amendment["record"]["deploy"] or amendment["id"] == source["id"]):
        raise ValueError("invalid correction")
    return dict(expected, by=amendment["sha"], change=amendment["id"])


def verify(sha: str, raw: bytes) -> dict:
    digest, components = package(sha)
    expected = {"manifest.sha256": digest, **components}
    actual = {}
    for line in raw.decode("ascii").splitlines():
        value, sep, path = line.partition("  ")
        if not sep or path in actual or path not in expected or not re.fullmatch("[a-f0-9]{64}", value):
            raise ValueError("invalid readback")
        actual[path] = value
    drift = [k for k in expected if actual.get(k) != expected[k]]
    return dict(state="DRIFT" if drift else "MATCH", installed=actual.get("manifest.sha256"),
                components={k: actual[k] for k in components if k in actual},
                mismatches=drift, checked=len(actual), sha=sha)


def readback(sha: str) -> dict:
    import sidecar_cycle as cycle
    # Only fixed paths, never use names from the remote manifest as commands.
    names = " ".join(["manifest.sha256", *(path for _, _, path in FILES)])
    payload = f"""set -eu
export LC_ALL=C
cd /opt/cfip-vm36-probe-v1
for d in /opt /opt/cfip-vm36-probe-v1 tools lib /usr /usr/local /usr/local/sbin; do
  [ -d "$d" ] && [ ! -L "$d" ] || exit 1
  ls -ldn "$d" | awk 'NR==1 && $3=="0" && ($1=="drwxr-xr-x" || $1=="drwx------") {{ok=1}} END {{exit !(ok && NR==1)}}'
done
for f in {names}; do
  [ -f "$f" ] && [ ! -L "$f" ] || exit 1
  mode=-rwx------
  if [ "$f" = manifest.sha256 ]; then mode=-rw-------; fi
  ls -ldn "$f" | awk -v mode="$mode" 'NR==1 && $3=="0" && $1==mode {{ok=1}} END {{exit !(ok && NR==1)}}'
done
test -x {ENTRY}
sha256sum {names}
"""
    raw = cycle._read_bytes(cycle.VM36 + " --stdin", payload=payload.encode("ascii"))
    return dict(verify(sha, raw), permissions_checked=True)
