#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
TEST_TMP="$(mktemp -d)"
# shellcheck disable=SC1090
. "$ROOT/sidecar-auto-sync.sh"
trap 'rm -rf "$TEST_TMP"' EXIT
APP_DIR="$TEST_TMP/app"
export TZ=UTC
TEST_EPOCH=1785299400  # 2026-07-29 04:30 UTC
current_epoch() { printf '%s\n' "$TEST_EPOCH"; }
STAGING_FILE="$APP_DIR/candidate-staging/sidecar-candidates.latest.tsv"
QUALIFIED_FILE="$APP_DIR/router-candidate-competition-qualified.tsv"
CANARY_HISTORY_FILE="$APP_DIR/router-candidate-canary-history.tsv"
WATCHLIST_FILE="$APP_DIR/router-candidate-watchlist.tsv"
REVIEWED="$TEST_TMP/reviewed.tsv"
BASELINES="$TEST_TMP/incumbents.tsv"
primary_probes="$TEST_TMP/primary-probes.tsv"
fixture_probes() (
  date() { if [ "$1" = +%s ]; then echo "$TEST_EPOCH"; else command date "$@"; fi; }
  export -f date
  export TEST_EPOCH APP_DIR
  export CFIP_ROUTER_CANARY_HISTORY_FILE="$CANARY_HISTORY_FILE"
  export CFIP_ROUTER_PRIMARY_CANARY_HISTORY_FILE="$PRIMARY_CANARY_HISTORY_FILE"
  export CFIP_ROUTER_CANARY_QUALIFIED_FILE="$TEST_TMP/gate-competition.tsv"
  export CFIP_ROUTER_PRIMARY_CANARY_QUALIFIED_FILE="$TEST_TMP/gate-primary.tsv"
  bash "$ROOT/router-candidate-gate.sh" "$1" --emit-probes
)
review_candidates() {
  fixture_probes qualify >"$TEST_TMP/probes.tsv"
  choose_qualified_candidates "$@" "$TEST_TMP/probes.tsv" "$((TEST_EPOCH - 1800))"
}
CFIP_AUTO_SYNC_RECORDS="auto3.example.test auto4.example.test"
CFIP_AUTO_SYNC_PRIMARY_RECORDS="auto.example.test auto1.example.test auto2.example.test"
CF_RECORD_NAMES="auto.example.test auto1.example.test auto2.example.test auto3.example.test auto4.example.test"
mkdir -p "$(dirname "$STAGING_FILE")"
cat >"$STAGING_FILE" <<'DATA'
schema_version	exported_epoch	observed_at	candidate_ip	direct_MBps	round1_MBps	round2_MBps	min_MBps	avg_MBps	http1	http2	status	path_mode	candidate_tier
cfip-sidecar-candidates-v2	1785297600	2026-07-29 03:30:00	104.17.1.10	9.00	4.70	4.60	4.60	4.65	200	200	low	sidecar_proxy	observation
cfip-sidecar-candidates-v2	1785297600	2026-07-29 03:31:00	104.17.1.11	9.00	4.30	4.20	4.20	4.25	200	200	low	sidecar_proxy	observation
DATA
cat >"$QUALIFIED_FILE" <<'DATA'
candidate_ip	consecutive_pass_days	pass_exports	window_min_MBps	window_avg_MBps	last_observed_at	status	path_mode
104.17.1.11	5	5	4.20	4.40	2026-07-29 04:15:00	competition_qualified	router_isolated_xray
104.17.1.10	3	3	4.60	4.70	2026-07-29 04:16:00	competition_qualified	router_isolated_xray
DATA
CURRENT="$TEST_TMP/current.tsv"
cat >"$CURRENT" <<'DATA'
auto.example.test	104.17.137.93
auto1.example.test	104.17.153.15
auto2.example.test	104.17.134.190
auto3.example.test	104.17.137.93
auto4.example.test	104.17.153.15
DATA
QUALIFIED="$TEST_TMP/qualified.tsv"; TARGETS="$TEST_TMP/targets.tsv"; PENDING="$TEST_TMP/pending.tsv"
printf '104.17.9.9\t9\t3.60\t3.90\n104.17.1.1\t3\t4.50\t4.60\n104.17.8.8\t5\t4.20\t4.70\n' \
  | rank_candidate_rows 2 >"$TEST_TMP/portable-ranking.tsv"
awk -F '\t' 'NR==1 && $1=="104.17.1.1"{a=1} NR==2 && $1=="104.17.8.8"{b=1} END{exit(a&&b)?0:1}' \
  "$TEST_TMP/portable-ranking.tsv" \
  || { echo "portable numeric ranking is wrong" >&2; exit 1; }

append_watch_result() {
  local observed="$1" ip="$2" epoch="$3" minimum="$4" average="$5" status="$6"
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t200\t200\t20000000\t20000000\t%s\trouter_isolated_xray\n' \
    "$observed" "$ip" "$epoch" "$minimum" "$(awk -v a="$average" -v m="$minimum" 'BEGIN {printf "%.2f", 2*a-m}')" \
    "$minimum" "$average" "$status" >>"$CANARY_HISTORY_FILE"
}
printf 'observed_at\tcandidate_ip\tsource_export_epoch\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\tpath_mode\n' >"$CANARY_HISTORY_FILE"
append_watch_result '2026-07-29 04:16:00' 104.17.1.10 1785297600 4.60 4.70 pass
append_watch_result '2026-07-29 04:15:00' 104.17.1.11 1785297600 4.20 4.40 pass
PLAN="$TEST_TMP/canary-plan.tsv"
build_canary_plan "$CURRENT" "$PLAN"
review_candidates "$QUALIFIED" "$PLAN" "$REVIEWED" "$BASELINES"
[ "$(awk -F '\t' 'NR==1{print $1}' "$QUALIFIED")" = 104.17.1.10 ] || { echo "minimum-speed ranking is wrong" >&2; exit 1; }
printf '104.17.137.93\t3.00\n104.17.153.15\t3.00\n' >"$BASELINES"
build_competition_targets "$CURRENT" "$QUALIFIED" "$TARGETS" "$BASELINES"
awk -F '\t' '$1=="auto3.example.test" && $2=="104.17.1.10" && $5=="challenger"{a=1} $1=="auto4.example.test" && $2=="104.17.1.11"{b=1} END{exit(a&&b)?0:1}' "$TARGETS"
if grep -Eq '^auto(1|2)?\.example\.test\t' "$TARGETS"; then echo "primary record entered competition write plan" >&2; exit 1; fi
choose_pending_target "$CURRENT" "$TARGETS" "$PENDING"
awk -F '\t' 'NR==1 && $1=="auto3.example.test" && $2=="104.17.1.10" && $3=="104.17.137.93"{ok=1} END{exit ok?0:1}' "$PENDING"

SWAP_CURRENT="$TEST_TMP/competition-swap-current.tsv"
SWAP_TARGETS="$TEST_TMP/competition-swap-targets.tsv"
printf 'auto3.example.test\t104.17.1.10\nauto4.example.test\t104.17.1.11\n' >"$SWAP_CURRENT"
printf 'auto3.example.test\t104.17.1.11\t4.20\t4.40\tchallenger\nauto4.example.test\t104.17.1.10\t4.60\t4.70\tchallenger\n' >"$SWAP_TARGETS"
choose_pending_target "$SWAP_CURRENT" "$SWAP_TARGETS" "$PENDING"
[ ! -s "$PENDING" ] && [ "$COMPETITION_TRANSITION_STATE" = order_only ] \
  || { echo "competition ordering-only swap was not suppressed" >&2; exit 1; }

PARTIAL_TARGETS="$TEST_TMP/competition-partial-targets.tsv"
printf 'auto3.example.test\t104.17.1.11\t4.20\t4.40\tchallenger\nauto4.example.test\t104.17.1.12\t4.10\t4.30\tchallenger\n' >"$PARTIAL_TARGETS"
choose_pending_target "$SWAP_CURRENT" "$PARTIAL_TARGETS" "$PENDING"
awk -F '\t' 'NR==1 && $1=="auto4.example.test" && $2=="104.17.1.12" && $3=="104.17.1.11"{ok=1} END{exit ok?0:1}' "$PENDING" \
  || { echo "competition transition did not choose the safe non-duplicating update" >&2; exit 1; }
[ "$COMPETITION_TRANSITION_STATE" = ready ] \
  || { echo "safe competition transition state was not reported" >&2; exit 1; }

DUPLICATE_COMPETITION_CURRENT="$TEST_TMP/competition-duplicate-current.tsv"
printf 'auto3.example.test\t104.17.1.11\nauto4.example.test\t104.17.1.11\n' >"$DUPLICATE_COMPETITION_CURRENT"
choose_pending_target "$DUPLICATE_COMPETITION_CURRENT" "$SWAP_TARGETS" "$PENDING"
awk -F '\t' 'NR==1 && $1=="auto4.example.test" && $2=="104.17.1.10" && $3=="104.17.1.11"{ok=1} END{exit ok?0:1}' "$PENDING" \
  || { echo "existing duplicate competition slots did not select a safe repair" >&2; exit 1; }

head -n 1 "$QUALIFIED" >"$TEST_TMP/one-qualified.tsv"
build_competition_targets "$CURRENT" "$TEST_TMP/one-qualified.tsv" "$TARGETS" "$BASELINES"
awk -F '\t' '$1=="auto3.example.test" && $2=="104.17.1.10" && $5=="challenger"{a=1} $1=="auto4.example.test" && $2=="104.17.153.15" && $5=="retained"{b=1} END{exit(a&&b)?0:1}' "$TARGETS"

: >"$TEST_TMP/no-qualified.tsv"
build_competition_targets "$CURRENT" "$TEST_TMP/no-qualified.tsv" "$TARGETS"
awk -F '\t' '$1=="auto3.example.test" && $2=="104.17.137.93" && $5=="retained"{a=1} $1=="auto4.example.test" && $2=="104.17.153.15" && $5=="retained"{b=1} END{exit(a&&b)?0:1}' "$TARGETS"

