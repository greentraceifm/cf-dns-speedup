#!/usr/bin/env bash
set -Eeuo pipefail
root=$(cd -- "$(dirname -- "$0")/.." && pwd)
export TZ=UTC0 LC_ALL=C
APP_DIR=$(mktemp -d)
trap 'rm -rf -- "$APP_DIR"' EXIT
source <(sed '$d' "$root/cf-dns-speedup.sh")
epoch=1797054000
date() { if [[ $* == +%s ]]; then echo "$epoch"; else command date "$@"; fi; }
stamp=$(date -d "@$epoch" '+%F %T')
ip=192.0.2.20
CF_RECORD_NAMES='auto auto1 auto2 auto3 auto4'
CFST_PASSWALL_REAL_PATH_ID=vm36-real
CFST_PASSWALL_REAL_PROFILE_SHA256=$(printf 'a%.0s' {1..64})
CFST_PASSWALL_STABLE_REPAIR_REQUIRE_REAL_PASS=1
CFST_PASSWALL_REAL_PASS_RECENT_ROWS=3
base_header=$'observed_at\tsection\tremarks\taddress\tport\tbytes\ttotal_s\tspeed_bps\tspeed_MBps\thttp\tstatus\tresolved_ip'
extra_header=$'path_mode\tpeer_source\tpeer_ip\tconnection_id\tpeer_connection_id\tpath_id\tconfig_fingerprint\texpected_bytes\tcurl_exit\texpires_epoch\ttask_id'
header="$base_header"$'\t'"$extra_header"
fields=("$stamp" benchmark node "$ip" 443 20971520 2 10485760 10.00 200 ok "$ip" production_passwall outbound_connection "$ip"
        probe-1 probe-1 "$CFST_PASSWALL_REAL_PATH_ID" "$CFST_PASSWALL_REAL_PROFILE_SHA256" 20971520 0 "$epoch" task-1)
