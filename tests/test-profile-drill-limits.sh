#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
. "$ROOT/tools/rehearse-vm36-probe-profile.sh"
fail() { echo "profile drill budget test failed: $*" >&2; exit 1; }
die() { echo "$*" >&2; exit 1; }

(
  current='luci-app-passwall-26.12.26-r1 noarch'
  upgraded='luci-app-passwall-27.1.1-r1 noarch'
  legacy='luci-app-passwall-26.12.13-r1 noarch'
  fixture='{"log":{"loglevel":"warning"},"inbounds":[{"port":1070}],
    "outbounds":[{"protocol":"vmess","settings":{"address":"auto.greentraceifm.top","port":443},
      "streamSettings":{"method":"ws","security":"tls","tlsSettings":{"serverName":"test.invalid"}}},
      {"protocol":"freedom","tag":"direct","settings":{"firewall":[{"action":"allow"}]}},
      {"protocol":"freedom","tag":"blackhole","settings":{"firewall":[{"action":"block","delay":0,"logLevel":"none"}]}}]}'
  drill_review_profile "$current" 26.12.22 - <<<"$fixture" || fail firewall_layout
  direct=$(jq '.outbounds[1,2].protocol="direct"' <<<"$fixture")
  drill_review_profile "$upgraded" 26.12.31 - <<<"$direct" || fail direct_layout
  old=$(jq '.outbounds[2]={tag:"blackhole",protocol:"blackhole"}' <<<"$fixture")
  drill_review_profile "$legacy" 26.11.9 - <<<"$old" || fail legacy_layout
  if drill_review_profile "$legacy" 26.12.22 - <<<"$fixture" ||
     drill_review_profile "$legacy" 26.12.31 - <<<"$old" ||
     drill_review_profile "$current" 26.12.31 - <<<"$direct" ||
     drill_review_profile "$upgraded" 26.12.22 - <<<"$direct" ||
     drill_review_profile "$upgraded" 26.12.31 - <<<"$fixture" ||
     drill_review_profile "$upgraded" 26.12.31 - <<<"$(jq '.outbounds[2].protocol="freedom"' <<<"$direct")" ||
     drill_review_profile "$current" 26.12.22 - <<<"$old" ||
     drill_review_profile "$current" 26.11.9 - <<<"$fixture" ||
     drill_review_profile "${current/26.12.26/26.12.27}" 26.12.22 - <<<"$fixture" ||
     drill_review_profile "$current" 26.12.22 - <<<"$fixture $fixture"; then fail unreviewed_profile; fi
  for edit in '.outbounds[2].settings.firewall[0].action="allow"' \
      '.outbounds[2].settings.firewall=[{action:"allow"}]+.outbounds[2].settings.firewall' \
      '.outbounds[2].settings.firewall[0].port=443' '.outbounds[2].tag="other"' \
      '.outbounds[0].mux.enabled=true' '.outbounds[0].mux={}' '.api={}' \
      '.outbounds[0].streamSettings.tlsSettings.allowInsecure=true'; do
    if drill_review_profile "$current" 26.12.22 - <<<"$(jq "$edit" <<<"$fixture")"; then fail "$edit"; fi
    if drill_review_profile "$upgraded" 26.12.31 - <<<"$(jq "$edit" <<<"$direct")"; then fail "$edit"; fi
  done
)

drill_limits --measure-isolated
[[ $leg_seconds == 35 && $group_seconds == 300 && -z $timing ]] || fail legacy_limits
[[ ${ports[*]} == '1070 19170 19171 19171 19170 1070' ]] || fail paired_order
drill_limits --measure-current
[[ ${ports[*]} == 1070 && $timing == ' timing=current_only_v1' ]] || fail current_only
drill_limits --measure-current-low-speed
[[ ${ports[*]} == 1070 && $account == 1 && $leg_seconds == 90 && $group_seconds == 300 &&
   $timing == ' timing=current_low_speed_v1' ]] || fail slow_current_only
drill_limits --measure-contrast
[[ ${ports[*]} == '1070 19171 19171 1070' && $account == 1 && $timing == ' timing=contrast_v1' ]] || fail contrast_order
drill_limits --calibrate-active
[[ ${ports[*]} == '1070 19170 19170 1070' && $account == 1 && $timing == ' timing=active_calibration_v1' &&
   $object_bytes == 20971520 ]] || fail calibration_order