PRODUCTION_CURRENT="$TEST_TMP/production-current.tsv"
printf 'auto.example.test\t162.159.237.251\nauto1.example.test\t104.26.1.38\nauto2.example.test\t104.17.129.81\nauto3.example.test\t104.26.7.141\nauto4.example.test\t104.17.131.246\n' >"$PRODUCTION_CURRENT"
PRODUCTION_QUALIFIED="$TEST_TMP/production-qualified.tsv"
printf '162.159.237.251\t7\t4.20\t4.38\n104.26.7.141\t7\t4.10\t4.24\n' >"$PRODUCTION_QUALIFIED"
build_competition_targets "$PRODUCTION_CURRENT" "$PRODUCTION_QUALIFIED" "$TARGETS"
awk -F '\t' '$1=="auto3.example.test" && $2=="104.26.7.141" && $5=="retained"{a=1} $1=="auto4.example.test" && $2=="104.17.131.246" && $5=="retained"{b=1} END{exit(a&&b)?0:1}' "$TARGETS" \
  || { echo "occupied competition candidates generated a mirror update" >&2; exit 1; }
choose_pending_target "$PRODUCTION_CURRENT" "$TARGETS" "$PENDING"
[ ! -s "$PENDING" ] && [ "$COMPETITION_TRANSITION_STATE" = none ] \
  || { echo "retained competition targets produced a duplicate update plan" >&2; exit 1; }

(
  QUALIFIED_FILE="$TEST_TMP/hold-qualification.tsv"
  CANARY_HISTORY_FILE="$TEST_TMP/hold-history.tsv"
  head -n 1 "$APP_DIR/router-candidate-competition-qualified.tsv" >"$QUALIFIED_FILE"
  head -n 1 "$APP_DIR/router-candidate-canary-history.tsv" >"$CANARY_HISTORY_FILE"
  for row in '104.26.7.141 4.22 4.50' '104.17.131.246 4.00 4.40' '104.21.37.100 4.25 4.48'; do
    read -r ip minimum average <<<"$row"
    printf '%s\t5\t5\t%s\t%s\t2026-07-29 04:15:00\tcompetition_qualified\trouter_isolated_xray\n' \
      "$ip" "$minimum" "$average" >>"$QUALIFIED_FILE"
    append_watch_result '2026-07-29 04:15:00' "$ip" 1785297600 "$minimum" "$average" pass
  done
  printf 'candidate_ip\tsource_export_epoch\tsource\n104.21.37.100\t1785297600\tstaging\n' >"$PLAN"
  printf '104.26.7.141\t1785297600\tretained\n' >>"$PLAN"
  sed -i '/104\.17\.131\.246/d' "$CANARY_HISTORY_FILE"
  review_candidates "$QUALIFIED" "$PLAN" "$REVIEWED" "$BASELINES"
  build_competition_targets "$PRODUCTION_CURRENT" "$QUALIFIED" "$TARGETS" "$BASELINES"
  choose_pending_target "$PRODUCTION_CURRENT" "$TARGETS" "$PENDING"
  [ ! -s "$PENDING" ] && grep -q $'auto3.example.test\t.*\tmeasured_retained$' "$TARGETS" \
    && grep -q $'auto4.example.test\t.*\tawaiting_incumbent_probe$' "$TARGETS" \
    || { echo "0.03 gap displaced the measured incumbent or transferred the write to auto4" >&2; exit 1; }
  [ "$(wc -l <"$REVIEWED")" -eq 3 ] || { echo "unprobed incumbent nominated as a challenger" >&2; exit 1; }

  printf '104.17.131.246\t1785297600\tretained\n' >>"$PLAN"
  append_watch_result '2026-07-29 04:15:00' 104.17.131.246 1785297600 4.00 4.40 pass
  review_candidates "$QUALIFIED" "$PLAN" "$REVIEWED" "$BASELINES"
  printf '104.21.37.100\t5\t5.00\t5.05\n' >"$QUALIFIED"
  build_competition_targets "$PRODUCTION_CURRENT" "$QUALIFIED" "$TARGETS" "$BASELINES"
  choose_pending_target "$PRODUCTION_CURRENT" "$TARGETS" "$PENDING"
  [ "$(cut -f1-2 "$PENDING")" = $'auto4.example.test\t104.21.37.100' ] \
    || { echo "retaining auto3 consumed the challenger or rejected equality at 25 percent" >&2; exit 1; }

  printf '2026-07-29 04:20:00\t104.26.7.141\t1785297600\t0\t0\t0\t0\t503\t503\t0\t0\tlow\trouter_isolated_xray\n' >>"$CANARY_HISTORY_FILE"
  review_candidates "$QUALIFIED" "$PLAN" "$REVIEWED" "$BASELINES"
  build_competition_targets "$PRODUCTION_CURRENT" "$QUALIFIED" "$TARGETS" "$BASELINES"
  choose_pending_target "$PRODUCTION_CURRENT" "$TARGETS" "$PENDING"
  [ "$(cut -f1,2,6 "$PENDING")" = $'auto3.example.test\t104.21.37.100\tcompetition_hard_failure_repair' ] \
    || { echo "earlier qualification hid a later hard failure" >&2; exit 1; }

  (
    # With one outside candidate, repair auto4 before an available 25% speed upgrade on auto3.
    cp "$CANARY_HISTORY_FILE" "$TEST_TMP/repair-priority-history.tsv"
    CANARY_HISTORY_FILE="$TEST_TMP/repair-priority-history.tsv"
    sed -i '/503/d' "$CANARY_HISTORY_FILE"
    append_watch_result '2026-07-29 04:20:00' 104.26.7.141 1785297600 3.20 3.30 low
    printf '2026-07-29 04:20:00\t104.17.131.246\t1785297600\t0\t0\t0\t0\t200\t200\t0\t0\tlow\trouter_isolated_xray\n' >>"$CANARY_HISTORY_FILE"
    review_candidates "$QUALIFIED" "$PLAN" "$REVIEWED" "$BASELINES"
    build_competition_targets "$PRODUCTION_CURRENT" "$QUALIFIED" "$TARGETS" "$BASELINES"
    choose_pending_target "$PRODUCTION_CURRENT" "$TARGETS" "$PENDING"
    [ "$(cut -f1,2,6 "$PENDING")" = $'auto4.example.test\t104.21.37.100\tcompetition_hard_failure_repair' ]
    sed -i 's/\t0\t0\tlow\trouter_isolated_xray/\t0x\t0\tlow\trouter_isolated_xray/' "$CANARY_HISTORY_FILE"
    review_candidates "$QUALIFIED" "$PLAN" "$REVIEWED" "$BASELINES"
    build_competition_targets "$PRODUCTION_CURRENT" "$QUALIFIED" "$TARGETS" "$BASELINES"
    choose_pending_target "$PRODUCTION_CURRENT" "$TARGETS" "$PENDING"
    [ "$(cut -f1,2,6 "$PENDING")" = $'auto3.example.test\t104.21.37.100\tchallenger' ]
    printf '2026-07-29 04:22:00\t104.21.37.100\t1785297600\t0\t0\t0\t0\t503\t503\t0\t0\tlow\trouter_isolated_xray\n' >>"$CANARY_HISTORY_FILE"
    review_candidates "$QUALIFIED" "$PLAN" "$REVIEWED" "$BASELINES"
    build_competition_targets "$PRODUCTION_CURRENT" "$QUALIFIED" "$TARGETS" "$BASELINES"
    choose_pending_target "$PRODUCTION_CURRENT" "$TARGETS" "$PENDING"
    [ ! -s "$QUALIFIED" ] && [ ! -s "$PENDING" ] || { echo "failed qualified challenger remained selectable" >&2; exit 1; }
  )

  # Both higher-ranked IPs are occupied. A third reviewed IP can still repair a duplicate.
  sed -i 's/4.25/3.80/g' "$QUALIFIED_FILE"
  sed -i '/503/d;/104\.21\.37\.100/d' "$CANARY_HISTORY_FILE"
  append_watch_result '2026-07-29 04:15:00' 104.21.37.100 1785297600 3.80 4.48 pass
  review_candidates "$QUALIFIED" "$PLAN" "$REVIEWED" "$BASELINES"
  sed 's/162.159.237.251/104.26.7.141/' "$PRODUCTION_CURRENT" >"$TEST_TMP/healthy-duplicate.tsv"
  choose_pending_global_dedupe_target "$TEST_TMP/healthy-duplicate.tsv" "$QUALIFIED" "$PENDING"
  [ "$(cut -f1,2,6 "$PENDING")" = $'auto3.example.test\t104.21.37.100\tglobal_dedupe' ] \
    || { echo "healthy duplicate or occupied leaders blocked global repair" >&2; exit 1; }

  TEST_EPOCH=$((1785297600 + CFIP_AUTO_SYNC_WATCHLIST_MAX_AGE_SECONDS))
  observed="$(date -d "@$TEST_EPOCH" '+%F %T')"
  sed -i "/^104\\.21\\.37\\.100/s/2026-07-29 04:15:00/$observed/" "$QUALIFIED_FILE"
  printf 'candidate_ip\tsource_export_epoch\tsource\n104.21.37.100\t%s\tstaging\n' "$TEST_EPOCH" >"$PLAN"
  append_watch_result "$observed" 104.21.37.100 "$TEST_EPOCH" 3.80 4.48 pass
  review_candidates "$QUALIFIED" "$PLAN" "$REVIEWED" "$BASELINES"
  build_competition_targets "$PRODUCTION_CURRENT" "$QUALIFIED" "$TARGETS" "$BASELINES"
  choose_pending_target "$PRODUCTION_CURRENT" "$TARGETS" "$PENDING"
  [ ! -s "$PENDING" ] || { echo "incumbent baseline expired early" >&2; exit 1; }
  TEST_EPOCH=$((TEST_EPOCH + 1))
  review_candidates "$QUALIFIED" "$PLAN" "$REVIEWED" "$BASELINES"
  build_competition_targets "$PRODUCTION_CURRENT" "$QUALIFIED" "$TARGETS" "$BASELINES"
  choose_pending_target "$PRODUCTION_CURRENT" "$TARGETS" "$PENDING"
  [ ! -s "$PENDING" ] && ! grep -Eq '104.26.7.141|104.17.131.246' "$BASELINES" \
    || { echo "expired incumbent evidence was treated as a current comparison or failure" >&2; exit 1; }
)

