"""Install or upgrade one component of a pinned CFIP health monitor."""
import argparse
import base64
import hashlib
import re
import subprocess

import cfip_reconcile as audit
import sidecar_cycle as source

FILES = ("audit-vm36-slots.sh", "vm36-health.sh", "health-loop.sh", "cfip-health.init")
BASELINE = "fb522ba2a03c1c90cf2a5c8e85ff8b696eb5e274"
LOOP = "e8d4c110388c848a9b69e2521214d66c673924db"
LOOP_DIGEST = "f4950f1e2394b74862df8be1cf67c126f9e28324d77cb5f62a692ba307b9dad0"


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


def upgrade_payload(blobs: dict, manifest: str, apply: bool) -> bytes:
    sampler = hashlib.sha256(manifest.encode()).hexdigest() != LOOP_DIGEST
    component = "vm36-health.sh" if sampler else "health-loop.sh"
    old, baseline = package(LOOP if sampler else BASELINE)
    pin = LOOP_DIGEST if sampler else "9e25695de42fc714f0cd996bb2990fdaabea906e214d53cace0f20b6f76ee01e"
    if (set(blobs) != set(old) or [name for name in old if old[name] != blobs[name]] != [component]
            or hashlib.sha256(baseline.encode()).hexdigest() != pin):
        raise ValueError("unsupported upgrade")
    script = """set -eu
/bin/bash -s <<'CFIP_UPGRADE'
set -euo pipefail
umask 077
app=/root/cfip-health
service=/etc/init.d/cfip-health
latest=/tmp/cfip-health/latest
[[ -d $app && ! -L $app && $(readlink "$service") == "$app/cfip-health.init" ]]
cd "$app"
exec 7<cfip-health.init
flock -n 7
check() {
    local file
    for file in manifest audit-vm36-slots.sh vm36-health.sh health-loop.sh cfip-health.init; do
        [[ -f $file && ! -L $file ]] || return 1
    done
    [[ $(sha256sum <manifest | cut -d' ' -f1) == "$1" ]] &&
        sha256sum -c manifest >/dev/null && bash -n health-loop.sh && bash -n vm36-health.sh
}
"""
    script += f"before={hashlib.sha256(baseline.encode()).hexdigest()}\n"
    script += f"after={hashlib.sha256(manifest.encode()).hexdigest()}\n"
    script += f"apply={int(apply)}\n"
    script += f"component={component}\n"
    script += """check "$before"
[[ ! -e stop && ! -L stop && -f $latest && ! -L $latest ]]
running() {
    local result
    result=$("$service" status) && [[ $result == running ]]
}
running
stage=$(mktemp -d /tmp/cfip-health-check.XXXXXXXX)
armed=0
changed=0
phase=stage
wait_lock() {
    local n
    for ((n=0;n<=$2;n++)); do
        if flock -n "$1"; then return 0; fi
        if (( n < $2 )); then sleep 1; fi
    done
    return 1
}
replace_loop() {
    local source=$1 name
    for name in "$component" manifest; do
        cp -p "$source/$name" "$backup/next" && mv -f "$backup/next" "$name" || return 1
    done
}
finish() {
    local rc=$?
    trap - EXIT
    trap '' HUP INT TERM
    if (( rc )); then echo "HEALTH_FAILURE=$phase"; fi
    if (( armed )); then
        "$service" stop >/dev/null || true
        if (( changed )); then
            exec 9<&-
            exec 9<health-loop.sh
            exec 8<&-
            exec 8<vm36-health.sh
            if wait_lock 9 65 && wait_lock 8 20 && (cd "$backup" && check "$before") &&
               [[ -f $component && ! -L $component && -f manifest && ! -L manifest ]] &&
               cmp -s "$component" "$stage/$component" &&
               { cmp -s manifest "$stage/manifest" || cmp -s manifest "$backup/manifest"; }; then
                replace_loop "$backup" || true
            fi
        fi
        exec 9<&-
        exec 8<&-
        if [[ ! -e stop && ! -L stop ]] && check "$before" && "$service" start >/dev/null && running; then
            echo HEALTH_ROLLBACK=restored
        else
            echo HEALTH_ROLLBACK=manual_review
        fi
        rc=1
    fi
    if [[ -d $stage/restore ]]; then
        rm -f "$stage/restore/"{audit-vm36-slots.sh,vm36-health.sh,health-loop.sh,cfip-health.init,manifest}
        rmdir "$stage/restore"
    fi
    rm -f "$stage/"{audit-vm36-slots.sh,vm36-health.sh,health-loop.sh,cfip-health.init,manifest}
    rmdir "$stage"
    exit "$rc"
}
trap finish EXIT
trap 'exit 1' HUP INT TERM
cp -p audit-vm36-slots.sh vm36-health.sh health-loop.sh cfip-health.init "$stage/"
"""
    for name, blob in ((component, blobs[component]), ("manifest", manifest.encode())):
        script += f"""printf '%s' '{base64.b64encode(blob).decode()}' | base64 -d > "$stage/{name}"\n"""
    script += """(cd "$stage" && check "$after")
(
    cd "$stage"
    source ./health-loop.sh
    timeout() { return 75; }
    [[ $(health_sample 1) == *' reason=monitor_lock' ]]
    if [[ $component == vm36-health.sh ]]; then
        source ./vm36-health.sh
        curl() { printf '%s' '104.17.1.1|200|0.010000|0.020000|0.030000|0.030001|0123456789abcdef-HKG'; }
        [[ $(health_head 104.17.1.1) == 'ok '*',ok,HKG' ]]
        curl() { printf '%s' '|000|0.000000|0.000000|0.000000|2.000000|'; return 28; }
        [[ $(health_head 104.17.1.1) == 'failed '*',before_tcp,-' ]]
    fi
)
mkdir "$stage/restore"
cp -p audit-vm36-slots.sh vm36-health.sh health-loop.sh cfip-health.init manifest "$stage/restore/"
(cd "$stage/restore" && check "$before")
echo HEALTH_REHEARSAL=PASS
if (( !apply )); then exit 0; fi
phase=sampler
exec 8<vm36-health.sh
wait_lock 8 20
phase=backup
check "$before"
backup=$(mktemp -d /root/cfip-health-backup.XXXXXXXX)
cp -p audit-vm36-slots.sh vm36-health.sh health-loop.sh cfip-health.init manifest "$backup/"
(cd "$backup" && check "$before")
echo "HEALTH_BACKUP=$backup"
(cd "$stage" && check "$after")
check "$before"
armed=1
phase=stop
"$service" stop >/dev/null
phase=drain
exec 9<health-loop.sh
# The old loop's children inherit FD 9, including its 60 second sleep.
wait_lock 9 65
check "$before"
[[ ! -e stop && ! -L stop ]]
phase=replace
changed=1
replace_loop "$stage"
check "$after"
exec 9<&-
exec 8<&-
previous=$(<"$latest")
start=$(date +%s)
phase=start
"$service" start >/dev/null
phase=sample
for ((n=0;n<56;n++)); do
    sleep 1
    row=$(<"$latest")
    if [[ $row =~ ^schema=cfip.health.v1\\ epoch=([0-9]+)\\ path=direct_head\\ apply=false\\ action=observe\\ auto=ok/1\\ auto1=ok/1\\ auto2=ok/1\\ auto3=ok/1\\ auto4=ok/1$ ]] &&
       (( BASH_REMATCH[1] >= start )) && [[ $row != "$previous" ]]; then
        stamp=${BASH_REMATCH[1]}
        if [[ $component == vm36-health.sh ]]; then
            phases=${latest%/*}/phases
            [[ -f $phases && ! -L $phases ]]
            tail -n 1 "$phases" | awk -v stamp="$stamp" '
                $1=="schema=cfip.head.v1" && $2=="epoch=" stamp && NF==7 {
                    for (i=3;i<=7;i++) {
                        slot = i==3 ? "auto" : "auto" (i-3)
                        if (index($i,slot "=")!=1 || $i ~ /;/ ||
                            $i !~ /,0,200,[0-9.]+,[0-9.]+,[0-9.]+,[0-9.]+,ok,([A-Z][A-Z][A-Z]|-)$/) exit 1
                    }
                    ok=1
                } END {exit !ok}'
        fi
        running
        check "$after"
        armed=0
        echo HEALTH_UPGRADE=PASS
        exit 0
    fi
done
exit 1
CFIP_UPGRADE
"""
    return script.encode("ascii")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("sha")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--install", action="store_true")
    mode.add_argument("--upgrade", action="store_true")
    mode.add_argument("--rehearse-upgrade", action="store_true")
    args = p.parse_args()
    if not re.fullmatch("[a-f0-9]{40}", args.sha):
        raise ValueError("full SHA required")
    blobs, manifest = package(args.sha)
    digest = hashlib.sha256(manifest.encode()).hexdigest()
    print("manifest=" + digest, flush=True)
    if args.install or args.upgrade:
        entry = audit.registration(args.sha)
        if (audit.git("rev-parse", "HEAD") != args.sha or audit.git("status", "--porcelain")
                or entry["record"]["deploy"] != ["vm36"] or entry["record"]["artifacts"]["vm36"] != digest
                or audit.github_status(entry)["state"] != "MATCH"):
            raise ValueError("unverified commit")
    if args.upgrade or args.rehearse_upgrade:
        # Relay only allowlisted failure phases, even on a nonzero remote exit.
        script = upgrade_payload(blobs, manifest, args.upgrade)
        raw = source._read_bytes(source.VM36 + " --stdin",
                                 payload=b"(\n"+script+b") || echo HEALTH_EXIT=failed\n", timeout=280)
        if raw.endswith(b"HEALTH_EXIT=failed\n"):
            for line in raw.splitlines():
                if re.fullmatch(rb"HEALTH_(FAILURE=(stage|sampler|backup|stop|drain|replace|start|sample)"
                                rb"|ROLLBACK=(restored|manual_review))", line):
                    print(line.decode("ascii"))
            raise ValueError("upgrade failed")
        expected = rb"HEALTH_REHEARSAL=PASS\n"
        if args.upgrade:
            expected += rb"HEALTH_BACKUP=/root/cfip-health-backup\.[a-zA-Z0-9]{8}\nHEALTH_UPGRADE=PASS\n"
        if not re.fullmatch(expected, raw):
            raise ValueError("missing upgrade receipt")
        print(raw.decode("ascii"), end="")
        return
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
