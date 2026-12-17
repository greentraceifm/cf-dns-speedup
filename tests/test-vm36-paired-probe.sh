#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
TOOL="$ROOT/tools/vm36-paired-probe.sh"
. "$TOOL"
embedded="$(declare -f reserve_pair_budget)"
. "$ROOT/lib/shadow-budget-v1.sh"
[[ "$embedded" == "$(declare -f reserve_pair_budget)" ]] || exit 1
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
fail() { echo "paired probe test failed: $*" >&2; exit 1; }

(
  if ! command -v flock >/dev/null; then
    [[ ${CFIP_REQUIRE_REAL_FLOCK:-0} != 1 ]] || fail missing_flock
    echo 'SKIP budget ledger: requires Linux flock'
    exit 0
  fi
  APP_DIR="$tmp"
  ledger="$tmp/shadow-download.budget"
  now=$((20000*86400))
  exec 9>>"$ledger.lock"
  flock -n 9
  if reserve_pair_budget "$now" 20971520; then fail busy_budget; fi
  if reserve_pair_budget "$now" 20971520 renew; then fail busy_renew; fi
  if reserve_pair_budget "$now" 20971520 calibrate; then fail busy_calibration; fi
  exec 9>&-
  for ((i=0;i<12;i++)); do reserve_pair_budget "$now" 20971520 || fail reserve; done
  if reserve_pair_budget "$now" 20971520; then fail over_budget; fi
  reserve_pair_budget "$now" 8388608 || fail range_budget
  reserve_pair_budget "$now" 8388608 || fail exact_budget
  grep -Fxq "$now 1073741824" "$ledger" || fail exact_limit
  if reserve_pair_budget "$now" 20971520 calibrate; then fail over_calibration; fi
  if reserve_pair_budget "$now" 8388608; then fail extra; fi
  if reserve_pair_budget "$((now+57599))" 8388608; then fail midnight; fi
  reserve_pair_budget "$((now+57600))" 20971520 || fail new_day
  if reserve_pair_budget "$((now+57600))" 8388608 renew; then fail small_renew; fi
  if reserve_pair_budget "$((now+57600))" 20971520 invalid; then fail invalid; fi
  reserve_pair_budget "$((now+57600))" 20971520 renew || fail renewal
  grep -Fxq "$((now+57600)) 125829120" "$ledger" || fail renewal_limit
  if reserve_pair_budget "$((now+57600))" 8388608 calibrate; then fail small_calibration; fi
  reserve_pair_budget "$((now+57600))" 20971520 calibrate || fail calibration
  grep -Fxq "$((now+57600)) 167772160" "$ledger" || fail calibration_limit
  if reserve_pair_budget "$now" 8388608; then fail rollback; fi
  printf 'bad\n' >"$ledger"
  if reserve_pair_budget "$now" 8388608; then fail corrupted_budget; fi
)

if command -v jq >/dev/null; then
  (
    RUNTIME_JSON="$tmp/profile.json"
    profile_for() {
      jq -n --argjson stream "$1" '{outbounds:[{tag:"probe",protocol:"vmess",settings:{port:443},streamSettings:$stream}]}' >"$RUNTIME_JSON"
      pair_transport_profile probe
    }
    ws=$(profile_for '{"method":"ws","wsSettings":{"path":"/a"}}')
    [[ $(jq -r .method <<<"$ws") == ws ]] || fail modern_ws
    [[ $ws == "$(profile_for '{"network":"ws","wsSettings":{"path":"/a"}}')" ]] || fail legacy_ws
    [[ $ws != "$(profile_for '{"method":"ws","wsSettings":{"path":"/b"}}')" ]] || fail path_fingerprint
    [[ $(profile_for '{}') == "$(profile_for '{"method":"raw","network":"tcp"}')" ]] || fail default_raw
    for stream in '{"method":"grpc"}' '{"method":"ws","network":"raw"}' '{"method":"ws","sockopt":{"dialerProxy":"other"}}'; do
      if profile_for "$stream" >/dev/null; then fail unsupported_profile; fi
    done
  )
elif [[ ${CFIP_REQUIRE_REAL_FLOCK:-0} == 1 ]]; then fail missing_jq; fi