MIRROR_DUP_CURRENT="$TEST_TMP/mirror-duplicate-current.tsv"
printf 'auto.example.test\t104.17.153.15\nauto1.example.test\t104.17.153.15\nauto2.example.test\t104.17.134.190\nauto3.example.test\t104.17.153.15\nauto4.example.test\t104.17.153.15\n' >"$MIRROR_DUP_CURRENT"
build_competition_targets "$MIRROR_DUP_CURRENT" "$TEST_TMP/no-qualified.tsv" "$TARGETS"
awk -F '\t' '$1=="auto3.example.test" && $2=="104.17.153.15" && $5=="retained"{a=1} $1=="auto4.example.test" && $2=="104.17.153.15" && $5=="retained"{b=1} END{exit(a&&b)?0:1}' "$TARGETS" \
  || { echo "competition slots changed without a qualified replacement" >&2; exit 1; }

if primary_records_have_duplicates "$MIRROR_DUP_CURRENT"; then :; else
  echo "duplicate primary detector missed duplicate records" >&2; exit 1
fi

GLOBAL_DUP_CURRENT="$TEST_TMP/global-duplicate-current.tsv"
printf 'auto.example.test\t104.26.1.38\nauto1.example.test\t104.26.1.38\nauto2.example.test\t104.17.129.81\nauto3.example.test\t104.26.15.28\nauto4.example.test\t104.26.1.38\n' >"$GLOBAL_DUP_CURRENT"
if (assert_competition_update_safe "$GLOBAL_DUP_CURRENT" auto4.example.test 104.26.1.38 challenger) >/dev/null 2>&1; then
  echo "cross-pool duplicate candidate was accepted" >&2; exit 1
fi
if (assert_competition_update_safe "$GLOBAL_DUP_CURRENT" auto4.example.test 104.26.1.38 stable_mirror) >/dev/null 2>&1; then
  echo "stable mirror duplicate was accepted" >&2; exit 1
fi

GLOBAL_DEDUPE_QUALIFIED="$TEST_TMP/global-dedupe-qualified.tsv"
printf '104.26.15.28\t7\t4.20\t4.38\n104.26.9.9\t6\t4.10\t4.24\n' >"$GLOBAL_DEDUPE_QUALIFIED"
GLOBAL_DEDUPE_PENDING="$TEST_TMP/global-dedupe-pending.tsv"
GLOBAL_CROSS_POOL_DUP="$TEST_TMP/global-cross-pool-duplicate.tsv"
printf 'auto.example.test\t104.26.1.38\nauto1.example.test\t104.17.130.81\nauto2.example.test\t104.17.129.81\nauto3.example.test\t104.26.15.28\nauto4.example.test\t104.26.1.38\n' >"$GLOBAL_CROSS_POOL_DUP"
choose_pending_global_dedupe_target "$GLOBAL_CROSS_POOL_DUP" "$GLOBAL_DEDUPE_QUALIFIED" \
  "$GLOBAL_DEDUPE_PENDING"
[ "$GLOBAL_DEDUPE_REQUIRED" -eq 1 ] && [ "$GLOBAL_DEDUPE_READY" -eq 1 ] \
  || { echo "existing cross-pool duplicate did not produce a safe repair plan" >&2; exit 1; }
awk -F '\t' 'NR==1 && $1=="auto4.example.test" && $2=="104.26.9.9" && $3=="104.26.1.38" && $6=="global_dedupe"{ok=1} END{exit ok?0:1}' \
  "$GLOBAL_DEDUPE_PENDING" \
  || { echo "global dedupe planner did not choose the first unoccupied qualified candidate" >&2; exit 1; }

GLOBAL_DEDUPE_NO_SAFE="$TEST_TMP/global-dedupe-no-safe.tsv"
printf '104.26.1.38\t7\t4.20\t4.38\n104.26.15.28\t6\t4.10\t4.24\n' >"$GLOBAL_DEDUPE_NO_SAFE"
choose_pending_global_dedupe_target "$GLOBAL_CROSS_POOL_DUP" "$GLOBAL_DEDUPE_NO_SAFE" \
  "$GLOBAL_DEDUPE_PENDING"
[ "$GLOBAL_DEDUPE_REQUIRED" -eq 1 ] && [ "$GLOBAL_DEDUPE_READY" -eq 0 ] \
  && [ ! -s "$GLOBAL_DEDUPE_PENDING" ] \
  && [ "$GLOBAL_DEDUPE_REASON" = duplicate_competition_slot_has_no_safe_qualified_replacement ] \
  || { echo "global dedupe planner did not fail closed without a safe candidate" >&2; exit 1; }

GLOBAL_DEDUPE_PRIMARY="$TEST_TMP/global-dedupe-primary.tsv"
printf 'auto.example.test\t104.26.1.38\nauto1.example.test\t104.26.1.38\nauto2.example.test\t104.17.129.81\nauto3.example.test\t104.26.15.28\nauto4.example.test\t104.26.9.9\n' >"$GLOBAL_DEDUPE_PRIMARY"
choose_pending_global_dedupe_target "$GLOBAL_DEDUPE_PRIMARY" "$GLOBAL_DEDUPE_QUALIFIED" \
  "$GLOBAL_DEDUPE_PENDING"
[ "$GLOBAL_DEDUPE_REQUIRED" -eq 0 ] && [ ! -s "$GLOBAL_DEDUPE_PENDING" ] \
  || { echo "global dedupe planner took ownership of a primary duplicate" >&2; exit 1; }

UNCHANGED_GLOBAL="$TEST_TMP/global-unchanged.tsv"
cp "$GLOBAL_DUP_CURRENT" "$UNCHANGED_GLOBAL"
assert_record_snapshot_unchanged "$GLOBAL_DUP_CURRENT" "$UNCHANGED_GLOBAL"
CHANGED_GLOBAL="$TEST_TMP/global-changed.tsv"
sed 's/auto2.example.test\t104.17.129.81/auto2.example.test\t104.17.130.81/' \
  "$GLOBAL_DUP_CURRENT" >"$CHANGED_GLOBAL"
if (assert_record_snapshot_unchanged "$GLOBAL_DUP_CURRENT" "$CHANGED_GLOBAL") >/dev/null 2>&1; then
  echo "concurrent five-slot change was accepted" >&2; exit 1
fi

VALID_TRANSITION="$TEST_TMP/global-valid-transition.tsv"
printf 'auto.example.test\t104.26.1.38\nauto1.example.test\t104.26.1.38\nauto2.example.test\t104.17.129.81\nauto3.example.test\t104.26.15.28\nauto4.example.test\t104.17.135.183\n' >"$VALID_TRANSITION"
verify_record_transition "$GLOBAL_DUP_CURRENT" "$VALID_TRANSITION" \
  auto4.example.test 104.17.135.183 challenger
UNEXPECTED_TRANSITION="$TEST_TMP/global-unexpected-transition.tsv"
printf 'auto.example.test\t104.26.1.38\nauto1.example.test\t104.26.1.38\nauto2.example.test\t104.17.135.183\nauto3.example.test\t104.26.15.28\nauto4.example.test\t104.17.135.183\n' >"$UNEXPECTED_TRANSITION"
if (verify_record_transition "$GLOBAL_DUP_CURRENT" "$UNEXPECTED_TRANSITION" \
    auto4.example.test 104.17.135.183 challenger) >/dev/null 2>&1; then
  echo "post-update cross-pool duplicate was accepted" >&2; exit 1
fi

REPORT_FILE="$TEST_TMP/sidecar-auto-sync.latest.tsv"
HISTORY_FILE="$TEST_TMP/sidecar-auto-sync-history.tsv"
DUPLICATE_GUARD_REASON=duplicate_with=auto.example.test
record_duplicate_guard_rejection 104.17.135.183 auto4.example.test 104.26.1.38 ""
awk -F '\t' 'NR==2 && $2=="awaiting_safe_competition_transition" && $4=="auto4.example.test" && $6=="duplicate_guard_rejected:duplicate_with=auto.example.test"{ok=1} END{exit ok?0:1}' "$REPORT_FILE" \
  || { echo "duplicate guard rejection did not refresh latest report with reason" >&2; exit 1; }
[ "$(awk 'END {print NR}' "$HISTORY_FILE")" -eq 2 ] \
  || { echo "duplicate guard rejection was not appended to report history" >&2; exit 1; }

SYNC_TASK_ID=20261110T043600-1234
HISTORY_BEFORE="$(wc -l <"$HISTORY_FILE")"
write_report updated 104.17.131.246 auto3.example.test 104.26.7.141 source=challenger
REPORT_SUCCESS="$(tail -n 1 "$REPORT_FILE")"
append_history_event failed_rolled_back 104.17.159.22 auto3.example.test 104.26.7.141 \
  'stage=http_gate_after;rollback=verified_five_slot_snapshot'
[ "$(wc -l <"$HISTORY_FILE")" -eq "$((HISTORY_BEFORE + 2))" ] \
  || { echo "failure audit event did not append to history" >&2; exit 1; }
[ "$(tail -n 1 "$REPORT_FILE")" = "$REPORT_SUCCESS" ] \
  || { echo "failure audit append unexpectedly replaced latest report" >&2; exit 1; }
awk -F '\t' 'END {exit ($2=="failed_rolled_back" && $3=="104.17.159.22" && $4=="auto3.example.test" && $5=="104.26.7.141" && $6 ~ /task_id=20261110T043600-1234/ && $6 ~ /rollback=verified_five_slot_snapshot/) ? 0 : 1}' "$HISTORY_FILE" \
  || { echo "failure audit event fields or task ID are incomplete" >&2; exit 1; }