(
  drill_limits --calibrate-pair
  measure=--calibrate-active
  [[ ${ports[*]} == '1070 19170' && $account == 1 && $timing == ' timing=active_pair_v1' ]]
  reserve_pair_budget() { [[ $2 == 20971520 && $3 == calibrate ]]; }
  [[ $(drill_reserve) == CAL_PAIR_RESERVED=41943040 ]]
  ports+=(1070)
  if drill_reserve; then fail extra_pair_leg; fi
)
(
  cfip_phase_wait=52
  drill_limits --calibrate-active
  [[ $group_seconds == 268 ]] || fail monitor_deadline
  cfip_phase_wait=53
  if drill_limits --calibrate-active; then fail monitor_overrun; fi
)
(
  measure=--measure-renew
  drill_limits "$measure"
  [[ ${ports[*]} == '19171 19171' && $timing == ' timing=renew_v1' && $account == 1 ]]
  object_bytes=20971520
  reserve_pair_budget() { [[ $2 == 20971520 && $3 == renew ]]; }
  [[ $(drill_reserve) == RENEW_RESERVED=41943040 ]]
  ports+=(19170)
  if drill_reserve; then exit 1; fi
)
drill_limits --measure-retest
(
  dir=$(mktemp -d)
  sync="$dir/cfip-sidecar-auto-sync.lock"
  other="$dir/cfip-candidate-gate.lock"
  trap 'rm -f "$sync" "$other"; rmdir "$dir"' EXIT
  measure=--calibration-window
  lock_fds=()
  if drill_lock "$sync"; then fail missing_sync; fi
  exec 9>"$sync"
  flock -sn 9
  drill_lock "$sync" || fail passive_vs_monitor
  drill_close_locks
  measure=--calibration-environment
  drill_limits "$measure"
  [[ ${#ports[@]} == 0 ]] || fail environment_ports
  if drill_budgeted; then fail environment_charge; fi
  drill_lock "$sync" || fail environment_vs_monitor
  flock -u 9
  if flock -n 9; then fail sync_overlapping_passive; fi
  drill_lock "$other" || fail observer_lock
  if flock -sn "$other" true; then fail duplicate_observer; fi
  drill_close_locks
  flock -n 9 || fail release_passive
  if drill_lock "$sync"; then fail passive_vs_writer; fi
  drill_close_locks
  for measure in --measure-retest --measure-renew; do
    if drill_lock "$sync"; then fail "writer overlapped $measure"; fi
    drill_close_locks
    flock -sn 9
    drill_lock "$sync" || fail "monitor before $measure"
    drill_lock "$other" || fail "candidate lock $measure"
    flock -u 9
    flock -sn "$sync" true || fail "monitor during $measure"
    if flock -n "$sync" true; then fail "sync during $measure"; fi
    if flock -sn "$other" true; then fail "second probe during $measure"; fi
    drill_close_locks
    flock -n 9 || fail "leaked sync lock $measure"
  done
  flock -sn 9
  for measure in --calibrate-active --measure-current --measure-contrast --measure-isolated; do
    if drill_lock "$sync"; then fail "unexpected sharing $measure"; fi
    drill_close_locks
  done
)
[[ ${ports[*]} == '19170 19171 19171 19170' && $account == 1 && $timing == ' timing=retest_v1' &&
   $object_bytes == 20971520 ]] || fail retest_order
(
  drill_limits --calibration-window
  [[ ${#ports[@]} == 0 ]] || fail window_ports
  drill_require_time() { return 0; }
  sleep() { ((elapsed+=1)); }
  drill_opens() { echo "20 10"; }
  drill_delta_frame() { echo "old a b"; }
  elapsed=0
  drill_quiet_window || fail idle
  [[ $elapsed == 3 ]] || fail short_window
  drill_opens() { echo "$elapsed 10"; }
  if drill_quiet_window; then fail tcp_churn; fi
  drill_opens() { echo "20 10"; }
  drill_delta_frame() { echo "old a $elapsed"; }
  if drill_quiet_window; then fail socket_churn; fi
  [[ $elapsed == 15 && $quiet_issue == socket_change ]] || fail unbounded_churn
  elapsed=0
  drill_delta_frame() { echo "old a $((elapsed < 3 ? elapsed : 3))"; }
  drill_quiet_window || fail transient_change
  [[ $elapsed == 6 ]] || fail insufficient_stability
  elapsed=0
  drill_delta_frame() { echo "old a $((elapsed / 2))"; }
  if drill_quiet_window; then fail nonconsecutive; fi
  elapsed=0
  drill_delta_frame() { (( elapsed >= 2 )) || return 1; echo "old a b"; }
  drill_wait_quiet || fail transient_recovery
  [[ $elapsed == 5 ]] || fail short_recovery
  elapsed=0
  drill_delta_frame() { return 1; }
  if drill_wait_quiet; then fail persistent_ambiguity; fi
  [[ $elapsed == 2 ]] || fail unbounded_recovery
  (
    measure=--calibrate-active elapsed=0
    drill_require_time() { tick=$elapsed; }
    drill_delta_frame() { (( elapsed >= 5 )) || return 1; echo "old a b"; }
    drill_wait_quiet || fail late_idle
    [[ $elapsed == 8 ]] || fail joined_late_idle
    elapsed=0
    drill_delta_frame() { return 1; }
    if drill_wait_quiet; then fail persistent_active; fi
    [[ $elapsed == 7 ]] || fail active_retry_bound
  )
  (
    measure=--calibration-window incumbent=192.0.2.1
    drill_require_time() { tick=$elapsed; }
    drill_delta_frame() { echo "old a b"; }
    cfip_edge_snapshot() { echo "idle local 74 bytes=1/bytes=$((elapsed < 6 ? elapsed : 6))"; }
    elapsed=0
    drill_wait_quiet || fail burst_recovery
    [[ $elapsed == 10 ]] || fail stitched_burst
    cfip_edge_snapshot() { echo "idle local 74 bytes=1/bytes=$elapsed"; }
    elapsed=0
    if drill_wait_quiet; then fail ongoing_traffic; fi
    [[ $quiet_issue == edge_activity && $elapsed == 20 ]] || fail burst_retry_bound
    drill_opens() { return 1; }
    elapsed=0
    if drill_wait_quiet; then fail missing_counters; fi
    [[ $quiet_issue == counters && $elapsed == 0 ]] || fail retried_missing_counters
  )
  incumbent=192.0.2.1
  drill_delta_frame() { echo "old a b"; }
  cfip_edge_snapshot() { echo "idle local 74 bytes=1/bytes=$elapsed"; }
  if drill_quiet_window || [[ $quiet_issue != edge_activity ]]; then fail idle_counter_change; fi
  cfip_edge_snapshot() { echo "idle local $elapsed bytes=1/bytes=1"; }
  if drill_quiet_window || [[ $quiet_issue != edge_change ]]; then fail idle_identity_change; fi
  elapsed=0
  drill_opens() { echo "$((20 + (elapsed >= 3))) 10"; }
  drill_delta_frame() { echo "old a $((elapsed >= 3))"; }
  cfip_edge_snapshot() { echo "idle local $((74 + (elapsed >= 3))) bytes=1/bytes=1"; }
  drill_quiet_window || fail simultaneous_change
  [[ $elapsed == 6 ]] || fail premature_window
  elapsed=0
  cfip_edge_snapshot() { echo "idle local $((74 + (elapsed >= 4))) bytes=1/bytes=1"; }
  if drill_quiet_window || [[ $quiet_issue != edge_change ]]; then fail joined_windows; fi
  (
    measure=--calibrate-active elapsed=0
    cfip_observe_frame() { :; }
    drill_delta_frame() { echo "old a b"; }
    cfip_edge_snapshot() { echo "idle local 74 bytes=1/bytes=1"; }
    drill_opens() { echo "$((20+elapsed)) $((10+2*elapsed))"; }
    [[ $(drill_quiet_window) == 'CAL_PRE_OPENS=3 6' ]] || fail background_opens
    (
      port=1070 attempted_legs=0 tick=0
      cfip_scope_snapshot() { echo "scope $elapsed"; }
      drill_baseline() { prior=fallback; }
      drill_opens() { echo "20 10"; }
      drill_transfer_baseline
      [[ $prior == 'old a b' && $opens == '20 10' && $scope_before == 'scope 2' &&
         $elapsed == 3 && $delta == 1 ]] || fail quiet_baseline
      elapsed=0
      drill_delta_frame() { echo "old a $((elapsed>=3))"; }
      drill_transfer_baseline
      [[ $prior == 'old a 1' && $scope_before == 'scope 5' && $elapsed == 6 ]] || fail stale_anchor
      drill_opens() { echo "$((20+elapsed)) 10"; }
      drill_transfer_baseline >/dev/null
      [[ $prior == fallback && $scope_before == "scope $elapsed" ]] || fail anchor_churn
      drill_opens() { echo '20 10'; }
      cfip_scope_snapshot() { return 1; }
      if drill_quiet_window baseline || [[ ${quiet_prior+x} ]]; then fail missing_anchor; fi
      cfip_scope_snapshot() { :; }
      drill_delta_frame() { :; }
      drill_transfer_baseline
      [[ $scope_before == "" && $prior == "" ]] || fail empty_anchor
      attempted_legs=3
      drill_transfer_baseline
      [[ $prior == fallback ]] || fail stale_first_leg
    )
    (
      cfip_compare_edge() { [[ $1 == "$2" ]]; }
      drill_quiet_window >/dev/null || fail missing_window
      edge_baseline='idle local 74 bytes=1/bytes=1'
      drill_confirm_quiet_edge || fail consistent_edge
      edge_baseline='idle local 74 bytes=1/bytes=2'
      if drill_confirm_quiet_edge; then fail resumed_traffic; fi
      cfip_edge_snapshot() { :; }
      drill_quiet_window >/dev/null || fail empty_window
      edge_baseline=""
      drill_confirm_quiet_edge || fail empty_edge
      cfip_edge_snapshot() { return 1; }
      if drill_quiet_window || drill_confirm_quiet_edge; then fail stale_quiet_edge; fi
    )
    (
      # Discard the first two increments and the jump at the transition.
      drill_opens() { echo "$((20+elapsed+90*(elapsed>=3))) $((10+2*elapsed+70*(elapsed>=3)))"; }
      cfip_edge_snapshot() { echo "idle local $((74+(elapsed>=3))) bytes=1/bytes=1"; }
      [[ $(drill_quiet_window) == 'CAL_PRE_OPENS=3 6' ]] || fail reopened_edge_totals
      cfip_edge_snapshot() { echo "idle local 74 bytes=1/bytes=1"; }
      drill_delta_frame() { echo "old a $((elapsed>=3))"; }
      [[ $(drill_quiet_window) == 'CAL_PRE_OPENS=3 6' ]] || fail reopened_proxy_totals
    )
    drill_opens() { echo "$((20-elapsed)) 10"; }
    if drill_quiet_window || [[ $quiet_issue != counters ]]; then fail precheck_reset; fi
    drill_opens() { echo "$((20+elapsed)) 10"; }
    drill_delta_frame() { echo "old a $elapsed"; }
    if drill_quiet_window; then fail proxy_churn; fi
    drill_delta_frame() { echo "old a b"; }
    cfip_edge_snapshot() { echo "idle local 74 bytes=1/bytes=$elapsed"; }
    if drill_quiet_window; then fail concurrent_edge; fi
    cfip_edge_snapshot() { return 1; }
    if drill_quiet_window; then fail missing_edge; fi
  )
)
(
  measure=--measure-retest port=19170 mode=isolated_fixed_incumbent attempted_legs=1
  http=200 bytes=11307320 rc=28
  drill_allow_fallback "$bytes" || fail incumbent_timeout
  attempted_legs=4 bytes=1241326
  drill_allow_fallback "$bytes" || fail last_timeout
  if port=19171 drill_allow_fallback "$bytes"; then fail candidate_timeout; fi
  if measure=--calibrate-active drill_allow_fallback "$bytes"; then fail calibration_timeout; fi
  if rc=0 drill_allow_fallback "$bytes"; then fail changed_object; fi
  if drill_allow_fallback 22; then fail counter_mismatch; fi
  if http=206 drill_allow_fallback "$bytes"; then fail partial_response; fi
  if rc=23 drill_allow_fallback "$bytes"; then fail storage_error; fi
)
drill_limits ""
[[ ${#ports[@]} == 0 && $account == 0 ]] || fail parse_only_download
drill_limits --measure-low-speed
[[ $leg_seconds == 90 && $group_seconds == 600 && $timing == ' timing=low_speed_v1' ]] || fail slow_limits
if drill_limits --measure-unknown; then fail unknown_mode; fi

[[ $(drill_transfer_phases 1.300000 1.650000 5.650000 20971520) == \
  'tls_ready_s=1.300000 ttfb_s=1.650000 after_tls_s=0.350000 response_s=4.000000 response_MiBps=5.000' ]] ||
  fail transfer_phases
for first in unknown '' 0.000000 1.200000 5.650000 5.700000; do
  [[ $(drill_transfer_phases 1.300000 "$first" 5.650000 20971520) == phases=unknown ]] || fail invalid_first_byte
done
[[ $(drill_transfer_phases 0.000000 1.000000 2.000000 20971520) == phases=unknown ]] || fail missing_tls
[[ $(drill_transfer_phases 1.000000 1.000000 nan 20971520) == phases=unknown ]] || fail invalid_total
for size in 0 20971521 -1 nan; do
  [[ $(drill_transfer_phases 1.000000 1.200000 3.000000 "$size") == phases=unknown ]] || fail invalid_bytes
done
(
  mode=production_socks_1070 http=200 rc=28 bytes=9367700 sha=unknown
  tls_ready=1.200000 first_byte=2.000000 elapsed=35.000000
  if diag=$(drill_transfer_diagnostic "$bytes" 2>&1); then fail partial_accepted; fi
  [[ $diag == *'transfer=rejected rc=28 '* && $diag == *'response_MiBps=0.271' ]] || fail partial_timing
  bytes=20971520 sha=ae07013a948fc3b2bbe699e25522e6d6e20e0bc298fceb051a755f3a860b32f3
  if drill_transfer_diagnostic "$bytes" 2>/dev/null; then fail timeout_accepted; fi
  rc=0
  if drill_transfer_diagnostic 9367700 2>/dev/null; then fail short_file_accepted; fi
  if sha=wrong drill_transfer_diagnostic "$bytes" 2>/dev/null; then fail digest_ignored; fi
  if http=206 drill_transfer_diagnostic "$bytes" 2>/dev/null; then fail partial_http_accepted; fi
  receipt=$(drill_transfer_diagnostic "$bytes" 2>/dev/null) || fail complete_rejected
  [[ -z $receipt ]] || fail polluted_stdout
  drill_limits --measure-video
  [[ $object_host == video.twimg.com && $object_path == /amplify_video/*.mp4 && $object_bytes == 2451219 &&
     $account == 0 && $timing == ' timing=video_only_v1' && ${ports[*]} == '1070 19170 19171 19171 19170 1070' ]] ||
    fail video_limits
  if drill_transfer_diagnostic "$bytes" 2>/dev/null; then fail mismatched_video_object; fi
  bytes=2451219 sha=cb06e0a7090d6973e5e91dec1e46571a930c79132bf9c19e7fb12f2f286bd6f7
  drill_transfer_diagnostic "$bytes" 2>/dev/null || fail rejected_clip
  drill_limits --measure-isolated
  [[ $object_host == greentrace-speedtest.pages.dev && $object_path == /20mb.bin &&
     $object_bytes == 20971520 ]] || fail stale_video_limits
  if drill_transfer_diagnostic "$bytes" 2>/dev/null; then fail clip_counted; fi
)

(
  drill_limits --measure-video-ranges
  [[ $timing == ' timing=video_ranges_v1' && $account == 0 && $leg_seconds == 35 && $group_seconds == 300 &&
     ${ports[*]} == '1070 19170 19171 19171 19170 1070' ]] || fail range_limits
  tmp=$(mktemp -d)
  trap 'drill_remove_files "$tmp"; rmdir -- "$tmp"' EXIT
  auth=(--config "$tmp/curl.conf")
  port=19171 budget=34
  if drill_video_args; then fail short_budget; fi
  budget=35
  drill_video_args
  [[ ${video_args[0]} == -q && ${video_args[1]} == --fail-early ]] || fail curl_defaults
  idx=0
  ranges=() limits=() sizes=() targets=() configs=() proxies=() protocols=()
  for arg in "${video_args[@]}"; do
    ((idx+=1))
    case $arg in
      --range) ranges+=("${video_args[idx]}") ;;
      --max-time) limits+=("${video_args[idx]}") ;;
      --max-filesize) sizes+=("${video_args[idx]}") ;;
      --config) configs+=("${video_args[idx]}") ;;
      --socks5-hostname) proxies+=("${video_args[idx]}") ;;
      --http*) protocols+=("$arg") ;;
      https://*|--next) targets+=("$arg") ;;
    esac
  done
  url="https://video.twimg.com$object_path"
  [[ ${ranges[*]} == '0-32767 2424832-2451218 32768-2451218' &&
     ${limits[*]} == '10 10 15' && ${sizes[*]} == '32768 26387 2418451' &&
     ${targets[*]} == "$url --next $url --next $url" &&
     ${protocols[*]} == '--http2 --http2 --http2' &&
     ${configs[*]} == "$tmp/curl.conf $tmp/curl.conf $tmp/curl.conf" &&
     ${proxies[*]} == '127.0.0.1:19171 127.0.0.1:19171 127.0.0.1:19171' ]] || fail range_args
  rc=0 started=1234 mode=isolated_fixed_candidate peer=192.0.2.2:443
  good='206 32768 2.100000 45454 2.000000 2 1 0 bytes 0-32767/2451219
206 26387 0.400000 45454 0.250000 2 0 0 bytes 2424832-2451218/2451219
206 2418451 3.100000 45454 0.300000 2 0 0 bytes 32768-2451218/2451219'
  printf '%s\n' "$good" >"$tmp/metrics"
  if drill_video_receipt; then fail empty_range; fi
  # Tiny fixture bodies allow a real digest comparison without copying media.
  for i in 0 1 2; do
    printf 'fixture%s' "$i" >"$tmp/part$i"
    digest=$(sha256sum <"$tmp/part$i")
    video_sha[i]=${digest%% *}
  done
  [[ $(drill_video_receipt) == "video_ranges=1234 mode=$mode peer=$peer http2_reused=1 bytes=2477606 range_first_s=2.000000,0.250000,0.300000 metadata_complete_s=2.500000 total_s=5.600000" ]] || fail range_receipt
  if rc=28 drill_video_receipt; then fail range_timeout; fi
  for invalid in "${good/206/200}" "${good/32768/32767}" "${good/26387/26387.0}" \
      "${good/0-32767/0-32766}" "${good/2451219/2451220}" "${good/45454/45455}" \
      "${good/2 0 0 bytes/2 1 1 bytes}" "${good/2 0 0 bytes/2 0 1 bytes}" \
      "${good/2 1 0 bytes/2 0 0 bytes}" "${good/2 0 0 bytes/2 0.0 0 bytes}" \
      "${good/2 1 0 bytes/1.1 1 0 bytes}" "${good/0.250000/0.450000}" \
      "${good/3.100000/15.100000}" "${good%$'\n'*}" "$good"$'\n'"$good"; do
    printf '%s\n' "$invalid" >"$tmp/metrics"
    if drill_video_receipt; then fail invalid_range; fi
  done
  printf '%s\n' "$good" >"$tmp/metrics"
  printf 'x' >>"$tmp/part2"
  if drill_video_receipt; then fail wrong_last_digest; fi
)

midnight=$((20000 * 86400 - 28800))
cutoff=$((midnight + 255 * 60))
for minute in 254 305 900; do
  drill_time_allowed "$((midnight + minute * 60))" || fail safe_window
done
for minute in 255 274 275 304; do
  if drill_time_allowed "$((midnight + minute * 60))"; then fail natural_cycle_window; fi
done
for measure in --measure-isolated --measure-low-speed; do
  (
    drill_limits "$measure"
    drill_time_allowed "$((cutoff - group_seconds - 1))" "$group_seconds" || fail last_safe_second
    for now in "$((cutoff - group_seconds))" "$((cutoff - 1))" "$((midnight + 86400 - group_seconds))"; do
      if drill_time_allowed "$now" "$group_seconds"; then fail run_crosses_boundary; fi
    done

    # No real project locks. Four simulated acquisitions spend 20 seconds.
    tick=1000 wall=$((midnight + 43200))
    drill_clock() { :; }
    drill_lock() {
      [[ $group_start == 1000 ]] || fail clock_started_after_lock
      ((tick+=5, wall+=5))
    }
    drill_begin
    [[ $remaining == $((group_seconds - 20 - 12)) ]] || fail lock_cost
    drill_leg_budget
    [[ $budget == "$leg_seconds" && $leg_end == $((1020 + leg_seconds)) ]] || fail leg_limit
    tick=$((1000 + group_seconds - 43)) wall=$((wall_start + tick - 1000))
    drill_leg_budget
    [[ $budget == 31 && $leg_end == $((1000 + group_seconds - 12)) ]] || fail remaining_budget
    ((tick+=27, wall+=27))
    drill_checkpoint 4 || fail exact_dns_budget
    ((tick+=1, wall+=1))
    if drill_checkpoint 4; then fail insufficient_dns_budget; fi
    ((tick+=3, wall+=3))
    if drill_checkpoint; then fail cleanup_reserve_spent; fi

    drill_limits "$measure"
    tick=1000 wall=$((cutoff - 1))
    if drill_checkpoint; then fail lock_during_unsafe_window; fi
    wall=$((midnight + 305 * 60))
    drill_checkpoint
    ((tick+=10, wall+=10))
    drill_checkpoint
    for offsets in '9 10' '10 9' '14 10' '10 14'; do
      read -r mono delta <<<"$offsets"
      tick=$((1000 + mono)) wall=$((wall_start + delta))
      if drill_checkpoint; then fail "rollback or drift $offsets"; fi
    done
    drill_clock() { return 1; }
    if drill_checkpoint; then fail clock_unavailable; fi
    measure=""
    drill_checkpoint || fail parse_only
  )
done

(
  name=auto.example.test
  drill_timeout() {
    [[ $* == "4 nslookup -type=A $name 127.0.0.1" ]] || return 1
    printf 'Server: 127.0.0.1\nAddress: 127.0.0.1:53\n\n%s\n' "$answer"
    return "$lookup_rc"
  }
  lookup_rc=0
  good=$'Name: auto.example.test.\nAddress 1: 192.0.2.1'
  answer=$good
  [[ $(slot_ip "$name" 127.0.0.1) == 192.0.2.1 ]] || fail expected_slot
  for answer in '' "${good/auto/auto2}" "${good/192/999}" "${good/192/019}" \
      "$good"$'\nAddress 2: 192.0.2.1' "$good"$'\nAddress: 192.0.2.2' \
      "$good"$'\nAddress: ::1' "$good trailing"; do
    if slot_ip "$name" 127.0.0.1; then fail ambiguous_dns; fi
  done
  answer=$good lookup_rc=1
  if slot_ip "$name" 127.0.0.1; then fail dns_nonzero_status; fi
  lookup_rc=0
  for answer in "$good"$'\nSERVFAIL' "$good"$'\nNXDOMAIN' "$good"$'\nREFUSED'; do
    if slot_ip "$name" 127.0.0.1; then fail mixed_negative; fi
  done
  drill_timeout() { printf '%s' "$answer"; return "$lookup_rc"; }
  for lookup_rc in 124 137; do
    answer=''
    rc=0
    slot_ip "$name" 127.0.0.1 || rc=$?
    [[ $rc == 75 ]] || fail empty_timeout
    answer=$good
    rc=0
    slot_ip "$name" 127.0.0.1 || rc=$?
    [[ $rc == 1 ]] || fail timeout_with_answer
  done
  attempts=0
  drill_require_time() { [[ $1 == 4 ]] || fail lookup_budget; attempts=$((attempts+1)); }
  slot_ip() {
    if (( attempts == 1 )); then return "$first_rc"; fi
    printf '192.0.2.2\n'
    return "$second_rc"
  }
  first_rc=75 second_rc=0
  drill_lookup_slot "$name" 127.0.0.1 2>/dev/null || fail retry_timeout
  [[ $attempts == 2 && $resolved_slot == 192.0.2.2 ]] || fail retry_result
  attempts=0 second_rc=75
  if drill_lookup_slot "$name" 127.0.0.1 2>/dev/null; then fail repeated_timeout; fi
  [[ $attempts == 2 ]] || fail unbounded_retry
  for first_rc in 1 2 3; do
    attempts=0 second_rc=0
    if drill_lookup_slot "$name" 127.0.0.1 2>/dev/null; then fail retried_error; fi
    [[ $attempts == 1 ]] || fail negative_retry
  done
  drill_limits --measure-retest
  waits=0 delays=0
  drill_require_time() {
    case "$1" in
      4) attempts=$((attempts+1)) ;;
      5) waits=$((waits+1)) ;;
      *) fail unbudgeted_wait ;;
    esac
  }
  sleep() { [[ $1 == 1 ]] || fail delay; delays=$((delays+1)); }
  slot_ip() {
    if (( attempts < 3 )); then return 75; fi
    printf '192.0.2.2\n'
    return "$third_rc"
  }
  attempts=0 third_rc=0
  drill_lookup_slot "$name" 1.1.1.1 2>/dev/null || fail delayed_retry
  [[ $attempts == 3 && $delays == 1 && $waits == 1 && $resolved_slot == 192.0.2.2 ]] || fail retry_limits
  attempts=0
  if drill_lookup_slot "$name" 1.1.1.1 2>/dev/null; then fail extra_retry_reused; fi
  [[ $attempts == 2 && $delays == 1 ]] || fail group_retry_limit
  for third_rc in 75 1 2 3; do
    drill_limits --measure-retest
    attempts=0
    if drill_lookup_slot "$name" 1.1.1.1 2>/dev/null; then fail ignored_third_failure; fi
    [[ $attempts == 3 ]] || fail unbounded_retest
  done
)

(
  pid=101 incumbent=192.0.2.1
  drill_timeout() { printf '%s\n' "$table"; }
  base='Proto Recv-Q Send-Q Local Address Foreign Address State PID/Program name
tcp 0 0 192.0.2.9:1001 192.0.2.1:443 ESTABLISHED 101/xray'
  table=$base
  before=$(drill_delta_frame "" 0 1)
  [[ $before == "old 192.0.2.9:1001 192.0.2.1:443" ]] || fail old_connections
  (
    measure=--measure-retest port=19171 candidate=192.0.2.2
    cfip_observe_frame() { :; }
    cfip_private_sockets() { :; }
    cfip_candidate_clear() { :; }
    table="${base/ESTABLISHED/CLOSE_WAIT}"
    drill_delta_frame "" 0 1 || fail unrelated_production_close
    if (port=19170; drill_delta_frame "" 0 1); then fail same_target_incumbent; fi
    (
      port=19170
      table="$base"$'\n''tcp 0 0 192.0.2.9:1020 192.0.2.8:443 CLOSE_WAIT 101/xray'
      [[ $(drill_delta_frame "" 0 1) == "$before" ]] || fail unrelated_incumbent_close
      if (measure=--calibrate-active; drill_delta_frame "" 0 1); then fail calibration_still_shared; fi
      if (unset -f cfip_private_sockets; drill_delta_frame "" 0 1); then fail missing_private_owner; fi
      table="${table/CLOSE_WAIT/ESTABLISHED}"
      [[ $(drill_delta_frame "" 0 1) == "$before" ]] || fail unrelated_incumbent_dial
      table="${table/192.0.2.8:443/::ffff:192.0.2.1:443}"
      [[ $(drill_delta_frame "" 0 1) != "$before" ]] || fail lost_incumbent_competitor
      if (table="${table/101\/xray/303\/other}"; drill_delta_frame "" 0 1); then fail wrong_incumbent_owner; fi
      for endpoint in 127.0.0.1:19170 127.0.0.1:19171; do
        if (table="${table/192.0.2.9:1020/$endpoint}"; drill_delta_frame "" 0 1); then fail private_inlet_busy; fi
      done
      if (table="$base"$'\n''tcp bad'; drill_delta_frame "" 0 1); then fail truncated_private_table; fi
    )
    if (unset -f cfip_candidate_clear; drill_delta_frame "" 0 1); then fail unobserved_candidate; fi
    for state in ESTABLISHED SYN_SENT CLOSE_WAIT FIN_WAIT2; do
      table="${base/192.0.2.1:443/::ffff:192.0.2.2:443}"
      table="${table/ESTABLISHED/$state}"
      if drill_delta_frame "" 0 1; then fail "candidate contention $state"; fi
    done
  )
  incoming='tcp 0 0 127.0.0.1:4000 127.0.0.1:1070 ESTABLISHED 202/curl
tcp 0 0 127.0.0.1:1070 127.0.0.1:4000 ESTABLISHED 101/xray'
  new='tcp 0 0 192.0.2.9:1002 192.0.2.1:443 ESTABLISHED 101/xray'
  table="$base
$incoming
$new"
  [[ $(drill_delta_frame "$before" 202 0) == "127.0.0.1:4000 192.0.2.9:1002" ]] || fail new_connection
  [[ -z $(drill_delta_frame "$before" 203 0) ]] || fail wrong_caller
  if drill_delta_frame "${before/1001/1004}" 202 0; then fail old_flow_gone; fi
  frame=$(drill_delta_frame "$before" 202 0)
  for change in "" "${frame/1002/1004}"; do
    delta=1 linked=0 observed=""
    drill_note_frame ""
    drill_note_frame "$frame"
    drill_note_frame "$frame"
    [[ $linked == 2 && $delta == 1 ]] || fail matching_frames
    drill_note_frame "$change"
    drill_note_frame "$frame"
    [[ $delta == 0 ]] || fail intermittent_frames
  done
  full=$table
  (
    measure=--calibrate-active port=1070 observer_id=verified
    cfip_observe_frame() { :; }
    cfip_edge_snapshot() { :; }
    tmp=$(mktemp -d)
    trap 'rm -f -- "$tmp/body"; rmdir -- "$tmp"' EXIT
    printf abc >"$tmp/body"
    object_bytes=3 observed=$frame byte_pair=$frame pending_pair=$frame
    delta=1 linked=2 byte_valid=1 byte_frames=2 observer_frames=2 loop_frames=2
    drill_production_complete || fail complete_live_evidence
    for change in 'port=19170' 'measure=--measure-current' 'observer_id=' 'linked=1' 'delta=0' \
      'byte_valid=0' 'loop_frames=1' 'observer_frames=1' 'byte_frames=1' 'object_bytes=4' \
      'byte_pair=changed' 'pending_pair=changed'; do
      ( export "$change"; if drill_production_complete; then fail "premature terminal $change"; fi )
    done
    closed='tcp 0 0 127.0.0.1:4000 127.0.0.1:1070 TIME_WAIT -'
    table="$base"$'\n'"$closed"
    [[ -z $(drill_delta_frame "$before" 202 0) ]] || fail unconfirmed_close
    terminal_frame() { drill_delta_frame "$before" 202 0 0 0 "${frame% *}"; }
    [[ $(terminal_frame) == closed ]] || fail confirmed_close
    drill_note_frame closed 1
    drill_note_frame closed 1
    [[ $linked == 2 && $delta == 1 ]] || fail invented_terminal_observation
    drill_note_frame "$frame" 1
    [[ $delta == 0 ]] || fail terminal_reuse
    for row in "" "${closed/4000/4001}"; do
      table="$base"$'\n'"$row"
      [[ -z $(terminal_frame) ]] || fail missing_terminal_observation
    done
    for row in "$closed" "$new" "$incoming" "${new/ESTABLISHED 101\/xray/FIN_WAIT2 -}" \
      "${new/101/303}" "${new/1002/1003}"; do
      table="$base"$'\n'"$closed"$'\n'"$row"
      if terminal_frame; then fail ambiguous_terminal; fi
    done
  )
  table="$full
tcp 0 0 192.0.2.9:1003 192.0.2.2:443 ESTABLISHED 101/xray"
  if drill_delta_frame "$before" 202 0; then fail unrelated_new_dial; fi
  (
    table="$table"$'\n'"${new/1002/1004}"
    if details=$(drill_delta_frame "$before" 202 0 1 2>&1); then fail mixed_competition; fi
    [[ $details == *'CAL_DIALS=target:2 other:1'* && $details == *'EDGE_REJECT=competing'* &&
       $details == *'unexpected=1 lost=0 outbound=3 caller=1 inbound=1'* ]] || fail dial_counts
  )
  busy=$(drill_delta_frame "" 0 1)
  table=$full
  if drill_delta_frame "$busy" 202 0; then fail other_edge_lost; fi
  table="$table
${new/1002/1003}"
  if drill_delta_frame "$before" 202 0; then fail two_new_dials; fi
  prior=$before curl_pid=202
  if drill_flow_pair; then fail two_byte_flows; fi
  table=$full
  [[ $(drill_flow_pair) == "$frame" ]] || fail byte_pair
  table=${full/4000/4001}
  if drill_flow_pair; then fail wrong_byte_caller; fi
  table=$base
  if drill_flow_pair; then fail old_byte_flow; fi
  table="${full/1002 192.0.2.1:443 ESTABLISHED/1002 192.0.2.1:443 SYN_SENT}"
  if drill_delta_frame "$before" 202 0; then fail unfinished_dial; fi
  [[ $(drill_delta_frame "$before" 202 0 0 1) == "pending $frame" ]] || fail pending_dial
  (
    table="${table/SYN_SENT 101\/xray/SYN_SENT -}"
    if details=$(drill_delta_frame "" 0 1 1 2>&1); then fail ownerless; fi
    [[ $details == *EDGE_REJECT=opening* && $details == *CAL_INVALID=owner_missing* ]] || fail ownerless_details
    table="${full/1002 192.0.2.1:443 ESTABLISHED 101/1002 192.0.2.1:443 ESTABLISHED 303}"
    if details=$(drill_delta_frame "" 0 1 1 2>&1); then fail competing_owner; fi
    [[ $details == *EDGE_REJECT=competing* && $details == *CAL_INVALID=other_owner* ]] || fail other_owner_details
  )
  if drill_delta_frame "$before" 203 0 0 1; then fail wrong_pending_caller; fi
  ( table="${table/SYN_SENT/CLOSE_WAIT}"; if drill_delta_frame "$before" 202 0 0 1; then fail closing; fi )
  (
    table="${table/SYN_SENT/CLOSE_WAIT}"
    if details=$(drill_delta_frame "" 0 1 1 2>&1); then fail closing_edge; fi
    [[ $details == *"CAL_SCOPE=edge:1 inlet:0 other:0"* ]] || fail edge_scope
    table="${table/1002 192.0.2.1/1002 192.0.2.2}"
    table="${table/4000 ESTABLISHED 101/4000 CLOSE_WAIT 101}"
    if details=$(drill_delta_frame "" 0 1 1 2>&1); then fail closing_elsewhere; fi
    [[ $details == *"CAL_SCOPE=edge:0 inlet:1 other:1"* ]] || fail unrelated_scope
  )
  ( table="$table"$'\n'"${new/1002/1003}"; if drill_delta_frame "$before" 202 0 0 1; then fail competing; fi )
  (
    measure=--calibration-window
    idle='tcp 0 0 192.0.2.9:1003 192.0.2.2:443 CLOSE_WAIT 101/xray'
    table="$base"$'\n'"$idle"
    if drill_delta_frame "" 0 1; then fail missing_observer; fi
    cfip_observe_frame() { :; }
    cfip_edge_snapshot() { :; }
    pinned_before=$(drill_delta_frame "" 0 1) || fail retiring_baseline
    [[ $pinned_before == *'retiring 192.0.2.9:1003 192.0.2.2:443 CLOSE_WAIT' ]] || fail pin
    measure=--calibrate-active
    table="$full"$'\n'"$idle"
    [[ $(drill_delta_frame "$pinned_before" 202 0) == "$frame" ]] || fail stable_retiring
    if drill_delta_frame "$before" 202 0; then fail new_close; fi
    for row in "" "${idle/CLOSE_WAIT/ESTABLISHED}" "${idle/CLOSE_WAIT/FIN_WAIT1}" \
      "${idle/101/303}" "${idle/0 0/1 0}" "${idle/0 0/0 1}" "${idle/1003/1004}"; do
      table="$full"$'\n'"$row"
      if drill_delta_frame "$pinned_before" 202 0; then fail changed_retiring; fi
    done
    for row in "${idle/192.0.2.2/192.0.2.1}" "${idle/1003/1070}" "${idle/443/1070}" \
      "${idle/0 0/0 1}" "${idle/CLOSE_WAIT/SYN_SENT}"; do
      table="$base"$'\n'"$row"
      if drill_delta_frame "" 0 1; then fail unsafe_close; fi
    done
  )
  drill_counter_match '30 10' '32 11' || fail expected_opens
  for counts in '32 12' '33 11' '31 11' '32 10' '' 'bad'; do
    if drill_counter_match '30 10' "$counts"; then fail unexpected_opens; fi
  done
  opens='30 10' counts='32 11' linked=2 observed=$frame delta=1 local_port=4000 account=1
  drill_opens() { printf '%s\n' "$counts"; }
  evidence=' corroborated_peer=192.0.2.1:443 socket_delta=1'
  [[ $(drill_current_result) == "$evidence active_delta=2 passive_delta=1 matching_frames=2 continuous=1" ]] || fail current_result
  (
    port=1070 measure=--calibrate-active
    cfip_scope_verify() { return 1; }
    [[ $(drill_current_result) == ' scope=unverified '* ]] || fail unverifiable_scope
    cfip_scope_verify() { return 0; }
    [[ $(drill_current_result) == "$evidence "* ]] || fail exact_counts
    # A competing dial may have disappeared before both final reads.
    for counts in '33 11' '32 12' '33 12' '31 12' '32 10' '29 12'; do
      [[ $(drill_current_result) != *corroborated* ]] || fail unexplained_counters
    done
  )
  account=0
  [[ $(drill_current_result) == "$evidence" ]] || fail paired_result
  for change in 'linked=1' 'local_port=4001' 'delta=0' 'counts=33 11'; do
    ( export "$change"; [[ -z $(drill_current_result) ]] ) || fail "ambiguous $change"
  done
  opens=""
  [[ -z $(drill_current_result) ]] || fail paired_missing_counters
  account=1
  [[ $(drill_current_result) == " opens=unavailable" ]] || fail current_missing_counters
)

(
  byte_edge=192.0.2.1 local_port=4000
  byte_pair='127.0.0.1:4000 192.0.2.9:1002'
  fixture_reply='ipv4 2 tcp 6 300 ESTABLISHED src=192.0.2.9 dst=192.0.2.1 sport=1002 dport=443 packets=100 bytes=6000 src=192.0.2.1 dst=192.0.2.9 sport=443 dport=1002 packets=600 bytes=22000000 [ASSURED]'
  drill_timeout() {
    [[ $1 == 3 && $2 == awk && ${!#} == /proc/net/nf_conntrack ]] || return 1
    awk "${@:3:$#-3}" <<<"$table"
  }
  table="$fixture_reply"
  [[ $(drill_reply_bytes "$byte_pair") == 22000000 ]] || fail reply_bytes
  ( byte_edge=192.0.2.2; if drill_reply_bytes "$byte_pair"; then fail wrong_edge; fi )
  for table in "" "${fixture_reply/sport=1002/sport=1001}" "${fixture_reply/dst=192.0.2.9/dst=192.0.2.8}" \
      "${fixture_reply/dport=1002/dport=1001}" "$fixture_reply"$'\n'"$fixture_reply" "${fixture_reply/22000000/0x3}"; do
    if drill_reply_bytes "$byte_pair"; then fail invalid_reply; fi
  done
  byte_valid=1 byte_frames=2 last_reply=18000000 table=$fixture_reply
  [[ $(drill_byte_result) == ' byte_check=consistent byte_frames=2 edge_reply_bytes=22000000' ]] || fail corroboration
  for change in 'byte_valid=0' 'byte_frames=1' 'last_reply=23000000' 'local_port=4001'; do
    ( export "$change"; [[ $(drill_byte_result) == ' byte_check=unknown '* ]] ) || fail "byte evidence $change"
  done
  for size in 20971519 26214401; do
    table=${fixture_reply/22000000/$size}
    [[ $(drill_byte_result) == ' byte_check=unknown '* ]] || fail body_size
  done
  tmp=$(mktemp -d)
  trap 'rm -f -- "$tmp/body"; rmdir -- "$tmp"' EXIT
  drill_require_time() { :; }
  drill_flow_pair() { printf '%s\n' "$byte_pair"; }
  byte_frames=0 last_size=0 last_reply=0
  printf 'a' >"$tmp/body"
  table=${fixture_reply/22000000/100}
  drill_note_bytes "$byte_pair"
  drill_note_bytes
  [[ $byte_frames == 1 ]] || fail duplicate_progress
  printf 'abc' >"$tmp/body"
  table=${fixture_reply/22000000/200}
  drill_note_bytes
  [[ $byte_frames == 2 ]] || fail byte_progress
  (
    measure=--measure-retest object_bytes=3 byte_valid=1
    drill_body_complete || fail private_complete
    for change in 'byte_frames=1' 'byte_pair=' 'object_bytes=4' 'byte_valid=0'; do
      ( export "$change"; if drill_body_complete; then fail premature_completion; fi )
    done
  )
  for mode in --measure-retest --measure-renew; do
    (
      measure=$mode object_bytes=4 byte_valid=1
      observer_frames=2 observer_id=fixture
      cfip_observe_frame() { return 1; } # Client has exited by the second size read.
      if drill_body_complete; then fail early_private_completion; fi
      printf 'abcd' >"$tmp/body"
      drill_note_bytes "$byte_pair" || fail private_completion_during_netstat
      [[ $byte_frames == 2 && $last_size == 3 && $last_reply == 200 ]] || fail synthetic_progress
      if drill_note_bytes '127.0.0.1:4001 192.0.2.9:1002'; then fail changed_private_pair; fi
      for change in 'byte_frames=1' 'observer_frames=1' 'observer_id=' 'object_bytes=5' 'byte_valid=0'; do
        ( export "$change"; if drill_note_bytes "$byte_pair"; then fail incomplete_private_identity; fi )
      done
      printf 'abc' >"$tmp/body"
    )
  done
  (
    measure=--calibrate-active object_bytes=3
    drill_flow_pair() { return 1; }
    drill_note_bytes || fail completed_body
    [[ $byte_frames == 2 ]] || fail invented_frame
    byte_frames=1
    if drill_note_bytes; then fail missing_live_sample; fi
    byte_valid=0
    [[ $(drill_byte_result) == *" byte_issue=pair" ]] || fail missing_reason
  )
  table=${fixture_reply/22000000/120}
  if drill_note_bytes; then fail reply_decreased; fi
  measure=--measure-retest
  ( byte_valid=0; [[ $(drill_byte_result) == *" byte_issue=progress" ]] ) || fail invalid_progress
  ( byte_frames=1; [[ $(drill_byte_result) == *" byte_issue=few_frames" ]] ) || fail invalid_frames
  ( local_port=4001; [[ $(drill_byte_result) == *" byte_issue=port" ]] ) || fail invalid_port
  check_counter_failure() (
    local table=$1 reason=$2
    [[ $(drill_byte_result) == *" byte_issue=counter_final_$reason" ]] || fail "final $reason"
    byte_frames=0 last_size=0 last_reply=0
    if drill_note_bytes "$byte_pair"; then fail "accepted $reason"; fi
    [[ $byte_issue == "counter_live_$reason" && $byte_frames == 0 && $last_reply == 0 ]] ||
      fail "live $reason"
  )
  check_counter_failure "" missing
  check_counter_failure "$fixture_reply"$'\n'"$fixture_reply" duplicate
  check_counter_failure "${fixture_reply/dport=1002/dport=1001}" reverse
  check_counter_failure "${fixture_reply/bytes=6000/bytes=6000 [UNREPLIED]}" untracked
  check_counter_failure "${fixture_reply% packets=600*}" format
  check_counter_failure "${fixture_reply/packets=100/packets=?}" format
  check_counter_failure "${fixture_reply/22000000/0x3}" format
  check_counter_failure "${fixture_reply/22000000/0}" zero
  check_counter_failure "${fixture_reply/22000000/999999999}" range
  check_counter_failure "$fixture_reply bytes=1" ambiguous
  (
    drill_timeout() { printf '22000000\n'; return "$test_rc"; }
    test_rc=124; check_counter_failure "" timeout
    test_rc=137; check_counter_failure "" killed
    test_rc=2; check_counter_failure "" read
    drill_timeout() { printf 'private\n'; }
    check_counter_failure "" read
  )
  [[ $(drill_byte_result) == *" byte_issue=counter_range" ]] || fail counter_range
  drill_poll_init
  [[ ! -e $tmp/poll ]] || fail timer_residue
  sleep() { [[ $1 == 1 ]] && normal=1; }
  fast_polls=0 normal=0 byte_frames=1
  drill_poll_wait
  [[ $fast_polls == 1 && $normal == 0 ]] || fail timer
  byte_frames=2
  drill_poll_wait
  [[ $normal == 1 ]] || fail stop_fast_polling
  fast_polls=8 normal=0 byte_frames=0
  drill_poll_wait
  [[ $normal == 1 ]] || fail cap_fast_polling
  exec {poll_fd}>&-
  drill_reset_body
  [[ ! -s $tmp/body ]] || fail stale_body
  byte_frames=0 last_size=0 last_reply=0
  drill_note_bytes "$byte_pair"
  [[ $byte_frames == 0 && $last_reply == 0 ]] || fail previous_body_used_before_first_byte
)

(
  drill_limits --measure-contrast
  waited=0
  drill_require_time() { [[ $1 == 4 ]]; }
  sleep() { ((waited+=1)); }
  drill_opens() { printf '30 10\n'; }
  drill_delta_frame() { if (( waited < 1 )); then return 1; fi; printf 'old client edge\n'; }
  drill_baseline
  [[ $waited == 2 && $delta == 1 && $prior == 'old client edge' ]] || fail stable_baseline
  drill_delta_frame() { printf 'old client edge%s\n' "$waited"; }
  if msg=$(drill_baseline 2>&1); then fail changing_baseline; fi
  [[ $msg == *'leg=1 skipped completed_legs=0 verified_bytes=0' ]] || fail busy_first_leg
  completed_legs=3
  if msg=$(drill_baseline 2>&1); then fail busy_last_leg; fi
  [[ $msg == *'leg=4 skipped completed_legs=3 verified_bytes=62914560' ]] || fail busy_partial
  drill_delta_frame() { if (( waited < 8 )); then return 1; fi; printf 'old client edge\n'; }
  ( drill_baseline; [[ $waited == 9 && $delta == 1 ]] ) || fail late_quiet_window
  drill_limits --measure-isolated
  [[ $completed_legs == 0 ]] || fail reset_leg_count
  drill_baseline
  [[ $waited == 2 && $delta == 0 ]] || fail delayed_pair
)

(
  measure=--measure-retest port=19171 waited=0
  drill_limits "$measure"
  drill_require_time() { :; }
  sleep() { ((waited+=1)); }
  cfip_observe_frame() { :; }
  cfip_private_sockets() { :; }
  drill_opens() { echo "$((30+waited)) 20"; }
  drill_delta_frame() { echo "old client edge"; }
  [[ $(drill_baseline) == 'PRIVATE_OPENS=1 1 0' ]] || fail private_background
  if (port=1070; drill_baseline) 2>/dev/null; then fail shared_background; fi
  if (measure=--calibrate-active; drill_baseline) 2>/dev/null; then fail calibration_background; fi
  if (unset -f cfip_private_sockets; drill_baseline) 2>/dev/null; then fail private_unobserved; fi
  drill_delta_frame() { echo "old client edge$waited"; }
  if (drill_baseline) 2>/dev/null; then fail private_production_churn; fi
  drill_delta_frame() { echo "old client edge"; }
  drill_opens() { echo "$((30-waited)) 20"; }
  if (drill_baseline) 2>/dev/null; then fail private_reset; fi
)

if [[ $OSTYPE != linux* ]]; then
  echo 'profile drill budget tests passed (Linux process and flock checks skipped)'
  exit 0
fi
drill_clock || fail real_clock
fixture=$(mktemp -d)
sleep 120 &
pid=$!
dispose() {
  kill "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
  rm -f -- "$fixture"/private/* "$fixture"/* 2>/dev/null || true
  rmdir -- "$fixture"/private 2>/dev/null || true
  rmdir -- "$fixture"
}
trap dispose EXIT
drill_stat "$pid"
birth=$proc_birth
locks=("$fixture"/{one,two,three,four})

run_case() {
  local expected=$1 rc
  shift
  set +e
  ( set -e; drill_init; "$@" ) >"$fixture/out" 2>"$fixture/err"
  rc=$?
  set -e
  if [[ $rc != "$expected" ]]; then
    cat "$fixture/err" >&2
    fail "$* expected $expected got $rc"
  fi
  if (( rc != 0 )) && [[ -s $fixture/out ]]; then fail "output on failure $*"; fi
  drill_stat "$pid" && [[ $proc_birth == "$birth" && $proc_state != Z ]] || fail original_process
}

take_locks() {
  local lock
  for lock in "${locks[@]}"; do drill_lock "$lock" || exit 75; done
}
check_released() {
  local lock
  for lock in "${locks[@]}"; do
    ( exec 9>>"$lock"; flock -n 9 ) || fail "leaked lock $lock"
  done
}

exec 8>>"${locks[2]}"
flock -n 8
run_case 75 take_locks
exec 8>&-
check_released

abort_calibration() {
  take_locks
  tmp=$fixture/abort
  mkdir "$tmp"
  printf 'partial' >"$tmp/body"
  cfip_observe_rejection() { echo FLOW_REJECT=edge_activity; }
  measure=--calibrate-active port=1070 attempted_legs=1 object_bytes=20971520
  byte_issue=identity byte_frames=2 byte_valid=1
  drill_abort_unattributed
  byte_valid=0
  (port=19170; drill_abort_unattributed)
  (measure=--measure-current; drill_abort_unattributed)
  drill_exec_child sleep 20 &
  curl_pid=$!
  drill_stat "$curl_pid"
  curl_birth=$proc_birth
  printf '%s\n' "$curl_pid" >"$fixture/aborted"
  drill_abort_unattributed
  fail missed_abort
}
run_case 1 abort_calibration
grep -qx 'CAL_ABORT=1 body_min=7' "$fixture/err" || fail abort_bytes
grep -qx 'CAL_BYTE_REJECT=identity frames=2' "$fixture/err" || fail abort_reason
[[ ! -e $fixture/abort && ! -d /proc/$(<"$fixture/aborted") ]] || fail abort_cleanup
check_released

interrupted() {
  local fd child try
  take_locks
  if ( exec 9>>"${locks[0]}"; flock -n 9 ); then fail unlocked_early; fi
  drill_timeout 3 bash -c 'for fd; do [[ ! -e /proc/$$/fd/$fd ]] || exit 1; done' _ "${lock_fds[@]}"
  tmp=$fixture/private
  mkdir "$tmp"
  touch "$tmp"/{baseline,profile.json,modified,probe-password,private.json,curl.conf,body,metrics,part0,part1,part2}
  registering=1
  drill_exec_child bash -c 'trap "" TERM; : >"$1"; exec sleep 20' _ "$fixture/ready" &
  probe_pid=$!
  drill_stat "$probe_pid"
  probe_birth=$proc_birth
  drill_registered
  registering=1
  drill_exec_child sleep 20 &
  curl_pid=$!
  kill -TERM "$BASHPID"
  drill_stat "$curl_pid"
  curl_birth=$proc_birth
  for try in 1 2 3; do
    [[ ! -e $fixture/ready || -e /proc/$curl_pid/fd/${lock_fds[0]} ]] || break
    sleep 1
  done
  [[ -f $fixture/ready && $pending_exit == 143 ]] || fail deferred_signal
  for child in "$probe_pid" "$curl_pid"; do
    for fd in "${lock_fds[@]}"; do [[ ! -e /proc/$child/fd/$fd ]] || fail child_lock_fd; done
  done
  if drill_stop_child "$probe_pid" "$((probe_birth + 1))"; then fail wrong_birth; fi
  if drill_stop_child "$pid" "$birth"; then fail signalled_original; fi
  printf '%s %s\n' "$probe_pid" "$curl_pid" >"$fixture/children"
  drill_registered
  fail ignored_signal
}
start=$SECONDS
run_case 143 interrupted
(( SECONDS - start <= 12 )) || fail unbounded_cleanup
read -r probe curl <"$fixture/children"
[[ ! -d /proc/$probe && ! -d /proc/$curl && ! -e $fixture/private ]] || fail incomplete_cleanup
check_released
unsafe_cleanup() {
  take_locks
  probe_pid=$pid probe_birth=$birth
}
run_case 90 unsafe_cleanup
check_released

# Run a harmless interpreter with the same argv shape as the private probe.
# Kill only this fixture's parent and check that the orphan guard releases it.
orphan_case() {
  local action=$1 try
  take_locks
  tmp=$fixture/private
  mkdir "$tmp"
  cd "$fixture"
  parser=$(command -v bash)
  printf '%s\n' 'touch started' 'read -r -t 20 _ <>hold' >run
  if [[ $action == deadline ]]; then
    drill_clock
    group_seconds=25
    group_start=$((tick - 20)) # Only five seconds remain when the guard starts.
  fi
  drill_arm_guard || fail guard_start
  touch "$tmp"/{baseline,private.json,probe-password,curl.conf,part0,part1,part2}
  drill_exec_private &
  probe_pid=$!
  drill_stat "$probe_pid"
  probe_birth=$proc_birth
  for try in 1 2 3; do
    [[ ! -f started ]] || break
    sleep 1
  done
  [[ -f started ]] || fail private_start
  printf '%s %s\n' "$probe_pid" "$probe_birth" >children
  case $action in
    crash) kill -KILL "$BASHPID" ;;
    ordinary) drill_guard_ready || fail guard_missing ;;
    stopped|lost|deadline)
      if [[ $action == stopped ]]; then kill -STOP "$guard_pid"; fi
      if [[ $action == lost ]]; then kill -KILL "$guard_pid"; fi
      for try in {1..8}; do
        if [[ $action == deadline && ! -d $tmp ]]; then break; fi
        if [[ $action != deadline ]] && ! drill_guard_ready; then break; fi
        sleep 1
      done
      if [[ $action == deadline ]]; then
        [[ ! -e $tmp ]] || fail guard_deadline
        if drill_owned_child "$probe_pid" "$probe_birth" && [[ $proc_state != Z ]]; then fail deadline_child_alive; fi
      fi
      measure=""
      drill_require_time
      fail broken_guard_accepted ;;
  esac
}
mkfifo "$fixture/hold"
run_case 0 orphan_case ordinary
[[ ! -e $fixture/private ]] || fail normal_guard_cleanup
rm -f -- "$fixture/started"
run_case 137 orphan_case crash
read -r probe born <"$fixture/children"
for try in 1 2 3 4 5; do
  if [[ ! -e $fixture/private ]] && { ! drill_stat "$probe" || [[ $proc_state == Z || $proc_birth != "$born" ]]; }; then
    break
  fi
  sleep 1
done
[[ ! -e $fixture/private ]] || fail guard_files
if drill_stat "$probe" && [[ $proc_birth == "$born" && $proc_state != Z ]]; then fail orphaned_private; fi
drill_stat "$pid" && [[ $proc_birth == "$birth" && $proc_state != Z ]] || fail guard_original
check_released
for action in stopped lost deadline; do
  rm -f -- "$fixture/started"
  run_case 90 orphan_case "$action"
  grep -q 'private cleanup guard lost' "$fixture/err" || fail "unexpected $action error"
  [[ ! -e $fixture/private ]] || fail "$action guard files"
  check_released
done

# Simulate drift only after the last of the fifteen postflight answers.
finish_case() {
  local problem=$1 slot
  local -A before_slot
  measure=$2
  drill_limits "$measure"
  take_locks
  RUNTIME_JSON=$fixture/runtime
  printf '{}\n' >"$RUNTIME_JSON"
  baseline_sha=$(sha256sum <"$RUNTIME_JSON")
  incumbent=192.0.2.1 candidate=192.0.2.2
  for slot in auto auto1 auto2 auto3 auto4; do before_slot[$slot]=$slot; done
  : >"$fixture/answers"
  slot_ip() {
    printf x >>"$fixture/answers"
    printf '%s\n' "${1%%.*}"
  }
  last_answer() { [[ $(<"$fixture/answers") == xxxxxxxxxxxxxxx ]]; }
  pidof() {
    printf '%s' "$pid"
    if last_answer; then
      case $problem in
        extra_pid) printf ' 12345' ;;
        pid_error) return 1 ;;
      esac
    fi
  }
  test_listener_count() {
    if last_answer && [[ $problem == occupied ]]; then echo 1; else echo 0; fi
    if last_answer && [[ $problem == netstat_error ]]; then return 1; fi
  }
  drill_clock() {
    tick=1000 wall=$((midnight + 43200))
    if last_answer; then
      case $problem in
        replaced) birth=$((birth + 1)) ;;
        expired) ((tick+=group_seconds, wall+=group_seconds)) ;;
        changed) printf 'changed\n' >"$RUNTIME_JSON" ;;
      esac
    fi
  }
  drill_finish
  [[ ${#lock_fds[@]} == 0 ]] || fail locks_at_receipt
}
receipt='VM36_PROFILE_DRILL=PASS auto_A_record=192.0.2.1 candidate=192.0.2.2 parsed=3 malformed_rejected=1 staged_copy_restored=byte_exact test_listeners_after=0 live_pid_unchanged=1 production_candidate_samples=0'
run_case 0 finish_case ok --measure-isolated
[[ $(<"$fixture/out") == "$receipt" ]] || fail legacy_receipt
run_case 0 finish_case ok --measure-low-speed
[[ $(<"$fixture/out") == "$receipt timing=low_speed_v1" ]] || fail slow_receipt
run_case 0 finish_case ok --measure-video
[[ $(<"$fixture/out") == "$receipt timing=video_only_v1" ]] || fail video_receipt
run_case 0 finish_case ok --measure-video-ranges
[[ $(<"$fixture/out") == "$receipt timing=video_ranges_v1" ]] || fail video_ranges_receipt
for problem in extra_pid replaced pid_error occupied netstat_error expired changed; do
  run_case 1 finish_case "$problem" --measure-low-speed
  [[ $(<"$fixture/answers") == xxxxxxxxxxxxxxx ]] || fail "early rejection $problem"
  check_released
done
echo 'profile drill budget tests passed'