prod=104.17.1.10
idle=172.67.74.75
table="$tmp/netstat"
netstat() { cat "$table"; }
write_table() {
  local port="$1" ip="$2"
  printf '%s\n' \
    'Proto Recv-Q Send-Q Local Address Foreign Address State PID/Program name' \
    "tcp 0 0 127.0.0.1:40201 127.0.0.1:$port ESTABLISHED 200/curl" \
    "tcp 0 0 127.0.0.1:$port 127.0.0.1:40201 ESTABLISHED 100/xray" \
    "tcp6 0 0 ::ffff:192.0.2.1:45000 ::ffff:$ip:443 ESTABLISHED 100/xray" >"$table"
}
write_table 1070 "$prod"
tuple="127.0.0.1:40201 192.0.2.1:45000 $prod:443"
[[ "$(socket_frame 100 200 1070 443)" == "$tuple" ]] || fail linked
[[ "$(socket_frame 100 0 1070 443)" == busy ]] || fail preexisting
[[ "$(socket_frame 10 200 1070 443)" == wait ]] || fail pid_substring
[[ "$(socket_frame 100 201 1070 443)" == wait ]] || fail wrong_curl
printf 'tcp 0 0 192.0.2.1:45001 %s:443 ESTABLISHED 100/xray\n' "$idle" >>"$table"
[[ "$(socket_frame 100 200 1070 443 "$prod:443")" == "busy|$prod:443" ]] || fail concurrent
write_table 19080 "$idle"
printf '%s\n' 'tcp 0 0 192.0.2.1:50000 198.51.100.1:8443 ESTABLISHED 555/xray' \
    'tcp 0 0 192.0.2.1:50001 198.51.100.2:8443 CLOSE_WAIT -' >>"$table"
[[ "$(socket_frame 100 200 19080 443)" == *" $idle:443" ]] || fail independent
sed -i 's/127.0.0.1:40201 ESTABLISHED 100/127.0.0.1:40202 ESTABLISHED 100/' "$table"
[[ "$(socket_frame 100 200 19080 443)" == busy ]] || fail mismatched_inbound
: >"$table"
[[ "$(socket_frame 100 200 1070 443)" == invalid ]] || fail unreadable_table
write_table 1070 "$prod"
printf 'tcp 0 0 192.0.2.1:50200 198.51.100.1:443 ESTABLISHED -\n' >>"$table"
[[ "$(socket_frame 100 0 1070 443 2>"$tmp/reason")" == invalid ]] || fail unknown_owner
grep -Fxq 'socket_frame_invalid header=1 malformed=0 unattributed=1' "$tmp/reason" || fail sanitized_reason