SNAPSHOT_EXPECTED="$TEST_TMP/rollback-expected.tsv"
SNAPSHOT_ACTUAL="$TEST_TMP/rollback-actual.tsv"
printf 'a.example.test\t192.0.2.1\nb.example.test\t192.0.2.2\n' >"$SNAPSHOT_EXPECTED"
cp "$SNAPSHOT_EXPECTED" "$SNAPSHOT_ACTUAL"
CF_RECORD_NAMES="a.example.test b.example.test"
rollback_snapshot_matches "$SNAPSHOT_EXPECTED" "$SNAPSHOT_ACTUAL" \
  || { echo "matching rollback snapshot was rejected" >&2; exit 1; }
printf 'a.example.test\t192.0.2.1\nb.example.test\t192.0.2.3\n' >"$SNAPSHOT_ACTUAL"
if rollback_snapshot_matches "$SNAPSHOT_EXPECTED" "$SNAPSHOT_ACTUAL"; then
  echo "mismatched rollback snapshot was accepted" >&2; exit 1
fi
CF_RECORD_NAMES="auto.example.test auto1.example.test auto2.example.test auto3.example.test auto4.example.test"

PRIMARY_QUALIFIED="$TEST_TMP/primary-qualified.tsv"
PRIMARY_CANARY_HISTORY_FILE="$TEST_TMP/primary-canary-history.tsv"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.137.93\t3\t3\t4.00\t4.10\t2026-07-29 04:20:00\tprimary_baseline_qualified\trouter_primary_isolated_xray\n104.17.153.15\t3\t3\t4.60\t4.70\t2026-07-29 04:21:00\tprimary_baseline_qualified\trouter_primary_isolated_xray\n104.17.134.190\t3\t3\t4.20\t4.30\t2026-07-29 04:22:00\tprimary_baseline_qualified\trouter_primary_isolated_xray\n' >"$PRIMARY_QUALIFIED"
PROMOTION_QUALIFIED="$TEST_TMP/promotion-qualified.tsv"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.1.10\t3\t3\t5.10\t5.20\t2026-07-29 04:16:00\tcompetition_qualified\trouter_isolated_xray\n104.17.1.11\t3\t3\t4.90\t5.00\t2026-07-29 04:17:00\tcompetition_qualified\trouter_isolated_xray\n' >"$PROMOTION_QUALIFIED"
PROMOTION_CURRENT="$TEST_TMP/promotion-current.tsv"
printf 'auto.example.test\t104.17.137.93\nauto1.example.test\t104.17.153.15\nauto2.example.test\t104.17.134.190\nauto3.example.test\t104.17.1.10\nauto4.example.test\t104.17.1.11\n' >"$PROMOTION_CURRENT"
PRIMARY_TARGETS="$TEST_TMP/primary-targets.tsv"
build_primary_targets "$PROMOTION_CURRENT" "$PRIMARY_QUALIFIED" "$PROMOTION_QUALIFIED" "$PRIMARY_TARGETS"
[ "$PRIMARY_BASELINE_READY" -eq 1 ] || { echo "complete primary baseline was not accepted" >&2; exit 1; }
awk -F '\t' '$1=="auto.example.test" && $2=="104.17.1.10" && $5=="challenger"{a=1} $1=="auto1.example.test" && $2=="104.17.153.15"{b=1} $1=="auto2.example.test" && $2=="104.17.134.190"{c=1} END{exit(a&&b&&c)?0:1}' "$PRIMARY_TARGETS" \
  || { echo "primary ranking or 25 percent promotion is wrong" >&2; exit 1; }
choose_pending_primary_target "$PROMOTION_CURRENT" "$PRIMARY_TARGETS" "$PENDING"
[ ! -s "$PENDING" ] \
  || { echo "primary plan selected a candidate already occupied by a competition slot" >&2; exit 1; }

head -n 1 "$PRIMARY_QUALIFIED" >"$TEST_TMP/empty-primary-qualified.tsv"
build_primary_targets "$PROMOTION_CURRENT" "$TEST_TMP/empty-primary-qualified.tsv" "$PROMOTION_QUALIFIED" "$PRIMARY_TARGETS"
[ "$PRIMARY_BASELINE_READY" -eq 0 ] && [ ! -s "$PRIMARY_TARGETS" ] \
  || { echo "incomplete primary baseline did not fail closed" >&2; exit 1; }

head -n 3 "$PRIMARY_QUALIFIED" >"$TEST_TMP/two-primary-qualified.tsv"
build_primary_targets "$PROMOTION_CURRENT" "$TEST_TMP/two-primary-qualified.tsv" "$PROMOTION_QUALIFIED" "$PRIMARY_TARGETS"
[ "$PRIMARY_BASELINE_READY" -eq 0 ] && [ ! -s "$PRIMARY_TARGETS" ] \
  || { echo "undersized primary ranking pool did not fail closed" >&2; exit 1; }

sed 's/104.17.1.10\t3\t3\t5.10/104.17.1.10\t3\t3\t4.99/' "$PROMOTION_QUALIFIED" >"$TEST_TMP/below-improvement.tsv"
build_primary_targets "$PROMOTION_CURRENT" "$PRIMARY_QUALIFIED" "$TEST_TMP/below-improvement.tsv" "$PRIMARY_TARGETS"
if grep -q $'\t104.17.1.10\t' "$PRIMARY_TARGETS"; then
  echo "challenger below 25 percent improvement entered primary targets" >&2; exit 1
fi
build_primary_targets "$CURRENT" "$PRIMARY_QUALIFIED" "$PROMOTION_QUALIFIED" "$PRIMARY_TARGETS"
if grep -q $'\t104.17.1.10\t' "$PRIMARY_TARGETS"; then
  echo "challenger outside auto3/auto4 entered primary targets" >&2; exit 1
fi

cat >"$PRIMARY_CANARY_HISTORY_FILE" <<'DATA'
observed_at	candidate_ip	source_export_epoch	round1_MBps	round2_MBps	min_MBps	avg_MBps	http1	http2	bytes1	bytes2	status	path_mode
2026-10-31 04:15:00	104.17.200.1	1793410500	1.20	1.00	1.00	1.10	200	200	20000000	20000000	low	router_primary_isolated_xray
2026-11-01 04:15:00	104.17.200.1	1793496900	1.10	0.90	0.90	1.00	200	200	20000000	20000000	low	router_primary_isolated_xray
2026-10-31 04:16:00	104.17.200.2	1793410500	1.30	1.10	1.10	1.20	200	200	20000000	20000000	low	router_primary_isolated_xray
2026-11-01 04:16:00	104.17.200.2	1793496900	1.20	1.00	1.00	1.10	200	200	20000000	20000000	low	router_primary_isolated_xray
2026-11-01 04:17:00	104.17.200.3	1793496900	4.20	4.10	4.10	4.15	200	200	20000000	20000000	pass	router_primary_isolated_xray
DATA
TEST_EPOCH="$(date -d '2026-11-01 04:30:00' +%s)"
(
  PRIMARY_CANARY_HISTORY_FILE="$TEST_TMP/soft-degradation.tsv"
  TEST_EPOCH="$(date -d '2026-12-12 04:30:00' +%s)"
  primary_cycle_start=$((TEST_EPOCH - 900))
  head -n 1 "$CANARY_HISTORY_FILE" >"$PRIMARY_CANARY_HISTORY_FILE"
  probe() {
    local status=low
    [ "$2" != 4.10 ] || status=pass
    printf '%s\t104.17.200.8\t%s\t%s\t%s\t%s\t%s\t%s\t200\t20000000\t20000000\t%s\trouter_primary_isolated_xray\n' \
      "$1" "$(date -d "$1" +%s)" "$2" "$2" "$2" "$2" "${3:-200}" "$status" >>"$PRIMARY_CANARY_HISTORY_FILE"
    fixture_probes primary-qualify >"$primary_probes"
  }
  probe '2026-12-01 04:20:00' 3.90
  probe '2026-12-12 04:10:00' 3.90
  probe '2026-12-12 04:20:00' 3.90
  if primary_slot_is_degraded 104.17.200.8; then echo "gap counted as consecutive days" >&2; exit 1; fi
  probe '2026-12-11 04:20:00' 3.90
  primary_slot_is_degraded 104.17.200.8 || { echo "consecutive soft failures missed" >&2; exit 1; }
  primary_cycle_start=$((TEST_EPOCH - 300))
  if primary_slot_is_degraded 104.17.200.8; then echo "earlier cycle caused repair" >&2; exit 1; fi
  probe '2026-12-12 04:26:00' 4.10
  if primary_slot_is_degraded 104.17.200.8; then echo "recovery was ignored" >&2; exit 1; fi
  sed -i '/2026-12-11/d' "$PRIMARY_CANARY_HISTORY_FILE"
  probe '2026-12-12 04:27:00' 0 503
  primary_slot_is_degraded 104.17.200.8 || { echo "one fresh hard failure missed" >&2; exit 1; }
)
fixture_probes primary-qualify >"$primary_probes"
REPAIR_CURRENT="$TEST_TMP/repair-current.tsv"
printf 'auto.example.test\t104.17.200.1\nauto1.example.test\t104.17.200.2\nauto2.example.test\t104.17.200.3\nauto3.example.test\t104.17.200.4\nauto4.example.test\t104.17.200.5\n' >"$REPAIR_CURRENT"
REPAIR_PRIMARY="$TEST_TMP/repair-primary-qualified.tsv"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.200.3\t5\t5\t4.10\t4.20\t2026-11-01 04:17:00\tprimary_baseline_qualified\trouter_primary_isolated_xray\n' >"$REPAIR_PRIMARY"
REPAIR_COMPETITION="$TEST_TMP/repair-competition-qualified.tsv"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.200.6\t4\t4\t4.24\t4.30\t2026-11-01 04:18:00\tcompetition_qualified\trouter_isolated_xray\n' >"$REPAIR_COMPETITION"
build_primary_targets "$REPAIR_CURRENT" "$REPAIR_PRIMARY" "$REPAIR_COMPETITION" "$PRIMARY_TARGETS"
[ "$PRIMARY_REPAIR_REQUIRED" -eq 1 ] && [ "$PRIMARY_REPAIR_READY" -eq 1 ] \
  || { echo "degraded primary repair was not prioritized" >&2; exit 1; }
