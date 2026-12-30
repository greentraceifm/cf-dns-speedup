#!/usr/bin/env bash
set -Eeuo pipefail
exec </dev/null

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
SCRIPT="$ROOT_DIR/cf-dns-speedup.sh"
FIXTURES="$ROOT_DIR/tests/fixtures"
TMP_DIR="${TMPDIR:-/tmp}/cf-dns-speedup-tests.$$"

cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

fail() {
  echo "not ok - $*" >&2
  exit 1
}

pass() {
  echo "ok - $*"
}

mkdir -p "$TMP_DIR"

sh "$ROOT_DIR/tests/test_operational_hardening.sh"
bash "$ROOT_DIR/tests/test-stable-real-evidence.sh"
bash "$ROOT_DIR/tests/test-delete-records-lock.sh"

MAIN_LINE="$(grep -n '^main ' "$SCRIPT" | tail -n 1 | cut -d: -f1)"
[ -n "$MAIN_LINE" ] || fail "cannot find main entrypoint"
head -n "$((MAIN_LINE - 1))" "$SCRIPT" > "$TMP_DIR/lib.sh"

APP_DIR="$TMP_DIR" . "$TMP_DIR/lib.sh"
. "$ROOT_DIR/lib/champion-pool.sh"

# The proxy-stop policy must reject unattended stopping and allow only an
# explicit maintenance-window override.
PROXY_PLUGIN=1
CFST_ALLOW_PROXY_STOP=0
if (assert_proxy_stop_policy) >"$TMP_DIR/proxy-policy-blocked.log" 2>&1; then
  fail "proxy-stop policy did not fail closed"
fi
pass "proxy-stop policy fails closed by default"
CFST_ALLOW_PROXY_STOP=1
assert_proxy_stop_policy || fail "explicit maintenance-window override was rejected"
pass "proxy-stop policy requires explicit override"

APP_DIR="$TMP_DIR"
OBSERVATION_HISTORY_FILE="$TMP_DIR/observation-history.tsv"
STABILITY_RESULT_FILE="$TMP_DIR/result.stability.tsv"
EXPOSED_SLOT_GUARD_STATE_FILE="$TMP_DIR/exposed-slot-guard.tsv"
EMERGENCY_REFRESH_REPORT_FILE="$TMP_DIR/emergency-refresh.latest.tsv"
EMERGENCY_REFRESH_VALIDATE_FILE="$TMP_DIR/emergency-refresh.validate.tsv"
EMERGENCY_RESCUE_SCAN_REPORT_FILE="$TMP_DIR/emergency-rescue-scan.latest.tsv"
CANDIDATE_CULTIVATION_REPORT_FILE="$TMP_DIR/candidate-cultivation.latest.tsv"
STABLE_POOL_REPLENISH_REPORT_FILE="$TMP_DIR/stable-pool-replenish.latest.tsv"
PASSWALL_CANDIDATE_VALIDATE_REPORT_FILE="$TMP_DIR/passwall-candidate-validate.latest.tsv"
PASSWALL_NODE_HISTORY_FILE="$TMP_DIR/passwall-node-observation-history.tsv"
PASSWALL_NODE_TOPOLOGY_FILE="$TMP_DIR/passwall-node-topology.tsv"
PASSWALL_RUNTIME_JSON="$TMP_DIR/runtime-missing.json"
PASSWALL_RUNTIME_JSON_FALLBACK="$TMP_DIR/etc/passwall/acl/default/global.json"
PASSWALL_STABLE_REPAIR_REPORT_FILE="$TMP_DIR/passwall-stable-repair.latest.tsv"
PASSWALL_STABLE_REPAIR_STATE_FILE="$TMP_DIR/passwall-stable-repair.state.tsv"
PASSWALL_STABLE_REPAIR_DIAGNOSTICS_FILE="$TMP_DIR/passwall-stable-repair.real-diagnostics.latest.tsv"
CHAMPION_POOL_FILE="$TMP_DIR/champion-pool.tsv"
CHAMPION_LIFECYCLE_AUDIT_FILE="$TMP_DIR/champion-lifecycle-audit.tsv"
EXTERNAL_OBSERVATION_POOL_FILE="$TMP_DIR/external-observation-pool.tsv"

CFST_DUAL_POOL_MODE=1
CFST_STABLE_SLOT_MODE=1
CFST_PRIMARY_SAFE_MODE=1
CFST_STABLE_SLOT_COUNT=3
CFST_RESULT_COUNT=5
CFST_STABLE_SLOT_MIN_SPEED=8
CFST_PRIMARY_MIN_SPEED=8
CFST_STABLE_SLOT_FALLBACK_MIN_SPEED=6.5
CFST_PRIMARY_FALLBACK_MIN_SPEED=6.5
CFST_STABLE_SLOT_PREFER_REGEX='^104\.17\.'
CFST_PRIMARY_PREFER_REGEX='^104\.17\.'
CFST_STABLE_SLOT_AVOID_REGEX='^(104\.20\.|104\.26\.|172\.67\.)'
CFST_PRIMARY_AVOID_REGEX='^(104\.20\.|104\.26\.|172\.67\.)'
CFST_STABLE_SLOT_ALLOW_CHALLENGER=0
CFST_STABLE_SLOT_ALLOW_AVOID=0
CFST_PRIMARY_ALLOW_CHALLENGER=0
CFST_PRIMARY_QUORUM_MODE=1
CFST_PRIMARY_QUORUM_MIN_OBSERVATIONS=2
CFST_PRIMARY_QUORUM_RECENT_PASSES=2
CFST_PRIMARY_DEGRADE_PROTECTION=1
CFST_PRIMARY_DEGRADE_MIN_SPEED=2
CFST_PRIMARY_GUARD_ENFORCE=1
CFST_EXPOSED_SLOT_GUARD=1
CFST_EXPOSED_SLOT_MIN_SPEED=6.5
CFST_EXPOSED_SLOT_BLOCK_TTL_SECONDS=43200
CFST_EXTERNAL_PROMOTION_ROUNDS=3
CFST_EXTERNAL_PROMOTION_MIN_SPEED=6.5
CFST_EXTERNAL_OBSERVATION_MIN_OK_ROUNDS=2
CFST_EXTERNAL_OBSERVATION_EVICT_FAILS=3
CFST_PASSWALL_CANDIDATE_EXTERNAL_OBSERVATION=1
CFST_PASSWALL_CANDIDATE_EXTERNAL_LIMIT=5
CFST_PASSWALL_STABLE_REPAIR_REQUIRE_REAL_PASS=1
CFST_PASSWALL_REAL_PASS_RECENT_ROWS=200
CFST_PASSWALL_REAL_PASS_MAX_AGE_SECONDS=21600
CFST_GUARD_REPAIR_APPLY=0
CFST_GUARD_REPAIR_STABLE_MIRROR=1
CFST_OBSERVE_GUARD_REPAIR_REPORT=1
CFST_OBSERVE_GUARD_REPAIR_APPLY=0
CFST_OBSERVE_GUARD_REPAIR_MAX_UPDATES=2
CFST_EMERGENCY_REFRESH=1
CFST_EMERGENCY_REFRESH_APPLY=0
CFST_OBSERVE_EMERGENCY_REFRESH_APPLY=0
CFST_EMERGENCY_REFRESH_PRIMARY_MAX_MIN_SPEED=2
CFST_EMERGENCY_REFRESH_MIN_SPEED=6.5
CFST_EMERGENCY_REFRESH_CANDIDATES=5
CFST_EMERGENCY_REFRESH_ROUNDS=2
CFST_EMERGENCY_REFRESH_MIN_PASSED_SLOTS=3
CFST_EMERGENCY_REFRESH_MAX_UPDATES=5
CFST_EMERGENCY_RESCUE_SCAN=1
CFST_EMERGENCY_RESCUE_DOWNLOAD_COUNT=40
CFST_EMERGENCY_RESCUE_TOTAL_TIMEOUT=1500
CFST_EMERGENCY_RESCUE_STABILITY_COUNT=8
CFST_EMERGENCY_RESCUE_STABILITY_ROUNDS=2
CFST_OBSERVATION_RECENT_WINDOW=2
CFST_OBSERVATION_STALE_LOW_COUNT=2
CFST_OBSERVATION_STABLE_MAX_LOW_COUNT=0
CFST_CANDIDATE_CULTIVATION=1
CFST_CANDIDATE_CULTIVATION_LIMIT=2
CFST_CANDIDATE_CULTIVATION_MIN_SPEED=10
CFST_CANDIDATE_CULTIVATION_ROUNDS=1
CFST_STABLE_POOL_REPLENISH=1
CFST_STABLE_POOL_REPLENISH_LIMIT=3
CFST_STABLE_POOL_REPLENISH_ROUNDS=2
CFST_STABLE_POOL_REPLENISH_MIN_SPEED=6.5
CFST_STABILITY_TEST_COUNT=12
CFST_STABILITY_TEST_ROUNDS=2
CFST_DOWNLOAD_COUNT=100
CFST_DOWNLOAD_COUNT_STEP=0
CFST_DOWNLOAD_COUNT_MAX=100
CFST_TOTAL_TIMEOUT=3600
CFST_CHAMPION_POOL=1
CFST_CHAMPION_POOL_SIZE=10
CFST_DEGRADE_MIN_SPEED=2
CFST_CHAMPION_FAIL_MIN_SPEED=8
CFST_FAIL_EVICT_COUNT=3

cp "$FIXTURES/dual-pool-observation-history.tsv" "$OBSERVATION_HISTORY_FILE"
cp "$FIXTURES/dual-pool-stability-results.tsv" "$STABILITY_RESULT_FILE"

tail -n +2 "$STABILITY_RESULT_FILE" \
  | sort_stability_results \
  | apply_dual_pool_slots \
  | promote_primary_safe_candidate \
  | promote_stable_slots > "$TMP_DIR/selected.tsv"

FIRST_IP="$(awk -F '\t' 'NR == 1 {print $1}' "$TMP_DIR/selected.tsv")"
[ "$FIRST_IP" = "104.17.10.1" ] || fail "stable preferred IP should be first, got $FIRST_IP"

TOP3="$(awk -F '\t' 'NR <= 3 {print $1}' "$TMP_DIR/selected.tsv")"
SELECTED_COUNT="$(wc -l < "$TMP_DIR/selected.tsv" | tr -d ' ')"
[ "$SELECTED_COUNT" = "5" ] || fail "selector should preserve full result count, got $SELECTED_COUNT"
echo "$TOP3" | grep -q '^104\.26\.2\.86$' && fail "stale IP entered primary stable slots"
echo "$TOP3" | grep -q '^172\.67\.76\.149$' && fail "avoid-family challenger entered primary stable slots"
echo "$TOP3" | grep -q '^104\.17\.200\.1$' && fail "unobserved challenger entered primary stable slots"
echo "$TOP3" | grep -q '^104\.17\.201\.1$' && fail "single-observation IP entered primary stable slots"
pass "dual-pool keeps stale IP out of primary slots"

ORIGINAL_STABILITY_RESULT_FILE="$STABILITY_RESULT_FILE"
GUARDED_STABILITY_RESULT_FILE="$TMP_DIR/guarded-selected.tsv"
{
  printf 'ip\tlatency_ms\tcfst_speed_mbps\tmin_speed_mbps\tavg_speed_mbps\tok_rounds\tsource\n'
  cat "$TMP_DIR/selected.tsv"
} > "$GUARDED_STABILITY_RESULT_FILE"
STABILITY_RESULT_FILE="$GUARDED_STABILITY_RESULT_FILE"
VALIDATE_RESULT_FILE="$TMP_DIR/validate-current.latest.tsv"
awk -F '\t' '
  BEGIN {print "ip\tprevious_latency_ms\tprevious_speed_mbps\tmin_speed_mbps\tavg_speed_mbps\tok_rounds"}
  {
    min = NR <= 3 ? 8.00 : 0.25
    avg = NR <= 3 ? 8.50 : 0.40
    ok = 2
    printf "%s\t0\t0\t%.2f\t%.2f\t%d\n", $1, min, avg, ok
  }
