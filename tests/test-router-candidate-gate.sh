#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
SCRIPT="$ROOT/router-candidate-gate.sh"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT
mkdir -p "$TMP_DIR/bin"
printf '#!/usr/bin/env sh\nexit 0\n' >"$TMP_DIR/bin/flock"
chmod +x "$TMP_DIR/bin/flock"
export PATH="$TMP_DIR/bin:$PATH"
export APP_DIR="$TMP_DIR/app"
export CONFIG_FILE="$TMP_DIR/missing.env"
export CFIP_CANDIDATE_GATE_LOCK="$TMP_DIR/gate.lock"
V1_HEADER=$'schema_version\texported_epoch\tobserved_at\tcandidate_ip\tdirect_MBps\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tstatus\tpath_mode'
V2_HEADER=$'schema_version\texported_epoch\tobserved_at\tcandidate_ip\tdirect_MBps\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tstatus\tpath_mode\tcandidate_tier'
NOW="$(date +%s)"
OBSERVED_AT="$(date '+%F %T')"

write_v1() {
  printf '%s\ncfip-sidecar-candidates-v1\t%s\t%s\t%s\t9.00\t%s\t%s\t%s\t%s\t200\t200\tpass\tsidecar_proxy\n' \
    "$V1_HEADER" "$2" "$OBSERVED_AT" "$3" "$4" "$5" "$6" "$7" >"$1"
}
write_v2() {
  printf '%s\ncfip-sidecar-candidates-v2\t%s\t%s\t%s\t9.00\t%s\t%s\t%s\t%s\t200\t200\t%s\tsidecar_proxy\t%s\n' \
    "$V2_HEADER" "$2" "$OBSERVED_AT" "$3" "$4" "$5" "$6" "$7" "$8" "$9" >"$1"
}

V1="$TMP_DIR/v1.tsv"; V2="$TMP_DIR/v2.tsv"
write_v1 "$V1" "$NOW" 104.17.1.10 6.80 6.70 6.70 6.75
bash "$SCRIPT" import "$V1" | grep -q 'count=1; staging only'
write_v2 "$V2" "$NOW" 104.17.1.11 4.20 4.00 4.00 4.10 low observation
bash "$SCRIPT" import "$V2" | grep -q 'count=1; staging only'
bash "$SCRIPT" list | grep -q $'^104.17.1.11\t4.00\t4.10\t'
STAGED="$APP_DIR/candidate-staging/sidecar-candidates.latest.tsv"
BASELINE_SHA="$(sha256sum "$STAGED" | awk '{print $1}')"
bash "$SCRIPT" validate-candidate 104.17.1.12
if bash "$SCRIPT" validate-candidate 203.0.113.9 >/dev/null 2>&1; then
  echo "non-Cloudflare validate-candidate input was accepted" >&2; exit 1
fi
ALLOWED="$TMP_DIR/allowed.tsv"
printf 'candidate_ip\tsource_export_epoch\tsource\n104.17.1.12\t%s\tretained\n' "$NOW" >"$ALLOWED"
(
  export CFIP_ROUTER_CANARY_ALLOWED_FILE="$ALLOWED"
  # shellcheck disable=SC1090
  . "$SCRIPT"
  load_config
  [ "$(candidate_from_staging 104.17.1.12)" = 104.17.1.12 ]
  [ "$(candidate_source_epoch 104.17.1.12)" = "$NOW" ]
) || { echo "retained candidate allowlist was not accepted" >&2; exit 1; }
printf 'candidate_ip\tsource_export_epoch\tsource\n104.17.1.12\t%s\tretained\n' "$((NOW-1))" >"$TMP_DIR/wrong-epoch.tsv"
if (
  export CFIP_ROUTER_CANARY_ALLOWED_FILE="$TMP_DIR/wrong-epoch.tsv"
  # shellcheck disable=SC1090
  . "$SCRIPT"
  load_config
  candidate_from_staging 104.17.1.12 >/dev/null
) 2>/dev/null; then
  echo "allowlist detached from the current export was accepted" >&2; exit 1
fi