# Exercise the actual per-leg reader, reporting and validation with a synthetic body.
(
  PAIR_DIR="$tmp"
  OBJECT_BYTES=20971520
  # Capture the invocation without opening a network connection.
  mkdir "$tmp/bin"
  printf '%s\n' '#!/bin/sh' 'printf "%s\n" "$@"' >"$tmp/bin/nice"
  chmod +x "$tmp/bin/nice"
  export PATH="$tmp/bin:$PATH"
  (download_range 1070) >"$tmp/args"
  if grep -Fxq -- --range "$tmp/args"; then fail unexpected_range; fi
  grep -Fxq 20971520 "$tmp/args" || fail full_limit
  (OBJECT_BYTES=8388608; download_range 1070) >"$tmp/args"
  grep -Fxq 0-8388607 "$tmp/args" || fail missing_range
  printf 'HTTP/1.1 200 OK\r\n\r\n' >"$PAIR_DIR/headers"
  response_matches 200 "$FULL_SHA256" || fail full_response
  if response_matches 206 "$FULL_SHA256" || response_matches 200 bad; then fail full_validation; fi
  printf 'HTTP/1.1 200 OK\r\nContent-Range: bytes 0-3/16\r\n\r\n' >"$PAIR_DIR/headers"
  if response_matches 200 "$FULL_SHA256"; then fail full_range; fi
)
(
  PAIR_DIR="$tmp/legs"; mkdir "$PAIR_DIR"
  OBJECT_BYTES=4
  download_range() {
    printf '%s' "${BODY:-test}" >"$PAIR_DIR/body"
    printf 'HTTP/1.1 %s\r\nContent-Range: bytes %s/16\r\n\r\n' \
      "${HTTP:-206}" "${RANGE:-0-3}" >"$PAIR_DIR/headers"
    printf '%s\t%s\t0.250\t%s\n' "${HTTP:-206}" "${COUNT:-4}" "${LOCAL_PORT:-40201}"
    sleep 0.45
    return "${RC:-0}"
  }
  tcp_opens() {
    [[ "$path" == production_socks_1070 ]] || { touch "$tmp/counter-used-for-candidate"; return 1; }
    if [[ -e "$PAIR_DIR/metrics" ]]; then echo "${AFTER:-12 21}"; else echo '10 20'; fi
  }
  socket_frame() {
    if [[ "$2" == 0 ]]; then echo "${BASE:-wait}"; else echo "${FRAME:-$tuple}"; fi
  }
  check_leg() {
    local path="$1" expected_peer="$2" transfer="$3" port=1070 pinned="$prod:443"
    if [[ "$path" == candidate_isolated_xray ]]; then port=19080; pinned="$idle:443"; fi
    STOP_REASON=""; LEGS_STARTED=0
    rm -f "$PAIR_DIR/metrics"
    measure_leg 1 "$path" 100 "$port" "$idle" 443 "$prod" test-profile "$pinned" 999
    if [[ "${SKIP:-0}" == 1 ]]; then
      [[ -n "$STOP_REASON" && "$LEGS_STARTED" == 0 && ! -e "$PAIR_DIR/metrics" ]] || fail zero_downloads
      return
    fi
    awk -F '\t' -v peer="$expected_peer" -v transfer="$transfer" -v corr="${CORR:-unknown}" '
      END {exit !(NF==24 && $11==peer && $22==transfer && $23==corr &&
        (($12=="socket_verified")==(peer!="unknown")) &&
        (($24=="literal_config_and_pid_socket")==(corr!="unknown")) &&
        ((length($20)==64 && $19!="unknown")==($22=="complete")))}' "$PAIR_DIR/rows.partial" ||
      fail "$path/$expected_peer/$transfer"
  }
  check_leg production_socks_1070 "$prod:443" complete
  AFTER='13 22' FRAME="$tuple|$prod:443" CORR="$prod:443" check_leg production_socks_1070 unknown failed
  [[ "$STOP_REASON" == concurrent_or_unobserved_tcp ]] || fail concurrent_abort
  BASE=busy SKIP=1 check_leg production_socks_1070 unknown failed
  BASE=invalid SKIP=1 check_leg production_socks_1070 unknown failed
  FRAME=wait check_leg production_socks_1070 unknown complete
  LOCAL_PORT=40202 check_leg production_socks_1070 unknown complete
  FRAME="${tuple/$prod/$idle}" check_leg production_socks_1070 unknown complete
  FRAME="${tuple/$prod/$idle}" AFTER='999 800' check_leg candidate_isolated_xray "$idle:443" complete
  check_leg candidate_isolated_xray unknown complete
  COUNT=3 BODY=tes check_leg production_socks_1070 "$prod:443" failed
  RANGE=1-4 check_leg production_socks_1070 "$prod:443" failed
  HTTP=200 check_leg production_socks_1070 "$prod:443" failed
  RC=28 check_leg production_socks_1070 "$prod:443" failed
  download_range() { exec sleep 15; }
  t=$SECONDS
  FRAME=busy check_leg production_socks_1070 unknown failed
  [[ "$STOP_REASON" == ambiguous_socket_table && "$LEGS_STARTED" == 1 && $((SECONDS-t)) -lt 10 ]] ||
    fail did_not_cancel_own_process
  [[ ! -e "$tmp/counter-used-for-candidate" ]] || fail host_global_counter
)