row() { local IFS=$'\t'; printf '%s\n' "${*}"; }
row ip best avg recent fail first last source health score low type state reason count passes lows ready > "$CHAMPION_POOL_FILE"
row "$ip" 10 10 10 0 "$stamp" "$stamp" observation stable 20 0 stable stable ok 3 3 0 1 >> "$CHAMPION_POOL_FILE"
printf 'name\tip\n' > "$APP_DIR/slots"
i=0
for slot in $CF_RECORD_NAMES; do row "$slot" "192.0.2.$((++i))"; done >> "$APP_DIR/slots"
checks=0
expect() {
  local expected=$1 final=0 actual
  [[ $expected != qualified ]] || final=1
  actual=$(passwall_stable_repair_evaluate audit auto "$APP_DIR/slots")
  if ! awk -F '\t' -v ip="$ip" -v expected="$expected" -v final="$final" '
    NR==1 {count=index(";" $0 ";", ";final=" final ";")}
    $1==ip {matches+=($8==expected)}
    END {exit !(count && matches==1)}' <<<"$actual"; then
    printf 'expected %s (final=%s), got\n%s\n' "$expected" "$final" "$actual" >&2; exit 1
  fi
  checks=$((checks+1))
}
sample() {
  local -a values=("${fields[@]}")
  local change
  for change in "$@"; do values[$((${change%%=*}-1))]=${change#*=}; done
  row "${values[@]}"
}
check_sample() {
  local expected=$1; shift
  { echo "$header"; sample "$@"; } > "$PASSWALL_NODE_HISTORY_FILE"
  expect "$expected"
}
check_sample qualified
check_sample incomplete_transfer 6=0 9=7.00
check_sample incomplete_transfer 6=8192 20=8192 7=0.001 8=8192000 9=7.81
check_sample incomplete_transfer 6=20971519
check_sample incomplete_transfer 20=5242880
check_sample incomplete_transfer 21=28
for elapsed in 0 -1 2s 1e-8 NaN Inf 3.076923076923077 ''; do check_sample invalid_elapsed "7=$elapsed"; done
check_sample inconsistent_speed 8=8738133
check_sample inconsistent_speed 9=50.00
check_sample speed_below_min 7=3.077 8=6815574 9=6.50
check_sample unverified_peer 4=rotating.example.test
check_sample unverified_peer 13=candidate_isolated_xray
check_sample unverified_peer 14=curl_remote_ip
check_sample unverified_peer 15=192.0.2.21
check_sample unverified_peer 16=001 17=1
check_sample unverified_peer 16=unknown 17=unknown
check_sample unverified_peer 23=-
check_sample untrusted_path_profile 18=other
CFST_PASSWALL_REAL_PATH_ID=001 check_sample untrusted_path_profile 18=1
check_sample untrusted_path_profile 19="$(printf 'b%.0s' {1..64})"
(
  unset CFST_PASSWALL_REAL_PATH_ID CFST_PASSWALL_REAL_PROFILE_SHA256 CFST_PASSWALL_STABLE_REPAIR_REQUIRE_REAL_PASS
  check_sample untrusted_path_profile
)
checks=$((checks+1))
check_sample expired_evidence "22=$((epoch-1))"
check_sample expired_evidence 22=bogus
check_sample future_timestamp "1=$(date -d "@$((epoch+1))" '+%F %T')"
check_sample stale_timestamp "1=$(date -d "@$((epoch-21601))" '+%F %T')"
check_sample qualified "1=$(date -d "@$((epoch-21600))" '+%F %T')"
check_sample invalid_timestamp '1=2026-02-30 00:00:00'
for legacy_header in "$base_header" "$header"; do
  { echo "$legacy_header"; row "${fields[@]:0:12}"; } > "$PASSWALL_NODE_HISTORY_FILE"
  expect unverified_legacy_path
done
(
  unset CFST_PASSWALL_REAL_PATH_ID CFST_PASSWALL_REAL_PROFILE_SHA256
  echo "$header" > "$PASSWALL_NODE_HISTORY_FILE"
  uci() { case "$3" in *.remarks) echo test;; *.address) echo "$ip";; *.port) echo 443;; esac; }
  date() { case "$*" in '+%F %T') echo "$stamp";; '+%s') echo "$epoch";; *) command date "$@";; esac; }
  passwall_append_node_history_row test $'20971520\t2.0\t10485760\t10.00\t200'
  [[ $(head -n 1 "$PASSWALL_NODE_HISTORY_FILE") == "$header" ]]
  awk -F '\t' -v ip="$ip" 'NR==2 {ok=(NF==12 && $9=="10.00" && $11=="ok" && $12==ip)} END {exit !(NR==2 && ok)}' "$PASSWALL_NODE_HISTORY_FILE"
  expect unverified_legacy_path
  for age in 21600 21601; do
    low_stamp=$(date -d "@$((epoch-age))" '+%F %T')
    { echo "$base_header"; sample "1=$low_stamp" 11=degraded | cut -f1-12; } > "$PASSWALL_NODE_HISTORY_FILE"
    expected_block=$ip
    if [[ $age -gt 21600 ]]; then expected_block=''; fi
    [[ $(passwall_recent_low_resolved_ips) == "$expected_block" ]]
  done
)
checks=$((checks+5))
{ echo "$base_header"; sample; } > "$PASSWALL_NODE_HISTORY_FILE"
expect invalid_evidence_schema
{ echo "${header/peer_ip/client_ip}"; sample; } > "$PASSWALL_NODE_HISTORY_FILE"
expect invalid_evidence_schema
{ echo "$header"; sample; sample; } > "$PASSWALL_NODE_HISTORY_FILE"
expect qualified
for field in 6=0 13=sidecar 15=192.0.2.21 17=other; do
  { echo "$header"; sample "$field"; sample; } > "$PASSWALL_NODE_HISTORY_FILE"
  expect conflicting_observation
done
older=$(date -d "@$((epoch-5))" '+%F %T')
for change in 23=task-2 '16=conn-2 17=conn-2'; do
  { echo "$header"; sample "1=$older" $change; printf '\n\n\n'; sample; } > "$PASSWALL_NODE_HISTORY_FILE"
  expect reused_observation
done
{ echo "$header"; sample "1=$older" 11=degraded 23=task-2 16=conn-2 17=conn-2; sample; } > "$PASSWALL_NODE_HISTORY_FILE"
expect qualified
{ echo "$header"; sample "1=$older" 23=task-2 16=conn-2 17=conn-2; sample 6=0; } > "$PASSWALL_NODE_HISTORY_FILE"
expect incomplete_transfer
{ echo "$header"; sample; sample '1=invalid' 23=task-2 16=conn-2 17=conn-2; sample; } > "$PASSWALL_NODE_HISTORY_FILE"
expect invalid_timestamp
printf 'stable real evidence gate passed (%d assertions)\n' "$checks"