awk -F '\t' '$1=="auto.example.test" && $2=="104.17.200.6" && $5=="degraded_repair"{a=1} $1=="auto1.example.test" && $2=="104.17.200.2" && $5=="degraded_hold"{b=1} $1=="auto2.example.test" && $2=="104.17.200.3"{c=1} END{exit(a&&b&&c)?0:1}' "$PRIMARY_TARGETS" \
  || { echo "degraded primary repair did not preserve healthy slots" >&2; exit 1; }
choose_pending_primary_target "$REPAIR_CURRENT" "$PRIMARY_TARGETS" "$PENDING"
awk -F '\t' 'NR==1 && $1=="auto.example.test" && $2=="104.17.200.6"{ok=1} END{exit ok?0:1}' "$PENDING" \
  || { echo "degraded primary repair did not produce a safe single-record update" >&2; exit 1; }

# A primary-grade replacement is not yet available, but a competition-grade
# candidate outside the five exposed slots can safely enter auto3/auto4 first.
# The next natural cycle must then be able to promote the released, primary-
# grade competition candidate into the degraded primary slot.
TRANSITION_CURRENT="$TEST_TMP/repair-transition-current.tsv"
printf 'auto.example.test\t104.17.200.1\nauto1.example.test\t104.17.200.2\nauto2.example.test\t104.17.200.3\nauto3.example.test\t104.17.200.4\nauto4.example.test\t104.17.200.5\n' >"$TRANSITION_CURRENT"
TRANSITION_PRIMARY="$TEST_TMP/repair-transition-primary.tsv"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.200.3\t5\t5\t4.10\t4.20\t2026-11-01 04:17:00\tprimary_baseline_qualified\trouter_primary_isolated_xray\n' >"$TRANSITION_PRIMARY"
TRANSITION_COMPETITION="$TEST_TMP/repair-transition-competition.tsv"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.200.4\t5\t5\t4.20\t4.30\t2026-11-01 04:18:00\tcompetition_qualified\trouter_isolated_xray\n104.17.200.6\t3\t3\t3.80\t4.00\t2026-11-01 04:19:00\tcompetition_qualified\trouter_isolated_xray\n' >"$TRANSITION_COMPETITION"
TRANSITION_QUALIFIED="$TEST_TMP/repair-transition-eligible.tsv"
printf '104.17.200.4\t5\t4.20\t4.30\n104.17.200.6\t3\t3.80\t4.00\n' >"$TRANSITION_QUALIFIED"
TRANSITION_TARGETS="$TEST_TMP/repair-transition-targets.tsv"
build_primary_targets "$TRANSITION_CURRENT" "$TRANSITION_PRIMARY" "$TRANSITION_COMPETITION" "$TRANSITION_TARGETS"
[ "$PRIMARY_REPAIR_REQUIRED" -eq 1 ] && [ "$PRIMARY_REPAIR_READY" -eq 0 ] \
  || { echo "primary repair transition did not expose the blocked state" >&2; exit 1; }
plan_primary_repair_transition "$TRANSITION_CURRENT" "$TRANSITION_QUALIFIED" "$PENDING" \
  || { echo "safe competition transition was not planned" >&2; exit 1; }
awk -F '\t' 'NR==1 && $1=="auto3.example.test" && $2=="104.17.200.6"{ok=1} END{exit ok?0:1}' "$PENDING" \
  || { echo "competition transition did not choose the outside candidate" >&2; exit 1; }
[ "$(awk -F '\t' 'NR==1{print $3}' "$PENDING")" = 104.17.200.4 ] \
  || { echo "competition transition did not preserve the previous content for rollback" >&2; exit 1; }

TRANSITION_NEXT_CURRENT="$TEST_TMP/repair-transition-next-current.tsv"
printf 'auto.example.test\t104.17.200.1\nauto1.example.test\t104.17.200.2\nauto2.example.test\t104.17.200.3\nauto3.example.test\t104.17.200.6\nauto4.example.test\t104.17.200.5\n' >"$TRANSITION_NEXT_CURRENT"
build_primary_targets "$TRANSITION_NEXT_CURRENT" "$TRANSITION_PRIMARY" "$TRANSITION_COMPETITION" "$TRANSITION_TARGETS"
[ "$PRIMARY_REPAIR_REQUIRED" -eq 1 ] && [ "$PRIMARY_REPAIR_READY" -eq 1 ] \
  || { echo "released competition candidate was not available for primary repair" >&2; exit 1; }
choose_pending_primary_target "$TRANSITION_NEXT_CURRENT" "$TRANSITION_TARGETS" "$PENDING"
awk -F '\t' 'NR==1 && $1=="auto.example.test" && $2=="104.17.200.4"{ok=1} END{exit ok?0:1}' "$PENDING" \
  || { echo "next-cycle primary repair did not select the released candidate" >&2; exit 1; }

(
  printf '104.17.200.5\t4\t4.60\t4.65\n104.17.200.4\t5\t3.80\t3.90\n104.17.200.6\t3\t3.60\t3.65\n' >"$TRANSITION_QUALIFIED"
  plan_primary_repair_transition "$TRANSITION_CURRENT" "$TRANSITION_QUALIFIED" "$PENDING"
  [ "$(cat "$PENDING")" = $'auto4.example.test\t104.17.200.6\t104.17.200.5\t3.60\t3.65\trepair_release' ]
  sed -i '1d' "$TRANSITION_QUALIFIED"
  if plan_primary_repair_transition "$TRANSITION_CURRENT" "$TRANSITION_QUALIFIED" "$PENDING"; then
    echo "released an unreviewed or competition-only incumbent" >&2; exit 1
  fi
  [ ! -s "$PENDING" ]
  sed 's/104.17.200.5/104.17.200.6/' "$TRANSITION_CURRENT" >"$TRANSITION_NEXT_CURRENT"
  HISTORY_FILE="$TEST_TMP/release-sync.tsv"
  WATCHLIST_FILE="$TEST_TMP/release-watch.tsv"
  GATE_SCRIPT=/bin/true
  printf 'observed_at\tstatus\tcandidate_ip\trecord_name\tprevious_ip\tdetail\n2026-11-01 04:30:00\tupdated\t104.17.200.6\tauto4.example.test\t104.17.200.5\tsource=repair_release_min=3.60_avg=3.65\n' >"$HISTORY_FILE"
  printf 'candidate_ip\tconsecutive_pass_days\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tlast_observed_epoch\tstatus\n' >"$WATCHLIST_FILE"
  for ip in 104.17.200.7 104.17.200.8; do
    printf '%s\t9\t5.0\t5.1\t2026-11-01 04:15:00\t%s\tretained\n' "$ip" "$TEST_EPOCH" >>"$WATCHLIST_FILE"
  done
  TEST_EPOCH=$((TEST_EPOCH + 86400))
  STAGING_FILE="$TEST_TMP/next-export.tsv"
  sed "s/1785297600/$TEST_EPOCH/g" "$APP_DIR/candidate-staging/sidecar-candidates.latest.tsv" >"$STAGING_FILE"
  build_canary_plan "$TRANSITION_NEXT_CURRENT" "$PLAN"
  [ "$(wc -l <"$PLAN")" -eq 4 ]
  [ "$(sed -n '2p' "$PLAN")" = "$(printf '104.17.200.5\t%s\tretained' "$TEST_EPOCH")" ]
  append_watch_result '2026-11-02 04:35:00' 104.17.200.5 "$TEST_EPOCH" 4.60 4.65 pass
  TEST_EPOCH=$((TEST_EPOCH + 600))
  QUALIFIED_FILE="$TEST_TMP/next-qualified.tsv"
  head -n 1 "$TRANSITION_COMPETITION" >"$QUALIFIED_FILE"
  printf '104.17.200.5\t5\t5\t4.60\t4.65\t2026-11-02 04:35:00\tcompetition_qualified\trouter_isolated_xray\n' >>"$QUALIFIED_FILE"
  PRIMARY_CANARY_HISTORY_FILE="$TEST_TMP/next-primary-history.tsv"
  cp "$TEST_TMP/primary-canary-history.tsv" "$PRIMARY_CANARY_HISTORY_FILE"
  printf '2026-11-02 04:36:00\t104.17.200.1\t%s\t3.90\t3.90\t3.90\t3.90\t200\t200\t20000000\t20000000\tlow\trouter_primary_isolated_xray\n' \
    "$((TEST_EPOCH - 250))" >>"$PRIMARY_CANARY_HISTORY_FILE"
  fixture_probes primary-qualify >"$primary_probes"
  review_candidates "$TRANSITION_QUALIFIED" "$PLAN" "$REVIEWED" "$BASELINES"
  build_primary_targets "$TRANSITION_NEXT_CURRENT" "$TRANSITION_PRIMARY" "$REVIEWED" "$TRANSITION_TARGETS"
  choose_pending_primary_target "$TRANSITION_NEXT_CURRENT" "$TRANSITION_TARGETS" "$PENDING"
  [ "$(cut -f1,2,6 "$PENDING")" = $'auto.example.test\t104.17.200.5\tdegraded_repair' ]
  append_watch_result '2026-11-02 04:38:00' 104.17.200.5 "$((TEST_EPOCH - 600))" 3.10 3.15 low
  review_candidates "$TRANSITION_QUALIFIED" "$PLAN" "$REVIEWED" "$BASELINES"
  build_primary_targets "$TRANSITION_NEXT_CURRENT" "$TRANSITION_PRIMARY" "$REVIEWED" "$TRANSITION_TARGETS"
  [[ "$PRIMARY_REPAIR_REQUIRED" -eq 1 && "$PRIMARY_REPAIR_READY" -eq 0 ]]
  build_canary_plan "$TRANSITION_NEXT_CURRENT" "$PLAN"
  if grep -Fq '104.17.200.5' "$PLAN"; then echo "spent reservation persisted" >&2; exit 1; fi
)

