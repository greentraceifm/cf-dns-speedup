#!/bin/sh
set -eu
umask 077
export LC_ALL=C TZ=CST-8
root=$(CDPATH= cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
APP=$work

# Exercise only marked shell blocks. Never invoke PowerShell or SSH.
extract_block() {
    awk -v label="$1" '
    { sub(/\r$/, "") }
    $0=="# BEGIN " label { begin++; inside=1; next }
    $0=="# END " label { end++; inside=0; next }
    inside { print }
    END { if (begin!=1 || end!=1 || inside) exit 1 }
    ' "$root/tools/Invoke-CfipReadonlyAudit.ps1"
}
extract_block 'RESERVE AUDIT' > audit.sh
extract_block 'VM36 SUMMARY' > summary.sh
extract_block 'HTTP AUDIT' > http.sh

now=1797026400 # 2026-12-12 06:00:00 BJT
date() { [ "$#" = 1 ] && [ "$1" = +%s ] || exit 1; printf '%s\n' "$now"; }
env_file=sidecar-auto-sync.env
latest=sidecar-auto-sync.latest.tsv
history=sidecar-auto-sync-history.tsv
log=sidecar-auto-sync.log
report=emergency-reserve.latest.tsv
flag=CFIP_AUTO_SYNC_RESERVE_ENABLED
source=/tmp/cfip-sidecar-auto-sync.Ab9xZ2/reserve-candidates.tsv
at='2026-12-12 04:35:12'
done_at='2026-12-12 04:36:36'
id=20261212T043500-499
sync_event() {
    printf '%s\t%s\t\t\t\t%s;task_id=%s\n' "$1" "$2" "${4:-PRIVATE_DETAIL}" "$3"
}
sync_files() {
    {
        printf 'observed_at\tstatus\tcandidate_ip\trecord_name\tprevious_ip\tdetail\n'
        sync_event "$@"
    } > "$latest"
    cp "$latest" "$history"
}
reserve() {
    printf 'observed_at\tsource\tsource_rows\tnew_rows\texcluded_occupied\tstale_rows\taccepted_rows\tqualified_review_count\tstatus\n' > "$report"
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$@" >> "$report"
}
attempt() { printf '%s reserve observation %s\n' "$1" "$2" > "$log"; }
baseline() {
    printf '%s=1\n' "$flag" > "$env_file"
    sync_files "$done_at" updated "$id"
    attempt "$at" 'result: no_candidates'
    reserve "$at" "$source" 0 0 0 0 0 2 no_candidates
}
passed=0
check() {
    name=$1
    # Check the entire output, including the generic tail, for disclosure.
    printf 'SYNC_LOG_LAST=%s\nRESERVE_IMPORT_FLAG=%s\nRESERVE_LAST_ATTEMPT=%s\nRESERVE_LAST_REPORT=%s\n' \
        "${5:-$at reserve_observation}" "${4:-1}" "${3:-$2}" "$2" > expected
    . ./audit.sh > output 2> errors
    {
        IFS= read -r latest_line
        IFS= read -r history_line
        case "$latest_line $history_line" in *PRIVATE*|*task_id*|*';'*) exit 1 ;; esac
        while IFS= read -r line; do printf '%s\n' "$line"; done
    } < output > actual
    if [ -s errors ] || ! cmp -s expected actual; then
        printf 'reserve audit mismatch: %s\n' "$name" >&2
        diff expected actual >&2 || :
        exit 1
    fi
    passed=$((passed+1))
}

empty="same_cycle $at status=no_candidates source_rows=0 new_rows=0 occupied=0 stale=0 accepted=0 review=2"
logged="$at result=no_candidates"
baseline
check empty_with_historical_review "$empty" "$logged"
[ "$latest_line" = "SYNC_LATEST=$done_at status=updated" ]
[ "$history_line" = "SYNC_HISTORY_LAST=$done_at status=updated" ]
printf '%s Cloudflare competition slot sync complete: record=PRIVATE_RECORD; PassWall was not stopped or restarted\n' "$done_at" >> "$log"
check later_sync_log "$empty" "$logged" 1 "$done_at sync_complete"
printf '%s=0\n' "$flag" > "$env_file"
check disabled disabled disabled 0 "$done_at sync_complete"
printf 'export %s="1" # PRIVATE_COMMENT\n' "$flag" > "$env_file"
sync_files "$done_at" awaiting_primary_baseline "$id"
check non_updating_sync "$empty" "$logged" 1 "$done_at sync_complete"