' "$TMP_DIR/selected.tsv" > "$VALIDATE_RESULT_FILE"
DNS_SLOT4="$(best_ip_list | awk 'NR == 4 {print $1}')"
DNS_SLOT5="$(best_ip_list | awk 'NR == 5 {print $1}')"
[ "$DNS_SLOT4" = "104.17.10.1" ] || fail "exposed slot guard should mirror slot 4 to first stable IP, got $DNS_SLOT4"
[ "$DNS_SLOT5" = "104.17.10.2" ] || fail "exposed slot guard should mirror slot 5 to second stable IP, got $DNS_SLOT5"
print_exposed_slot_guard | awk -F '\t' 'NR > 1 && $5 == "mirrored" {mirrored++} END {exit mirrored >= 2 ? 0 : 1}' \
  || fail "exposed slot guard should report mirrored competitive slots"
refresh_exposed_slot_guard_state
awk -F '\t' '$3 == "172.67.76.149" && $5 == "blocked" {found=1} END {exit found ? 0 : 1}' "$EXPOSED_SLOT_GUARD_STATE_FILE" \
  || fail "exposed slot guard state did not remember degraded competitive IP"
cat > "$VALIDATE_RESULT_FILE" <<'EOF'
ip	previous_latency_ms	previous_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds
104.17.10.1	0	0	8.00	8.50	2
104.17.10.2	0	0	8.00	8.50	2
104.17.10.3	0	0	8.00	8.50	2
EOF
DNS_SLOT4_AFTER_REPAIR="$(best_ip_list | awk 'NR == 4 {print $1}')"
[ "$DNS_SLOT4_AFTER_REPAIR" = "104.17.10.1" ] || fail "exposed slot guard state should keep degraded IP mirrored after DNS repair, got $DNS_SLOT4_AFTER_REPAIR"
CF_RECORD_NAMES="auto.example.test auto1.example.test auto2.example.test auto3.example.test auto4.example.test"
CFST_GUARD_REPAIR_CURRENT_FILE="$TMP_DIR/current-dns.tsv"
cat > "$CFST_GUARD_REPAIR_CURRENT_FILE" <<'EOF'
name	ip
auto.example.test	104.17.10.1
auto1.example.test	104.17.10.2
auto2.example.test	104.17.10.3
auto3.example.test	172.67.76.149
auto4.example.test	104.26.2.86
EOF
guard_repair_plan_rows > "$TMP_DIR/guard-repair-plan.tsv"
awk -F '\t' '$1 == "auto3.example.test" && $2 == "172.67.76.149" && $3 == "104.17.10.1" && $4 == "update" {found=1} END {exit found ? 0 : 1}' "$TMP_DIR/guard-repair-plan.tsv" \
  || fail "guard-repair should plan auto3 update to mirrored stable slot"
awk -F '\t' '$1 == "auto4.example.test" && $2 == "104.26.2.86" && $3 == "104.17.10.2" && $4 == "update" {found=1} END {exit found ? 0 : 1}' "$TMP_DIR/guard-repair-plan.tsv" \
  || fail "guard-repair should plan auto4 update to mirrored stable slot"
cp "$TMP_DIR/guard-repair-plan.tsv" "$GUARD_REPAIR_REPORT_FILE"
[ "$(guard_repair_update_count)" = "2" ] || fail "guard-repair update count should be 2"
check_cloudflare_auth() {
  :
}
upsert_single_dns_record() {
  printf '%s\t%s\n' "$1" "$2" >> "$TMP_DIR/applied-dns.tsv"
}
apply_guard_repair_report_updates
awk -F '\t' '$1 == "auto3.example.test" && $2 == "104.17.10.1" {found=1} END {exit found ? 0 : 1}' "$TMP_DIR/applied-dns.tsv" \
  || fail "guard-repair auto apply should update auto3 to stable mirror"
awk -F '\t' '$1 == "auto4.example.test" && $2 == "104.17.10.2" {found=1} END {exit found ? 0 : 1}' "$TMP_DIR/applied-dns.tsv" \
  || fail "guard-repair auto apply should update auto4 to stable mirror"
awk -F '\t' '$1 == "auto.example.test" || $1 == "auto1.example.test" || $1 == "auto2.example.test" {bad=1} END {exit bad ? 1 : 0}' "$TMP_DIR/applied-dns.tsv" \
  || fail "guard-repair auto apply should not rewrite primary slots"

cat > "$VALIDATE_RESULT_FILE" <<'EOF'
ip	previous_latency_ms	previous_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds
104.26.10.1	0	0	16.00	16.50	2
104.26.10.2	0	0	16.00	16.50	2
172.67.10.3	0	0	16.00	16.50	2
104.20.10.4	0	0	0.10	0.20	2
172.67.10.5	0	0	0.10	0.20	2
EOF
cat > "$STABILITY_RESULT_FILE" <<'EOF'
ip	latency_ms	cfst_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds	source
104.26.10.1	0	16.00	16.00	16.50	2	champion
104.26.10.2	0	16.00	16.00	16.50	2	champion
172.67.10.3	0	16.00	16.00	16.50	2	champion
104.20.10.4	0	16.00	0.10	0.20	2	champion
172.67.10.5	0	16.00	0.10	0.20	2	champion
EOF
cat > "$CFST_GUARD_REPAIR_CURRENT_FILE" <<'EOF'
name	ip
auto.example.test	104.17.10.1
auto1.example.test	104.17.10.2
auto2.example.test	104.17.10.3
auto3.example.test	104.20.10.4
auto4.example.test	172.67.10.5
EOF
guard_repair_plan_rows > "$TMP_DIR/guard-repair-failed-run-plan.tsv"
awk -F '\t' '$1 == "auto.example.test" && $4 == "ok" {found=1} END {exit found ? 0 : 1}' "$TMP_DIR/guard-repair-failed-run-plan.tsv" \
  || fail "guard-repair should not rewrite stable primary slot after failed run"
awk -F '\t' '$1 == "auto3.example.test" && $2 == "104.20.10.4" && $3 == "104.17.10.1" && $4 == "update" {found=1} END {exit found ? 0 : 1}' "$TMP_DIR/guard-repair-failed-run-plan.tsv" \
  || fail "guard-repair should mirror degraded auto3 to current stable primary after failed run"
awk -F '\t' '$1 == "auto4.example.test" && $2 == "172.67.10.5" && $3 == "104.17.10.2" && $4 == "update" {found=1} END {exit found ? 0 : 1}' "$TMP_DIR/guard-repair-failed-run-plan.tsv" \
  || fail "guard-repair should mirror degraded auto4 to current stable primary after failed run"
STABILITY_RESULT_FILE="$ORIGINAL_STABILITY_RESULT_FILE"
pass "exposed slot guard mirrors degraded competitive slots"

cat > "$VALIDATE_RESULT_FILE" <<'EOF'
ip	previous_latency_ms	previous_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds
104.17.10.1	0	0	0.30	0.40	2
104.17.10.2	0	0	0.40	0.50	2
104.17.10.3	0	0	0.50	0.60	2
104.17.10.1	0	0	0.30	0.40	2
104.17.10.2	0	0	0.40	0.50	2
EOF
cat > "$STABILITY_RESULT_FILE" <<'EOF'
ip	latency_ms	cfst_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds	source
104.26.20.1	0	18.00	18.00	18.00	2	champion
104.26.20.2	0	17.00	17.00	17.00	2	champion
172.67.20.3	0	16.00	16.00	16.00	2	champion
104.20.20.4	0	15.00	15.00	15.00	2	champion
172.67.20.5	0	14.00	14.00	14.00	2	champion
EOF
download_speed_bps() {
  case "$2" in
    104.26.20.1) echo 18874368 ;;
    104.26.20.2) echo 17825792 ;;
    172.67.20.3) echo 16777216 ;;
    104.20.20.4) echo 1048576 ;;
    *) echo 0 ;;
  esac
}
CFST_URL="https://example.test/20mb.bin"
CFST_PORT=443
CFST_STABILITY_CONNECT_TIMEOUT=1
CFST_STABILITY_TIMEOUT=1
emergency_refresh_primary_degraded || fail "emergency refresh should trigger when all primary slots are degraded"
emergency_refresh_validate_candidates
[ "$(emergency_refresh_passed_count)" = "3" ] || fail "emergency refresh should find three freshly passing candidates"
emergency_refresh_plan_rows > "$TMP_DIR/emergency-refresh-plan.tsv"
awk -F '\t' '$1 == "auto.example.test" && $3 == "104.26.20.1" && $4 == "update" {found=1} END {exit found ? 0 : 1}' "$TMP_DIR/emergency-refresh-plan.tsv" \
  || fail "emergency refresh should promote freshly validated candidate to auto"
awk -F '\t' '$1 == "auto3.example.test" && $3 == "104.26.20.1" && $4 == "update" {found=1} END {exit found ? 0 : 1}' "$TMP_DIR/emergency-refresh-plan.tsv" \
  || fail "emergency refresh should mirror exposed slots to refreshed primary winners"
cp "$TMP_DIR/emergency-refresh-plan.tsv" "$EMERGENCY_REFRESH_REPORT_FILE"
[ "$(emergency_refresh_update_count)" = "5" ] || fail "emergency refresh should plan bounded five-slot replacement"
awk -F '\t' 'BEGIN {OFS="\t"} NR == 1 {print; next} {if (NR == 2) $4="2.10"; print}' "$VALIDATE_RESULT_FILE" > "$TMP_DIR/validate-current.not-all-bad.tsv"
mv "$TMP_DIR/validate-current.not-all-bad.tsv" "$VALIDATE_RESULT_FILE"
if emergency_refresh_primary_degraded; then
  fail "emergency refresh should not trigger while any primary slot is above trigger"
fi
cp "$FIXTURES/dual-pool-stability-results.tsv" "$ORIGINAL_STABILITY_RESULT_FILE"
STABILITY_RESULT_FILE="$ORIGINAL_STABILITY_RESULT_FILE"
pass "emergency refresh only promotes freshly validated candidates during full primary degradation"

cat > "$VALIDATE_RESULT_FILE" <<'EOF'
ip	previous_latency_ms	previous_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds
104.17.10.1	0	0	0.30	0.40	2
104.17.10.2	0	0	0.40	0.50	2
104.17.10.3	0	0	0.50	0.60	2
EOF
cat > "$EMERGENCY_REFRESH_VALIDATE_FILE" <<'EOF'
ip	latency_ms	cfst_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds	source
104.26.30.1	0	18.00	0.10	0.20	2	champion
EOF
ORIGINAL_RESULT_FILE="$RESULT_FILE"
ORIGINAL_STABILITY_FILE="$STABILITY_RESULT_FILE"
run_speedtest() {
  printf 'IP 地址,已发送,已接收,丢包率,平均延迟,下载速度 (MB/s)\n' > "$RESULT_FILE"
  cat > "$STABILITY_RESULT_FILE" <<'EOF'
ip	latency_ms	cfst_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds	source
104.26.30.1	0	20.00	9.00	9.20	2	new
104.26.30.2	0	19.00	8.50	8.80	2	new
172.67.30.3	0	18.00	8.20	8.30	2	new
104.20.30.4	0	17.00	1.00	1.20	2	new
EOF
}
emergency_rescue_scan || fail "emergency rescue scan should produce a report"
[ "$RESULT_FILE" = "$ORIGINAL_RESULT_FILE" ] || fail "emergency rescue scan should restore RESULT_FILE"
[ "$STABILITY_RESULT_FILE" = "$ORIGINAL_STABILITY_FILE" ] || fail "emergency rescue scan should restore STABILITY_RESULT_FILE"
[ "$(emergency_refresh_passed_count)" = "3" ] || fail "emergency rescue scan should provide three passing candidates"
emergency_refresh_plan_rows > "$TMP_DIR/emergency-refresh-rescue-plan.tsv"
awk -F '\t' '$1 == "auto.example.test" && $3 == "104.26.30.1" && $4 == "update" {found=1} END {exit found ? 0 : 1}' "$TMP_DIR/emergency-refresh-rescue-plan.tsv" \
  || fail "emergency rescue scan should feed emergency DNS plan"
