"""Read-only comparison of the deployed reserve lookup and three DNS resolvers."""
import base64
import re

import sidecar_cycle as source


# Run the reviewed bytes in memory, omitting the dispatcher and disabling file logs.
CHECK = r"""
set -eu
script=/root/cf-dns-speedup/cf-dns-speedup.sh
expected=94add91b7a5de8b745e0d18958475eae371f88f90fa5dbd40a94d3ef2f5b8bb3
health_release=048c3586ec0c96181b5006bfe16931216a4de67478035e3d04cfe768b2cc786d
[ -f "$script" ] && [ ! -L "$script" ] || exit 1
body=$(cat "$script")
digest=$(printf '%s\n' "$body" | sha256sum)
[ "${digest%% *}" = "$expected" ] || [ "${digest%% *}" = "$health_release" ] || exit 1
[ "$(printf '%s\n' "$body" | tail -n 1)" = 'main "$@"' ] || exit 1
{
    printf '%s\n' "$body" | sed '$d'
    cat <<'CHECK_END'
stable_audit_only=1
log() { :; }
load_config audit
set -f
for slot in $CF_RECORD_NAMES; do printf 'slot=%s\n' "$slot"; done
emergency_reserve_occupied_ips
CHECK_END
} | timeout 60 bash -s 2>/dev/null
"""


def check():
    start, _, before = source.read_live_slots()
    encoded = base64.b64encode(CHECK.encode("ascii")).decode("ascii")
    lines = source._read(f"printf '%s' '{encoded}' | base64 -d | {source.VM36} --stdin")
    if len(lines) != 10:
        raise ValueError("incomplete lookup")
    result = {}
    for name, address in zip(lines[:5], lines[5:]):
        match = re.fullmatch(r"slot=(auto[1-4]?)\.greentraceifm\.top", name)
        if not match or match[1] in result:
            raise ValueError("unexpected slot")
        result[match[1]] = source.project_ip(address)
    second, end, after = source.read_live_slots()
    if not start <= second <= end <= start + 120 or before != after or result != before:
        raise ValueError("stale or inconsistent DNS")


if __name__ == "__main__":
    try:
        check()
    except (OSError, ValueError):
        raise SystemExit("RESERVE_LOOKUP=BLOCKED") from None
    print("RESERVE_LOOKUP=PASS records=5 distinct=5 resolvers=3")
