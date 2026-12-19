#!/usr/bin/env bash
# Keep a bounded, volatile record. Losing history must never grant a qualification.
set -euo pipefail
health_sample() {
    local start=$1 sample rc reason
    if sample=$(timeout 52 /bin/bash ./vm36-health.sh 2>/dev/null); then
        printf '%s\n' "$sample"
        return 0
    else
        rc=$?
    fi
    case "$rc" in
        75) reason=monitor_lock ;;
        124) reason=timeout ;;
        137|143) reason=terminated ;;
        *) reason=sample_failed ;;
    esac
    printf 'schema=cfip.health.v1 epoch=%s path=direct_head apply=false action=check_monitor reason=%s\n' "$start" "$reason"
}

[[ ${BASH_SOURCE[0]} == "$0" ]] || return 0
umask 077
cd /root/cfip-health
exec 9<health-loop.sh
flock -n 9 || exit 75
state=/tmp/cfip-health
if [[ ! -e $state ]]; then mkdir -m 700 "$state"; fi
[[ -d $state && ! -L $state ]] || exit 1
ls -ldn "$state" | awk '$1=="drwx------" && $3==0 {ok=1} END {exit !ok}' || exit 1
previous=
while :; do
    start=$(date +%s)
    if [[ -e stop ]]; then exit 0; fi
    sample=$(health_sample "$start")
    action=${sample#*action=}
    action=${action%% *}
    if [[ $action != "$previous" ]]; then
        logger -t cfip-health "$sample" || true
        previous=$action
    fi
    printf '%s\n' "$sample" >> "$state/history"
    if (( $(wc -c < "$state/history") > 1048576 )); then
        mv -f "$state/history" "$state/previous"
    fi
    printf '%s\n' "$sample" > "$state/next"
    mv -f "$state/next" "$state/latest"
    delay=$((start + 60 - $(date +%s)))
    if (( delay < 1 || delay > 60 )); then delay=60; fi
    sleep "$delay"
done