pass "emergency rescue scan finds fresh replacements without polluting production result files"

GUARD_STATUS="$(print_primary_slot_guard | awk -F '\t' '$2 == "104.26.2.86" {print $6}')"
[ "$GUARD_STATUS" = "degraded" ] || fail "primary-slot guard should report degraded IP, got ${GUARD_STATUS:-missing}"
pass "primary-slot guard reports degraded primary slots"

BAD_STABILITY_RESULT_FILE="$TMP_DIR/bad-primary.tsv"
cat > "$BAD_STABILITY_RESULT_FILE" <<'EOF'
ip	latency_ms	cfst_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds	source
104.26.2.86	80	55.00	0.23	0.30	0	champion
104.17.10.1	85	9.50	9.40	9.60	2	observation
104.17.10.2	90	9.00	8.90	9.20	2	observation
EOF
ORIGINAL_STABILITY_RESULT_FILE="$STABILITY_RESULT_FILE"
STABILITY_RESULT_FILE="$BAD_STABILITY_RESULT_FILE"
if ( assert_primary_slot_guard >/dev/null 2>&1 ); then
  fail "primary guard should block degraded primary candidate"
fi
STABILITY_RESULT_FILE="$ORIGINAL_STABILITY_RESULT_FILE"
pass "primary-slot guard blocks unsafe DNS update"

SHORT_STABILITY_RESULT_FILE="$TMP_DIR/short-primary.tsv"
cat > "$SHORT_STABILITY_RESULT_FILE" <<'EOF'
ip	latency_ms	cfst_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds	source
104.17.10.1	85	9.50	9.40	9.60	2	observation
104.17.10.2	90	9.00	8.90	9.20	2	observation
EOF
STABILITY_RESULT_FILE="$SHORT_STABILITY_RESULT_FILE"
MISSING_STATUS="$(print_primary_slot_guard | awk -F '\t' '$2 == "missing" {print $6; exit}')"
[ "$MISSING_STATUS" = "missing" ] || fail "primary guard should report missing primary slot, got ${MISSING_STATUS:-missing-report-absent}"
if ( assert_primary_slot_guard >/dev/null 2>&1 ); then
  fail "primary guard should block missing primary slot"
fi
STABILITY_RESULT_FILE="$ORIGINAL_STABILITY_RESULT_FILE"
pass "primary-slot guard blocks missing primary slots"

VALIDATE_RESULT_FILE="$TMP_DIR/validate-current.cultivation.tsv"
cat > "$VALIDATE_RESULT_FILE" <<'EOF'
ip	previous_latency_ms	previous_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds
104.17.10.1	0	0	8.00	8.50	2
EOF
STABILITY_RESULT_FILE="$TMP_DIR/cultivation-stability.tsv"
cat > "$STABILITY_RESULT_FILE" <<'EOF'
ip	latency_ms	cfst_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds	source
104.17.10.1	0	14.00	14.00	14.00	2	current_dns
104.26.40.1	0	16.00	16.00	16.00	2	new
172.67.40.2	0	15.00	15.00	15.00	2	new
104.20.40.3	0	9.00	9.00	9.00	2	new
EOF
download_speed_bps() {
  case "$2" in
    104.26.40.1) echo 15728640 ;;
    172.67.40.2) echo 14680064 ;;
    *) echo 0 ;;
  esac
}
CFST_URL="https://example.test/20mb.bin"
CFST_PORT=443
cultivation_validate_candidates
awk -F '\t' '$1 == "104.26.40.1" && $4 == "15.00" && $6 == "1" {found=1} END {exit found ? 0 : 1}' "$CANDIDATE_CULTIVATION_REPORT_FILE" \
  || fail "candidate cultivation should validate top challenger"
awk -F '\t' '$1 == "104.17.10.1" {found=1} END {exit found ? 1 : 0}' "$CANDIDATE_CULTIVATION_REPORT_FILE" \
  || fail "candidate cultivation should skip already validated current DNS IP"
pass "candidate cultivation validates high-throughput challengers without duplicating current DNS"

# Replay this historical fixture at its observation time with the production age limit.
fixture_epoch=$(date -d '2026-07-05 15:05:01' +%s)
date() { if [[ $* == '+%s' ]]; then echo "$fixture_epoch"; else command date "$@"; fi; }
CFST_PASSWALL_REAL_PATH_ID=vm36-production
CFST_PASSWALL_REAL_PROFILE_SHA256=$(printf '%064d' 1)
# Build attributed fixtures only from explicitly selected simulated transfers.
# Ordinary observer rows keep the twelve fields produced in production.
fixture_real_history() {
  awk -F '\t' -v OFS='\t' -v section="$1" -v path="$CFST_PASSWALL_REAL_PATH_ID" -v profile="$CFST_PASSWALL_REAL_PROFILE_SHA256" '
    NR == 1 {print $0,"path_mode","peer_source","peer_ip","connection_id","peer_connection_id","path_id","config_fingerprint","expected_bytes","curl_exit","expires_epoch","task_id"; next}
    $2 == section {
      stamp=$1; gsub(/[-:]/," ",stamp); expiry=mktime(stamp " -1")+21600
      $4=$12
      conn=$12 "-" NR
      print $0,"production_passwall","outbound_connection",$12,conn,conn,path,profile,"20971520","0",sprintf("%.0f",expiry),"task-" conn
      next
    }
    {print}
  '
}
fixture_real_history testNode > "$PASSWALL_NODE_HISTORY_FILE" <<'EOF'
observed_at	section	remarks	address	port	bytes	total_s	speed_bps	speed_MBps	http	status	resolved_ip
2026-07-05 09:05:00	sectionA	auto3	auto3.example.test	443	5242880	3.0	1700000	1.62	200	degraded	104.17.10.1
2026-07-05 09:10:00	testNode	auto4	auto4.example.test	443	20971520	2.4	8738133	8.33	200	ok	104.17.10.2
2026-07-05 09:15:00	testNode	auto4	auto4.example.test	443	20971520	2.5	8388608	8.00	200	ok	104.17.10.3
2026-07-05 09:20:00	testNode	auto4	auto4.example.test	443	20971520	2.6	8065969	7.69	200	ok	104.17.10.4
2026-07-05 15:05:00	sectionA	auto3	auto3.example.test	443	5242880	2.8	1800000	1.72	200	degraded	104.17.10.1
EOF
cat > "$CHAMPION_POOL_FILE" <<'EOF'
ip	best_min_speed	best_avg_speed	recent_min_speed	fail_count	first_seen	last_seen	source	health_status	stable_score	recent_low_count	pool_type	lifecycle_state	lifecycle_reason	observation_count	consecutive_passes	consecutive_lows	promotion_ready
104.17.10.1	9.00	9.20	8.80	0	2026-07-01 00:00:00	2026-07-05 00:00:00	observation	stable	30.00	0	stable	stable	ok	10	5	0	1
104.17.10.2	9.80	9.90	9.70	0	2026-07-01 00:00:00	2026-07-05 00:00:00	observation	stable	35.00	0	stable	stable	ok	10	5	0	1
104.17.10.3	9.50	9.60	9.40	0	2026-07-01 00:00:00	2026-07-05 00:00:00	observation	stable	34.00	0	stable	stable	ok	10	5	0	1
104.17.10.4	9.20	9.30	9.10	0	2026-07-01 00:00:00	2026-07-05 00:00:00	observation	stable	20.00	0	stable	stable	ok	10	5	0	1
104.26.40.1	16.00	16.00	16.00	0	2026-07-05 00:00:00	2026-07-05 00:00:00	new	challenger	-8.00	0	competitive	challenger	no_observation	0	0	0	0
EOF
CF_RECORD_NAMES="auto.example.test auto1.example.test auto2.example.test auto3.example.test auto4.example.test"
sed -i 's/2026-07-05 00:00:00/2026-07-05 09:10:00/g' "$CHAMPION_POOL_FILE"
CFST_GUARD_REPAIR_CURRENT_FILE="$TMP_DIR/passwall-stable-current.tsv"
cat > "$CFST_GUARD_REPAIR_CURRENT_FILE" <<'EOF'
name	ip
auto.example.test	104.17.90.1
auto1.example.test	104.17.90.2
auto2.example.test	104.17.90.3
auto3.example.test	104.17.10.1
auto4.example.test	104.17.90.4
EOF
passwall_current_tcp_node() { echo sectionA; }
passwall_current_address() { echo auto3.example.test; }
CFST_PASSWALL_STABLE_REPAIR_MIN_STABLE=3
CFST_PASSWALL_STABLE_REPAIR_DEGRADED_COUNT=2
passwall_stable_repair_plan_rows > "$PASSWALL_STABLE_REPAIR_REPORT_FILE"
awk -F '\t' '$1 == "auto3.example.test" && $2 == "104.17.10.1" && $3 == "104.17.10.2" && $4 == "update" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_STABLE_REPAIR_REPORT_FILE" \
  || fail "passwall stable repair should plan one-slot stable DNS replacement after consecutive degradation"
pass "passwall stable repair plans bounded replacement from stable pool"

(
  fixture_epoch=$(command date -d '2026-12-11 09:06:00' +%s)
  history_source=$PASSWALL_NODE_HISTORY_FILE pool_source=$CHAMPION_POOL_FILE
  PASSWALL_NODE_HISTORY_FILE="$TMP_DIR/degradation-trigger.tsv"
  CHAMPION_POOL_FILE="$TMP_DIR/degradation-champions.tsv"
  awk -F '\t' -v OFS='\t' 'NR > 1 {$7="2026-12-11 09:05:00"} {print}' "$pool_source" > "$CHAMPION_POOL_FILE"
  awk -F '\t' -v OFS='\t' -v expiry="$((fixture_epoch+21600-60))" 'NR == 1 {print} $2 == "testNode" {$1="2026-12-11 09:05:00"; $22=expiry; print}' "$history_source" > "$TMP_DIR/fresh-alternatives.tsv"
  check_trigger_plan() {
    local expected=$1 stamp report
    shift
    cp "$TMP_DIR/fresh-alternatives.tsv" "$PASSWALL_NODE_HISTORY_FILE"
    for stamp in "$@"; do
      printf '%s\tsectionA\tauto3\tauto3.example.test\t443\t5242880\t3.0\t1700000\t1.62\t200\tdegraded\t104.17.10.1\n' "$stamp" >> "$PASSWALL_NODE_HISTORY_FILE"
    done
    report=$(passwall_stable_repair_plan_rows)
    awk -F '\t' -v action="$expected" 'NR == 2 && $4 == action {ok=1} END {exit !ok}' <<<"$report" || fail "trigger [$*] expected $expected, got $report"
  }
  check_trigger_plan skip_not_degraded '2026-07-05 09:05:00' '2026-07-05 15:05:00'
  [[ $(passwall_node_degraded_count) == 2 ]] || fail 'historical degradation reporting changed'
  check_trigger_plan update '2026-12-10 21:05:07' '2026-12-11 09:05:43'
  check_trigger_plan skip_not_degraded '2026-12-10 15:05:00' '2026-12-11 09:05:00'
  check_trigger_plan skip_not_degraded '2026-12-11 08:59:00' '2026-12-11 09:05:00'
  check_trigger_plan skip_not_degraded '2026-12-11 09:05:00' '2026-12-11 09:05:43'
  check_trigger_plan skip_not_degraded '2026-12-10 15:05:00' '2026-12-10 21:05:00'
  check_trigger_plan skip_not_degraded '2026-12-10 21:05:00' '2026-12-11 09:06:01'
  check_trigger_plan skip_not_degraded '2026-12-10 21:05:00' 'bad-time' '2026-12-11 09:05:00'
  fixture_epoch=$(command date -d '2026-12-11 21:06:00' +%s)
  check_trigger_plan skip_not_degraded '2026-12-11 09:05:00' '2026-12-11 21:05:00'
)
pass "stable repair requires a fresh degradation streak across adjacent observation windows, including overnight"

