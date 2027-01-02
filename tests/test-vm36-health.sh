#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
fixture=$(mktemp -d)
trap 'rm -f "$fixture"/{test.sh,phases,phases.previous,calls}; rmdir "$fixture"' EXIT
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
    [[ $3 == -sI && $7 == 2 && $9 == 4 && ${13} == /dev/null ]] || exit 1
    printf 'head\n' >> "$fixture/calls"
    if [[ -n ${simulated:-} ]]; then printf '%s' "$simulated"; return "$rc_test"; fi
    case "$ip" in
        104.17.1.1) [[ ${offline:-0} -lt 1 ]] || { printf '|000|0.000000|0.000000|0.000000|0.001000|'; return 7; };;
        104.17.1.2) [[ ${offline:-0} -lt 2 ]] || { printf '|000|0.000000|0.000000|0.000000|2.000000|'; return 28; };;
    esac
    printf '%s|200|0.010000|0.020000|0.030000|0.030001|0123456789abcdef-HKG' "$ip"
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
    : > "$fixture/calls"
    [[ $(offline=2 health_once "$fixture") == *"action=check_shared_upstream auto=failed/3 auto1=failed/3 auto2=ok/1 auto3=ok/1 auto4=ok/1" ]]
    [[ $(wc -l < "$fixture/calls") == 9 ]]
    [[ $(grep -o ',connect,-' "$fixture/phases" | wc -l) == 3 ]]
    [[ $(grep -o ',before_tcp,-' "$fixture/phases" | wc -l) == 3 ]]
    [[ $(grep -o ',ok,HKG' "$fixture/phases" | wc -l) == 3 ]]
    if grep -Eq '104\.17\.|0123456789abcdef-HKG' "$fixture/phases"; then exit 1; fi
    local simulated rc_test
    simulated='104.17.1.1|000|0.011000|0.000000|0.000000|2.001000|0123456789abcdef-HKG'
    rc_test=28
    [[ $(health_head 104.17.1.1) == 'failed '*',before_tls,-' ]]
    simulated='104.17.1.1|000|0.011000|0.022000|0.000000|4.001000|'
    [[ $(health_head 104.17.1.1) == 'failed '*',before_reply,-' ]]
    simulated='104.17.1.1|000|0.011000|0.022000|0.032000|4.001000|'
    [[ $(health_head 104.17.1.1) == 'failed '*',after_reply,-' ]]
    rc_test=35
    [[ $(health_head 104.17.1.1) == 'failed '*',tls,-' ]]
    rc_test=0
    simulated='104.17.1.1|200|0.011000|0.022000|0.032000|0.040000|sensitive-data-SJC'
    [[ $(health_head 104.17.1.1) == 'ok '*',ok,-' ]]
    [[ $(health_head 104.17.1.2) == 'unknown '*',peer,-' ]]
    simulated='104.17.1.1|503|0.011000|0.022000|0.032000|0.040000|0123456789abcdef-SJC'
    [[ $(health_head 104.17.1.1) == 'unknown '*',http,-' ]]
    simulated='bad'
    [[ $(health_head 104.17.1.1) == 'unknown '*',unmeasured,-' ]]
    truncate -s 2097152 "$fixture/phases"
    health_phases "$fixture" record
    [[ $(<"$fixture/phases") == record && -s $fixture/phases.previous ]]
    rm "$fixture/phases"
    ln -s "$fixture/calls" "$fixture/phases"
    if health_phases "$fixture" record; then exit 1; fi
    echo 'CFIP_HEAD_PHASES=PASS'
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