DUPLICATE_CURRENT="$TEST_TMP/duplicate-current.tsv"
printf 'auto.example.test\t104.17.153.15\nauto1.example.test\t104.17.153.15\nauto2.example.test\t104.17.134.190\nauto3.example.test\t104.17.135.183\nauto4.example.test\t104.17.153.186\n' >"$DUPLICATE_CURRENT"
DUPLICATE_PRIMARY="$TEST_TMP/duplicate-primary.tsv"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.153.15\t7\t7\t4.19\t4.32\t2026-08-19 04:16:01\tprimary_baseline_qualified\trouter_primary_isolated_xray\n104.17.134.190\t7\t7\t4.14\t4.40\t2026-08-19 04:16:13\tprimary_baseline_qualified\trouter_primary_isolated_xray\n' >"$DUPLICATE_PRIMARY"
DUPLICATE_COMPETITION="$TEST_TMP/duplicate-competition.tsv"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.135.183\t7\t7\t4.20\t4.38\t2026-08-19 04:15:27\tcompetition_qualified\trouter_isolated_xray\n104.17.153.186\t7\t7\t4.06\t4.33\t2026-08-19 04:15:38\tcompetition_qualified\trouter_isolated_xray\n' >"$DUPLICATE_COMPETITION"
build_primary_targets "$DUPLICATE_CURRENT" "$DUPLICATE_PRIMARY" "$DUPLICATE_COMPETITION" "$PRIMARY_TARGETS"
[ "$PRIMARY_BASELINE_READY" -eq 1 ] || { echo "duplicate primary repair was not accepted" >&2; exit 1; }
awk -F '\t' '$1=="auto.example.test" && $2=="104.17.153.15"{a=1} $1=="auto1.example.test" && $2=="104.17.135.183" && $5=="duplicate_repair"{b=1} $1=="auto2.example.test" && $2=="104.17.134.190"{c=1} END{exit(a&&b&&c)?0:1}' "$PRIMARY_TARGETS" \
  || { echo "duplicate primary repair target is wrong" >&2; exit 1; }

DUPLICATE_PRIMARY_CURRENT="$TEST_TMP/duplicate-primary-current.tsv"
printf 'auto.example.test\t104.17.153.15\nauto1.example.test\t104.17.153.15\nauto2.example.test\t104.17.134.190\nauto3.example.test\t104.17.129.81\nauto4.example.test\t104.17.153.15\n' >"$DUPLICATE_PRIMARY_CURRENT"
DUPLICATE_PRIMARY_QUALIFIED="$TEST_TMP/duplicate-primary-qualified.tsv"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.153.15\t6\t6\t4.26\t4.36\t2026-08-23 04:35:54\tprimary_baseline_qualified\trouter_primary_isolated_xray\n104.17.134.190\t6\t6\t4.14\t4.35\t2026-08-23 04:36:05\tprimary_baseline_qualified\trouter_primary_isolated_xray\n' >"$DUPLICATE_PRIMARY_QUALIFIED"
DUPLICATE_PRIMARY_COMPETITION="$TEST_TMP/duplicate-primary-competition.tsv"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.129.81\t3\t3\t4.27\t4.37\t2026-08-23 04:35:20\tcompetition_qualified\trouter_isolated_xray\n' >"$DUPLICATE_PRIMARY_COMPETITION"
build_primary_targets "$DUPLICATE_PRIMARY_CURRENT" "$DUPLICATE_PRIMARY_QUALIFIED" "$DUPLICATE_PRIMARY_COMPETITION" "$PRIMARY_TARGETS"
awk -F '\t' '$1=="auto.example.test" && $2=="104.17.153.15"{a=1} $1=="auto1.example.test" && $2=="104.17.129.81"{b=1} $1=="auto2.example.test" && $2=="104.17.134.190"{c=1} END{exit(a&&b&&c)?0:1}' "$PRIMARY_TARGETS" \
  || { echo "duplicate primary repair did not produce three distinct targets" >&2; exit 1; }

UNUSED_REPAIR_CURRENT="$TEST_TMP/unused-repair-current.tsv"
printf 'auto.example.test\t104.17.129.81\nauto1.example.test\t104.17.129.81\nauto2.example.test\t104.17.134.190\nauto3.example.test\t104.17.158.61\nauto4.example.test\t104.17.153.15\n' >"$UNUSED_REPAIR_CURRENT"
UNUSED_REPAIR_PRIMARY="$TEST_TMP/unused-repair-primary.tsv"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.129.81\t3\t3\t4.29\t4.33\t2026-08-27 04:36:02\tprimary_baseline_qualified\trouter_primary_isolated_xray\n104.17.134.190\t7\t7\t4.13\t4.36\t2026-08-27 04:36:13\tprimary_baseline_qualified\trouter_primary_isolated_xray\n104.17.153.15\t6\t6\t4.26\t4.40\t2026-08-26 04:35:53\tprimary_baseline_qualified\trouter_primary_isolated_xray\n' >"$UNUSED_REPAIR_PRIMARY"
UNUSED_REPAIR_COMPETITION="$TEST_TMP/unused-repair-competition.tsv"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.130.125\t7\t7\t4.14\t4.33\t2026-08-27 04:35:27\tcompetition_qualified\trouter_isolated_xray\n104.17.129.81\t4\t4\t4.27\t4.36\t2026-08-24 04:35:22\tcompetition_qualified\trouter_isolated_xray\n104.17.158.61\t3\t3\t4.23\t4.32\t2026-08-27 04:35:39\tcompetition_qualified\trouter_isolated_xray\n' >"$UNUSED_REPAIR_COMPETITION"
build_primary_targets "$UNUSED_REPAIR_CURRENT" "$UNUSED_REPAIR_PRIMARY" "$UNUSED_REPAIR_COMPETITION" "$PRIMARY_TARGETS"
awk -F '\t' '$1=="auto.example.test" && $2!=""{a=$2} $1=="auto1.example.test" && $2!=""{b=$2} $1=="auto2.example.test" && $2!=""{c=$2} END{exit(a!="" && b!="" && c!="" && a!=b && a!=c && b!=c)?0:1}' "$PRIMARY_TARGETS" \
  || { echo "duplicate repair did not produce three distinct primary targets" >&2; exit 1; }

FAILED_DUPLICATE_CURRENT="$TEST_TMP/failed-duplicate-current.tsv"
printf 'auto.example.test\t104.17.129.81\nauto1.example.test\t104.17.129.81\nauto2.example.test\t104.17.134.190\nauto3.example.test\t104.17.130.125\nauto4.example.test\t104.17.153.15\n' >"$FAILED_DUPLICATE_CURRENT"
FAILED_DUPLICATE_PRIMARY="$TEST_TMP/failed-duplicate-primary.tsv"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.134.190\t6\t6\t4.13\t4.33\t2026-08-29 04:36:09\tprimary_baseline_qualified\trouter_primary_isolated_xray\n104.17.153.15\t4\t4\t4.26\t4.41\t2026-08-26 04:35:53\tprimary_baseline_qualified\trouter_primary_isolated_xray\n' >"$FAILED_DUPLICATE_PRIMARY"
FAILED_DUPLICATE_COMPETITION="$TEST_TMP/failed-duplicate-competition.tsv"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.130.125\t6\t6\t4.14\t4.31\t2026-08-29 04:35:22\tcompetition_qualified\trouter_isolated_xray\n104.17.158.61\t4\t4\t4.11\t4.28\t2026-08-29 04:35:34\tcompetition_qualified\trouter_isolated_xray\n' >"$FAILED_DUPLICATE_COMPETITION"
build_primary_targets "$FAILED_DUPLICATE_CURRENT" "$FAILED_DUPLICATE_PRIMARY" "$FAILED_DUPLICATE_COMPETITION" "$PRIMARY_TARGETS"
[ "$PRIMARY_BASELINE_READY" -eq 1 ] || { echo "failed duplicate incumbent blocked safe primary repair" >&2; exit 1; }
choose_pending_primary_target "$FAILED_DUPLICATE_CURRENT" "$PRIMARY_TARGETS" "$PENDING"
[ ! -s "$PENDING" ] \
  || { echo "primary repair selected a candidate already occupied by a competition slot" >&2; exit 1; }

UNSAFE_SWAP_CURRENT="$TEST_TMP/unsafe-primary-swap-current.tsv"
printf 'auto.example.test\t104.17.153.15\nauto1.example.test\t104.17.129.81\nauto2.example.test\t104.17.134.190\nauto3.example.test\t104.17.130.125\nauto4.example.test\t104.17.153.186\n' >"$UNSAFE_SWAP_CURRENT"
UNSAFE_SWAP_PRIMARY="$TEST_TMP/unsafe-primary-swap-qualified.tsv"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.153.15\t6\t6\t4.26\t4.40\t2026-08-26 04:35:53\tprimary_baseline_qualified\trouter_primary_isolated_xray\n104.17.134.190\t6\t6\t4.13\t4.38\t2026-08-26 04:36:16\tprimary_baseline_qualified\trouter_primary_isolated_xray\n' >"$UNSAFE_SWAP_PRIMARY"
UNSAFE_SWAP_COMPETITION="$TEST_TMP/unsafe-primary-swap-competition.tsv"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.129.81\t4\t4\t4.27\t4.36\t2026-08-24 04:35:22\tcompetition_qualified\trouter_isolated_xray\n104.17.130.125\t6\t6\t4.25\t4.35\t2026-08-26 04:35:19\tcompetition_qualified\trouter_isolated_xray\n' >"$UNSAFE_SWAP_COMPETITION"
build_primary_targets "$UNSAFE_SWAP_CURRENT" "$UNSAFE_SWAP_PRIMARY" "$UNSAFE_SWAP_COMPETITION" "$PRIMARY_TARGETS"
choose_pending_primary_target "$UNSAFE_SWAP_CURRENT" "$PRIMARY_TARGETS" "$PENDING"
if awk -F '\t' '$2 == "104.17.129.81" {found=1} END {exit found ? 0 : 1}' "$PENDING"; then
  echo "primary planning allowed a one-record swap that creates a duplicate" >&2
  exit 1