cat >> "$CHAMPION_POOL_FILE" <<'EOF'
104.17.10.5	10.00	10.10	9.90	0	2026-07-01 00:00:00	2026-07-05 09:10:00	observation	stable	40.00	0	stable	stable	ok	10	5	0	1
EOF
stable_repair_candidate_rows > "$TMP_DIR/stable-repair-candidates.real-gate.tsv"
awk -F '\t' '$1 == "104.17.10.5" {bad=1} $1 == "104.17.10.2" {good=1} END {exit (!bad && good) ? 0 : 1}' "$TMP_DIR/stable-repair-candidates.real-gate.tsv" \
  || fail "passwall stable repair should require a real-path pass before using a stable candidate"
pass "passwall stable repair requires real-path qualification"

sed -i 's/^auto1.example.test\t.*/auto1.example.test\t104.17.10.5/' "$CFST_GUARD_REPAIR_CURRENT_FILE"
printf '%s\tsectionA\toccupied-candidate\t104.17.10.5\t443\t20971520\t2.0\t10485760\t10.00\t200\tok\t104.17.10.5\tproduction_passwall\toutbound_connection\t104.17.10.5\tocc\tocc\t%s\t%s\t20971520\t0\t%s\ttask-occ\n' \
  "$(date -d "@$((fixture_epoch - 1800))" '+%F %T')" "$CFST_PASSWALL_REAL_PATH_ID" "$CFST_PASSWALL_REAL_PROFILE_SHA256" "$((fixture_epoch+19800))" >> "$PASSWALL_NODE_HISTORY_FILE"
stable_repair_candidate_rows auto3.example.test "$CFST_GUARD_REPAIR_CURRENT_FILE" > "$TMP_DIR/stable-repair-candidates.occupied.tsv"
awk -F '\t' '$1 == "104.17.10.5" {bad=1} END {exit bad ? 1 : 0}' "$TMP_DIR/stable-repair-candidates.occupied.tsv" \
  || fail "passwall stable repair should exclude IPs already used by another DNS slot"
gate_counts="$(passwall_stable_repair_gate_summary auto3.example.test "$CFST_GUARD_REPAIR_CURRENT_FILE")"
[[ "$gate_counts" == *"occupied_other_slots=1"* ]] \
  || fail "stable repair diagnostics should report occupied-slot exclusions: $gate_counts"
pass "passwall stable repair excludes candidates already occupying other DNS slots"
(
  PASSWALL_STABLE_REPAIR_DIAGNOSTICS_FILE="$TMP_DIR/audit-must-not-publish.tsv"
  passwall_stable_repair_evaluate audit auto3.example.test "$CFST_GUARD_REPAIR_CURRENT_FILE" > "$TMP_DIR/audit.tsv"
  readiness=';real_header_legacy=0;real_header_verified_format=1;real_path_id_valid=1;real_profile_format_valid=1'
  [[ $(head -n 1 "$TMP_DIR/audit.tsv") == "$gate_counts$readiness" ]] && grep -q '^resolved_ip' "$TMP_DIR/audit.tsv" &&
    [[ ! -e $PASSWALL_STABLE_REPAIR_DIAGNOSTICS_FILE ]] || fail 'pool audit must report the live gates without publishing history'
)
sed -i 's/^auto1.example.test\t.*/auto1.example.test\t104.17.90.2/' "$CFST_GUARD_REPAIR_CURRENT_FILE"
(
  # Use private snapshots so each refusal exercises the normal planner independently.
  slots_source=$CFST_GUARD_REPAIR_CURRENT_FILE
  CFST_GUARD_REPAIR_CURRENT_FILE="$TMP_DIR/slot-case.tsv"
  CHAMPION_POOL_FILE="$TMP_DIR/pool-case.tsv"
  PASSWALL_NODE_HISTORY_FILE="$TMP_DIR/history-case.tsv"
  cp "$TMP_DIR/passwall-node-observation-history.tsv" "$PASSWALL_NODE_HISTORY_FILE"
  cp "$slots_source" "$CFST_GUARD_REPAIR_CURRENT_FILE"
  target=auto3.example.test
  assert_gate() {
    local report
    report=$(passwall_stable_repair_plan_rows)
    awk -F '\t' -v action="$1" -v evidence="$2" 'NF == 5 && $4 == action && index($5,evidence) {ok=1} END {exit !ok}' <<<"$report" || fail "$report"
  }
  for count in 0 1 2 3; do
    head -n "$((count+2))" "$TMP_DIR/champion-pool.tsv" > "$CHAMPION_POOL_FILE"
    if (( count < 3 )); then assert_gate blocked_insufficient_stable_pool "stable_candidates=$count min_required=3"; else assert_gate update passwall_degraded_use_stable_pool; fi
  done
  # Keep the third eligible champion behind the freshness gate, even with a fresh real pass.
  for stamp in '2026-07-05 09:05:00' '2026-07-05 15:06:00' '2026-02-30 10:00:00' ''; do
    awk -F '\t' -v OFS='\t' -v stamp="$stamp" 'NR <= 5 {if (NR == 5) $7=stamp; print}' "$TMP_DIR/champion-pool.tsv" > "$CHAMPION_POOL_FILE"
    assert_gate blocked_insufficient_stable_pool 'champion_time_rejected=1;'
  done
  head -n 4 "$TMP_DIR/champion-pool.tsv" > "$CHAMPION_POOL_FILE"
  tail -n 1 "$CHAMPION_POOL_FILE" > "$TMP_DIR/repeat-row"
  cat "$TMP_DIR/repeat-row" >> "$CHAMPION_POOL_FILE"
  assert_gate blocked_insufficient_stable_pool 'stable_candidates=2 min_required=3'
  awk -F '\t' -v OFS='\t' '{$18=0; print}' "$TMP_DIR/repeat-row" >> "$CHAMPION_POOL_FILE"
  assert_gate blocked_insufficient_stable_pool 'stable_candidates=1 min_required=3'
  cp "$TMP_DIR/champion-pool.tsv" "$CHAMPION_POOL_FILE"
  # Move the target to a qualified IP which is otherwise a valid spare.
  sed 's/^auto3.example.test\t.*/auto3.example.test\t104.17.10.2/' "$slots_source" > "$CFST_GUARD_REPAIR_CURRENT_FILE"
  assert_gate update passwall_degraded_use_stable_pool
  counts=$(passwall_stable_repair_gate_summary "$target" "$CFST_GUARD_REPAIR_CURRENT_FILE")
  [[ ";$counts;" == *';current_ip=1;'* && ";$counts;" == *';final=3;'* ]] || fail "$counts"
  for bad in missing unavailable 300.1.2.3 104.017.10.1; do
    sed "s/^auto1.example.test.*/auto1.example.test\t$bad/" "$slots_source" > "$CFST_GUARD_REPAIR_CURRENT_FILE"
    assert_gate blocked_unknown_occupancy 'occupancy_known=0;'
  done
  head -n -1 "$slots_source" > "$CFST_GUARD_REPAIR_CURRENT_FILE"
  assert_gate blocked_unknown_occupancy 'occupancy_known=0;'
  cp "$slots_source" "$CFST_GUARD_REPAIR_CURRENT_FILE"
  tail -1 "$slots_source" >> "$CFST_GUARD_REPAIR_CURRENT_FILE"
  assert_gate blocked_unknown_occupancy 'occupancy_known=0;'
  if command -v jq >/dev/null; then
    (
      unset CFST_GUARD_REPAIR_CURRENT_FILE
      CF_RECORD_NAMES=$target CF_ZONE_ID=fixture
      cf_api() { [[ $1 == GET ]] || return 1; printf '%s\n' "$reply"; }
      record='{"name":"auto3.example.test","type":"A","content":"104.17.10.1"}'
      reply="{\"success\":true,\"result\":[$record]}"
      [[ $(passwall_stable_repair_current_rows) == "$target"$'\t104.17.10.1' ]] || fail 'single A record not recognized'
      for reply in "{\"success\":true,\"result\":[$record,$record]}" "{\"success\":true,\"result\":[$record],\"result_info\":{\"total_count\":2}}" '{"success":false}' '{}'; do
        assert_gate blocked_unknown_occupancy 'occupancy_known=0;'
      done
    )
  else
    echo 'skip - real jq DNS response fixtures (jq unavailable)'
  fi
  cp "$slots_source" "$CFST_GUARD_REPAIR_CURRENT_FILE"
  : > "$PASSWALL_NODE_HISTORY_FILE"
  counts=$(passwall_stable_repair_gate_summary "$target" "$CFST_GUARD_REPAIR_CURRENT_FILE")
  [[ ";$counts;" == *';real_no_history=1;'* && ";$counts;" == *';real_qualified=0;'* && ";$counts;" == *';final=0;'* ]] || fail "$counts"
  [[ $(tr ';' '\n' <<<"$counts" | grep -c '^real_qualified=') == 1 ]] || fail "repeated metric: $counts"
  head -n 2 "$TMP_DIR/passwall-node-observation-history.tsv" > "$PASSWALL_NODE_HISTORY_FILE"
  fixture_epoch=$(command date -d '2026-07-05 09:06:00' +%s)
  tail -n 1 "$PASSWALL_NODE_HISTORY_FILE" > "$TMP_DIR/repeat-sample"
  cat "$TMP_DIR/repeat-sample" >> "$PASSWALL_NODE_HISTORY_FILE"
  assert_gate skip_not_degraded 'consecutive_degraded=1'
)
pass "stable gate counts distinct free spares, checks champion age and slot completeness, and refreshes diagnostics"
mv "$CHAMPION_POOL_FILE" "$TMP_DIR/champion-pool.before-missing-test.tsv"
gate_counts="$(passwall_stable_repair_gate_summary auto3.example.test "$CFST_GUARD_REPAIR_CURRENT_FILE")"
[[ "$gate_counts" == *"pool_rows=0"* ]] \
  || fail "stable repair diagnostics should explain a missing champion pool: $gate_counts"
mv "$TMP_DIR/champion-pool.before-missing-test.tsv" "$CHAMPION_POOL_FILE"
pass "passwall stable repair diagnostics handle a missing champion pool"

