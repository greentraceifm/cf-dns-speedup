"""Build unsigned review material from two immutable Git commits, never a worktree."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess


def wrapper(commit):
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise SystemExit("full commit ID required")
    git = ["git", "--no-replace-objects"]
    if subprocess.check_output(git + ["cat-file", "-t", commit]) != b"commit\n":
        raise SystemExit("expected commit")
    source = subprocess.check_output(
        git + ["show", commit + ":tools/cfip-110-root-maintenance-bootstrap.sh"])
    bodies = re.findall(rb"(?ms)^  cat <<'WRAPPER_BODY'\n(.*?)^WRAPPER_BODY$", source)
    if len(bodies) != 1 or len(source) > 262144:
        raise SystemExit("invalid release source")
    body = bodies[0]
    versions = re.findall(rb"(?m)^CHANNEL_VERSION=(.*)$", body)
    if (len(versions) != 1 or not re.fullmatch(rb"[1-9][0-9]{0,8}", versions[0])
            or b"'cfip-root-maintenance-v1 upgrade-signed')" not in body):
        raise SystemExit("signed upgrade unsupported")
    # Windows may otherwise start the System32 WSL launcher ahead of Git Bash.
    bash = shutil.which("bash")
    if os.name == "nt":
        git_exe = shutil.which("git")
        if git_exe:
            git_bash = Path(git_exe).resolve().parents[1] / "bin" / "bash.exe"
            if git_bash.is_file():
                bash = str(git_bash)
    if not bash:
        raise SystemExit("Bash required for wrapper syntax validation")
    subprocess.run([bash, "-n"], input=body, check=True)
    return int(versions[0]), hashlib.sha256(body).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline")
    parser.add_argument("target")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    previous, old_hash = wrapper(args.baseline)
    version, new_hash = wrapper(args.target)
    if version <= previous:
        raise SystemExit("channel version must increase")
    content = f"cfip-110-channel-v1\n{version}\n{args.target}\n{old_hash}\n{new_hash}\n"
    with args.output.open("xb") as output:
        output.write(content.encode("ascii"))


if __name__ == "__main__":
    main()