fi

# Exercise the scheduled entry's planning path with all external I/O stubbed.
(
  TEST_EPOCH=1785299400
  GATE_SCRIPT=/bin/true
  LOCK_FILE="$TEST_TMP/run.lock"
  WATCHLIST_FILE="$TEST_TMP/run-watchlist.tsv"
  PRIMARY_QUALIFIED_FILE="$TEST_TMP/run-primary.tsv"
  cp "$PRIMARY_QUALIFIED" "$PRIMARY_QUALIFIED_FILE"
  printf '104.17.9.9\t5\t5\t8.00\t8.10\t2026-07-28 04:15:00\tprimary_baseline_qualified\trouter_primary_isolated_xray\n' >>"$PRIMARY_QUALIFIED_FILE"
  QUALIFIED_FILE="$PROMOTION_QUALIFIED"
  CANARY_HISTORY_FILE="$TEST_TMP/run-canary-history.tsv"
  head -n 1 "$APP_DIR/router-candidate-canary-history.tsv" >"$CANARY_HISTORY_FILE"
  append_watch_result '2026-07-29 04:16:00' 104.17.1.10 1785297600 5.10 5.20 pass
  append_watch_result '2026-07-29 04:17:00' 104.17.1.11 1785297600 4.90 5.00 pass
  original_staging="$STAGING_FILE"
  STAGING_FILE="$TEST_TMP/run-staging.tsv"
  CFIP_AUTO_SYNC_APPLY=0; CFIP_AUTO_SYNC_PRIMARY_PROMOTION_APPLY=0
  load_config() { :; }; need_cmd() { :; }; flock() { :; }
  main_project_lock_busy() { return 1; }
  snapshot_xray_pids() { echo 1; }; snapshot_xray_listeners() { echo 1070; }
  sha256sum() { echo fixture; }; http_gate() { :; }; pull_export() { :; }
  collect_current_records() { cp "$PROMOTION_CURRENT" "$1"; }
  check_primary_plan() (
    trap 'rm -rf "$TMP_DIR"' EXIT
    # Exercise both real history readers while keeping the fixture aggregate tables.
    export -f fixture_probes
    export TEST_EPOCH ROOT TEST_TMP APP_DIR CANARY_HISTORY_FILE PRIMARY_CANARY_HISTORY_FILE
    GATE_SCRIPT="$TEST_TMP/test-gate"
    printf '#!/usr/bin/env bash\ncase "$1" in qualify|primary-qualify) fixture_probes "$1";; esac\n' >"$GATE_SCRIPT"
    chmod +x "$GATE_SCRIPT"
    run_sync
    [ "$PRIMARY_BASELINE_READY" -eq 1 ] || { echo "current primary baselines were lost" >&2; exit 1; }
    if grep -Fq '104.17.9.9' "$TMP_DIR/primary-targets.tsv"; then
      echo "a former primary was nominated from its old baseline" >&2; exit 1
    fi
    [ "$(awk -F '\t' '$5=="challenger"{n++} END{print n+0}' "$TMP_DIR/primary-targets.tsv")" = "$1" ] \
      || { echo "unexpected primary nominations for $2" >&2; exit 1; }
    [ "$(awk 'NR>1{n++} END{print n+0}' "$TMP_DIR/reviewed-competition.tsv")" = "$3" ] \
      || { echo "unexpected reviewed competition set for $2" >&2; exit 1; }
  )
  head -n 1 "$original_staging" >"$STAGING_FILE"
  check_primary_plan 0 empty_export 0
  cp "$original_staging" "$STAGING_FILE"
  TEST_EPOCH=$((1785297600 + CFIP_AUTO_SYNC_EXPORT_MAX_AGE_SECONDS))
  check_primary_plan 0 same_export_without_new_review 0
  replayed_at="$(date -d "@$TEST_EPOCH" '+%F %T')"
  append_watch_result "$replayed_at" 104.17.1.10 1785297600 5.10 5.20 pass
  append_watch_result "$replayed_at" 104.17.1.11 1785297600 4.90 5.00 pass
  sed -E "s/2026-07-29 04:1[67]:00/$replayed_at/g" "$PROMOTION_QUALIFIED" >"$TEST_TMP/replayed-qualification.tsv"
  QUALIFIED_FILE="$TEST_TMP/replayed-qualification.tsv"
  check_primary_plan 1 fresh_export_at_limit 2
  TEST_EPOCH=$((TEST_EPOCH + 1))
  # The same export is probed again now. Its new observation cannot renew the source epoch.
  replayed_at="$(date -d "@$TEST_EPOCH" '+%F %T')"
  append_watch_result "$replayed_at" 104.17.1.10 1785297600 5.10 5.20 pass
  append_watch_result "$replayed_at" 104.17.1.11 1785297600 4.90 5.00 pass
  sed -E "s/2026-07-29 04:1[67]:00/$replayed_at/g" "$PROMOTION_QUALIFIED" >"$TEST_TMP/replayed-qualification.tsv"
  QUALIFIED_FILE="$TEST_TMP/replayed-qualification.tsv"
  check_primary_plan 0 expired_replay 0
)

GATE_SCRIPT="$ROOT/router-candidate-gate.sh"
WATCHLIST_FILE="$APP_DIR/router-candidate-watchlist.tsv"
CANARY_HISTORY_FILE="$APP_DIR/router-candidate-canary-history.tsv"
CFIP_AUTO_SYNC_WATCHLIST_MAX_AGE_SECONDS=172800
WATCH_STAGING="$APP_DIR/candidate-staging/watchlist.tsv"
WATCH_PLAN="$TEST_TMP/watch-plan.tsv"
WATCH_QUALIFIED="$APP_DIR/watch-qualified.tsv"
STAGING_FILE="$WATCH_STAGING"
QUALIFIED_FILE="$WATCH_QUALIFIED"
TEST_EPOCH="$(date -d '2026-08-01 04:00:00' +%s)"
write_watch_staging() {
  local epoch="$1" first="$2" second="$3" third="$4"
  printf '%s\n' 'schema_version	exported_epoch	observed_at	candidate_ip	direct_MBps	round1_MBps	round2_MBps	min_MBps	avg_MBps	http1	http2	status	path_mode	candidate_tier' >"$WATCH_STAGING"
  for ip in "$first" "$second" "$third"; do
    printf 'cfip-sidecar-candidates-v2\t%s\t2026-08-01 03:30:00\t%s\t9.00\t4.20\t4.10\t4.10\t4.15\t200\t200\tlow\tsidecar_proxy\tobservation\n' "$epoch" "$ip" >>"$WATCH_STAGING"
  done
}
printf 'observed_at\tcandidate_ip\tsource_export_epoch\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\tpath_mode\n' >"$CANARY_HISTORY_FILE"

write_watch_staging "$TEST_EPOCH" 104.17.2.20 104.17.2.21 104.17.2.22
build_canary_plan "$CURRENT" "$WATCH_PLAN"
[ "$(awk 'END {print NR-1}' "$WATCH_PLAN")" -eq 3 ] || { echo "day-one canary count is not three" >&2; exit 1; }
awk -F '\t' 'NR>1 && $3!="staging"{bad=1} END{exit bad?1:0}' "$WATCH_PLAN" \
  || { echo "day-one plan did not contain only new candidates" >&2; exit 1; }
append_watch_result '2026-08-01 04:15:00' 104.17.2.20 "$TEST_EPOCH" 4.50 4.60 pass
append_watch_result '2026-08-01 04:16:00' 104.17.2.21 "$TEST_EPOCH" 4.30 4.40 pass
append_watch_result '2026-08-01 04:17:00' 104.17.2.22 "$TEST_EPOCH" 4.10 4.20 pass
refresh_watchlist "$WATCH_PLAN"
awk -F '\t' '$1=="104.17.2.20" && $2==1{a=1} $1=="104.17.2.21" && $2==1{b=1} END{exit(a&&b)?0:1}' "$WATCHLIST_FILE" \
  || { echo "day-one watchlist did not retain the best two candidates" >&2; exit 1; }
[ "$(awk 'END {print NR-1}' "$WATCHLIST_FILE")" -eq 2 ] || { echo "watchlist exceeded two entries" >&2; exit 1; }

TEST_EPOCH=$((TEST_EPOCH + 86400))
write_watch_staging "$TEST_EPOCH" 104.17.2.20 104.17.2.23 104.17.2.24
build_canary_plan "$CURRENT" "$WATCH_PLAN"
awk -F '\t' 'NR==2 && $1=="104.17.2.20" && $3=="retained"{a=1} NR==3 && $1=="104.17.2.21" && $3=="retained"{b=1} NR==4 && $1=="104.17.2.23" && $3=="staging"{c=1} END{exit(a&&b&&c)?0:1}' "$WATCH_PLAN" \
  || { echo "day-two plan is not two retained plus one new candidate" >&2; exit 1; }
[ "$(awk 'END {print NR-1}' "$WATCH_PLAN")" -eq 3 ] || { echo "day-two plan exceeded three candidates" >&2; exit 1; }
append_watch_result '2026-08-02 04:15:00' 104.17.2.20 "$TEST_EPOCH" 4.40 4.50 pass
append_watch_result '2026-08-02 04:16:00' 104.17.2.21 "$TEST_EPOCH" 4.20 4.30 pass
append_watch_result '2026-08-02 04:17:00' 104.17.2.23 "$TEST_EPOCH" 4.80 4.90 pass
refresh_watchlist "$WATCH_PLAN"
awk -F '\t' '$1=="104.17.2.20" && $2==2{a=1} $1=="104.17.2.21" && $2==2{b=1} END{exit(a&&b)?0:1}' "$WATCHLIST_FILE" \
  || { echo "streak priority did not preserve both day-two challengers" >&2; exit 1; }