recent_pass="$(date -d "@$((fixture_epoch - 1800))" '+%F %T')"
older_pass="$(date -d "@$((fixture_epoch - 7200))" '+%F %T')"
stale_pass="$(date -d "@$((fixture_epoch - 172800))" '+%F %T')"
future_pass="$(date -d "@$((fixture_epoch + 3600))" '+%F %T')"
cp "$PASSWALL_NODE_HISTORY_FILE" "$TMP_DIR/passwall-node-history.before-freshness.tsv"
fixture_real_history sectionA > "$PASSWALL_NODE_HISTORY_FILE" <<EOF
observed_at	section	remarks	address	port	bytes	total_s	speed_bps	speed_MBps	http	status	resolved_ip
$recent_pass	sectionA	recent	auto.example.test	443	20971520	2.0	10485760	10.00	200	ok	104.17.10.20
$older_pass	sectionA	older	auto.example.test	443	20971520	2.0	10485760	10.00	200	degraded	104.17.10.20
$stale_pass	sectionA	stale	auto.example.test	443	20971520	2.0	10485760	10.00	200	ok	104.17.10.21
$future_pass	sectionA	future	auto.example.test	443	20971520	2.0	10485760	10.00	200	ok	104.17.10.22
2026-02-30 12:00:00	sectionA	invalid	auto.example.test	443	20971520	2.0	10485760	10.00	200	ok	104.17.10.23
$recent_pass	sectionA	http-fail	auto.example.test	443	20971520	2.0	10485760	10.00	500	ok	104.17.10.24
$recent_pass	sectionA	status-fail	auto.example.test	443	20971520	2.0	10485760	10.00	200	degraded	104.17.10.25
$recent_pass	sectionA	speed-fail	auto.example.test	443	20971520	20.0	1048576	1.00	200	ok	104.17.10.26
$recent_pass	sectionA	failed-tie	auto.example.test	443	20971520	2.0	10485760	10.00	500	ok	104.17.10.27
$recent_pass	sectionA	passed-tie	auto.example.test	443	20971520	2.0	10485760	10.00	200	ok	104.17.10.27
EOF
CFST_PASSWALL_REAL_PASS_MAX_AGE_SECONDS=3600
passwall_real_pass_diagnostics > "$PASSWALL_STABLE_REPAIR_DIAGNOSTICS_FILE"
awk -F '\t' '$1 == "104.17.10.20" && $8 == "qualified" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_STABLE_REPAIR_DIAGNOSTICS_FILE" \
  || fail "real-path diagnostics should choose the newest valid timestamp, not the last file row"
awk -F '\t' '$1 == "104.17.10.21" && $8 == "stale_timestamp" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_STABLE_REPAIR_DIAGNOSTICS_FILE" \
  || fail "real-path diagnostics should reject stale observations"
awk -F '\t' '$1 == "104.17.10.22" && $8 == "future_timestamp" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_STABLE_REPAIR_DIAGNOSTICS_FILE" \
  || fail "real-path diagnostics should reject future observations"
awk -F '\t' '$1 == "104.17.10.23" && $8 == "invalid_timestamp" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_STABLE_REPAIR_DIAGNOSTICS_FILE" \
  || fail "real-path diagnostics should reject invalid timestamps"
awk -F '\t' '$1 == "104.17.10.24" && $8 == "http_not_200" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_STABLE_REPAIR_DIAGNOSTICS_FILE" \
  || fail "real-path diagnostics should explain HTTP failures"
awk -F '\t' '$1 == "104.17.10.25" && $8 == "status_not_ok" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_STABLE_REPAIR_DIAGNOSTICS_FILE" \
  || fail "real-path diagnostics should explain status failures"
awk -F '\t' '$1 == "104.17.10.26" && $8 == "speed_below_min" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_STABLE_REPAIR_DIAGNOSTICS_FILE" \
  || fail "real-path diagnostics should explain speed failures"
qualified_count="$(passwall_real_qualified_ips | wc -l | tr -d ' ')"
awk -F '\t' '$1 == "104.17.10.27" && $8 == "conflicting_observation" {ok=1} END {exit !ok}' "$PASSWALL_STABLE_REPAIR_DIAGNOSTICS_FILE" || fail 'conflicting samples must not qualify by file order'
[ "$qualified_count" = "1" ] || fail "real-path qualification should expose only one fresh qualified IP, got $qualified_count"
pass "real-path freshness and gate diagnostics reject stale, future, malformed, and failed samples"
CFST_PASSWALL_REAL_PASS_MAX_AGE_SECONDS=21600
cp "$TMP_DIR/passwall-node-history.before-freshness.tsv" "$PASSWALL_NODE_HISTORY_FILE"

cat > "$PASSWALL_STABLE_REPAIR_STATE_FILE" <<EOF
applied_at_epoch	applied_at	name	old_ip	new_ip
$(date +%s)	2026-07-08 14:33:41	auto3.example.test	104.17.10.1	104.17.10.2
EOF
passwall_stable_repair_plan_rows > "$PASSWALL_STABLE_REPAIR_REPORT_FILE"
awk -F '\t' '$1 == "auto3.example.test" && $2 == "104.17.10.2" && $3 == "104.17.10.2" && $4 == "skip_cooldown" && $5 ~ /old_ip=104.17.10.1/ {found=1} END {exit found ? 0 : 1}' "$PASSWALL_STABLE_REPAIR_REPORT_FILE" \
  || fail "passwall stable repair should not flap during cooldown"
stable_repair_candidate_rows > "$TMP_DIR/stable-repair-candidates.cooldown.tsv"
awk -F '\t' '$1 == "104.17.10.1" || $1 == "104.17.10.2" {bad=1} $1 == "104.17.10.3" {good=1} END {exit (!bad && good) ? 0 : 1}' "$TMP_DIR/stable-repair-candidates.cooldown.tsv" \
  || fail "passwall stable repair should quarantine recently replaced IPs"
rm -f "$PASSWALL_STABLE_REPAIR_STATE_FILE"
pass "passwall stable repair cooldown prevents immediate flapping"

fixture_real_history testNode > "$PASSWALL_NODE_HISTORY_FILE" <<'EOF'
observed_at	section	remarks	address	port	bytes	total_s	speed_bps	speed_MBps	http	status	resolved_ip
2026-07-05 09:06:00	testNode	auto4	auto4.example.test	443	20971520	2.4	8738133	8.33	200	ok	104.17.10.2
2026-07-05 09:05:00	sectionA	auto2	auto2.example.test	443	5242880	3.0	1700000	1.62	200	degraded	104.17.10.3
EOF
stable_repair_candidate_rows > "$TMP_DIR/stable-repair-candidates.low-ip.tsv"
awk -F '\t' '$1 == "104.17.10.3" {bad=1} $1 == "104.17.10.2" {good=1} END {exit (!bad && good) ? 0 : 1}' "$TMP_DIR/stable-repair-candidates.low-ip.tsv" \
  || fail "passwall stable repair should avoid recently low-throughput resolved IPs"
pass "passwall stable repair avoids recent low-throughput resolved IPs"

cat > "$PASSWALL_NODE_HISTORY_FILE" <<'EOF'
observed_at	section	remarks	address	port	bytes	total_s	speed_bps	speed_MBps	http	status
2026-07-05 09:05:00	sectionA	auto3	auto3.example.test	443	5242880	3.0	1700000	1.62	200	degraded
2026-07-05 15:05:00	sectionA	auto3	auto3.example.test	443	5242880	0.7	10500000	10.00	200	ok
2026-07-05 21:05:00	sectionA	auto3	auto3.example.test	443	5242880	3.2	1600000	1.53	200	degraded
2026-07-06 09:05:00	sectionA	auto3	auto3.example.test	443	5242880	3.1	1650000	1.57	200	degraded
EOF
CFST_PASSWALL_DEGRADED_WARN_COUNT=2
passwall_node_degraded_count_result="$(passwall_node_degraded_count)"
[ "$passwall_node_degraded_count_result" = "2" ] || fail "passwall node degraded count should track latest consecutive lows, got $passwall_node_degraded_count_result"
(date() { command date -d '2026-07-06 09:05:01' +%s; }; print_passwall_node_degradation) > "$TMP_DIR/passwall-node-degradation.tsv"
awk -F '\t' 'NR==2 && $5==1 && $7=="watch" {ok=1} END{exit !ok}' "$TMP_DIR/passwall-node-degradation.tsv" ||
  fail "yesterday's lows must not inflate current degradation"
printf '2026-07-06 09:10:00\tsectionA\tauto3\tauto3.example.test\t443\t5242880\t3.1\t1650000\t1.57\t200\tdegraded\n' >> "$PASSWALL_NODE_HISTORY_FILE"
(date() { command date -d '2026-07-06 09:10:01' +%s; }; print_passwall_node_degradation) > "$TMP_DIR/passwall-node-degradation.tsv"
awk -F '\t' 'NR == 2 && $1 == "sectionA" && $3 == "1.57" && $5 == "2" && $7 == "needs_maintenance" {found=1} END {exit found ? 0 : 1}' "$TMP_DIR/passwall-node-degradation.tsv" \
  || fail "passwall node degradation report should flag maintenance after repeated lows"
pass "passwall node degradation reports consecutive low-throughput observations"

cat > "$PASSWALL_NODE_HISTORY_FILE" <<'EOF'
observed_at	section	remarks	address	port	bytes	total_s	speed_bps	speed_MBps	http	status
2026-07-05 09:05:00	sectionA	auto3	auto3.example.test	443	5242880	3.0	1700000	1.62	200	degraded
2026-07-05 15:05:00	sectionA	auto3	auto3.example.test	443	5242880	0.7	10500000	10.00	200	ok
EOF
passwall_stable_repair_plan_rows > "$PASSWALL_STABLE_REPAIR_REPORT_FILE"
awk -F '\t' '$4 == "skip_not_degraded" && $5 ~ /current_section=sectionA/ && $5 ~ /consecutive_degraded=0/ {found=1} END {exit found ? 0 : 1}' "$PASSWALL_STABLE_REPAIR_REPORT_FILE" \
  || fail "passwall stable repair should explain skip_not_degraded with current section and degraded count"
pass "passwall stable repair explains why it does not act"
unset -f date

CFST_DNS_HEALTH_RETRIES=2
CFST_DNS_HEALTH_RETRY_SLEEP=0
dns_lookup_attempts_file="$TMP_DIR/dns-lookup-attempts"
echo 0 > "$dns_lookup_attempts_file"
nslookup() {
  attempts="$(cat "$dns_lookup_attempts_file")"
  attempts=$((attempts + 1))
  echo "$attempts" > "$dns_lookup_attempts_file"
  if [ "$1" = "auto.example.test" ] && [ "$attempts" -eq 1 ]; then
    return 0
  fi
  cat <<'EOF'
Server:		127.0.0.1
Address:	127.0.0.1:53

Non-authoritative answer:
Name:	auto.example.test
Address: 104.17.10.1
EOF
}
router_dns_ip="$(router_dns_lookup_with_retries auto.example.test)"
[ "$router_dns_ip" = "104.17.10.1" ] || fail "router DNS lookup should parse BusyBox nslookup answer after retry, got ${router_dns_ip:-empty}"
[ "$(cat "$dns_lookup_attempts_file")" = "2" ] || fail "router DNS lookup should retry once after empty answer, attempts=$(cat "$dns_lookup_attempts_file")"
CF_RECORD_NAMES="auto.example.test"
print_dns_health > "$TMP_DIR/dns-health.tsv"
grep -q '^auto.example.test router_dns 104.17.10.1$' "$TMP_DIR/dns-health.tsv" \
  || fail "DNS health should report parsed router DNS IP"
pass "DNS health retries and parses router nslookup output"
CF_RECORD_NAMES="auto.example.test auto1.example.test auto2.example.test auto3.example.test auto4.example.test"
fixture_epoch=$(date -d '2026-07-07 11:00:01' +%s)
date() { if [[ $* == '+%s' ]]; then echo "$fixture_epoch"; else command date "$@"; fi; }

