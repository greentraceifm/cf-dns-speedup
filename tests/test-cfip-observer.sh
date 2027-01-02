#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source lib/cfip-observer-v1.sh
fail() { echo "observer failed: $1" >&2; exit 1; }
pair='127.0.0.1:50000 192.0.2.1:50001'
port=1070 byte_edge=104.21.34.75
table() {
  printf 'sl local_address rem_address st\n'
  printf '1: 0100007F:C350 0100007F:042E 01 - - - - - 71\n'
  printf '2: 0100007F:042E 0100007F:C350 01 - - - - - 72\n'
  printf '3: 010200C0:C351 4B221568:01BB 01 - - - - - %s\n' "$inode"
  printf 'sl local_address remote_address st\n'
  printf '4: 010200C0:C352 010200C0:01BB 08 - - - - - 98\n'
}
loop_row() {
  printf 'ipv4 2 tcp 6 120 ESTABLISHED src=127.0.0.1 dst=127.0.0.1 sport=50000 dport=1070 packets=2 bytes=%s src=127.0.0.1 dst=127.0.0.1 sport=1070 dport=50000 packets=2 bytes=%s\n' "$loop_up" "$loop_down"
}
drill_timeout() {
  if [[ ${!#} == /proc/net/nf_conntrack ]]; then loop_row; else table; fi
}
loop_up=5 loop_down=7 loop_sent=0 loop_received=0 loop_frames=0
loop_check() { cfip_loopback_rows 127.0.0.1:50000 >/dev/null; }
if loop_row | sed 's/dport=50000/dport=50001/' | loop_check; then fail wrong_reverse; fi
if loop_row | sed 's/ESTABLISHED/CLOSE_WAIT/' | loop_check; then fail closed_loop; fi
if loop_row | sed 's/bytes=7/bytes=bad/' | loop_check; then fail invalid_loop; fi
if loop_row | sed 'p' | loop_check; then fail duplicate_loop; fi
if loop_check </dev/null; then fail missing_loop; fi
edge_baseline=""
cfip_edge_snapshot() { printf '%s' "${observed_idle:-}"; }
drill_stat() { proc_birth=$generation_seen proc_state=S; }
cfip_owns_sockets() { [[ $* == '200 71' || $* == "100 72 $inode" ]]; }
inode=73 pid=100 curl_pid=200 generation_seen=42 birth=42 curl_birth=42
observer_id="" observer_trace="" observer_frames=0 last_size=0 last_reply=0
cfip_observe_frame "$pair" 5 6 || fail first
last_size=5 last_reply=6
if (loop_down=6; cfip_observe_frame "$pair" 5 6); then fail loop_regression; fi
if (loop_up=4; cfip_observe_frame "$pair" 5 6); then fail request_regression; fi
if cfip_observe_frame "$pair" 10 12; then fail behind_body; fi
loop_down=11
cfip_observe_frame "$pair" 10 12 || fail second
[[ $observer_frames == 2 && $loop_frames == 2 ]] || fail progress
byte_pair=$pair observed=$pair byte_frames=2 byte_valid=1 started=1800000000 attempted_legs=1 local_port=50000
if loop_frames=1 cfip_observe_finish; then fail loop_gap; fi
proof=$(cfip_observe_finish) || fail summary
[[ ${proof%%$'\n'*} == 'CFIP_LOOP_V1=1 2 11' &&
   ${proof#*$'\n'} =~ ^CFIP_FLOW_V1=1\ 104.21.34.75\ 2\ [a-f0-9]{64}$ ]] || fail summary
observed='127.0.0.1:50000 192.0.2.1:50002'
if cfip_observe_finish; then fail wrong_outbound; fi
observed=$pair
(
  incumbent=$byte_edge measure=--calibrate-active delta=1 linked=2
  scope_before="edge 192.0.2.1:50003"
  tracked() { counter_row; counter_row | sed 's/50003/50001/g'; loop_row; }
  counter_row() {
    printf 'ipv4 2 tcp 6 100 ESTABLISHED src=192.0.2.1 dst=104.21.34.75 sport=50003 dport=443 packets=2 bytes=5 src=104.21.34.75 dst=192.0.2.1 sport=443 dport=50003 packets=2 bytes=180\n'
  }
  drill_timeout() { tracked | sed "${filter:-}"; }
  cfip_scope_verify || fail tracked
  for filter in '1d' '2d' '3d' '2p' '3p' '2s/50001/50002/g' '3s/1070/1071/g' \
    '2s/bytes=5/bytes=x/' '2s/dport=50001/dport=50002/'; do
    if cfip_scope_verify; then fail "scope $filter"; fi
  done
  filter=""
  if (observer_id=""; cfip_scope_verify); then fail unobserved; fi
  if (loop_frames=1; cfip_scope_verify); then fail insufficient_loop; fi
  if (unset scope_before; cfip_scope_verify); then fail missing_baseline; fi
  (scope_before=""; filter='1d'; cfip_scope_verify) || fail empty_baseline
  (scope_before="retired $scope_before"; filter='1d;2,3s/ESTABLISHED/TIME_WAIT/'; cfip_scope_verify) ||
    fail previous_time_wait_expired
  if (scope_before="retired $scope_before"; cfip_scope_verify); then fail retired_reused; fi
  if (scope_before+=$'\nretired edge 192.0.2.1:50001'; cfip_scope_verify); then fail dial_reused; fi
  if (cfip_scope_snapshot() { tracked | cfip_scope_rows "$incumbent"; return 1; }; cfip_scope_verify); then
    fail partial_snapshot
  fi
  drill_timeout() { tracked; counter_row | sed 's/50003/50004/g;s/ESTABLISHED/TIME_WAIT/'; }
  if cfip_scope_verify; then fail competing_closed; fi
)
local_port=50001
if cfip_observe_finish; then fail caller; fi
inode=97
if cfip_observe_frame "$pair" 15 16; then fail reuse; fi
inode=73 generation_seen=43
if cfip_observe_frame "$pair" 15 16; then fail restart; fi
generation_seen=42
if cfip_observe_frame "$pair" 3 4; then fail regression; fi
check() { cfip_socket_ids "${pair% *}" "$port" "${pair#* }" "$byte_edge" >/dev/null; }
if table | sed 's/4B221568/4B221569/' | check; then fail peer; fi
if table | sed '/^3:/d' | check; then fail closed; fi
if table | sed '/^2:/d' | check; then fail inbound; fi
if table | sed 's/010200C0:01BB/4B221568:01BB/' | check; then fail competing; fi
if table | sed 's/ 73$/ 72/' | check; then fail duplicate; fi
table | sed 's/0100007F:/0000000000000000FFFF00000100007F:/g' | check || fail tcp6
with_idle() {
  table
  printf '5: 010200C0:C353 4B221568:01BB 01 - - - - - 74\n'
}
if with_idle | check; then fail competing_established; fi
(
  port=19171
  candidate_table() { table | sed 's/:042E/:4AE3/g'; }
  candidate_table | check || fail isolated_candidate
  if with_idle | sed 's/:042E/:4AE3/g' | check; then fail isolated_competing; fi
  drill_timeout() { candidate_table | sed "${filter:-}"; }
  if cfip_candidate_clear "$byte_edge"; then fail candidate_in_use; fi
  cfip_candidate_clear "$byte_edge" "${pair#* }" 73 || fail original_dial
  if cfip_candidate_clear "$byte_edge" "${pair#* }" 74; then fail candidate_reuse; fi
  filter='/^3:/d'
  cfip_candidate_clear "$byte_edge" || fail unrelated_close
  filter='/^3:/s/ 01 / 08 /'
  if cfip_candidate_clear "$byte_edge" "${pair#* }" 73; then fail candidate_closing; fi
  filter='/^sl/d'
  if cfip_candidate_clear "$byte_edge" "${pair#* }" 73; then fail candidate_incomplete; fi
  local_port=50000
  reject_final() {
    filter=$2
    if cfip_observe_finish; then fail "unexpected acceptance $1"; fi
    [[ $observer_issue == "candidate_$1" ]] || fail "wanted $1 got $observer_issue"
  }
  reject_final closing '/^3:/s/ 01 / 08 /'
  reject_final closing '/^3:/{s/ 01 / 05 /;s/ 73$/ 0/;}'
  reject_final state '/^3:/s/ 73$/ 0/'
  reject_final state '/^3:/s/ 01 / 02 /'
  reject_final duplicate '/^3:/p'
  reject_final competing '/^3:/s/C351/C352/'
  reject_final reuse '/^3:/s/ 73$/ 74/'
  reject_final snapshot '/^sl/d'
  reject_final snapshot '/^3:/s/ 73$/ invalid/'
  (
    # Simulate a complete private transfer whose exact outbound is still
    # held in CLOSE_WAIT. The second table is only read after ownership.
    measure=--measure-retest probe_pid=100 probe_birth=42
    corroboration=' byte_check=consistent byte_frames=2 edge_reply_bytes=21800000'
    first='/^3:/s/ 01 / 08 /' final='/^3:/d'
    owned=1 counter=21800000 time_left=7
    drill_require_time() { [[ $1 == 7 && $time_left == 7 ]]; }
    drill_owned_child() { [[ $* == '100 42' && $alive == 1 ]]; }
    cfip_owns_sockets() { [[ $owned == 1 && $* == '100 73' ]]; }
    drill_reply_bytes() { [[ $1 == "$pair" && -n $counter ]] && printf '%s' "$counter"; }
    sleep() { [[ $1 == 1 ]] && filter=$final && alive=${after_sleep:-1}; }
    check_close() { filter=$first alive=1; cfip_observe_finish >/dev/null; }
    check_close || fail owned_close_wait_drain
    measure=--measure-renew check_close || fail owned_renewal_drain
    if measure=--calibrate-active check_close; then fail non_private; fi
    if owned=0 check_close; then fail unowned_close; fi
    if probe_birth=43 check_close; then fail stale_child; fi
    if after_sleep=0 check_close; then fail child_exited; fi
    if time_left=0 check_close; then fail deadline; fi
    if counter=21800001 check_close; then fail changed_counter; fi
    if counter='' check_close; then fail missing_counter; fi
    if corroboration='' check_close; then fail missing_final_bytes; fi
    if first='/^3:/{s/ 01 / 08 /;s/ 73$/ 0/;}' check_close; then fail orphan; fi
    if first='/^3:/{s/ 01 / 08 /;s/ 73$/ 74/;}' check_close; then fail wrong_inode; fi
    if first='/^3:/{s/ 01 / 08 /;p;}' check_close; then fail ambiguous_close; fi
    if first='/^3:/s/ 01 / 05 /' check_close; then fail unexpected_transition; fi
    for final in "$first" '' '/^3:/s/C351/C352/' '/^sl/d' '/^3:/s/ 73$/ 74/'; do
      if check_close; then fail unsafe_drain; fi
    done
  )
  filter=""
  cfip_observe_finish >/dev/null || fail candidate_finish
  [[ -z $observer_issue ]] || fail stale_issue
  if (sha256sum() { printf 'bad\n'; }; cfip_observe_finish); then fail bad_checksum; fi
  drill_timeout() { candidate_table; return 124; }
  reject_final read ''
  (set +o pipefail; reject_final read '')
)
counter_row() {
  printf 'ipv4 2 tcp 6 100 ESTABLISHED src=192.0.2.1 dst=104.21.34.75 sport=50003 dport=443 packets=2 bytes=150 src=104.21.34.75 dst=192.0.2.1 sport=443 dport=50003 packets=2 bytes=180\n'
}
idle_rows() {
  local pass
  with_idle
  for pass in 1 2 3 4; do
    echo TRACK
    if [[ $pass != "${1:-}" && $pass != "${2:-}" ]]; then counter_row; fi
  done
  echo AFTER
  with_idle
  printf 'ino: 74\n'
}
snapshot() { cfip_edge_rows 4B221568:01BB 104.21.34.75 010200C0:C351; }
edge_baseline=$(idle_rows | snapshot) || fail baseline
[[ $edge_baseline == 'idle 010200C0:C353 74 bytes=150/bytes=180' ]] || fail idle
with_idle | check || fail stable_idle
if with_idle | edge_baseline="${edge_baseline% *}" check; then fail missing_idle_totals; fi
if with_idle | edge_baseline="${edge_baseline% *} invalid" check; then fail invalid_idle_totals; fi
if table | check; then fail lost_idle; fi
if with_idle | sed 's/ 74$/ 75/' | check; then fail idle_reuse; fi
reject_snapshot() {
  local reason expected="EDGE_REJECT=$1"
  if reason=$(snapshot 2>&1 >/dev/null); then fail "accepted $1"; fi
  if [[ -n ${2:-} ]]; then expected="EDGE_GAPS=$2"$'\n'"$expected"; fi
  [[ $reason == "$expected" ]] || fail "diagnostic $1"
}
idle_rows | sed '/^ino:/d' | reject_snapshot owner
idle_rows | sed '/^ipv4/d' | reject_snapshot counter '1 1 1 1 1 1'
[[ $(idle_rows 1 | snapshot) == "$edge_baseline" ]] || fail warmup
[[ $(idle_rows 1 2 | snapshot) == "$edge_baseline" ]] || fail late_visibility
idle_rows 3 | reject_snapshot counter '1 0 0 1 0 0'
idle_rows 4 | reject_snapshot counter '1 0 0 0 1 0'
idle_rows 2 4 | reject_snapshot counter '1 0 1 0 1 0'
idle_rows 3 4 | reject_snapshot counter '1 0 0 1 1 1'
idle_rows | awk '
  /^TRACK/ {pass++}
  /^5:/ {print; sub(/C353/,"C354"); sub(/ 74$/," 75")}
  /^ino:/ {print "ino: 75"}
  /^ipv4/ {if(pass!=3)print; if(pass==4)next; gsub(/50003/,"50004")}
  {print}' | reject_snapshot counter '2 0 0 1 1 0'
idle_rows | awk '/^TRACK/ && ++n==4{next}1' | reject_snapshot snapshot
idle_rows | awk '/^ipv4/ && ++n==2{sub(/bytes=150/,"bytes=149")}1' | reject_snapshot activity
idle_rows | sed '/^ipv4/p' | reject_snapshot duplicate
idle_rows | sed 's/bytes=150/bytes=x/' | reject_snapshot invalid
idle_rows | awk '/^ipv4/ && ++n==1{sub(/bytes=150/,"bytes=149")}1' | reject_snapshot activity
idle_rows | awk '/^ipv4/ && ++n==3{sub(/bytes=180/,"bytes=181")}1' | reject_snapshot activity
idle_rows | sed '/^AFTER/,$s/ 74$/ 75/' | reject_snapshot reuse
idle_rows | sed '/^AFTER/,$d' | reject_snapshot snapshot
idle_rows | sed '/^AFTER/,$ { /^5:/d; }' | reject_snapshot lost
idle_rows | sed '/^AFTER/,$ { /^5:/s/C353/C354/; }' | reject_snapshot competing
idle_rows | sed 's/ 01 - - - - - 74/ 08 - - - - - 74/' | reject_snapshot closing
idle_rows | sed 's/ 01 - - - - - 74/ 02 - - - - - 74/' | reject_snapshot opening
idle_rows | sed '/^AFTER/,$s/ 01 - - - - - 74/ 06 - - - - - 0/' | reject_snapshot closing
idle_rows | sed '/^AFTER/,$s/ 01 - - - - - 74/ 01/' | reject_snapshot snapshot
observed_idle=$edge_baseline
cfip_compare_edge "" "" || fail empty_quiet_edge
for change in "activity:${edge_baseline%180}181" "reuse:${edge_baseline/ 74 / 75 }" "competing:"; do
  if message=$(cfip_compare_edge "${change#*:}" "$edge_baseline" 2>&1); then fail precharge_change; fi
  [[ $message == "EDGE_REJECT=${change%%:*}" ]] || fail precharge_reason
done
cfip_check_edge "${pair#* }" || fail consistent
observed_idle=$(idle_rows | sed 's/bytes=180/bytes=181/' | snapshot)
if cfip_check_edge "${pair#* }"; then fail idle_reply_active; fi
observed_idle=$(idle_rows | sed 's/bytes=150/bytes=151/' | snapshot)
if cfip_check_edge "${pair#* }"; then fail idle_request_active; fi
if cfip_observe_finish; then fail active_at_finish; fi

private_table() {
  local extra=${1:-} changed=${2:-0}
  printf 'sl local_address rem_address st\n'
  printf '1: 0100007F:C352 4B221568:01BB 01 - - - - - 100\n'
  printf '2: 0100007F:C353 4B221568:01BB 01 - - - - - 200\n'
  printf '3: 0100007F:01BB 00000000:0000 0A - - - - - 300\n'
  if [[ $extra == 1 ]]; then
    printf '4: 0100007F:C354 4B221568:01BB 01 - - - - - 400\n'
  fi
  printf 'sl local_address remote_address st\nOWNERS\n'
  printf 'pos: 0\nino: 100\npos: 0\nino: 200\n'
  if [[ $extra == 1 ]]; then printf 'ino: 400\n'; fi
  printf 'AFTER\n'
  printf 'sl local_address rem_address st\n'
  printf '1: 0100007F:C352 4B221568:01BB 01 - - - - - 100\n'
  if (( changed )); then
    printf '2: 0100007F:C353 4B221569:01BB 01 - - - - - 200\n'
  else
    printf '2: 0100007F:C353 4B221568:01BB 01 - - - - - 200\n'
  fi
  printf '3: 0100007F:01BB 00000000:0000 0A - - - - - 300\n'
  if [[ $extra == 1 ]]; then
    printf '4: 0100007F:C354 4B221568:01BB 01 - - - - - 400\n'
  fi
  printf 'sl local_address remote_address st\n'
}
drill_timeout() { private_table "${private_extra:-0}" "${private_changed:-0}" | sed "${private_filter:-}"; }
if ! cfip_private_sockets 900 100 200; then fail private_owner; fi
private_extra=1
if cfip_private_sockets 900 100 200; then fail private_extra; fi
private_extra=0 private_changed=1
if cfip_private_sockets 900 100 200; then fail private_changed; fi
private_changed=0 private_filter='/^ino: 200$/d'
if cfip_private_sockets 900 100 200; then fail private_missing_owner; fi
private_filter='/^ino: 400$/d' private_extra=1
cfip_private_sockets 900 100 200 || fail private_unrelated
private_filter='/^ino: 400$/d; /^2:/s/01 -/08 -/'
if cfip_private_sockets 900 100 200; then fail private_closing; fi
echo 'CFIP_OBSERVER_FIXTURES=PASS'