TEST_EPOCH=$((TEST_EPOCH + 86400))
write_watch_staging "$TEST_EPOCH" 104.17.2.25 104.17.2.26 104.17.2.27
build_canary_plan "$CURRENT" "$WATCH_PLAN"
append_watch_result '2026-08-03 04:15:00' 104.17.2.20 "$TEST_EPOCH" 4.35 4.45 pass
append_watch_result '2026-08-03 04:16:00' 104.17.2.21 "$TEST_EPOCH" 4.15 4.25 pass
append_watch_result '2026-08-03 04:17:00' 104.17.2.25 "$TEST_EPOCH" 4.90 5.00 pass
refresh_watchlist "$WATCH_PLAN"
printf 'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode\n104.17.2.20\t3\t3\t4.35\t4.52\t2026-08-03 04:15:00\tcompetition_qualified\trouter_isolated_xray\n104.17.2.21\t3\t3\t4.15\t4.32\t2026-08-03 04:16:00\tcompetition_qualified\trouter_isolated_xray\n104.17.2.99\t9\t9\t9.00\t9.00\t2026-08-03 04:17:00\tcompetition_qualified\trouter_isolated_xray\n' >"$WATCH_QUALIFIED"
TEST_EPOCH=$((TEST_EPOCH + 1800))
review_candidates "$TEST_TMP/watch-qualified-current.tsv" "$WATCH_PLAN" "$REVIEWED" "$BASELINES"
[ "$(awk 'END {print NR}' "$TEST_TMP/watch-qualified-current.tsv")" -eq 2 ] \
  || { echo "current-cycle qualification did not return exactly two candidates" >&2; exit 1; }
if awk -F '\t' '$1=="104.17.2.99"{found=1} END{exit found?0:1}' "$TEST_TMP/watch-qualified-current.tsv"; then
  echo "orphaned old qualification entered the current DNS plan" >&2; exit 1
fi

TEST_EPOCH=$((TEST_EPOCH + 86400))
write_watch_staging "$TEST_EPOCH" 104.17.2.26 104.17.2.27 104.17.2.28
build_canary_plan "$CURRENT" "$WATCH_PLAN"
append_watch_result '2026-08-04 04:15:00' 104.17.2.20 "$TEST_EPOCH" 3.20 3.30 low
append_watch_result '2026-08-04 04:16:00' 104.17.2.21 "$TEST_EPOCH" 4.10 4.20 pass
append_watch_result '2026-08-04 04:17:00' 104.17.2.26 "$TEST_EPOCH" 4.70 4.80 pass
refresh_watchlist "$WATCH_PLAN"
if awk -F '\t' '$1=="104.17.2.20"{found=1} END{exit found?0:1}' "$WATCHLIST_FILE"; then
  echo "failed retained candidate was not evicted" >&2; exit 1
fi
awk -F '\t' '$1=="104.17.2.21"{found=1} END{exit found?0:1}' "$WATCHLIST_FILE" \
  || { echo "healthy retained candidate was lost" >&2; exit 1; }
awk -F '\t' '$1=="104.17.2.26"{found=1} END{exit found?0:1}' "$WATCHLIST_FILE" \
  || { echo "new replacement candidate was not retained" >&2; exit 1; }

CONFIG_FILE="$TEST_TMP/config.env"; AUTO_CONFIG_FILE="$TEST_TMP/auto.env"
cat >"$CONFIG_FILE" <<'DATA'
CF_API_TOKEN=dummy
CF_ZONE_ID=dummy
CF_RECORD_NAMES="auto.example.test auto1.example.test auto2.example.test auto3.example.test auto4.example.test"
DATA
cat >"$AUTO_CONFIG_FILE" <<'DATA'
CFIP_AUTO_SYNC_APPLY=0
CFIP_AUTO_SYNC_RECORDS="auto3.example.test auto4.example.test"
CFIP_AUTO_SYNC_PRIMARY_RECORDS="auto.example.test auto1.example.test auto2.example.test"
CFIP_AUTO_SYNC_MAX_CANARIES=3
CFIP_AUTO_SYNC_MIN_MBPS=3.5
CFIP_AUTO_SYNC_PRIMARY_MIN_MBPS=4.0
CFIP_AUTO_SYNC_PRIMARY_IMPROVEMENT_PERCENT=25
CFIP_AUTO_SYNC_PRIMARY_PROMOTION_APPLY=0
DATA
load_config
sed 's/PRIMARY_PROMOTION_APPLY=0/PRIMARY_PROMOTION_APPLY=1/' "$AUTO_CONFIG_FILE" >"$TEST_TMP/enabled.env"
if ! (AUTO_CONFIG_FILE="$TEST_TMP/enabled.env" load_config >/dev/null 2>&1); then
  echo "authorized primary promotion apply value was rejected" >&2; exit 1
fi
sed 's/PRIMARY_PROMOTION_APPLY=0/PRIMARY_PROMOTION_APPLY=2/' "$AUTO_CONFIG_FILE" >"$TEST_TMP/unsafe.env"
if (AUTO_CONFIG_FILE="$TEST_TMP/unsafe.env" load_config >/dev/null 2>&1); then
  echo "invalid primary promotion apply value was accepted" >&2; exit 1
fi
sed 's/MAX_CANARIES=3/MAX_CANARIES=4/' "$AUTO_CONFIG_FILE" >"$TEST_TMP/too-many.env"
if (AUTO_CONFIG_FILE="$TEST_TMP/too-many.env" load_config >/dev/null 2>&1); then
  echo "more than three canaries were accepted" >&2; exit 1
fi
sed 's/MIN_MBPS=3.5/MIN_MBPS=3.4/' "$AUTO_CONFIG_FILE" >"$TEST_TMP/below-floor.env"
if (AUTO_CONFIG_FILE="$TEST_TMP/below-floor.env" load_config >/dev/null 2>&1); then
  echo "competition threshold below 3.5 MB/s was accepted" >&2; exit 1
fi

CF_API_TOKEN=dummy
CF_ZONE_ID=dummy
CF_REQUEST_TEST_OUTPUT="$TEST_TMP/cf-response.json"
CF_REQUEST_TEST_COUNTER="$TEST_TMP/curl-attempts"
: >"$CF_REQUEST_TEST_COUNTER"
curl() {
  local attempts
  cat >/dev/null
  printf 'x\n' >>"$CF_REQUEST_TEST_COUNTER"
  attempts="$(wc -l <"$CF_REQUEST_TEST_COUNTER")"
  if [ "$attempts" -lt 3 ]; then
    return 6
  fi
  printf '{"success":true,"result":[{"content":"104.17.1.10"}]}\n' >"$CF_REQUEST_TEST_OUTPUT"
  printf '200'
}
sleep() { :; }
jq() {
  local last=""
  for last in "$@"; do :; done
  grep -q '"success":true' "$last"
}
cf_get_record auto.example.test "$CF_REQUEST_TEST_OUTPUT"
[ "$(wc -l <"$CF_REQUEST_TEST_COUNTER")" -eq 3 ] \
  || { echo "Cloudflare transport retry count is wrong" >&2; exit 1; }

CF_REQUEST_TEST_JQ_MARKER="$TEST_TMP/jq-after-failure"
cf_request() { return 1; }
jq() { : >"$CF_REQUEST_TEST_JQ_MARKER"; return 0; }
if cf_get_record auto.example.test "$TEST_TMP/missing-response.json"; then
  echo "Cloudflare GET failure was not propagated" >&2; exit 1
fi
[ ! -e "$CF_REQUEST_TEST_JQ_MARKER" ] \
  || { echo "jq ran after a failed Cloudflare request" >&2; exit 1; }

HTTP_GATE_TEST_COUNTER="$TEST_TMP/http-gate-attempts"
: >"$HTTP_GATE_TEST_COUNTER"
curl() {
  local attempts url="$*"
  printf 'x\n' >>"$HTTP_GATE_TEST_COUNTER"
  attempts="$(wc -l <"$HTTP_GATE_TEST_COUNTER")"
  if [ "$attempts" -le 2 ]; then
    return 28
  fi
  printf '204'
}
http_gate \
  || { echo "HTTP gate did not recover from a transient failure" >&2; exit 1; }
[ "$(wc -l <"$HTTP_GATE_TEST_COUNTER")" -eq 4 ] \
  || { echo "HTTP gate retry count is wrong" >&2; exit 1; }

EXPORT_KEY="$TEST_TMP/export-key"
EXPORT_KNOWN_HOSTS="$TEST_TMP/known_hosts"
touch "$EXPORT_KEY" "$EXPORT_KNOWN_HOSTS"
SSH_KEY="$EXPORT_KEY"
SSH_KNOWN_HOSTS="$EXPORT_KNOWN_HOSTS"
die() { return 1; }
SYNC_FAILURE_DETAIL=""
if pull_export "$TEST_TMP/export.tsv"; then
  echo "invalid known_hosts path was not rejected" >&2; exit 1
fi
[ "$SYNC_FAILURE_DETAIL" = export_known_hosts_path_invalid ] \
  || { echo "known_hosts path failure reason was not captured" >&2; exit 1; }

echo "sidecar auto sync plan test passed"
grep -Fq 'HTTP_GATE_GOOGLE' "$ROOT/sidecar-auto-sync.sh"
grep -Fq 'HTTP_GATE_YOUTUBE' "$ROOT/sidecar-auto-sync.sh"
grep -Fq 'http_google=' "$ROOT/sidecar-auto-sync.sh"
grep -Fq 'http_youtube=' "$ROOT/sidecar-auto-sync.sh"
grep -Fq 'CFIP_AUTO_SYNC_RESERVE_ENABLED' "$ROOT/sidecar-auto-sync.sh"
grep -Fq 'read-cfip-reserve-export' "$ROOT/sidecar-auto-sync.example.env"
grep -Fq 'emergency-reserve' "$ROOT/sidecar-auto-sync.sh"