cp "$OBSERVATION_HISTORY_FILE" "$TMP_DIR/observation-history.before-champion-refresh.tsv"
cat > "$OBSERVATION_HISTORY_FILE" <<'EOF'
observed_at	ip	previous_latency_ms	previous_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds
2026-06-07 10:30:00	104.17.10.6	0	0	8.20	8.50	1
2026-06-07 20:30:00	104.17.10.6	0	0	8.40	8.60	1
2026-07-07 08:30:00	104.17.10.5	0	0	7.20	7.50	1
2026-07-07 10:30:00	104.17.10.5	0	0	7.40	7.70	1
EOF
cat > "$CHAMPION_POOL_FILE" <<'EOF'
ip	best_min_speed	best_avg_speed	recent_min_speed	fail_count	first_seen	last_seen	source	health_status	stable_score	recent_low_count	pool_type	lifecycle_state	lifecycle_reason	observation_count	consecutive_passes	consecutive_lows	promotion_ready
104.17.10.1	9.00	9.20	8.80	0	2026-07-01 00:00:00	2026-07-05 00:00:00	champion	stable	30.00	0	stable	stable	ok	10	5	0	1
EOF
cat > "$STABILITY_RESULT_FILE" <<'EOF'
ip	latency_ms	cfst_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds	source
104.17.10.1	0	9.00	8.80	9.20	2	champion
EOF
update_champion_pool >/dev/null
awk -F '\t' '$1 == "104.17.10.5" && $8 == "observation" && $9 == "stable" && $15 == "2" && $16 == "2" && $18 == "1" {found=1} END {exit found ? 0 : 1}' "$CHAMPION_POOL_FILE" \
  || fail "champion refresh should admit stable observation-only IPs"
awk -F '\t' '$1 == "104.17.10.6" {found=1} END {exit found ? 1 : 0}' "$CHAMPION_POOL_FILE" \
  || fail "champion refresh should not admit old observation-only IPs"
stable_repair_candidate_rows > "$TMP_DIR/stable-repair-candidates.tsv"
awk -F '\t' '$1 == "104.17.10.5" {found=1} END {exit found ? 1 : 0}' "$TMP_DIR/stable-repair-candidates.tsv" \
  || fail "stable repair candidates should exclude direct-only promoted IPs before real-path validation"
fixture_real_history testNode > "$PASSWALL_NODE_HISTORY_FILE" <<'EOF'
observed_at	section	remarks	address	port	bytes	total_s	speed_bps	speed_MBps	http	status	resolved_ip
2026-07-07 11:00:00	testNode	auto4	auto4.example.test	443	20971520	2.7	7767230	7.41	200	ok	104.17.10.5
EOF
stable_repair_candidate_rows > "$TMP_DIR/stable-repair-candidates.tsv"
awk -F '\t' '$1 == "104.17.10.5" && ($3 + 0) >= 7.40 {found=1} END {exit found ? 0 : 1}' "$TMP_DIR/stable-repair-candidates.tsv" \
  || fail "stable repair candidates should include promoted IPs after real-path validation"
awk -F '\t' '$1 == "104.17.10.6" {found=1} END {exit found ? 1 : 0}' "$TMP_DIR/stable-repair-candidates.tsv" \
  || fail "stable repair candidates should exclude old observation-only IPs"
grep -q 'champion-refresh)' "$SCRIPT" || fail "champion-refresh command is missing"
mv "$TMP_DIR/observation-history.before-champion-refresh.tsv" "$OBSERVATION_HISTORY_FILE"
pass "champion refresh separates direct stability from real-path repair qualification"
unset -f date

cat > "$OBSERVATION_HISTORY_FILE" <<'EOF'
observed_at	ip	previous_latency_ms	previous_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds
2026-07-07 08:30:00	104.17.10.8	0	0	5.00	5.20	0
EOF
cat > "$CHAMPION_POOL_FILE" <<'EOF'
ip	best_min_speed	best_avg_speed	recent_min_speed	fail_count	first_seen	last_seen	source	health_status	stable_score	recent_low_count	pool_type	lifecycle_state	lifecycle_reason	observation_count	consecutive_passes	consecutive_lows	promotion_ready
104.17.10.8	8.00	8.20	5.00	2	2026-07-07 08:30:00	2026-07-07 08:30:00	observation	watch	12.00	1	stable	watch	needs_retest	1	0	1	0
EOF
cat > "$STABILITY_RESULT_FILE" <<'EOF'
ip	latency_ms	cfst_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds	source
EOF
download_speed_bps() {
  case "$2" in
    104.17.10.8) echo 7340032 ;;
    *) echo 0 ;;
  esac
}
CFST_STABLE_POOL_REPLENISH_LIMIT=1
CFST_STABLE_POOL_REPLENISH_ROUNDS=2
stable_pool_replenish_impl > "$TMP_DIR/stable-pool-replenish.out"
awk -F '\t' '$2 == "104.17.10.8" && $7 == "pass" {pass_count++} END {exit pass_count == 2 ? 0 : 1}' "$STABLE_POOL_REPLENISH_REPORT_FILE" \
  || fail "stable pool replenish should record two passing rounds"
awk -F '\t' '$2 == "104.17.10.8" && ($5 + 0) >= 7.00 && ($7 + 0) == 1 {pass_count++} END {exit pass_count == 2 ? 0 : 1}' "$OBSERVATION_HISTORY_FILE" \
  || fail "stable pool replenish should append each passing round to observation history"
awk -F '\t' '$1 == "104.17.10.8" && $5 == "0" && $9 == "stable" && $16 >= 2 && $18 == "1" {found=1} END {exit found ? 0 : 1}' "$CHAMPION_POOL_FILE" \
  || fail "stable pool replenish should promote retested watch candidate"
grep -q 'stable-pool-replenish)' "$SCRIPT" || fail "stable-pool-replenish command is missing"
pass "stable pool replenish promotes freshly retested watch candidates"

cp "$FIXTURES/dual-pool-observation-history.tsv" "$OBSERVATION_HISTORY_FILE"
STABILITY_RESULT_FILE="$ORIGINAL_STABILITY_RESULT_FILE"
cp "$FIXTURES/lifecycle-champion-pool.tsv" "$CHAMPION_POOL_FILE"
update_champion_pool >/dev/null

HEADER_FIELDS="$(awk -F '\t' 'NR == 1 {print NF}' "$CHAMPION_POOL_FILE")"
DATA_FIELDS="$(awk -F '\t' 'NR == 2 {print NF}' "$CHAMPION_POOL_FILE")"
[ "$HEADER_FIELDS" = "$DATA_FIELDS" ] || fail "champion-pool header/data field mismatch: $HEADER_FIELDS/$DATA_FIELDS"

awk -F '\t' '$1 == "104.17.10.1" && $13 == "stable" && $18 == "1" {found=1} END {exit found ? 0 : 1}' "$CHAMPION_POOL_FILE" \
  || fail "stable IP did not retain lifecycle state and promotion_ready"
awk -F '\t' '$1 == "104.17.10.4" && $9 == "stable" && $13 == "stable" && $18 == "1" {found=1} END {exit found ? 0 : 1}' "$CHAMPION_POOL_FILE" \
  || fail "fallback-quorum stable IP was not promotion_ready"
grep -q '^print_champion_summary()' "$SCRIPT" || fail "champion summary function is missing"
grep -q 'guard-repair-dry-run' "$SCRIPT" || fail "observe-current guard-repair dry-run report is missing"
grep -q 'if \[ "$PUSH_MODE" = "domain" \]; then' "$SCRIPT" || fail "primary guard should only gate DNS update mode"
pass "champion lifecycle fields are generated consistently"

PASSWALL_NODE_REPORT_FILE="$TMP_DIR/passwall-node-benchmark.tsv"
PASSWALL_NODE_TOPOLOGY_FILE="$TMP_DIR/passwall-node-topology.tsv"
PASSWALL_BACKUP_DIR="$TMP_DIR/backups"
PASSWALL_CONFIG_FILE="$TMP_DIR/passwall.config"
CFST_PASSWALL_NODE_SECTIONS="slowNode fastNode"
CFST_PASSWALL_NODE_APPLY=1
CFST_PASSWALL_NODE_RESTART_WAIT=0
rm -f "$PASSWALL_NODE_HISTORY_FILE"
current_passwall_node="slowNode"
current_acl_node="slowNode"
printf 'config passwall\n' > "$PASSWALL_CONFIG_FILE"
passwall_current_tcp_node() { echo "$current_passwall_node"; }
passwall_current_acl_node() { echo "$current_acl_node"; }
uci() {
  case "$1 $2" in
    "-q get")
      case "$3" in
        passwall.@global\[0\].tcp_node) echo "$current_passwall_node" ;;
        passwall.@acl_rule\[1\].tcp_node) echo "$current_acl_node" ;;
        passwall.@acl_rule\[1\].enabled) echo 1 ;;
        passwall.@acl_rule\[1\].sources) echo 192.168.1.110 ;;
        passwall.slowNode.remarks) echo slow ;;
        passwall.fastNode.remarks) echo fast ;;
        passwall.slowNode.address) echo auto.example.test ;;
        passwall.fastNode.address) echo auto3.example.test ;;
        passwall.slowNode.port|passwall.fastNode.port) echo 443 ;;
        *) return 1 ;;
      esac
      ;;
    set\ passwall.@global\[0\].tcp_node=slowNode) current_passwall_node="slowNode" ;;
    set\ passwall.@global\[0\].tcp_node=fastNode) current_passwall_node="fastNode" ;;
    set\ passwall.@acl_rule\[1\].tcp_node=slowNode) current_acl_node="slowNode" ;;
    set\ passwall.@acl_rule\[1\].tcp_node=fastNode) current_acl_node="fastNode" ;;
    commit\ passwall) ;;
    *) return 1 ;;
  esac
}
nslookup() {
  case "$1" in
    auto.example.test) printf 'Name: %s\nAddress 1: 104.17.10.1\n' "$1" ;;
    auto3.example.test) printf 'Name: %s\nAddress 1: 104.17.10.3\n' "$1" ;;
    *) return 1 ;;
  esac
}
current_passwall_node="slowNode"
current_acl_node="fastNode"
passwall_node_topology_command > "$TMP_DIR/passwall-node-topology.out"
awk -F '\t' '$1 == "global" && $2 == "slowNode" && $7 == "scoped_override" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_NODE_TOPOLOGY_FILE" \
  || fail "passwall node topology should treat source-bound ACL mismatch as scoped override"
awk -F '\t' '$1 == "acl1" && $2 == "fastNode" && $6 == "192.168.1.110" && $7 == "scoped_override" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_NODE_TOPOLOGY_FILE" \
  || fail "passwall node topology should report ACL source binding"
pass "passwall node topology distinguishes scoped ACL override from global drift"
mkdir -p "$(dirname "$PASSWALL_RUNTIME_JSON_FALLBACK")"
printf '{"outbounds":[{"protocol":"vmess","tag":"proxy","settings":{"address":"104.17.10.9"}}]}\n' \
  >"$PASSWALL_RUNTIME_JSON_FALLBACK"
mkdir -p "$TMP_DIR/runtime-bin"
cat >"$TMP_DIR/runtime-bin/jq" <<'EOF'
#!/usr/bin/env sh
case "$*" in
  *'.tag // empty'*) printf 'runtime-only\n' ;;
  *'.settings.address'*) printf '104.17.10.9\n' ;;
  *) exit 1 ;;
esac
EOF
chmod +x "$TMP_DIR/runtime-bin/jq"
PATH="$TMP_DIR/runtime-bin:$PATH"
current_passwall_node=""
current_acl_node=""
passwall_node_topology_command > "$TMP_DIR/passwall-runtime-fallback.out"
awk -F '\t' '$1 == "global" && $2 == "runtime" && $4 == "104.17.10.9" && $7 == "runtime_fallback" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_NODE_TOPOLOGY_FILE" \
  || fail "passwall topology did not fall back to the active runtime JSON"
pass "passwall node topology reports runtime JSON fallback"
PASSWALL_NODE_REPORT_FILE="$TMP_DIR/passwall-runtime-node-check.tsv"
passwall_measure_current_node() {
  [ "$1" = "runtime_fallback" ] || fail "runtime fallback check used unexpected node section: $1"
  printf '20971520\t2.500000\t8388608\t8.00\t200\n'
}
passwall_restart_for_node_benchmark() { fail "read-only passwall-node-check attempted to restart PassWall"; }
passwall_node_check_command > "$TMP_DIR/passwall-runtime-node-check.out"
awk -F '\t' '$1 == "runtime_fallback" && $3 == "104.17.10.9" && $4 == "unknown" && $8 == "8.00" && $9 == "200" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_NODE_REPORT_FILE" \
  || fail "passwall node check did not report throughput against the active runtime address"