expect_reject() {
  if bash "$SCRIPT" import "$2" >"$TMP_DIR/$1.out" 2>&1; then echo "$1 unexpectedly passed" >&2; exit 1; fi
  [ "$(sha256sum "$STAGED" | awk '{print $1}')" = "$BASELINE_SHA" ] || { echo "$1 changed staging" >&2; exit 1; }
}
write_v2 "$TMP_DIR/stale.tsv" "$((NOW-172801))" 104.17.1.12 4.20 4.00 4.00 4.10 low observation
expect_reject stale "$TMP_DIR/stale.tsv"
write_v2 "$TMP_DIR/auto-sync-stale.tsv" "$((NOW-21601))" 104.17.1.12 4.20 4.00 4.00 4.10 low observation
if CFIP_IMPORT_MAX_AGE_SECONDS=21600 bash "$SCRIPT" import "$TMP_DIR/auto-sync-stale.tsv" \
  >"$TMP_DIR/auto_sync_stale.out" 2>&1; then
  echo "auto-sync stale export unexpectedly passed" >&2
  exit 1
fi
[ "$(sha256sum "$STAGED" | awk '{print $1}')" = "$BASELINE_SHA" ] \
  || { echo "auto-sync stale import changed staging" >&2; exit 1; }
write_v2 "$TMP_DIR/non-cf.tsv" "$NOW" 203.0.113.9 4.20 4.00 4.00 4.10 low observation
expect_reject non_cf "$TMP_DIR/non-cf.tsv"
write_v2 "$TMP_DIR/below-floor.tsv" "$NOW" 104.17.1.12 3.50 3.40 3.40 3.45 low observation
expect_reject below_floor "$TMP_DIR/below-floor.tsv"
write_v2 "$TMP_DIR/bad-tier.tsv" "$NOW" 104.17.1.12 4.20 4.00 4.00 4.10 pass excellent
expect_reject bad_tier "$TMP_DIR/bad-tier.tsv"
write_v2 "$TMP_DIR/bad-math.tsv" "$NOW" 104.17.1.12 4.20 4.00 4.20 4.10 low observation
expect_reject bad_math "$TMP_DIR/bad-math.tsv"
{ printf '%s\n' "$V2_HEADER"; tail -n 1 "$V2"; tail -n 1 "$V2"; } >"$TMP_DIR/duplicate.tsv"
expect_reject duplicate "$TMP_DIR/duplicate.tsv"
sed '1s/$/\tprofile_sha256/' "$V2" >"$TMP_DIR/secret-header.tsv"
expect_reject secret_header "$TMP_DIR/secret-header.tsv"
printf 'CFIP_ROUTER_CANARY_MIN_MBPS=3.4\n' >"$TMP_DIR/unsafe.env"
CONFIG_FILE="$TMP_DIR/unsafe.env" expect_reject unsafe_threshold "$V2"

printf '%s\n' "$V2_HEADER" >"$TMP_DIR/empty.tsv"
bash "$SCRIPT" import "$TMP_DIR/empty.tsv" | grep -q 'count=0; staging only'
[ "$(wc -l < "$STAGED")" -eq 1 ] || { echo "empty staging queue must contain only header" >&2; exit 1; }
bash "$SCRIPT" import "$V2" >/dev/null