# Full orchestration with private locks and process fixtures. No network access.
(
  RUNTIME_JSON="$tmp/runtime.json"
  PASSWALL_CONFIG_FILE="$tmp/passwall"
  printf '{}\n' >"$RUNTIME_JSON"; touch "$PASSWALL_CONFIG_FILE"
  # Give the fixture exactly the same argv layout as `xray run -c <runtime>`.
  bash -c 'while :; do sleep 1; done' xray run -c "$RUNTIME_JSON" &
  fake_prod=$!
  trap 'kill "$fake_prod"; wait "$fake_prod" 2>/dev/null || true' EXIT
  LOCK_FILE="$tmp/gate.lock"; SIDECAR_SYNC_LOCK="$tmp/sync.lock"
  CONFIG_FILE="$tmp/missing.env"
  need_cmd() { :; }
  assert_no_project_lock() { :; }
  assert_no_canary_residue() { :; }
  assert_runtime_json() { :; }
  snapshot_xray_pids() { echo "$fake_prod"; }
  snapshot_xray_listeners() { echo "127.0.0.1:1070|$fake_prod/xray"; }
  listener_pid() { if [[ "$1" == 1070 ]]; then echo "$fake_prod"; else echo "$CANARY_PID"; fi; }
  proxy_tag_from_runtime() { echo fixture; }
  jq() { if [[ "$1" == -er ]]; then echo 443; else echo '{"protocol":"vmess"}'; fi; }
  read_active_slot_ips() { printf '%s\n' "$prod" 104.17.1.11 104.17.1.12 104.17.1.13 "${LAST_SLOT:-104.17.1.14}"; }
  assert_canary_port_free() { [[ "${OCCUPIED:-0}" == 0 ]] || die "busy port"; }
  socket_frame() { echo "${INITIAL:-wait}"; }
  render_canary_config() { [[ "$1" == "$idle" && "$3" == single ]] || fail render; }
  start_canary() { [[ "${INITIAL:-wait}" == wait ]] || fail started_while_busy; CANARY_PID=43210; }
  cleanup_canary() { CANARY_PID=""; }
  measure_leg() {
    if [[ "${STOP_AT:-0}" == "$1" ]]; then STOP_REASON=test_busy; return; fi
    LEGS_STARTED=$((LEGS_STARTED+1))
    local hash="$(printf body | sha256sum | cut -d' ' -f1)"
    if [[ "${CHANGE:-0}" == 1 && "$1" == 3 ]]; then hash=changed; fi
    awk -v n="$1" -v path="$2" -v h="$hash" 'BEGIN{OFS="\t"; NF=24; $2=n; $3=path; $20=h; $22="complete"; print}' \
      >>"$PAIR_DIR/rows.partial"
  }
  APP_DIR="$tmp/pair-app"
  mkdir "$APP_DIR"
  date() { if [[ "$1" == +%s ]]; then echo 1728000000; else command date "$@"; fi; }
  run_fixture() (trap pair_cleanup EXIT; run_pair "$idle")
  if ! command -v flock >/dev/null 2>&1; then flock() { :; }; fi
  # Git Bash lacks Linux CPU/file-size limits. The Linux run exercises real ulimit.
  if [[ "$(uname -s)" != Linux ]]; then ulimit() { :; }; fi
  for i in 1 2; do
    run_fixture >"$tmp/log"
    report="$(sed -n 's/^shadow_report=//p' "$tmp/log")"
    [[ -f "$report" && "$(head -n1 "$report")" == "$PAIR_HEADER" ]] || fail publication
    [[ "$(awk -F '\t' 'NR>1{print $3}' "$report" | paste -sd, -)" == \
      "production_socks_1070,candidate_isolated_xray,candidate_isolated_xray,production_socks_1070" ]] || fail crossover
    [[ "$(ls -A "$(dirname "$report")" | paste -sd, -)" == run-status.tsv,samples.tsv ]] || fail residue
    [[ "${previous:-}" != "$report" ]] || fail overwritten
    previous="$report"
    # Remove only directories created by this test invocation.
    rm "$report" "$(dirname "$report")/run-status.tsv"; rmdir "$(dirname "$report")"
  done
  for i in 1 3; do
    rc=0
    STOP_AT="$i" run_fixture >"$tmp/log" || rc=$?
    [[ "$rc" == 3 ]] || fail group_status
    report="$(sed -n 's/^shadow_report=//p' "$tmp/log")"
    [[ "$(wc -l <"$report")" -eq "$i" ]] || fail later_legs_were_run
    awk -F '\t' -v n="$((i-1))" 'NR==2 {exit !($3==n && $2==(n?"stopped":"skipped"))}' \
      "$(dirname "$report")/run-status.tsv" || fail group_evidence
    rm "$report" "$(dirname "$report")/run-status.tsv"; rmdir "$(dirname "$report")"
  done
  for initial in invalid busy; do
    rc=0
    INITIAL="$initial" run_fixture >"$tmp/log" || rc=$?
    [[ "$rc" == 3 ]] || fail "initial_$initial"
    report="$(sed -n 's/^shadow_report=//p' "$tmp/log")"
    [[ "$(wc -l <"$report")" -eq 1 ]] || fail "initial_${initial}_downloaded"
    grep -Fq $'\tskipped\t0\tproduction_baseline_'"$initial" "$(dirname "$report")/run-status.tsv" || fail skip_reason
    rm "$report" "$(dirname "$report")/run-status.tsv"; rmdir "$(dirname "$report")"
  done
  for setting in occupancy port change; do
    case "$setting" in occupancy) LAST_SLOT="$idle";; port) OCCUPIED=1;; change) CHANGE=1;; esac
    if run_fixture >"$tmp/log" 2>&1; then fail "$setting admitted"; fi
    ! grep -q '^shadow_report=' "$tmp/log" || fail "$setting published"
    unset LAST_SLOT OCCUPIED CHANGE
  done
  kill -0 "$fake_prod" || fail production_cleanup
)
echo "VM36 paired probe offline tests passed"
