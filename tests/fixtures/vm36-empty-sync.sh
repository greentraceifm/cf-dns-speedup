#!/usr/bin/env bash
# Invoked in the canary mock environment, with its private curl, Xray and netstat.
set -Eeuo pipefail
fixture=$1
export_header=$2
[[ $APP_DIR == "$fixture/app" && $(command -v curl) == "$fixture/bin/curl" ]]
baseline_app=$APP_DIR
printf '%s\n' "$export_header" > "$fixture/empty-export.tsv"
printf '%s\n' "${export_header%$'\t'candidate_tier}" > "$fixture/empty-v1.tsv"
printf '%s\n' $'candidate_ip\tconsecutive_pass_days\tpass_exports\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tstatus\tpath_mode' \
  > "$fixture/empty-qualified.tsv"
printf '%s\n' '#!/bin/sh' 'exit 97' > "$fixture/bin/ssh"
chmod 700 "$fixture/bin/ssh"

test_gate_transitions() (
  source "$baseline_app/sidecar-auto-sync.sh"
  local gate=$GATE_SCRIPT snapshots="$fixture/before-empty" input
  mkdir "$snapshots"
  cp "$STAGING_FILE" "$QUALIFIED_FILE" "$CANARY_HISTORY_FILE" "$PRIMARY_QUALIFIED_FILE" "$snapshots/"
  cp "$APP_DIR/candidate-staging/import.latest.tsv" "$snapshots/"
  # A failed import must preserve the last accepted export, report and eligibility.
  : > "$fixture/zero"
  printf '%s' "$export_header" > "$fixture/truncated"
  printf '%s\n' 'invalid header' > "$fixture/bad-header"
  for input in zero truncated bad-header; do
    if "$gate" import "$fixture/$input"; then echo "accepted $input" >&2; exit 1; fi
  done
  mkdir "$fixture/invalid-qualified-destination"
  if CFIP_ROUTER_CANARY_QUALIFIED_FILE="$fixture/invalid-qualified-destination" \
    "$gate" import "$fixture/empty-export.tsv"; then echo 'lost revocation was accepted' >&2; exit 1; fi
  (
    exec 8>"$CFIP_CANDIDATE_GATE_LOCK"
    flock -n 8
    if "$gate" import "$fixture/empty-export.tsv" || "$gate" qualify --emit-probes; then
      echo 'competition publisher ignored gate lock' >&2; exit 1
    fi
  )
  cmp "$snapshots/import.latest.tsv" "$APP_DIR/candidate-staging/import.latest.tsv"
  cmp "$snapshots/${STAGING_FILE##*/}" "$STAGING_FILE"
  cmp "$snapshots/${QUALIFIED_FILE##*/}" "$QUALIFIED_FILE"
  for input in empty-v1.tsv empty-export.tsv; do
    "$gate" import "$fixture/$input"
    "$gate" import "$fixture/$input"
    cmp "$fixture/$input" "$STAGING_FILE"
    cmp "$fixture/empty-qualified.tsv" "$QUALIFIED_FILE"
    [[ $(stat -c '%a' "$QUALIFIED_FILE") == 600 ]]
    [[ $("$gate" qualify) == competition_qualified_count=0 ]]
    "$gate" qualify --emit-probes > "$fixture/empty-probes"
    [[ ! -s "$fixture/empty-probes" ]]
    cmp "$fixture/empty-qualified.tsv" "$QUALIFIED_FILE"
    cmp "$snapshots/${PRIMARY_QUALIFIED_FILE##*/}" "$PRIMARY_QUALIFIED_FILE"
    "$gate" import "$fixture/export.tsv"
    cmp "$fixture/empty-qualified.tsv" "$QUALIFIED_FILE"
    [[ $("$gate" qualify) == competition_qualified_count=1 ]]
    cmp "$snapshots/${QUALIFIED_FILE##*/}" "$QUALIFIED_FILE"
    cmp "$snapshots/${CANARY_HISTORY_FILE##*/}" "$CANARY_HISTORY_FILE"
  done
)