HISTORY="$APP_DIR/router-candidate-canary-history.tsv"
QUALIFIED="$APP_DIR/router-candidate-competition-qualified.tsv"
export TZ=UTC
export REAL_DATE="$(command -v date)"
cat >"$TMP_DIR/bin/date" <<'EOF'
#!/bin/sh
if [ "$1" = +%s ] && [ -n "${TEST_NOW:-}" ]; then echo "$TEST_NOW"; else exec "$REAL_DATE" "$@"; fi
EOF
chmod +x "$TMP_DIR/bin/date"
freeze_history_clock() {
  NOW="$(date -d "$1" +%s)"
  export TEST_NOW="$NOW"
}
freeze_history_clock '2024-01-06 03:40:00'
printf 'observed_at\tcandidate_ip\tsource_export_epoch\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\tpath_mode\n' >"$HISTORY"
add_history() {
  printf '%s\t104.17.1.10\t%s\t%s\t%s\t%s\t%s\t200\t200\t20000000\t20000000\t%s\trouter_isolated_xray\n' \
    "$1" "$2" "$3" "$4" "$5" "$6" "$7" >>"$HISTORY"
}
REPEATED_EPOCH="$((NOW-432000))"
add_history "2024-01-01 03:40:00" "$REPEATED_EPOCH" 4.30 4.20 4.20 4.25 pass
add_history "2024-01-02 03:40:00" "$REPEATED_EPOCH" 4.30 4.20 4.20 4.25 pass
add_history "2024-01-03 03:40:00" "$REPEATED_EPOCH" 4.30 4.20 4.20 4.25 pass
bash "$SCRIPT" qualify | grep -q 'competition_qualified_count=0'
[ "$(awk 'END {print NR}' "$QUALIFIED")" -eq 1 ] \
  || { echo "one Sidecar export was counted as three qualification days" >&2; exit 1; }
add_history "2024-01-03 03:41:00" "$((REPEATED_EPOCH+172800))" 4.30 4.20 4.20 4.25 pass
add_history "2024-01-03 03:42:00" "$((REPEATED_EPOCH+172860))" 4.30 4.20 4.20 4.25 pass
bash "$SCRIPT" qualify | grep -q 'competition_qualified_count=0' \
  || { echo "extra exports on day three supplied day twos missing independent export" >&2; exit 1; }

printf 'observed_at\tcandidate_ip\tsource_export_epoch\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\tpath_mode\n' >"$HISTORY"
add_history "2024-01-01 03:40:00" "$((NOW-432000))" 4.10 4.00 4.00 4.05 pass
add_history "2024-01-02 03:40:00" "$((NOW-345600))" 4.20 4.10 4.10 4.15 pass
add_history "2024-01-03 03:40:00" "$((NOW-259200))" 3.40 3.30 3.30 3.35 low
add_history "2024-01-04 03:40:00" "$((NOW-172800))" 4.10 4.00 4.00 4.05 pass
add_history "2024-01-05 03:40:00" "$((NOW-86400))" 4.20 4.10 4.10 4.15 pass
bash "$SCRIPT" qualify | grep -q 'competition_qualified_count=0'
add_history "2024-01-06 03:40:00" "$NOW" 4.30 4.20 4.20 4.25 pass
bash "$SCRIPT" qualify | grep -q 'competition_qualified_count=1'
awk -F '\t' '$1=="104.17.1.10" && $2==3 && $3==3 && $4==4.00 && $7=="competition_qualified" {ok=1} END{exit ok?0:1}' "$QUALIFIED" \
  || { echo "consecutive three-day qualification failed" >&2; exit 1; }

printf 'observed_at\tcandidate_ip\tsource_export_epoch\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\tpath_mode\n' >"$HISTORY"
add_history "2024-01-01 03:40:00" "$((NOW-432000))" 4.30 4.20 4.20 4.25 pass
add_history "2024-01-02 03:40:00" "$((NOW-345600))" 4.30 4.20 4.20 4.25 pass
add_history "2024-01-04 03:40:00" "$((NOW-172800))" 4.30 4.20 4.20 4.25 pass
add_history "2024-01-06 03:40:00" "$NOW" 4.30 4.20 4.20 4.25 pass
bash "$SCRIPT" qualify | grep -q 'competition_qualified_count=0'
[ "$(awk 'END {print NR}' "$QUALIFIED")" -eq 1 ] \
  || { echo "a missing calendar day must break consecutive qualification" >&2; exit 1; }
add_history "2024-01-03 03:40:00" "$((NOW-259200))" 4.30 4.20 4.20 4.25 pass
add_history "2024-01-05 03:40:00" "$((NOW-86400))" 4.30 4.20 4.20 4.25 pass
bash "$SCRIPT" qualify | grep -q 'competition_qualified_count=1'
awk -F '\t' '$1=="104.17.1.10" && $2==6 && $3==6 {ok=1} END{exit ok?0:1}' "$QUALIFIED" \
  || { echo "qualification did not recover after the missing day was restored" >&2; exit 1; }