grep -q '^status=ok$' "$TMP_DIR/passwall-runtime-node-check.out" \
  || fail "passwall node check should evaluate runtime fallback throughput"
grep -q '^topology_status=runtime_fallback$' "$TMP_DIR/passwall-runtime-node-check.out" \
  || fail "passwall node check should retain runtime fallback topology status"
[ -s "$PASSWALL_NODE_TOPOLOGY_FILE" ] \
  || fail "passwall node check should still write the topology report"
[ -z "$current_passwall_node" ] || fail "read-only passwall-node-check changed the UCI global node"
pass "passwall node check observes active runtime fallback without changing PassWall"

cat >"$TMP_DIR/runtime-bin/jq" <<'EOF'
#!/usr/bin/env sh
case "$*" in
  *'.tag // empty'*) printf 'fastNode\n' ;;
  *'.settings.address'*) printf 'auto3.example.test\n' ;;
  *) exit 1 ;;
esac
EOF
printf '{"outbounds":[{"protocol":"vmess","tag":"fastNode","settings":{"address":"auto3.example.test"}}]}\n' \
  >"$PASSWALL_RUNTIME_JSON_FALLBACK"
current_passwall_node=""
current_acl_node="slowNode"
CFST_PASSWALL_NODE_APPLY=0
acquire_lock() { :; }
passwall_measure_current_node() {
  [ "$1" = "fastNode" ] || fail "runtime-mapped benchmark used unexpected node section: $1"
  printf '20971520\t2.500000\t8388608\t8.00\t200\n'
}
passwall_node_benchmark_command > "$TMP_DIR/passwall-runtime-mapped-benchmark.out"
awk -F '\t' '$1 == "fastNode" && $3 == "auto3.example.test" && $8 == "8.00" && $9 == "200" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_NODE_REPORT_FILE" \
  || fail "passwall benchmark did not use the uniquely mapped runtime node"
grep -q '^source=runtime_mapped$' "$TMP_DIR/passwall-runtime-mapped-benchmark.out" \
  || fail "passwall benchmark did not identify its runtime mapping"
[ -z "$current_passwall_node" ] || fail "read-only runtime-mapped benchmark changed the UCI global node"
pass "passwall benchmark maps an active runtime tag to a configured node without changing PassWall"
cat >"$TMP_DIR/runtime-bin/jq" <<'EOF'
#!/usr/bin/env sh
case "$*" in
  *'.tag // empty'*) printf 'runtime-only\n' ;;
  *'.settings.address'*) printf 'auto3.example.test\n' ;;
  *) exit 1 ;;
esac
EOF
[ "$(passwall_runtime_node_section)" = "fastNode" ] \
  || fail "unique runtime address should map to its configured node"
pass "passwall benchmark maps a unique runtime endpoint when its tag differs"
CFST_PASSWALL_NODE_APPLY=1
if (passwall_node_benchmark_command >"$TMP_DIR/passwall-runtime-apply-blocked.out" 2>&1); then
  fail "applying benchmark should be blocked when the original UCI selection is empty"
fi
grep -q 'refusing an applying benchmark' "$TMP_DIR/passwall-runtime-apply-blocked.out" \
  || fail "applying benchmark refusal did not explain the restore safety condition"
[ -z "$current_passwall_node" ] || fail "blocked applying benchmark changed the UCI global node"
pass "passwall benchmark refuses configuration changes when the original selection cannot be restored"
CFST_PASSWALL_NODE_APPLY=1

cat >"$TMP_DIR/runtime-bin/jq" <<'EOF'
#!/usr/bin/env sh
case "$*" in
  *'.tag // empty'*) printf 'unknown-runtime-tag\n' ;;
  *'.settings.address'*) printf 'shared.example.test\n' ;;
  *) exit 1 ;;
esac
EOF
current_passwall_node=""
uci() {
  case "$1 $2" in
    "-q get")
      case "$3" in
        passwall.@global\[0\].tcp_node) echo "$current_passwall_node" ;;
        passwall.@acl_rule\[1\].tcp_node) echo "$current_acl_node" ;;
        passwall.slowNode.address|passwall.fastNode.address) echo shared.example.test ;;
        passwall.slowNode.remarks) echo slow ;;
        passwall.fastNode.remarks) echo fast ;;
        passwall.slowNode.port|passwall.fastNode.port) echo 443 ;;
        *) return 1 ;;
      esac
      ;;
    *) return 1 ;;
  esac
}
[ -z "$(passwall_runtime_node_section)" ] || fail "ambiguous runtime address was mapped to a node"
if (passwall_node_benchmark_command >"$TMP_DIR/passwall-runtime-ambiguous-benchmark.out" 2>&1); then
  fail "ambiguous runtime node should fail closed"
fi
grep -q 'cannot be mapped uniquely' "$TMP_DIR/passwall-runtime-ambiguous-benchmark.out" \
  || fail "ambiguous runtime benchmark error did not explain the safe failure"
pass "passwall benchmark fails closed when runtime mapping is ambiguous"

cat >"$TMP_DIR/runtime-bin/jq" <<'EOF'
#!/usr/bin/env sh
case "$*" in
  *'.tag // empty'*) printf 'runtime-only\n' ;;
  *'.settings.address'*) printf '104.17.10.9\n' ;;
  *) exit 1 ;;
esac
EOF
uci() {
  case "$1 $2" in
    "-q get")
      case "$3" in
        passwall.@global\[0\].tcp_node) echo "$current_passwall_node" ;;
        passwall.@acl_rule\[1\].tcp_node) echo "$current_acl_node" ;;
        passwall.@acl_rule\[1\].enabled) echo 1 ;;
        passwall.@acl_rule\[1\].sources) echo 192.168.1.110 ;;
        passwall.slowNode.remarks) echo slow ;;
        passwall.fastNode.remarks) echo fast ;;
        passwall.slowNode.address) echo auto.example.test ;;
        passwall.fastNode.address) echo auto3.example.test ;;
        passwall.slowNode.port|passwall.fastNode.port) echo 443 ;;
        *) return 1 ;;
      esac
      ;;
    set\ passwall.@global\[0\].tcp_node=slowNode) current_passwall_node="slowNode" ;;
    set\ passwall.@global\[0\].tcp_node=fastNode) current_passwall_node="fastNode" ;;
    set\ passwall.@acl_rule\[1\].tcp_node=slowNode) current_acl_node="slowNode" ;;
    set\ passwall.@acl_rule\[1\].tcp_node=fastNode) current_acl_node="fastNode" ;;
    commit\ passwall) ;;
    *) return 1 ;;
  esac
}
current_passwall_node=""
passwall_current_tcp_node() { echo "$current_passwall_node"; }
passwall_current_address() {
  if [ -n "$current_passwall_node" ]; then echo auto3.example.test; else passwall_runtime_address; fi
}
cat > "$PASSWALL_NODE_HISTORY_FILE" <<'EOF'
observed_at	section	remarks	address	port	bytes	total_s	speed_bps	speed_MBps	http	status	resolved_ip
2026-07-05 09:05:00	legacyNode	legacy	104.17.10.9	443	5242880	3.0	1700000	1.62	200	degraded	104.17.10.9
2026-07-05 15:05:00	legacyNode	legacy	104.17.10.9	443	5242880	3.2	1600000	1.53	200	degraded	104.17.10.9
2026-07-05 15:10:00	otherNode	other	other.example.test	443	5242880	3.0	1700000	1.62	200	degraded	104.17.10.8
EOF
CFST_PASSWALL_DEGRADED_WARN_COUNT=2
passwall_node_degraded_count_result="$(passwall_node_degraded_count)"
[ "$passwall_node_degraded_count_result" = "2" ] || fail "runtime fallback degradation count should use the active runtime address"
(date() { command date -d '2026-07-05 15:05:00' +%s; }; print_passwall_node_degradation) > "$TMP_DIR/passwall-runtime-degradation.tsv"
awk -F '\t' 'NR == 2 && $1 == "runtime_fallback" && $2 == "104.17.10.9" && $3 == "1.53" && $5 == "2" && $7 == "needs_maintenance" {found=1} END {exit found ? 0 : 1}' "$TMP_DIR/passwall-runtime-degradation.tsv" \
  || fail "runtime fallback degradation report should flag repeated low throughput"
passwall_stable_repair_degraded_count_result="$(date() { command date -d '2026-07-05 15:06:00' +%s; }; passwall_stable_repair_degraded_count)"
[ "$passwall_stable_repair_degraded_count_result" = "2" ] || fail "stable repair should count only the active runtime fallback history"
pass "runtime fallback degradation history is isolated and actionable"
(
  date() { command date -d "$clock" +%s; }
  clock='2026-12-30 17:00:00'
  print_passwall_node_degradation | awk -F '\t' 'NR==2 && $3=="n/a" && $5==0 && $7=="stale_history" && $8=="2026-07-05 15:05:00" {ok=1} END{exit !ok}' ||
    fail "old runtime history must be dated, not actionable"
  clock='2026-07-05 15:04:59'
  print_passwall_node_degradation | grep -q 'invalid_history' || fail "future history accepted"
  clock='2026-12-30 17:00:00'
  PASSWALL_NODE_HISTORY_FILE=/dev/null
  print_passwall_node_degradation | grep -q 'no_history' || fail "no samples treated as healthy"
  APP_DIR="$TMP_DIR/health"
  mkdir "$APP_DIR"
  print_sync_health | grep -qx 'sidecar_receipt=missing' || fail "missing sync receipt"
  receipt="$APP_DIR/sidecar-auto-sync.latest.tsv"
  history="$APP_DIR/sidecar-auto-sync-history.tsv"
  printf 'observed_at\tstatus\tcandidate_ip\trecord_name\tprevious_ip\tdetail\n2026-12-30 04:36:23\talready_present\t\t\t\tprivate;task_id=20261230T043500-123\n' > "$receipt"
  print_sync_health | grep -qx 'sidecar_receipt=missing' || fail "missing sync history"
  cp "$receipt" "$history"
  summary=$(print_sync_health)
  [[ $summary == *sidecar_receipt=current* && $summary == *sidecar_status=already_present* && $summary != *private* ]] ||
    fail "current sync receipt and redaction"
  clock='2026-12-31 04:35:00'
  print_sync_health | grep -qx 'sidecar_receipt=stale' || fail "previous sync presented as current"
  clock='2026-12-30 17:00:00'
  printf '2026-12-30 05:01:00\tfailed\t\t\t\tprivate;task_id=20261230T050000-234\n' >> "$history"
  print_sync_health | grep -qx 'sidecar_receipt=failed' || fail "stale success masks failed retry"
  sed 's/already_present/updated/' "$receipt" > "$history"
  print_sync_health | grep -qx 'sidecar_receipt=invalid' || fail "mismatched history"
  cp "$receipt" "$history"
  printf 'extra\n' >> "$receipt"
  print_sync_health | grep -qx 'sidecar_receipt=invalid' || fail "ambiguous sync receipt"
)
pass "daily sync and observation freshness are independent"
current_passwall_node="slowNode"
current_acl_node="slowNode"
passwall_restart_for_node_benchmark() { :; }
acquire_lock() { :; }
release_lock() { :; }