# Failed observations are new. Duplicates need not appear in any counter.
attempt "$at" 'result: updated'
reserve '2026-12-12 04:35:11' "$source" 4 2 1 0 0 3 updated
check failed_rows 'same_cycle 2026-12-12 04:35:11 status=updated source_rows=4 new_rows=2 occupied=1 stale=0 accepted=0 review=3' "$at result=updated"
reserve "$at" "$source" 12 12 0 0 12 12 updated
check limit "same_cycle $at status=updated source_rows=12 new_rows=12 occupied=0 stale=0 accepted=12 review=12" "$at result=updated"
attempt "$at" 'result: already_processed'
reserve "$at" "$source" 2 0 0 0 0 0 already_processed
check duplicates "same_cycle $at status=already_processed source_rows=2 new_rows=0 occupied=0 stale=0 accepted=0 review=0" "$at result=already_processed"
reserve "$at" "$source" 3 0 1 2 0 1 already_processed
check stale_export "same_cycle $at status=already_processed source_rows=3 new_rows=0 occupied=1 stale=2 accepted=0 review=1" "$at result=already_processed"

baseline
reserve '2026-12-11 04:35:12' "$source" 0 0 0 0 0 2 no_candidates
check old_report stale "$logged"
attempt '2026-12-11 04:35:12' 'result: no_candidates'
check old_pair stale stale 1 '2026-12-11 04:35:12 reserve_observation'
for reason in export_unavailable import_failed unconfirmed; do
    case "$reason" in
        export_unavailable) msg='restricted reserve export unavailable' ;;
        import_failed) msg='emergency reserve import failed' ;;
        unconfirmed) msg='no confirmed import report' ;;
    esac
    printf '%s reserve observation result: no_candidates\n%s reserve observation skipped: %s\n' \
        '2026-12-11 04:35:12' "$at" "$msg" > "$log"
    check "$reason" skipped "$at skipped=$reason"
done
reserve "$at" "$source" 0 0 0 0 0 0 no_source
check no_source_is_unconfirmed skipped "$at skipped=unconfirmed"
attempt "$at" 'result: no_candidates'
check no_source_is_not_empty mismatch "$logged"
reserve "$at" "$source" 1 1 0 0 1 0 updated
check status_disagrees mismatch "$logged"
reserve '2026-12-12 04:35:13' "$source" 0 0 0 0 0 2 no_candidates
check report_after_result mismatch "$logged"
reserve '2026-12-12 04:34:59' "$source" 0 0 0 0 0 2 no_candidates
check same_date_before_start stale "$logged"
baseline
attempt '2026-12-12 04:36:37' 'result: no_candidates'
check after_sync ambiguous_attempt ambiguous_attempt 1 '2026-12-12 04:36:37 reserve_observation'
baseline
printf '%s reserve observation skipped: emergency reserve import failed\n' "$at" >> "$log"
check multiple_attempts ambiguous_attempt
baseline
sync_files '2026-12-12 04:40:00' updated "$id"
attempt '2026-12-12 04:38:13' 'result: no_candidates'
check import_timeout mismatch '2026-12-12 04:38:13 result=no_candidates' 1 '2026-12-12 04:38:13 reserve_observation'
sync_files '2026-12-12 05:05:01' updated "$id"
check sync_timeout unverified_sync unverified_sync 1 '2026-12-12 04:38:13 reserve_observation'

# A failed sync appends history without replacing the last successful latest.
for status in failed failed_rolled_back rollback_failed manual_review; do
    baseline
    sync_event '2026-12-12 05:00:01' "$status" 20261212T050000-517 >> "$history"
    check "$status" sync_failed
    [ "$history_line" = "SYNC_HISTORY_LAST=2026-12-12 05:00:01 status=$status" ]