printf 'observed_at\tcandidate_ip\tsource_export_epoch\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\tpath_mode\n' >"$HISTORY"
freeze_history_clock '2024-03-01 03:40:00'
add_history "2024-02-28 03:40:00" "$((NOW-172800))" 4.30 4.20 4.20 4.25 pass
add_history "2024-02-29 03:40:00" "$((NOW-86400))" 4.30 4.20 4.20 4.25 pass
add_history "2024-03-01 03:40:00" "$NOW" 4.30 4.20 4.20 4.25 pass
bash "$SCRIPT" qualify | grep -q 'competition_qualified_count=1'
awk -F '\t' '$1=="104.17.1.10" && $2==3 {ok=1} END{exit ok?0:1}' "$QUALIFIED" \
  || { echo "valid leap day did not count as a calendar day" >&2; exit 1; }

printf 'observed_at\tcandidate_ip\tsource_export_epoch\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\tpath_mode\n' >"$HISTORY"
freeze_history_clock '2026-03-02 03:40:00'
add_history "2026-02-27 03:40:00" "$((NOW-259200))" 4.30 4.20 4.20 4.25 pass
add_history "2026-02-28 03:40:00" "$((NOW-172800))" 4.30 4.20 4.20 4.25 pass
add_history "2026-02-29 03:40:00" "$((NOW-86400))" 4.30 4.20 4.20 4.25 pass
add_history "2026-03-02 03:40:00" "$NOW" 4.30 4.20 4.20 4.25 pass
bash "$SCRIPT" qualify | grep -q 'competition_qualified_count=0'
[ "$(awk 'END {print NR}' "$QUALIFIED")" -eq 1 ] \
  || { echo "non-leap February 29 incorrectly contributed to qualification" >&2; exit 1; }

printf 'observed_at\tcandidate_ip\tsource_export_epoch\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\tpath_mode\n' >"$HISTORY"
freeze_history_clock '2026-05-02 03:40:00'
add_history "2026-04-29 03:40:00" "$((NOW-259200))" 4.30 4.20 4.20 4.25 pass
add_history "2026-04-30 03:40:00" "$((NOW-172800))" 4.30 4.20 4.20 4.25 pass
add_history "2026-04-31 03:40:00" "$((NOW-86400))" 4.30 4.20 4.20 4.25 pass
add_history "2026-05-02 03:40:00" "$NOW" 4.30 4.20 4.20 4.25 pass
bash "$SCRIPT" qualify | grep -q 'competition_qualified_count=0'
[ "$(awk 'END {print NR}' "$QUALIFIED")" -eq 1 ] \
  || { echo "invalid month day incorrectly contributed to qualification" >&2; exit 1; }

printf 'observed_at\tcandidate_ip\tsource_export_epoch\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\tpath_mode\n' >"$HISTORY"
add_history "0000-12-31 03:40:00" "$((NOW-172800))" 4.30 4.20 4.20 4.25 pass
add_history "0001-01-01 03:40:00" "$((NOW-86400))" 4.30 4.20 4.20 4.25 pass
add_history "0001-01-02 03:40:00" "$NOW" 4.30 4.20 4.20 4.25 pass
bash "$SCRIPT" qualify | grep -q 'competition_qualified_count=0'
[ "$(awk 'END {print NR}' "$QUALIFIED")" -eq 1 ] \
  || { echo "year zero incorrectly contributed to qualification" >&2; exit 1; }

