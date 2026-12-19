#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
fixture=$(mktemp -d)
trap 'rm -f "$fixture/test.sh"; rmdir "$fixture"' EXIT
audit_dns_slots() {
    local n addr
    for n in 0 1 2 3 4; do
        addr="104.17.1.$((n+1))"
        printf 'DNS auto%s.greentraceifm.top | 127.0.0.1=%s | 192.168.1.1=%s | 1.1.1.1=%s\n' \
          "${n#0}" "$addr" "$addr" "${bad:-$addr}"
    done
}
sync_snapshot() { echo stable; }
sleep() { :; }
curl() {
    local ip=${11##*:}
    case "$ip" in
        104.17.1.1) [[ ${offline:-0} -lt 1 ]] || return 7;;
        104.17.1.2) [[ ${offline:-0} -lt 2 ]] || return 28;;
    esac
    printf '%s|200|0.010000|0.020000' "$ip"
}
run_health() {
    # Substitute the installed path only in the isolated filesystem fixture.
    sed 's|^readonly gate=.*|readonly gate=./router-candidate-gate.sh|' \
        tools/vm36-health.sh > "$fixture/test.sh"
    source "$fixture/test.sh"
    [[ $(health_once) == *"action=observe "* ]]
    [[ $(offline=1 health_once) == *"action=verify_forwarding auto=failed/3"* ]]
    [[ $(offline=2 health_once) == *"action=check_shared_upstream "* ]]
    if bad=127.0.0.1 health_once; then exit 1; fi
    echo 'CFIP_NATIVE_HEALTH=PASS'
}
run_health
source tools/health-loop.sh
timeout() {
    if (( exit_code )); then printf 'sensitive diagnostic'; return "$exit_code"; fi
    echo good
}
exit_code=0
[[ $(health_sample 123) == good ]]
for outcome in 75:monitor_lock 124:timeout 137:terminated 143:terminated 1:sample_failed; do
    exit_code=${outcome%:*}
    [[ $(health_sample 123) == "schema=cfip.health.v1 epoch=123 path=direct_head apply=false action=check_monitor reason=${outcome#*:}" ]]
done
echo 'CFIP_HEALTH_REASONS=PASS'