done
baseline
printf '%s ERROR: PRIVATE_TOKEN\n' '2026-12-12 05:00:01' >> "$log"
check failed_before_history unverified_sync unverified_sync 1 '2026-12-12 05:00:01 error'
baseline
sync_event "$done_at" updated "$id" >> "$history"
check overlapping_sync unverified_sync
baseline
printf 'PRIVATE_PARTIAL' >> "$history"
check truncated_history unverified_sync
baseline
now=1797107699 # One second before the next 04:35.
check before_next_run "$empty" "$logged"
now=1797107700
check missed_next_run stale
now=1797021312
check future_finish unverified_sync
now=1797026400
sync_event "$done_at" updated 20261212T043501-500 > "$latest"
check inconsistent_latest unverified_sync
sync_files "$done_at" updated 20261212T046100-499
check bad_task_time unverified_sync
sync_files "$done_at" updated "$id" "task_id=$id"
check two_task_ids unverified_sync
sync_files "$done_at" PRIVATE_STATUS "$id"
check unknown_terminal unverified_sync
baseline
rm "$history"
check missing_history unverified_sync
baseline
rm "$latest"
check missing_latest unverified_sync
baseline
rm "$log"
check missing_log missing_attempt missing_attempt 1 unknown
baseline
rm "$report"
check missing_report missing "$logged"
: > "$report"
check empty_report invalid "$logged"

baseline
for fields in \
    '13 0 0 0 0 0 already_processed' '1 0 0 0 0 13 already_processed' \
    '0 0 0 0 0 01 no_candidates' '1 0 0 0 0 0 no_candidates' \
    '0 0 0 0 0 0 already_processed' '1 1 0 0 0 0 already_processed' \
    '1 0 0 0 0 0 updated' '1 1 0 0 2 0 updated' \
    '2 1 2 0 0 0 updated' '2 1 0 1 0 0 updated' \
    '0 0 0 0 0 1 no_source' '0 0 0 0 -1 0 no_candidates' \
    '0 0 0 0 0 PRIVATE_COUNT no_candidates' '0 0 0 0 0 0 PRIVATE_STATUS'; do
    # shellcheck disable=SC2086
    reserve "$at" "$source" $fields
    check "$fields" invalid "$logged"
done
for bad in '2026-02-29 04:35:12' '2026-12-12 24:00:00' '2026-12-12 04:35:60' '2026-12-12 4:35:12'; do
    reserve "$bad" "$source" 0 0 0 0 0 2 no_candidates
    check bad_timestamp invalid "$logged"
done
for bad in '/root/PRIVATE_PATH/reserve-candidates.latest.tsv' '/tmp/cfip-sidecar-auto-sync.Ab9xZ/reserve-candidates.tsv' "$source.extra"; do
    reserve "$at" "$bad" 0 0 0 0 0 2 no_candidates
    check wrong_source invalid "$logged"
done
baseline
printf 'PRIVATE_EXTRA\n' >> "$report"
check extra_row invalid "$logged"
printf 'PRIVATE_HEADER\n%s\t%s\t0\t0\t0\t0\t0\t2\tno_candidates\n' "$at" "$source" > "$report"
check wrong_header invalid "$logged"
baseline
reserve "$at" "$source" 0 0 0 0 0 2 "no_candidates$(printf '\t')PRIVATE_COLUMN"
check extra_column invalid "$logged"
baseline
printf '%s reserve obs' "$at" >> "$log"
check truncated_attempt invalid_attempt invalid_attempt 1 redacted
baseline
printf '%s reserve observation result: no_candidates PRIVATE_TOKEN\n' "$at" >> "$log"
check poisoned_tail invalid_attempt
attempt "$at" 'skipped: PRIVATE_REASON'
check unknown_reason invalid_attempt
attempt "$at" 'result: no_source'
check impossible_result invalid_attempt
attempt '2026-02-29 04:35:12' 'result: no_candidates'
check malformed_attempt invalid_attempt invalid_attempt 1 redacted
baseline
printf '%s ERROR: PRIVATE_TOKEN\n' "$done_at" >> "$log"
check generic_tail "$empty" "$logged" 1 "$done_at error"
printf '%s=1=PRIVATE_TOKEN\n' "$flag" > "$env_file"
check poisoned_flag unknown_flag unknown_flag invalid "$done_at error"
printf '%s=1\n%s=1\n' "$flag" "$flag" > "$env_file"
check duplicate_flag unknown_flag unknown_flag invalid "$done_at error"
printf 'OTHER=PRIVATE_TOKEN\n' > "$env_file"
check unset_flag unknown_flag unknown_flag unset "$done_at error"
: > "$env_file"
check empty_env unknown_flag unknown_flag unset "$done_at error"
rm "$env_file" "$latest" "$history" "$log" "$report"
check all_missing unknown_flag unknown_flag MISSING_ENV unknown