PRIMARY_HISTORY="$APP_DIR/router-primary-canary-history.tsv"
PRIMARY_QUALIFIED="$APP_DIR/router-primary-baseline-qualified.tsv"
printf 'observed_at\tcandidate_ip\tsource_export_epoch\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\tpath_mode\n' >"$PRIMARY_HISTORY"
add_primary_history() {
  printf '%s\t104.17.2.20\t%s\t%s\t%s\t%s\t%s\t200\t200\t20000000\t20000000\t%s\trouter_primary_isolated_xray\n' \
    "$1" "$2" "$3" "$4" "$5" "$6" "$7" >>"$PRIMARY_HISTORY"
}
freeze_history_clock '2024-01-03 04:20:00'
add_primary_history "2024-01-01 04:20:00" "$((NOW-172800))" 4.30 4.20 4.20 4.25 pass
add_primary_history "2024-01-02 04:20:00" "$((NOW-86400))" 4.40 4.30 4.30 4.35 pass
bash "$SCRIPT" primary-qualify | grep -q 'primary_baseline_qualified_count=0'
add_primary_history "2024-01-03 04:20:00" "$NOW" 4.50 4.40 4.40 4.45 pass
bash "$SCRIPT" primary-qualify | grep -q 'primary_baseline_qualified_count=1'
awk -F '\t' '$1=="104.17.2.20" && $2==3 && $3==3 && $4==4.20 && $7=="primary_baseline_qualified" && $8=="router_primary_isolated_xray" {ok=1} END{exit ok?0:1}' "$PRIMARY_QUALIFIED" \
  || { echo "primary three-day baseline qualification failed" >&2; exit 1; }

cp "$PRIMARY_HISTORY" "$TMP_DIR/three-days.tsv"
for command in qualify primary-qualify reserve-qualify; do
  case "$command" in
    qualify) history="$HISTORY"; path=router_isolated_xray; table="$QUALIFIED" ;;
    primary-qualify) history="$PRIMARY_HISTORY"; path=router_primary_isolated_xray; table="$PRIMARY_QUALIFIED" ;;
    reserve-qualify) history="$APP_DIR/router-reserve-canary-history.tsv"; path=router_reserve_isolated_xray; table="$APP_DIR/router-reserve-passwall-qualified.tsv" ;;
  esac
  sed "s/router_primary_isolated_xray/$path/g" "$TMP_DIR/three-days.tsv" >"$TMP_DIR/control.tsv"
  for defect in control mixed_path header columns status http bytes round min avg nan negative epoch future_source stale_source future_observation bad_clock bad_ip; do
    awk -F '\t' -v OFS='\t' -v defect="$defect" '
      NR==1 && defect=="header" {$8="http2"}
      NR==2 || NR==3 {
        if (defect=="mixed_path") $13="sidecar_proxy"
        if (defect=="columns") $14="extra"
        if (defect=="status") $12="low"
        if (defect=="http") $8="0200"
        if (defect=="bytes") $11="20000000x"
        if (defect=="round") $4="4.3junk"
        if (defect=="min") $6=$4
        if (defect=="avg") $7="7.00"
        if (defect=="nan") $4="NaN"
        if (defect=="negative") $5="-4.2"
        if (defect=="epoch") $3=$3 "x"
        if (defect=="future_source") $3=sprintf("%.0f",$3+60)
        if (defect=="stale_source") $3=sprintf("%.0f",$3-172801)
        if (defect=="future_observation") $1="2024-01-04 04:20:00"
        if (defect=="bad_clock") sub(/04:20/,"28:20",$1)
      }
      NR>1 && defect=="bad_ip" {$2="203.0.113.5"}
      {print}
    ' "$TMP_DIR/control.tsv" >"$history"
    bash "$SCRIPT" "$command" >/dev/null
    wanted=1; [ "$defect" != control ] || wanted=2
    [ "$(wc -l <"$table")" -eq "$wanted" ] || { echo "$command: $defect gave unexpected qualification" >&2; exit 1; }
    if [[ $command == qualify && ( $defect == control || $defect == mixed_path ) ]]; then
      (
        fixture="$TMP_DIR"
        source "$ROOT/sidecar-auto-sync.sh"
        trap - EXIT INT TERM
        current_epoch() { echo "$TEST_NOW"; }
        printf 'candidate_ip\tsource_export_epoch\tsource\n104.17.2.20\t%s\tstaging\n' "$TEST_NOW" >"$fixture/plan"
        bash "$SCRIPT" qualify --emit-probes >"$fixture/probes"
        choose_qualified_candidates "$fixture/chosen" "$fixture/plan" "$fixture/reviewed" "$fixture/baselines" \
          "$fixture/probes" "$TEST_NOW"
        [ "$(wc -l <"$fixture/chosen")" -eq "$((wanted-1))" ] || { echo "$defect: unexpected planner ranking" >&2; exit 1; }
      )
    fi
  done