run_case() (
  local apply=$1 input_export="$fixture/empty-export.tsv"
  export APP_DIR="$fixture/empty-$apply" CONFIG_FILE
  CONFIG_FILE="$APP_DIR/config.env"
  mkdir "$APP_DIR"
  cp "$baseline_app"/{sidecar-auto-sync.sh,router-candidate-gate.sh,config.env} "$APP_DIR/"
  source "$APP_DIR/sidecar-auto-sync.sh"
  # The production EXIT trap owns TMP_DIR and removes it at the end of this case.
  export CFIP_AUTO_SYNC_RESERVE_ENABLED=0 CFIP_AUTO_SYNC_APPLY=$apply CFIP_AUTO_SYNC_PRIMARY_PROMOTION_APPLY=$apply
  export FIXTURE_CANARY_HTTP=503
  awk -F '\t' -v OFS='\t' -v apply="$apply" 'NR==2 && !apply {$6="2000-01-01 12:00:00"} {print}' \
    "$baseline_app/router-candidate-competition-qualified.tsv" > "$QUALIFIED_FILE"
  awk -F '\t' 'END {exit !(NR==2 && $1=="104.17.1.10" && $7=="competition_qualified")}' "$QUALIFIED_FILE"
  cp "$baseline_app/${CANARY_HISTORY_FILE##*/}" "$CANARY_HISTORY_FILE"
  printf '%s\n' $'auto\t104.17.1.11' $'auto1\t104.17.1.12' $'auto2\t104.17.1.13' \
    $'auto3\t104.17.1.14' $'auto4\t104.17.1.15' > "$APP_DIR/slots"
  : > "$APP_DIR/patches"
  cp "$APP_DIR/slots" "$APP_DIR/initial-slots"
  pull_export() { cp "$input_export" "$1"; }
  sha256sum() {
    if [[ ${1:-} == /etc/config/passwall ]]; then command sha256sum "$fixture/passwall"; else command sha256sum "$@"; fi
  }
  # Keep the real GET/PATCH helpers, request validation, planning and verification.
  # Only their transport reads and writes the five synthetic slots in APP_DIR.
  cf_request() {
    local method=$1 url=$2 output=$3 payload=${4:-} slot content
    case $method in
      GET)
        slot=${url##*name=}
        content=$(record_content "$APP_DIR/slots" "$slot")
        [[ -n $content ]] || return 1
        jq -n --arg slot "$slot" --arg ip "$content" '{success:true,result:[{id:$slot,content:$ip}]}' > "$output";;
      PATCH)
        slot=${url##*/}
        content=$(jq -er '.content' "$payload")
        printf '%s\t%s\n' "$slot" "$content" >> "$APP_DIR/patches"
        awk -F '\t' -v OFS='\t' -v slot="$slot" -v ip="$content" '$1==slot {$2=ip} {print}' \
          "$APP_DIR/slots" > "$APP_DIR/new-slots"
        mv "$APP_DIR/new-slots" "$APP_DIR/slots"
        jq -n --arg ip "$content" '{success:true,result:{content:$ip}}' > "$output";;
      *) return 97;;
    esac
  }
  invoke_sync() (trap cleanup EXIT; run_sync)
  invoke_sync
  cmp "$fixture/empty-export.tsv" "$STAGING_FILE"
  cmp "$fixture/empty-qualified.tsv" "$QUALIFIED_FILE"
  cmp "$baseline_app/${CANARY_HISTORY_FILE##*/}" "$CANARY_HISTORY_FILE"
  awk -F '\t' 'END {exit !(NR==2 && $2=="awaiting_primary_repair_candidate" && $3=="" && $4=="auto")}' "$REPORT_FILE"
  [[ ! -s "$APP_DIR/patches" ]]
  cmp "$APP_DIR/initial-slots" "$APP_DIR/slots"
  printf 'empty_export_rows=0 apply=%s status=awaiting_primary_repair_candidate executable_plan=0 mock_patch_attempts=0\n' "$apply"

  if [[ $apply == 0 ]]; then
    input_export="$fixture/export.tsv"
    export FIXTURE_CANARY_HTTP=200
    invoke_sync
    cmp "$input_export" "$STAGING_FILE"
    awk -F '\t' 'END {exit !(NR==2 && $1=="104.17.1.10" && $2>=3 && $7=="competition_qualified")}' "$QUALIFIED_FILE"
    awk -F '\t' 'END {exit !(NR==2 && $2=="primary_planned" && $3=="104.17.1.10" && $4=="auto")}' "$REPORT_FILE"
    [[ ! -s "$APP_DIR/patches" ]]
    cmp "$APP_DIR/initial-slots" "$APP_DIR/slots"
    printf 'recovery_export_rows=1 apply=0 status=primary_planned target=auto candidate=104.17.1.10 mock_patch_attempts=0\n'
  fi
)

test_gate_transitions
for apply in 0 1; do run_case "$apply"; done