# The lookup function sees only these responses, including errors with useful-looking stdout.
nslookup() {
    printf '%s\n' "$*" >> calls
    printf 'PRIVATE_STDERR\n' >&2
    if [ "$mode" = retry ] && [ ! -f tried ]; then
        : > tried
        return 1
    fi
    printf '%b\n' "$sample"
    [ "$mode" != error ]
}
sleep() { [ "$1" = 1 ]; }
. "$root/tools/audit-vm36-slots.sh"
dns_check() {
    sample=$2
    mode=${3:-success}
    : > calls
    actual=$(dns_answer auto.example.test 192.0.2.1 2> errors)
    if [ "$actual" != "$1" ] || [ -s errors ] ||
        ! awk -v count="${4:-1}" '$0!="-type=A auto.example.test 192.0.2.1" {bad=1} END {exit (bad || NR!=count)}' calls; then
        printf 'DNS audit mismatch: expected %s, got %s\n' "$1" "$actual" >&2
        exit 1
    fi
    passed=$((passed+1))
}
resolver='Server:\t\t192.0.2.1\nAddress:\t192.0.2.1:53\n\nNon-authoritative answer:\n'
answer='Name:\tauto.example.test\nAddress: 104.17.10.1'
dns_check 104.17.10.1 "$resolver$answer"
dns_check 104.17.10.1 'Name: AUTO.EXAMPLE.TEST.\nAddress 1: 104.17.10.1'
dns_check 104.17.10.1 "$answer" retry 2
dns_check QUERY_ERROR "$answer" error 3
dns_check NO_ANSWER "$resolver" success 3
dns_check NO_ANSWER 'Name: auto.example.test' success 3
dns_check NAME_MISMATCH 'Name: auto.example.test.PRIVATE\nAddress: 104.17.10.1'
dns_check NAME_MISMATCH 'Name: autoXexampleXtest\nAddress: 104.17.10.1'
dns_check AMBIGUOUS "$answer\nAddress: 104.17.10.2"
dns_check AMBIGUOUS "$answer\nAddress: 104.17.10.1"
dns_check AMBIGUOUS "$answer\nName: other.example.test\nAddress: 104.17.10.2"
dns_check INVALID_ANSWER "auto.example.test canonical name = PRIVATE\n$answer"
dns_check INVALID_ANSWER "$answer\n** server returned PRIVATE"
dns_check INVALID_ANSWER 'Address: 192.0.2.1'
for ip in 256.1.1.1 1.2.3.04 1.2.3 1.2.3.4.5 ::1 1.1.1.1:53 '1.2.3.4 PRIVATE' 'PRIVATE'; do
    dns_check INVALID_ANSWER "Name: auto.example.test\nAddress: $ip"
done

