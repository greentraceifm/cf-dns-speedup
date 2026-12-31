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
        if ((j)); then name="auto$j"; fi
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
    local ip=$1 info rc=0 peer http tcp tls first total ray state phase pop=- stamp
    stamp=$(date +%s) || return 1
    info=$(curl -q -4 -sI --noproxy '*' --connect-timeout 2 --max-time 4 \
        --resolve "greentrace-speedtest.pages.dev:443:$ip" -o /dev/null \
        -w '%{remote_ip}|%{http_code}|%{time_connect}|%{time_appconnect}|%{time_starttransfer}|%{time_total}|%header{cf-ray}' \
        https://greentrace-speedtest.pages.dev/20mb.bin) || rc=$?
    IFS='|' read -r peer http tcp tls first total ray <<< "$info"
    if [[ $rc == 0 && $peer == "$ip" && $http == 200 && $tls =~ ^[0-9]+\.[0-9]+$ && $tls != 0.000000 ]]; then
        state=ok
    elif [[ ( $rc == 7 || $rc == 28 || $rc == 35 ) && ( -z $peer || $peer == "$ip" ) ]]; then
        state=failed
    else
        state=unknown
    fi
    # Record only milestones actually reached. A timeout before TCP completion
    # does not identify which network hop failed. Never keep a full Ray ID.
    local timing
    for timing in "$tcp" "$tls" "$first" "$total"; do
        if [[ ! $timing =~ ^[0-9]{1,2}\.[0-9]{6}$ || ! $http =~ ^[0-9]{3}$ ]]; then
            printf '%s %s,%s,000,-,-,-,-,unmeasured,-' "$state" "$stamp" "$rc"
            return
        fi
    done
    if [[ -n $peer && $peer != "$ip" ]]; then phase=peer
    elif [[ $state == ok ]]; then
        phase=ok
        if [[ $ray =~ ^[0-9a-fA-F]{16,32}-([A-Z]{3})$ ]]; then pop=${BASH_REMATCH[1]}; fi
    elif [[ $rc == 7 ]]; then phase=connect
    elif [[ $rc == 35 ]]; then phase=tls
    elif [[ $rc == 28 ]]; then
        if [[ $tcp == 0.000000 ]]; then phase=before_tcp
        elif [[ $tls == 0.000000 ]]; then phase=before_tls
        elif [[ $first == 0.000000 ]]; then phase=before_reply
        else phase=after_reply
        fi
    elif [[ $rc == 0 && $peer == "$ip" && $http != 200 ]]; then phase=http
    else phase=unknown
    fi
    printf '%s %s,%s,%s,%s,%s,%s,%s,%s,%s' "$state" "$stamp" "$rc" "$http" \
        "$tcp" "$tls" "$first" "$total" "$phase" "$pop"
}

health_phases() (
    local dir=$1 line=$2 file bytes
    umask 077
    [[ -d $dir && ! -L $dir && ${#line} -le 2048 ]] || return 1
    # VM36 has no stat; only inspect mode and UID, never parse the pathname.
    # shellcheck disable=SC2012
    ls -ldn "$dir" | awk -v uid="$EUID" 'NR==1 && $1=="drwx------" && $3==uid {ok=1} END {exit !ok}' || return 1
    for file in "$dir/phases" "$dir/phases.previous"; do
        [[ ! -L $file && ( ! -e $file || -f $file ) ]] || return 1
    done
    if [[ -f $dir/phases ]]; then
        bytes=$(wc -c < "$dir/phases") || return 1
        if (( bytes + ${#line} + 1 > 2097152 )); then
            mv -f "$dir/phases" "$dir/phases.previous" || return 1
        fi
    fi
    printf '%s\n' "$line" >> "$dir/phases"
)

health_once() {
    local baseline slots started name ip state count=0 unknown=0 result="" attempts first
    local digest detail="" attempt fingerprint
    digest=$(sha256sum < "$gate") || return 1
    [[ ${digest%% *} == "$expected" ]] || return 1
    baseline=$(sync_snapshot) || return 1
    started=$(date +%s)
    slots=$(health_snapshot) || return 1
    while read -r name ip; do
        first=$(date +%s)
        fingerprint=$(printf '%s' "$ip" | sha256sum) || return 1
        detail+=" $name=${fingerprint:0:16}:"
        for attempts in 1 2 3; do
            attempt=$(health_head "$ip") || return 1
            state=${attempt%% *}
            detail+=${attempt#* }
            [[ $state == failed && $attempts -lt 3 ]] || break
            detail+=";"
            sleep 2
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
    if [[ -n ${1:-} ]] && ! health_phases "$1" "schema=cfip.head.v1 epoch=$started$detail"; then
        logger -t cfip-health 'phase_history_unavailable' || true
    fi
    printf 'schema=cfip.health.v1 epoch=%s path=direct_head apply=false action=%s%s\n' "$started" "$action" "$result"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    # shellcheck source=tools/audit-vm36-slots.sh
    source "$(dirname "$0")/audit-vm36-slots.sh"
    exec 8<"$0"
    flock -n 8 || exit 75
    # Only the installed loop writes the bounded auxiliary history.
    phases=""
    if [[ $PWD == /root/cfip-health && $0 == ./vm36-health.sh ]]; then phases=/tmp/cfip-health; fi
    health_once "$phases" || { echo 'CFIP_HEALTH=BLOCKED'; exit 1; }
fi
