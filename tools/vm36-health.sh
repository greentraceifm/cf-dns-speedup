#!/usr/bin/env bash
# Read-only, one bounded observation per active address. No forwarding claims.
set -euo pipefail
export LC_ALL=C
readonly gate=/root/cf-dns-speedup/router-candidate-gate.sh
readonly expected=fac40e6cfb99bbbc85758fab14a2e115cc9f5e685be063de27f4527cb98b92c4

health_snapshot() {
    local name ip j line dns
    local -A seen=()
    local -a lines=()
    dns=$(audit_dns_slots) || return 1
    mapfile -t lines <<< "$dns"
    [[ ${#lines[@]} == 5 ]] || return 1
    for j in 0 1 2 3 4; do
        name=auto
        if ((j)); then name+=$j; fi
        line=${lines[j]}
        ip=${line#*127.0.0.1=}
        ip=${ip%% *}
        [[ $ip =~ ^[0-9.]+$ && $line == "DNS $name.greentraceifm.top | 127.0.0.1=$ip | 192.168.1.1=$ip | 1.1.1.1=$ip" ]] || return 1
        [[ -z ${seen[$ip]:-} ]] || return 1
        bash "$gate" validate-candidate "$ip" || return 1
        seen[$ip]=1
        printf '%s %s\n' "$name" "$ip"
    done
}

health_head() {
    local ip=$1 info rc=0 peer http tcp tls
    info=$(curl -q -4 -sI --noproxy '*' --connect-timeout 2 --max-time 4 \
        --resolve "greentrace-speedtest.pages.dev:443:$ip" -o /dev/null \
        -w '%{remote_ip}|%{http_code}|%{time_connect}|%{time_appconnect}' \
        https://greentrace-speedtest.pages.dev/20mb.bin) || rc=$?
    IFS='|' read -r peer http tcp tls <<< "$info"
    if [[ $rc == 0 && $peer == "$ip" && $http == 200 && $tls =~ ^[0-9]+\.[0-9]+$ && $tls != 0.000000 ]]; then
        printf 'ok'
    elif [[ ( $rc == 7 || $rc == 28 || $rc == 35 ) && ( -z $peer || $peer == "$ip" ) ]]; then
        printf 'failed'
    else
        printf 'unknown'
    fi
}

health_once() {
    local baseline slots started name ip state count=0 unknown=0 result="" attempts first
    local digest
    digest=$(sha256sum < "$gate") || return 1
    [[ ${digest%% *} == "$expected" ]] || return 1
    baseline=$(sync_snapshot) || return 1
    started=$(date +%s)
    slots=$(health_snapshot) || return 1
    while read -r name ip; do
        first=$(date +%s)
        attempts=1
        state=$(health_head "$ip") || return 1
        while [[ $state == failed && $attempts -lt 3 ]]; do
            sleep 2
            state=$(health_head "$ip") || return 1
            attempts=$((attempts+1))
        done
        if (( $(date +%s) - first > 30 )); then state=unknown; fi
        case "$state" in
            failed) count=$((count+1));;
            unknown) unknown=$((unknown+1));;
        esac
        result+=" $name=$state/$attempts"
    done <<< "$slots"
    local final finished
    final=$(health_snapshot) || return 1
    [[ $slots == "$final" && $(sync_snapshot) == "$baseline" ]] || return 1
    finished=$(date +%s) || return 1
    (( finished >= started && finished - started < 55 )) || return 1
    local action=observe
    if ((count > 1)); then action=check_shared_upstream
    elif ((unknown)); then action=check_monitor
    elif ((count)); then action=verify_forwarding
    fi
    printf 'schema=cfip.health.v1 epoch=%s path=direct_head apply=false action=%s%s\n' "$started" "$action" "$result"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    # shellcheck source=tools/audit-vm36-slots.sh
    source "$(dirname "$0")/audit-vm36-slots.sh"
    exec 8<"$0"
    flock -n 8 || exit 75
    health_once || { echo 'CFIP_HEALTH=BLOCKED'; exit 1; }
fi
