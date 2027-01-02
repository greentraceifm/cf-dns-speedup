#!/bin/sh
set -eu
root=$(CDPATH= cd "$(dirname "$0")/.." && pwd)
# Replace the single production entry call. No credentials, network or real loader.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
sed '/^stable_live$/,$d' "$root/tools/audit-vm36-stable-live.sh" >"$work/functions.sh"
. "$work/functions.sh"
app=$work
: >"$app/cf-dns-speedup.sh"
sha256sum() { printf '%s  -\n' "$digest_fixture"; }
sleep() { [ "$1" = 2 ]; }
timeout() {
    [ "$*" = "45 bash $app/cf-dns-speedup.sh passwall-stable-pool-audit" ] || return 1
    printf x >>"$work/attempts"
    case "$scenario" in
        failed) echo PRIVATE >&2; return 1 ;;
        invalid) echo PRIVATE >&2 ;;
        dns|recovered)
            if [ "$scenario" = dns ] || [ "$(cat "$work/attempts")" = x ]; then
                echo 'curl: (6) Could not resolve host: api.cloudflare.com' >&2
            fi ;;
    esac
    printf '%s\n' "$summary"
    printf 'resolved_ip\tlatest_observed_at\tlatest_observed_epoch\tage_seconds\tspeed_MBps\thttp\tstatus\treason\n'
    printf '%s\tPRIVATE\t1\t1\t7\t%s\tok\t%s\n' "$ip" "$http" "$reason"
}
base='pool_rows=10;unoccupied=10;champion_time_rejected=10;after_real_gate=0;stable=0;promotion_ready=0;speed_ok=0;real_history_ips=1;real_qualified=0;final=0;real_header_legacy=1;real_header_verified_format=0;real_path_id_valid=0;real_profile_format_valid=0;real_stale_timestamp=1'
positive='pool_rows=1;unoccupied=1;champion_time_rejected=0;after_real_gate=1;stable=1;promotion_ready=1;speed_ok=1;real_history_ips=1;real_qualified=1;final=1;real_header_legacy=0;real_header_verified_format=1;real_path_id_valid=1;real_profile_format_valid=1;occupancy_known=1'
for scenario in stale health valid failed invalid dns recovered missing ambiguous reused mismatch unsupported \
    legacy schema path profile nonboolean promotion count missing_gate bad_ip bad_http; do
    : >"$work/attempts"
    summary="$base;occupancy_known=1"
    ip=192.0.2.1
    http=200
    digest_fixture=$expected
    reason=stale_timestamp
    calls=x
    result=unknown
    case "$scenario" in
        stale) result=verified ;;
        health) digest_fixture=$health_release; result=verified ;;
        valid|legacy|schema|path|profile|nonboolean|promotion|count|missing_gate|bad_ip|bad_http)
            reason=qualified
            summary=$positive
            case "$scenario" in
                valid) result=verified ;;
                legacy) summary=$(echo "$positive" | sed 's/header_legacy=0/header_legacy=1/') ;;
                schema) summary=$(echo "$positive" | sed 's/verified_format=1/verified_format=0/') ;;
                path) summary=$(echo "$positive" | sed 's/path_id_valid=1/path_id_valid=0/') ;;
                profile) summary=$(echo "$positive" | sed 's/profile_format_valid=1/profile_format_valid=0/') ;;
                nonboolean) summary=$(echo "$positive" | sed 's/path_id_valid=1/path_id_valid=2/') ;;
                promotion) summary=$(echo "$positive" | sed 's/promotion_ready=1/promotion_ready=0/') ;;
                count) summary=$(echo "$positive" | sed 's/speed_ok=1/speed_ok=2/') ;;
                missing_gate) summary=$(echo "$positive" | sed 's/after_real_gate=1;//') ;;
                bad_ip) ip=192.0.2.999 ;;
                bad_http) http=503 ;;
            esac ;;
        dns) calls=xx ;;
        recovered) calls=xx; result=verified ;;
        missing) summary=$base ;;
        ambiguous) summary="$base;occupancy_known=0" ;;
        reused) summary="$summary;final=0" ;;
        mismatch) reason=qualified ;;
        unsupported) calls=""; digest_fixture=unknown ;;
    esac
    output=$(stable_live)
    [ "$(cat "$work/attempts")" = "$calls" ]
    [ "$(printf '%s\n' "$output" | tail -n 1)" = "STABLE_LIVE=$result" ]
    case "$output" in *PRIVATE*) exit 1 ;; esac
    case "$result:$output" in unknown:*final=*) exit 1 ;; esac
done
if command -v jq >/dev/null 2>&1; then
    stock='{"inbounds":[{"protocol":"socks","port":1070}],"outbounds":[{"protocol":"vmess","settings":{"address":"auto.greentraceifm.top","port":443,"id":"PRIVATE"}}]}'
    [ "$(printf '%s\n' "$stock" | probe_shape)" = 'PAIR_LAYOUT=absent inbounds=1 vmess=1 api=false probe_ports=0' ]
    for change in '.api={}' '.inbounds[0].port=19170' '.outbounds+=.outbounds' \
        '.outbounds[0].settings.address="PRIVATE"' '.outbounds[0].streamSettings.sockopt.dialerProxy="PRIVATE"'; do
        output=$(printf '%s\n' "$stock" | jq "$change" | probe_shape)
        case "$output" in *PRIVATE*) exit 1 ;; PAIR_LAYOUT=unverified*) ;; *) exit 1 ;; esac
    done
    for invalid in '' '{' '{}' "$stock $stock" '{"inbounds":[{}],"outbounds":[{}]}'; do
        if printf '%s\n' "$invalid" | probe_shape >"$work/output"; then exit 1; fi
        [ ! -s "$work/output" ]
    done
else
    echo 'probe layout fixture checks skipped: jq unavailable'
fi
echo 'stable live audit tests passed'
