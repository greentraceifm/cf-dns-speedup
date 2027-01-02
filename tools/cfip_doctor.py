"""Read-only dependency checks. VM36 can run the companion shell check alone."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SPEC = json.loads((ROOT / "config/dependencies.json").read_text("utf8"))


def check(name: str) -> str:
    if name == "python":
        return "PASS" if sys.version_info[:2] >= tuple(SPEC["python_min"]) else "BLOCKED"
    path = shutil.which(name)
    if name == "bash" and os.name == "nt" and shutil.which("git"):
        git_bash = Path(shutil.which("git")).parents[1] / "bin/bash.exe"
        if git_bash.is_file():
            path = str(git_bash)
    if not path:
        return "BLOCKED"
    args = {"bash": ["-c", "(( BASH_VERSINFO[0] >= 4 ))"],
            "flock": ["-n", ".", "true"], "awk": ["BEGIN {exit 0}"],
            "xray": ["version"], "unzip": ["-v"], "docker": ["version"],
            "ip": ["-V"], "openssl": ["version"]}
    try:
        subprocess.run([path, *args.get(name, ["--version"])], check=True, timeout=10,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return "BLOCKED"
    return "PASS"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("profile", choices=SPEC["profiles"])
    profile = parser.parse_args().profile
    if profile == "vm36":
        return subprocess.run(["sh", str(ROOT / "tools/vm36-doctor.sh")], timeout=30).returncode
    results = {key: check(key) for key in SPEC["profiles"][profile]}
    if profile == "dev":
        for name in ("flock", "shellcheck"):
            if check(name) != "PASS":
                results[name] = "WARN"
    state = max(results.values(), key=["PASS", "WARN", "BLOCKED"].index)
    print(json.dumps(dict(profile=profile, status=state, checks=results)))
    return int(state == "BLOCKED")


if __name__ == "__main__":
    sys.exit(main())