done
unset TEST_NOW
NOW="$(date +%s)"
OBSERVED_AT="$(date '+%F %T')"

printf 'CFIP_ROUTER_PRIMARY_CANARY_MIN_MBPS=3.9\n' >"$TMP_DIR/unsafe-primary.env"
if CONFIG_FILE="$TMP_DIR/unsafe-primary.env" bash "$SCRIPT" primary-qualify >"$TMP_DIR/unsafe-primary.out" 2>&1; then
  echo "primary threshold below 4.0 MB/s was accepted" >&2; exit 1
fi
if bash "$SCRIPT" primary-canary 203.0.113.9 >"$TMP_DIR/non-cf-primary.out" 2>&1; then
  echo "non-Cloudflare primary canary target was accepted" >&2; exit 1
fi

RESERVE_SOURCE="$TMP_DIR/reserve.tsv"
RESERVE_HEADER=$'schema_version\texported_epoch\tobserved_at\tcandidate_ip\tdirect_MBps\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\treserve_tier'
{
  printf '%s\n' "$RESERVE_HEADER"
  printf 'cfip-sidecar-reserve-v1\t%s\t%s\t104.17.2.30\t8.00\t2.60\t2.40\t2.40\t2.50\t200\t200\t20000000\t20000000\tobservation\temergency_observation\n' "$NOW" "$OBSERVED_AT"
  printf 'cfip-sidecar-reserve-v1\t%s\t%s\t104.17.2.31\t8.00\t1.80\t1.70\t1.70\t1.75\t503\t503\t0\t0\tfailed\tfailed_observation\n' "$NOW" "$OBSERVED_AT"
} >"$RESERVE_SOURCE"
export CFIP_ROUTER_RESERVE_SOURCE_FILE="$RESERVE_SOURCE"
export CFIP_ROUTER_RESERVE_REQUIRED_DAYS=3
export CFIP_ROUTER_RESERVE_QUALIFICATION_MAX_AGE_SECONDS=345600
export CF_RECORD_NAMES='auto auto1 auto2 auto3 auto4'
export CF_API_TOKEN=test-token
export CF_ZONE_ID=test-zone
cat >"$TMP_DIR/bin/jq" <<'EOF'
#!/usr/bin/env sh
case "$1" in
  -e) exit 0 ;;
  -r) sed -n 's/.*"content":"\([^"]*\)".*/\1/p' ;;
  *) exit 2 ;;
esac
EOF
cat >"$TMP_DIR/bin/curl" <<'EOF'
#!/usr/bin/env sh
printf '{"success":true,"result":[{"content":"%s"}]}\n' "${FAKE_CF_ACTIVE:-104.17.2.99}"
EOF
chmod +x "$TMP_DIR/bin/jq" "$TMP_DIR/bin/curl"
(
  # shellcheck disable=SC1090
  . "$SCRIPT"
  load_config
  [ "$(reserve_candidate_from_source)" = 104.17.2.30 ]
  if (reserve_candidate_from_source 104.17.2.31 >/dev/null 2>&1); then
    echo "failed reserve observation was selectable for PassWall canary" >&2
    exit 1
  fi
  assert_reserve_candidate_not_active 104.17.2.30
  FAKE_CF_ACTIVE=104.17.2.30
  export FAKE_CF_ACTIVE
  if (assert_reserve_candidate_not_active 104.17.2.30) >/dev/null 2>&1; then
    echo "active DNS candidate was not excluded from reserve canary" >&2
    exit 1
  fi
)

if grep -Eiq 'passwall (restart|stop)|/etc/init.d/passwall|uci (set|commit)|(--request|-X)[[:space:]]*(PUT|PATCH|DELETE)' "$SCRIPT"; then
  echo "candidate gate contains forbidden production mutation" >&2; exit 1
fi

echo "router candidate gate test passed"