CFST_EXTERNAL_CANDIDATES=1
CFST_EXTERNAL_OBSERVATION_POOL=1
CFST_ISP_PROFILE=cf
printf '104.17.30.0/24\n' > "$APP_DIR/external-candidates.runtime.txt"
cat > "$STABILITY_RESULT_FILE" <<'EOF'
ip	latency_ms	cfst_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds	source
104.17.30.1	100.00	9.00	8.50	8.70	2	new
104.17.31.1	100.00	9.00	8.50	8.70	2	outside-cidr
EOF
rm -f "$EXTERNAL_OBSERVATION_POOL_FILE"
update_external_observation_pool
update_external_observation_pool
update_external_observation_pool
awk -F '\t' '$1 == "104.17.30.1" && $5 == "3" && $6 == "0" && $7 == "3" && $12 == "eligible_manual_review" {found=1} END {exit found ? 0 : 1}' "$EXTERNAL_OBSERVATION_POOL_FILE" \
  || fail "external observation should count a two-round successful run as one promotion pass"
if awk -F '\t' '$1 == "104.17.31.1" {found=1} END {exit found ? 0 : 1}' "$EXTERNAL_OBSERVATION_POOL_FILE"; then
  fail "external observation should exclude IPs outside configured CIDR ranges"
fi
pass "external observation separates per-run rounds from cross-run promotion"

CFST_PASSWALL_CANDIDATE_APPLY=0
CFST_PASSWALL_CANDIDATE_LIMIT=1
CFST_PASSWALL_CANDIDATE_RAW_LIMIT=2
CFST_PASSWALL_CANDIDATE_SOURCE_MIN_SPEED=6.5
CFST_PASSWALL_CANDIDATE_TEST_NAME="auto4.example.test"
CFST_PASSWALL_CANDIDATE_TEST_SECTION="testNode"
rm -f "$PASSWALL_NODE_HISTORY_FILE"
passwall_candidate_validate_command > "$TMP_DIR/passwall-candidate-validate-external.out"
awk -F '\t' '$2 == "104.17.30.1" && $3 ~ /^external_observation:/ && $8 == "planned" && $9 == "dry_run" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_CANDIDATE_VALIDATE_REPORT_FILE" \
  || fail "eligible external observations should feed the real PassWall validation queue"
pass "eligible external observations feed only the PassWall validation queue"
rm -f "$EXTERNAL_OBSERVATION_POOL_FILE" "$APP_DIR/external-candidates.runtime.txt"
CFST_EXTERNAL_CANDIDATES=0

passwall_measure_current_node() {
  case "$1" in
    slowNode) printf '20971520\t5.000000\t4194304\t4.00\t200\n' ;;
    fastNode) printf '20971520\t2.500000\t8388608\t8.00\t200\n' ;;
    *) printf '0\t0\t0\t0.00\t000\n' ;;
  esac
}
passwall_node_benchmark_command > "$TMP_DIR/passwall-node.out"
[ "$current_passwall_node" = "fastNode" ] || fail "passwall node benchmark should select fastest node"
[ "$current_acl_node" = "slowNode" ] || fail "passwall node benchmark should preserve source-bound ACL by default"
grep -q '^selected=fastNode$' "$TMP_DIR/passwall-node.out" || fail "passwall node benchmark should report selected node"
awk -F '\t' '$1 == "fastNode" && $8 == "8.00" && $9 == "200" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_NODE_REPORT_FILE" \
  || fail "passwall node benchmark should write parseable throughput report"
awk -F '\t' '$2 == "slowNode" && $9 == "4.00" && $11 == "degraded" && $12 == "104.17.10.1" {slow=1} $2 == "fastNode" && $9 == "8.00" && $11 == "ok" && $12 == "104.17.10.3" {fast=1} END {exit (slow && fast) ? 0 : 1}' "$PASSWALL_NODE_HISTORY_FILE" \
  || fail "passwall node benchmark should append resolved IP throughput history"
pass "passwall node benchmark selects the fastest end-to-end proxy node"

cat > "$STABILITY_RESULT_FILE" <<'EOF'
ip	latency_ms	cfst_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds	source
104.17.20.1	120.00	11.00	11.00	11.20	2	new
104.17.20.2	121.00	10.00	10.00	10.30	2	new
EOF
cat > "$VALIDATE_RESULT_FILE" <<'EOF'
ip	latency_ms	cfst_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds
EOF
cat > "$CHAMPION_POOL_FILE" <<'EOF'
ip	best_min_speed	best_avg_speed	recent_min_speed	fail_count	first_seen	last_seen	source	health_status	stable_score	recent_low_count	pool_type	lifecycle_state	lifecycle_reason	observation_count	consecutive_passes	consecutive_lows	promotion_ready
EOF
rm -f "$PASSWALL_NODE_HISTORY_FILE" "$OBSERVATION_HISTORY_FILE"
CFST_CANDIDATE_CULTIVATION=1
CFST_CANDIDATE_CULTIVATION_MIN_SPEED=8
CFST_PASSWALL_CANDIDATE_VALIDATE=1
CFST_PASSWALL_CANDIDATE_APPLY=0
CFST_PASSWALL_CANDIDATE_LIMIT=2
CFST_PASSWALL_CANDIDATE_TEST_NAME="auto4.example.test"
CFST_PASSWALL_CANDIDATE_TEST_SECTION="testNode"
passwall_candidate_validate_command > "$TMP_DIR/passwall-candidate-validate-dry.out"
grep -q '^status=dry_run$' "$TMP_DIR/passwall-candidate-validate-dry.out" \
  || fail "passwall candidate validation should default to dry-run"
awk -F '\t' '$2 == "104.17.20.1" && $8 == "planned" && $9 == "dry_run" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_CANDIDATE_VALIDATE_REPORT_FILE" \
  || fail "passwall candidate validation dry-run should report planned candidates"
cat > "$STABILITY_RESULT_FILE" <<'EOF'
ip	latency_ms	cfst_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds	source
104.17.20.3	122.00	8.40	8.40	8.50	2	new
EOF
CFST_CANDIDATE_CULTIVATION_MIN_SPEED=10
CFST_PASSWALL_CANDIDATE_SOURCE_MIN_SPEED=6.5
CFST_PASSWALL_CANDIDATE_LIMIT=1
CFST_PASSWALL_CANDIDATE_RAW_LIMIT=1
passwall_candidate_validate_command > "$TMP_DIR/passwall-candidate-validate-source-floor.out"
awk -F '\t' '$2 == "104.17.20.3" && $8 == "planned" && $9 == "dry_run" {found=1} END {exit found ? 0 : 1}' "$PASSWALL_CANDIDATE_VALIDATE_REPORT_FILE" \
  || fail "passwall candidate validation should use its own source floor before real proxy gate"
unset CFST_PASSWALL_CANDIDATE_SOURCE_MIN_SPEED
CFST_CANDIDATE_CULTIVATION_MIN_SPEED=8
cat > "$STABILITY_RESULT_FILE" <<'EOF'
ip	latency_ms	cfst_speed_mbps	min_speed_mbps	avg_speed_mbps	ok_rounds	source
104.17.20.1	120.00	11.00	11.00	11.20	2	new
104.17.20.2	121.00	10.00	10.00	10.30	2	new
EOF
cat > "$PASSWALL_NODE_HISTORY_FILE" <<EOF
observed_at	section	remarks	address	port	bytes	total_s	speed_bps	speed_MBps	http	status	resolved_ip
$(date '+%F %T')	testNode	test	auto4.example.test	443	20971520	5.0	4194304	4.00	200	degraded	104.17.20.1
EOF
CFST_PASSWALL_CANDIDATE_LIMIT=1
CFST_PASSWALL_CANDIDATE_RAW_LIMIT=2
passwall_candidate_validate_command > "$TMP_DIR/passwall-candidate-validate-blocked-top.out"
awk -F '\t' '$2 == "104.17.20.1" {bad=1} $2 == "104.17.20.2" && $8 == "planned" {good=1} END {exit (!bad && good) ? 0 : 1}' "$PASSWALL_CANDIDATE_VALIDATE_REPORT_FILE" \
  || fail "passwall candidate validation should backfill after filtering a low-throughput top candidate"

current_passwall_node="origNode"
current_acl_node="origAcl"
current_test_ip="104.17.99.9"
printf 'config passwall\n' > "$PASSWALL_CONFIG_FILE"
check_cloudflare_auth() { :; }
guard_repair_current_rows() { printf 'auto4.example.test\t%s\n' "$current_test_ip"; }
upsert_single_dns_record() {
  [ "$1" = "auto4.example.test" ] || fail "unexpected DNS test name: $1"
  current_test_ip="$2"
}
passwall_current_tcp_node() { echo "$current_passwall_node"; }
passwall_current_acl_node() { echo "$current_acl_node"; }
passwall_set_tcp_node() {
  current_passwall_node="$1"
  current_acl_node="${2:-$current_acl_node}"
}
passwall_restart_for_node_benchmark() { :; }
update_champion_pool() { :; }
uci() {
  case "$1 $2" in
    "-q get")
      case "$3" in
        passwall.testNode.remarks) echo test ;;
        passwall.testNode.address) echo auto4.example.test ;;
        passwall.testNode.port) echo 443 ;;
        *) return 1 ;;
      esac
      ;;
    *) return 1 ;;
  esac
}
nslookup() {
  [ "$1" = "auto4.example.test" ] || return 1
  printf 'Name: %s\nAddress 1: %s\n' "$1" "$current_test_ip"
}
passwall_measure_current_node() {
  read -r _maybe_consumed_stdin || true
  case "$current_test_ip" in
    104.17.20.1) printf '20971520\t2.500000\t8388608\t8.00\t200\n' ;;
    104.17.20.2) printf '20971520\t5.000000\t4194304\t4.00\t200\n' ;;
    *) printf '0\t0\t0\t0.00\t000\n' ;;
  esac
}
rm -f "$PASSWALL_NODE_HISTORY_FILE" "$OBSERVATION_HISTORY_FILE"
CFST_PASSWALL_CANDIDATE_APPLY=1
CFST_PASSWALL_CANDIDATE_LIMIT=2
CFST_PASSWALL_CANDIDATE_RAW_LIMIT=2
CFST_PASSWALL_CANDIDATE_DNS_WAIT_SECONDS=0
CFST_PASSWALL_CANDIDATE_RESTART_WAIT=0
CFST_PASSWALL_CANDIDATE_MIN_MBPS=6.5
passwall_candidate_validate_command > "$TMP_DIR/passwall-candidate-validate-apply.out"
[ "$current_passwall_node" = "origNode" ] || fail "passwall candidate validation should restore original global node"
[ "$current_acl_node" = "origAcl" ] || fail "passwall candidate validation should restore original ACL node"
[ "$current_test_ip" = "104.17.99.9" ] || fail "passwall candidate validation should restore original test DNS IP"
awk -F '\t' '$2 == "104.17.20.1" && $6 == "8.00" && $8 == "pass" {pass_ip=1} $2 == "104.17.20.2" && $6 == "4.00" && $8 == "low" {low_ip=1} END {exit (pass_ip && low_ip) ? 0 : 1}' "$PASSWALL_CANDIDATE_VALIDATE_REPORT_FILE" \
  || fail "passwall candidate validation should report real PassWall pass/low results"
awk -F '\t' '$2 == "testNode" && $4 == "auto4.example.test" && $12 == "104.17.20.1" {pass_seen=1} $2 == "testNode" && $12 == "104.17.20.2" {low_seen=1} END {exit (pass_seen && low_seen) ? 0 : 1}' "$PASSWALL_NODE_HISTORY_FILE" \
  || fail "passwall candidate validation should append resolved-IP node history"
awk -F '\t' '$2 == "104.17.20.1" && $5 == "8.00" && $7 == "1" {pass_obs=1} $2 == "104.17.20.2" {low_obs=1} END {exit (pass_obs && !low_obs) ? 0 : 1}' "$OBSERVATION_HISTORY_FILE" \
  || fail "passwall candidate validation should only cultivate candidates that pass real PassWall throughput"
grep -q 'passwall-candidate-validate)' "$SCRIPT" || fail "passwall-candidate-validate command is missing"
pass "passwall candidate validation gates cultivation on real proxy throughput"

echo "all regression tests passed"