# A failed lock check or a sync committed during DNS resolution invalidates
# the entire snapshot, even if a partial answer would look usable.
(
    sync_snapshot() {
        [ "$mode" != busy ] || return 1
        if [ -f changed ]; then echo after; else echo before; fi
    }
    audit_dns_slots() {
        if [ "$mode" = changed ]; then : > changed; fi
        echo DNS_OK
    }
    mode=success
    [ "$(audit_queue_slots)" = "VM36_SNAPSHOT=$now $now
DNS_OK" ] || exit 1
    for mode in busy changed; do
        if audit_queue_slots > output; then exit 1; fi
        [ ! -s output ] || exit 1
    done
)
passed=$((passed+3))

curl() {
    printf '%s\n' "$*" >> http_calls
    printf 'PRIVATE_STDERR\n' >&2
    printf '%b' "$receipt"
    return "$curl_rc"
}
http_check() {
    receipt=$1 curl_rc=$2
    : > http_calls
    . ./http.sh > output 2> errors
    [ ! -s errors ] && [ "$(wc -l < http_calls)" = 4 ] && [ "$(wc -l < output)" = 8 ] || exit 1
    for host in www.google.com www.youtube.com; do
        for method in DEFAULT SOCKS; do
            url="https://$host/generate_204"
            grep -Fxq "${method}_HTTP $url=$3" output || exit 1
            grep -Fxq "HTTP_TIMING route=$method url=$url rc=$2 $4" output || exit 1
        done
    done
    passed=$((passed+1))
}
times='dns_s=0.02 tcp_s=0.08 tls_s=1.14 first_s=1.23 total_s=1.24'
http_check '204 0.02 0.08 1.14 1.23 1.24' 0 204 "$times"
http_check '503 0.02 0.08 1.14 1.23 1.24' 0 503 "$times"
http_check '204 0.02 0.08 1.14 1.23 1.24' 28 000 "$times"
http_check '000 0.00 0.00 0.00 0.00 8.00' 6 000 'dns_s=0.00 tcp_s=0.00 tls_s=0.00 first_s=0.00 total_s=8.00'
http_check '204 0.02 0.08 1.14 1.23 PRIVATE' 0 000 'timing=unknown'
http_check '204 0.02 0.08 1.14 1.23 1.24\nPRIVATE' 0 000 'timing=unknown'
http_check '' 127 000 'timing=unknown'
unset -f curl

# Run the complete summary against private fixtures and fake process/cron output.
baseline
for file in cf-dns-speedup.sh router-candidate-gate.sh sidecar-auto-sync.sh; do : > "$file"; done
printf '%s\n' 'CFST_OBSERVE_CRON="30 8,10,14,20 * * *"' 'CFST_PASSWALL_STABLE_REPAIR_MIN_SPEED=6.5' \
    'CFST_PASSWALL_STABLE_REPAIR_APPLY=1=PRIVATE_FLAG' 'OTHER=PRIVATE' > config.env
printf '%s\n' 'CFIP_AUTO_SYNC_APPLY=0' 'CFIP_AUTO_SYNC_PRIMARY_PROMOTION_APPLY=PRIVATE' >> "$env_file"
printf 'observed_at\tsection\tremarks\taddress\tport\tbytes\ttotal_s\tspeed_bps\tspeed_MBps\thttp\tstatus\tresolved_ip\n' > passwall-node-observation-history.tsv
printf '%s\tPRIVATE_ID\tPRIVATE_NAME\tPRIVATE_HOST\t443\t1024\t1\t1024\t4.25\t200\tdegraded\tPRIVATE_IP\n' "$at" >> passwall-node-observation-history.tsv
printf 'PRIVATE_LOG\n%s passwall node observe completed: status=degraded\n' "$at" > passwall-node-observe.log
printf 'name\tcurrent_ip\tdesired_ip\taction\treason\nPRIVATE\tPRIVATE\tPRIVATE\tblocked_insufficient_stable_pool\tgate_counts=stable=0;final=0;real_history_ips=2\n' > passwall-stable-repair.latest.tsv
printf 'PRIVATE_HISTORY\nPRIVATE_TOKEN\n' > champion-pool.tsv
ps() { printf ' 123 root /tmp/xray run -c PRIVATE_PATH\n 124 root bash /tmp/sidecar-auto-sync.sh PRIVATE_ARG\n'; }
crontab() { printf '35 4 * * * timeout 1800 /tmp/sidecar-auto-sync.sh run PRIVATE_CRON\n# passwall-node-observe.sh\n'; }
. ./summary.sh > summary 2> errors
[ ! -s errors ]
if grep -Eq 'PRIVATE|task_id=|reserve-candidates|/tmp/xray' summary; then
    echo 'unexpected raw data in VM36 summary' >&2
    exit 1
fi
for expected in 'CFST_OBSERVE_CRON=30 8,10,14,20 * * *' 'CFST_PASSWALL_STABLE_REPAIR_MIN_SPEED=6.5' \
    'CFST_PASSWALL_STABLE_REPAIR_APPLY=invalid' 'CFIP_AUTO_SYNC_APPLY=0' 'CFIP_AUTO_SYNC_PRIMARY_PROMOTION_APPLY=invalid' \
    'FILE=champion-pool.tsv LINES=2' "FILE=passwall-node-observation-history.tsv LINES=2 last=$at speed_MBps=4.25 http=200 status=degraded" \
    'FILE=passwall-stable-repair.latest.tsv LINES=2 action=blocked_insufficient_stable_pool final=0' \
    'SYNC_JOBS=1 DAILY_0435=1 OBSERVE_JOBS=0' 'OBSERVE_LOG_LAST_EVENT=degraded' \
    'XRAY_PROCESS_MATCHES=1 CFIP_PROCESS_MATCHES=1'; do
    grep -Fqx "$expected" summary || { printf 'missing summary: %s\n' "$expected" >&2; exit 1; }
done
passed=$((passed+1))
printf 'reserve, DNS and VM36 summary audit tests passed (%s cases)\n' "$passed"
