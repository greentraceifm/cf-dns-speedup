#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

APP_DIR="${APP_DIR:-/root/cf-dns-speedup}"
CONFIG_FILE="${CONFIG_FILE:-$APP_DIR/config.env}"
AUTO_CONFIG_FILE="${AUTO_CONFIG_FILE:-$APP_DIR/sidecar-auto-sync.env}"
GATE_SCRIPT="${CFIP_AUTO_SYNC_GATE_SCRIPT:-$APP_DIR/router-candidate-gate.sh}"
STAGING_FILE="${CFIP_CANDIDATE_STAGING_DIR:-$APP_DIR/candidate-staging}/sidecar-candidates.latest.tsv"
QUALIFIED_FILE="${CFIP_ROUTER_CANARY_QUALIFIED_FILE:-$APP_DIR/router-candidate-competition-qualified.tsv}"
CANARY_HISTORY_FILE="${CFIP_ROUTER_CANARY_HISTORY_FILE:-$APP_DIR/router-candidate-canary-history.tsv}"
WATCHLIST_FILE="${CFIP_AUTO_SYNC_WATCHLIST_FILE:-$APP_DIR/router-candidate-watchlist.tsv}"
PRIMARY_QUALIFIED_FILE="${CFIP_ROUTER_PRIMARY_CANARY_QUALIFIED_FILE:-$APP_DIR/router-primary-baseline-qualified.tsv}"
PRIMARY_CANARY_HISTORY_FILE="${CFIP_ROUTER_PRIMARY_CANARY_HISTORY_FILE:-$APP_DIR/router-primary-canary-history.tsv}"
REPORT_FILE="${CFIP_AUTO_SYNC_REPORT_FILE:-$APP_DIR/sidecar-auto-sync.latest.tsv}"
HISTORY_FILE="${CFIP_AUTO_SYNC_HISTORY_FILE:-$APP_DIR/sidecar-auto-sync-history.tsv}"
STATE_FILE="${CFIP_AUTO_SYNC_STATE_FILE:-$APP_DIR/sidecar-auto-sync.state}"
LOCK_FILE="${CFIP_AUTO_SYNC_LOCK_FILE:-/tmp/cfip-sidecar-auto-sync.lock}"
PASSWALL_OBSERVE_LOCK="${CFST_PASSWALL_NODE_OBSERVE_LOCK:-/tmp/cf-dns-speedup-passwall-node-observe.lock}"

REMOTE_HOST="${CFIP_AUTO_SYNC_REMOTE_HOST:-ollama@192.168.1.110}"
REMOTE_COMMAND="${CFIP_AUTO_SYNC_REMOTE_COMMAND:-read-cfip-export}"
CFIP_AUTO_SYNC_RESERVE_ENABLED="${CFIP_AUTO_SYNC_RESERVE_ENABLED:-0}"
RESERVE_REMOTE_COMMAND="${CFIP_AUTO_SYNC_RESERVE_REMOTE_COMMAND:-read-cfip-reserve-export}"
RESERVE_SCRIPT="${CFIP_AUTO_SYNC_RESERVE_SCRIPT:-$APP_DIR/cf-dns-speedup.sh}"
SSH_KEY="${CFIP_AUTO_SYNC_SSH_KEY:-/root/.ssh/cfip-sidecar-export}"
SSH_KNOWN_HOSTS="${CFIP_AUTO_SYNC_KNOWN_HOSTS:-/root/.ssh/known_hosts}"

CFIP_AUTO_SYNC_APPLY="${CFIP_AUTO_SYNC_APPLY:-0}"
CFIP_AUTO_SYNC_RECORDS="${CFIP_AUTO_SYNC_RECORDS:-}"
CFIP_AUTO_SYNC_PRIMARY_RECORDS="${CFIP_AUTO_SYNC_PRIMARY_RECORDS:-}"
CFIP_AUTO_SYNC_MAX_CANARIES="${CFIP_AUTO_SYNC_MAX_CANARIES:-3}"
CFIP_AUTO_SYNC_WATCHLIST_MAX_AGE_SECONDS="${CFIP_AUTO_SYNC_WATCHLIST_MAX_AGE_SECONDS:-172800}"
CFIP_AUTO_SYNC_EXPORT_MAX_AGE_SECONDS="${CFIP_AUTO_SYNC_EXPORT_MAX_AGE_SECONDS:-21600}"
CFIP_AUTO_SYNC_MIN_MBPS="${CFIP_AUTO_SYNC_MIN_MBPS:-3.5}"
CFIP_AUTO_SYNC_PRIMARY_MIN_MBPS="${CFIP_AUTO_SYNC_PRIMARY_MIN_MBPS:-4.0}"
CFIP_AUTO_SYNC_PRIMARY_IMPROVEMENT_PERCENT="${CFIP_AUTO_SYNC_PRIMARY_IMPROVEMENT_PERCENT:-25}"
CFIP_AUTO_SYNC_PRIMARY_PROMOTION_APPLY="${CFIP_AUTO_SYNC_PRIMARY_PROMOTION_APPLY:-0}"

TMP_DIR=""
UPDATE_APPLIED=0
WRITE_PHASE=idle
WRITE_PENDING="$APP_DIR/dns-write.pending"
WRITE_STOP="$APP_DIR/dns-write.stop"
ROLLBACK_RECORD_ID=""
ROLLBACK_RECORD_NAME=""
ROLLBACK_CONTENT=""
APPLIED_CONTENT=""
ROLLBACK_SNAPSHOT_FILE=""
SYNC_TASK_ID=""
SYNC_FAILURE_STAGE="startup"
SYNC_FAILURE_DETAIL=""
SYNC_EVENT_REPORTING=0
CF_API_TOKEN=""
CF_ZONE_ID=""
HTTP_GATE_GOOGLE="unknown"
HTTP_GATE_YOUTUBE="unknown"

log() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }
die() { log "ERROR: $*" >&2; exit 1; }
need_cmd() { command -v "$1" >/dev/null 2>&1 || die "missing command: $1"; }

main_project_lock_busy() {
  local lock="${1:-/tmp/cf-dns-speedup.lock}"
  [ ! -L "$lock" ] || return 0
  [ -e "$lock" ] || return 1
  [ -d "$lock" ] && return 0
  [ -f "$lock" ] || return 0
  flock -n "$lock" -c true >/dev/null 2>&1 && return 1
  return 0
}

decimal_at_least() {
  awk -v value="$1" -v minimum="$2" 'BEGIN {exit (value + 0) >= (minimum + 0) ? 0 : 1}'
}

cf_request() {
  local method="$1" url="$2" output="$3" payload="${4:-}" status attempt=1
  while [ "$attempt" -le 3 ]; do
    rm -f "$output"
    status=""
    if [ -n "$payload" ]; then
      status="$(printf 'silent\nshow-error\nrequest = "%s"\nheader = "Authorization: Bearer %s"\nheader = "Content-Type: application/json"\nurl = "%s"\noutput = "%s"\nwrite-out = "%%{http_code}"\n' \
        "$method" "$CF_API_TOKEN" "$url" "$output" | curl -q --connect-timeout 10 --max-time 30 --config - --data-binary "@$payload")" || status=""
    else
      status="$(printf 'silent\nshow-error\nrequest = "%s"\nheader = "Authorization: Bearer %s"\nurl = "%s"\noutput = "%s"\nwrite-out = "%%{http_code}"\n' \
        "$method" "$CF_API_TOKEN" "$url" "$output" | curl -q --connect-timeout 10 --max-time 30 --config -)" || status=""
    fi
    if [ "$status" = 200 ] && jq -e '.success == true' "$output" >/dev/null 2>&1; then
      return 0
    fi
    # A lost response does not establish that a mutation failed.
    [ "$method" = GET ] || return 1
    case "$status" in
      ""|408|429|500|502|503|504) ;;
      *) return 1 ;;
    esac
    [ "$attempt" -lt 3 ] || return 1
    log "Cloudflare API request failed; retrying ($attempt/3)" >&2
    sleep 2
    attempt=$((attempt + 1))
  done
  return 1
}

cf_get_record() {
  local name="$1" output="$2"
  cf_request GET "https://api.cloudflare.com/client/v4/zones/$CF_ZONE_ID/dns_records?type=A&name=$name" "$output" || return 1
  jq -e --arg name "$name" '
    .result | type == "array" and length == 1 and
    (.[0] | .name == $name and .type == "A" and
      ([.id,.content,.modified_on] | all(type == "string" and length > 0)))' "$output" >/dev/null
}

cf_patch_content() {
  local record_id="$1" content="$2" output="$3" payload="$TMP_DIR/payload.json"
  jq -n --arg content "$content" '{content: $content}' >"$payload" || return 1
  cf_request PATCH "https://api.cloudflare.com/client/v4/zones/$CF_ZONE_ID/dns_records/$record_id" "$output" "$payload" || return 1
  jq -e --arg content "$content" --arg id "$record_id" --arg name "$ROLLBACK_RECORD_NAME" '
    .result | .id == $id and .name == $name and .type == "A" and .content == $content
    and (.modified_on | type == "string" and length > 0)' "$output" >/dev/null
}

writer_enabled() {
  [ -f "$APP_DIR/dns-write.owner" ] && [ ! -L "$APP_DIR/dns-write.owner" ] &&
    [ "$(cat "$APP_DIR/dns-write.owner")" = sidecar-auto-sync ] &&
    [ ! -e "$WRITE_STOP" ] && [ ! -L "$WRITE_STOP" ]
}

persist_path() {
  # BusyBox fsync and GNU sync FILE must both propagate errors.
  if command -v fsync >/dev/null 2>&1; then
    fsync "$1"
  else
    sync "$1"
  fi
}

external_write_guard() {
  # A local owner file cannot fence other API clients. No production
  # mutation until a provider-side or exclusive writer is integrated.
  log "external DNS write exclusion unavailable" >&2
  return 1
}

write_phase() {
  local version=- now
  case "$1" in
    sending) version=$(jq -er '.result[0].modified_on' "$TMP_DIR/before-write.json") || return 1 ;;
    confirmed) version=$(jq -er '.result.modified_on' "$TMP_DIR/update.json") || return 1 ;;
    restored) version=$(jq -er '.result.modified_on' "$TMP_DIR/rollback.json") || return 1 ;;
  esac
  now=$(date +%s) || return 1
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$SYNC_TASK_ID" "$1" "$ROLLBACK_RECORD_NAME" \
    "$ROLLBACK_CONTENT" "$APPLIED_CONTENT" "$now" "$ROLLBACK_RECORD_ID" "$version" >>"$WRITE_PENDING" || return 1
  persist_path "$WRITE_PENDING" && persist_path "$APP_DIR" || return 1
  WRITE_PHASE="$1"
}

archive_write() {
  local archive="$APP_DIR/dns-write-history/$SYNC_TASK_ID.tsv"
  # Publish the complete transaction without replacing any earlier audit.
  [ ! -e "$archive" ] && [ ! -L "$archive" ] &&
    ln "$WRITE_PENDING" "$archive" &&
    persist_path "$APP_DIR/dns-write-history" &&
    rm -f "$WRITE_PENDING" && persist_path "$APP_DIR"
}

matches_receipt() {
  local receipt="$1" record="$TMP_DIR/owner.json"
  cf_get_record "$ROLLBACK_RECORD_NAME" "$record" || return 1
  jq -e --slurpfile saved "$receipt" '
    def identity: [.id,.name,.type,.content,.modified_on,.ttl,.proxied];
    (.result[0] | identity) == ($saved[0].result | identity)' "$record" >/dev/null
}

begin_write() {
  local lock="$APP_DIR/dns-write.lock"
  [ ! -L "$lock" ] && { [ ! -e "$lock" ] || [ -f "$lock" ]; } || die "unsafe DNS lock"
  exec 7>>"$lock" || die "cannot open DNS write lock"
  flock -n 7 || die "DNS write lock busy"
  writer_enabled || die "DNS writes stopped or exclusive writer not confirmed"
  [ ! -e "$WRITE_PENDING" ] && [ ! -L "$WRITE_PENDING" ] || die "unresolved DNS transaction"
  external_write_guard || die "DNS mutation requires external exclusion"
  [ ! -L "$APP_DIR/dns-write-history" ] && mkdir -p "$APP_DIR/dns-write-history" \
    || die "cannot prepare DNS audit directory"
  [ ! -e "$APP_DIR/dns-write-history/$SYNC_TASK_ID.tsv" ] && [ ! -L "$APP_DIR/dns-write-history/$SYNC_TASK_ID.tsv" ] \
    || die "duplicate DNS transaction id"
  collect_current_records_safe "$TMP_DIR/locked.tsv" &&
    rollback_snapshot_matches "$ROLLBACK_SNAPSHOT_FILE" "$TMP_DIR/locked.tsv" \
    || die "five-slot snapshot changed before write"
  cf_get_record "$ROLLBACK_RECORD_NAME" "$TMP_DIR/before-write.json" || die "cannot recheck target"
  jq -e --slurpfile original "$TMP_DIR/target-current.json" \
    '.result[0] == $original[0].result[0]' "$TMP_DIR/before-write.json" >/dev/null \
    || die "target version changed before write"
  # Exclusive creation persists across process death. Never reclaim on a timer.
  (set -C; : >"$WRITE_PENDING") || die "unresolved DNS transaction"
  write_phase sending || die "cannot persist DNS write intent"
  writer_enabled && external_write_guard || die "DNS writes stopped"
  collect_current_records_safe "$TMP_DIR/preflight.tsv" &&
    rollback_snapshot_matches "$ROLLBACK_SNAPSHOT_FILE" "$TMP_DIR/preflight.tsv" &&
    writer_enabled && external_write_guard || die "DNS metadata or exclusion changed before send"
  cf_patch_content "$ROLLBACK_RECORD_ID" "$APPLIED_CONTENT" "$TMP_DIR/update.json" \
    || die "Cloudflare update unconfirmed; reconcile before resuming"
  write_phase confirmed || die "cannot persist DNS confirmation"
  UPDATE_APPLIED=1
}

owns_transition() {
  local snapshot="$TMP_DIR/ownership.tsv"
  writer_enabled && [ -f "$WRITE_PENDING" ] && [ ! -L "$WRITE_PENDING" ] || return 1
  [ "$(tail -n 1 "$WRITE_PENDING" | cut -f1)" = "$SYNC_TASK_ID" ] || return 1
  collect_current_records_safe "$snapshot" || return 1
  ( verify_record_transition "$ROLLBACK_SNAPSHOT_FILE" "$snapshot" "$ROLLBACK_RECORD_NAME" "$APPLIED_CONTENT" ) || return 1
  matches_receipt "$TMP_DIR/update.json"
}

cleanup() {
  local rc=$?
  local rollback_status=not_required rollback_check="" failure_detail
  trap - EXIT INT TERM
  failure_detail="stage=$SYNC_FAILURE_STAGE;write=$WRITE_PHASE;http_google=$HTTP_GATE_GOOGLE;http_youtube=$HTTP_GATE_YOUTUBE"
  if [ -n "$SYNC_FAILURE_DETAIL" ]; then
    failure_detail="$failure_detail;reason=$SYNC_FAILURE_DETAIL"
  fi
  if [ "$rc" -ne 0 ] && [ "$SYNC_EVENT_REPORTING" -eq 1 ]; then
    if [ "$UPDATE_APPLIED" -eq 1 ] && [ "$WRITE_PHASE" = confirmed ] && [ -n "$ROLLBACK_RECORD_ID" ] && [ -n "$TMP_DIR" ]; then
      if ! owns_transition; then
        rollback_status=ownership_unknown
        log "ERROR: rollback blocked; DNS ownership unknown, subsequent writes suspended"
      elif write_phase restoring && writer_enabled && external_write_guard && cf_patch_content "$ROLLBACK_RECORD_ID" "$ROLLBACK_CONTENT" "$TMP_DIR/rollback.json"; then
        rollback_status=rollback_failed
        rollback_check="$TMP_DIR/rollback-records.tsv"
        if collect_current_records_safe "$rollback_check" \
          && [ -n "$ROLLBACK_SNAPSHOT_FILE" ] \
          && rollback_snapshot_matches "$ROLLBACK_SNAPSHOT_FILE" "$rollback_check" \
          && matches_receipt "$TMP_DIR/rollback.json"; then
          rollback_status=verified
          UPDATE_APPLIED=0
          log "Cloudflare rollback verified against the pre-update five-slot snapshot"
        else
          log "ERROR: Cloudflare rollback verification failed for $ROLLBACK_RECORD_NAME"
        fi
      else
        rollback_status=rollback_failed
        log "ERROR: Cloudflare rollback request failed for $ROLLBACK_RECORD_NAME"
      fi
    elif [ "$WRITE_PHASE" != idle ]; then
      rollback_status=manual_review
    fi
    if [ "$rollback_status" = verified ]; then
      append_history_event failed_rolled_back "$APPLIED_CONTENT" "$ROLLBACK_RECORD_NAME" "$ROLLBACK_CONTENT" \
        "$failure_detail;rollback=verified_five_slot_snapshot"
      persist_path "$HISTORY_FILE" && write_phase restored && archive_write
    elif [ "$rollback_status" = rollback_failed ]; then
      append_history_event rollback_failed "$APPLIED_CONTENT" "$ROLLBACK_RECORD_NAME" "$ROLLBACK_CONTENT" \
        "$failure_detail;rollback=not_verified"
    elif [ "$rollback_status" = ownership_unknown ] || [ "$rollback_status" = manual_review ]; then
      append_history_event manual_review "$APPLIED_CONTENT" "$ROLLBACK_RECORD_NAME" "$ROLLBACK_CONTENT" \
        "$failure_detail;rollback=$rollback_status"
      persist_path "$HISTORY_FILE"
    else
      append_history_event failed "$APPLIED_CONTENT" "$ROLLBACK_RECORD_NAME" "$ROLLBACK_CONTENT" \
        "$failure_detail;rollback=$rollback_status"
    fi
  fi
  [ -z "$TMP_DIR" ] || rm -rf "$TMP_DIR"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

load_config() {
  [ -r "$CONFIG_FILE" ] || die "missing config: $CONFIG_FILE"
  # shellcheck disable=SC1090
  . "$CONFIG_FILE"
  [ ! -r "$AUTO_CONFIG_FILE" ] || . "$AUTO_CONFIG_FILE"

  CF_API_TOKEN="${CF_API_TOKEN:-}"
  CF_ZONE_ID="${CF_ZONE_ID:-}"
  CFIP_AUTO_SYNC_APPLY="${CFIP_AUTO_SYNC_APPLY:-0}"
  CFIP_AUTO_SYNC_RECORDS="${CFIP_AUTO_SYNC_RECORDS:-}"
  CFIP_AUTO_SYNC_PRIMARY_RECORDS="${CFIP_AUTO_SYNC_PRIMARY_RECORDS:-}"
  CFIP_AUTO_SYNC_MAX_CANARIES="${CFIP_AUTO_SYNC_MAX_CANARIES:-3}"
  CFIP_AUTO_SYNC_WATCHLIST_MAX_AGE_SECONDS="${CFIP_AUTO_SYNC_WATCHLIST_MAX_AGE_SECONDS:-172800}"
  CFIP_AUTO_SYNC_EXPORT_MAX_AGE_SECONDS="${CFIP_AUTO_SYNC_EXPORT_MAX_AGE_SECONDS:-21600}"
  CFIP_AUTO_SYNC_MIN_MBPS="${CFIP_AUTO_SYNC_MIN_MBPS:-3.5}"
  CFIP_AUTO_SYNC_PRIMARY_MIN_MBPS="${CFIP_AUTO_SYNC_PRIMARY_MIN_MBPS:-4.0}"
  CFIP_AUTO_SYNC_PRIMARY_IMPROVEMENT_PERCENT="${CFIP_AUTO_SYNC_PRIMARY_IMPROVEMENT_PERCENT:-25}"
  CFIP_AUTO_SYNC_PRIMARY_PROMOTION_APPLY="${CFIP_AUTO_SYNC_PRIMARY_PROMOTION_APPLY:-0}"
  export CFIP_ROUTER_CANARY_REQUIRED_DAYS="${CFIP_ROUTER_CANARY_REQUIRED_DAYS:-3}"
  export CFIP_ROUTER_CANARY_MIN_MBPS="$CFIP_AUTO_SYNC_MIN_MBPS"
  export CFIP_ROUTER_PRIMARY_CANARY_MIN_MBPS="$CFIP_AUTO_SYNC_PRIMARY_MIN_MBPS"

  [ -n "$CF_API_TOKEN" ] || die "Cloudflare token is missing"
  [ -n "$CF_ZONE_ID" ] || die "Cloudflare zone id is missing"
  [ "$CFIP_AUTO_SYNC_APPLY" = 0 ] || [ "$CFIP_AUTO_SYNC_APPLY" = 1 ] \
    || die "CFIP_AUTO_SYNC_APPLY must be 0 or 1"
  [[ "$CFIP_AUTO_SYNC_MAX_CANARIES" =~ ^[0-9]+$ ]] \
    && [ "$CFIP_AUTO_SYNC_MAX_CANARIES" -ge 1 ] \
    && [ "$CFIP_AUTO_SYNC_MAX_CANARIES" -le 3 ] \
    || die "CFIP_AUTO_SYNC_MAX_CANARIES must be between 1 and 3"
  [[ "$CFIP_AUTO_SYNC_WATCHLIST_MAX_AGE_SECONDS" =~ ^[0-9]+$ ]] \
    && [ "$CFIP_AUTO_SYNC_WATCHLIST_MAX_AGE_SECONDS" -ge 86400 ] \
    && [ "$CFIP_AUTO_SYNC_WATCHLIST_MAX_AGE_SECONDS" -le 604800 ] \
    || die "watchlist max age must be between 86400 and 604800 seconds"
  [[ "$CFIP_AUTO_SYNC_EXPORT_MAX_AGE_SECONDS" =~ ^[0-9]+$ ]] \
    && [ "$CFIP_AUTO_SYNC_EXPORT_MAX_AGE_SECONDS" -ge 1800 ] \
    && [ "$CFIP_AUTO_SYNC_EXPORT_MAX_AGE_SECONDS" -le 43200 ] \
    || die "automatic sync export max age must be between 1800 and 43200 seconds"
  decimal_at_least "$CFIP_AUTO_SYNC_MIN_MBPS" 3.5 \
    || die "automatic sync threshold cannot be below 3.5 MB/s"
  decimal_at_least "$CFIP_AUTO_SYNC_PRIMARY_MIN_MBPS" 4.0 \
    || die "primary promotion threshold cannot be below 4.0 MB/s"
  [[ "$CFIP_AUTO_SYNC_PRIMARY_IMPROVEMENT_PERCENT" =~ ^[0-9]+$ ]] \
    && [ "$CFIP_AUTO_SYNC_PRIMARY_IMPROVEMENT_PERCENT" -ge 25 ] \
    || die "primary improvement requirement cannot be below 25 percent"
  { [ "$CFIP_AUTO_SYNC_PRIMARY_PROMOTION_APPLY" = 0 ] || [ "$CFIP_AUTO_SYNC_PRIMARY_PROMOTION_APPLY" = 1 ]; } \
    || die "CFIP_AUTO_SYNC_PRIMARY_PROMOTION_APPLY must be 0 or 1"
  { [ "$CFIP_AUTO_SYNC_RESERVE_ENABLED" = 0 ] || [ "$CFIP_AUTO_SYNC_RESERVE_ENABLED" = 1 ]; } \
    || die "CFIP_AUTO_SYNC_RESERVE_ENABLED must be 0 or 1"
  if [ "$CFIP_AUTO_SYNC_RESERVE_ENABLED" = 1 ]; then
    [ -x "$RESERVE_SCRIPT" ] || die "reserve observer script is not executable"
    [ "$RESERVE_REMOTE_COMMAND" = read-cfip-reserve-export ] \
      || die "reserve remote command must use the fixed read-only command"
  fi
  [ -n "$CFIP_AUTO_SYNC_RECORDS" ] || die "automatic competition records are missing"
  [ -n "$CFIP_AUTO_SYNC_PRIMARY_RECORDS" ] || die "automatic primary records are missing"
}

snapshot_xray_pids() {
  pidof xray 2>/dev/null | tr ' ' '\n' | sed '/^$/d' | sort -n
}

snapshot_xray_listeners() {
  netstat -lntp 2>/dev/null | awk 'NR > 2 && /xray/ {print $4 "|" $7}' | sort
}

http_gate() {
  local attempt=1
  while [ "$attempt" -le 3 ]; do
    HTTP_GATE_GOOGLE="$(curl -sS -o /dev/null -w '%{http_code}' \
      --connect-timeout 8 --max-time 15 https://www.google.com/generate_204)" \
      || HTTP_GATE_GOOGLE=000
    HTTP_GATE_YOUTUBE="$(curl -sS -o /dev/null -w '%{http_code}' \
      --connect-timeout 8 --max-time 15 https://www.youtube.com/generate_204)" \
      || HTTP_GATE_YOUTUBE=000
    if [ "$HTTP_GATE_GOOGLE" = 204 ] && [ "$HTTP_GATE_YOUTUBE" = 204 ]; then
      [ "$attempt" -eq 1 ] || log "HTTP gate recovered on attempt $attempt"
      return 0
    fi
    log "HTTP gate attempt $attempt failed: google=$HTTP_GATE_GOOGLE youtube=$HTTP_GATE_YOUTUBE"
    [ "$attempt" -lt 3 ] || return 1
    sleep 2
    attempt=$((attempt + 1))
  done
}

write_report() {
  local status="$1" candidate="${2:-}" record="${3:-}" previous="${4:-}" detail="${5:-}"
  local temporary="$REPORT_FILE.tmp.$$" now
  now="$(date '+%F %T')"
  if [ -n "$SYNC_TASK_ID" ]; then
    detail="${detail:+$detail;}task_id=$SYNC_TASK_ID"
  fi
  printf 'observed_at\tstatus\tcandidate_ip\trecord_name\tprevious_ip\tdetail\n' >"$temporary"
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$now" "$status" "$candidate" "$record" "$previous" "$detail" >>"$temporary"
  chmod 600 "$temporary"
  mv -f "$temporary" "$REPORT_FILE"
  if [ ! -f "$HISTORY_FILE" ]; then
    printf 'observed_at\tstatus\tcandidate_ip\trecord_name\tprevious_ip\tdetail\n' >"$HISTORY_FILE"
    chmod 600 "$HISTORY_FILE"
  fi
  tail -n 1 "$REPORT_FILE" >>"$HISTORY_FILE"
}

append_history_event() {
  local status="$1" candidate="${2:-}" record="${3:-}" previous="${4:-}" detail="${5:-}" now
  now="$(date '+%F %T')"
  if [ -n "$SYNC_TASK_ID" ]; then
    detail="${detail:+$detail;}task_id=$SYNC_TASK_ID"
  fi
  if [ ! -f "$HISTORY_FILE" ]; then
    printf 'observed_at\tstatus\tcandidate_ip\trecord_name\tprevious_ip\tdetail\n' >"$HISTORY_FILE"
    chmod 600 "$HISTORY_FILE"
  fi
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$now" "$status" "$candidate" "$record" "$previous" "$detail" >>"$HISTORY_FILE"
}

record_duplicate_guard_rejection() {
  local candidate="$1" target="$2" previous="$3" phase="$4"
  write_report awaiting_safe_competition_transition "$candidate" "$target" "$previous" \
    "duplicate_guard_rejected${phase}:${DUPLICATE_GUARD_REASON}"
  log "safe single-record update rejected by global duplicate guard${phase}; no Cloudflare write"
}

pull_export() {
  local destination="$1"
  if ! { [ -f "$SSH_KEY" ] && [ ! -L "$SSH_KEY" ]; }; then
    SYNC_FAILURE_DETAIL=export_ssh_key_missing
    die "sidecar pull key is missing" || return 1
  fi
  if [ ! -f "$SSH_KNOWN_HOSTS" ]; then
    SYNC_FAILURE_DETAIL=export_known_hosts_missing
    die "SSH known_hosts is missing" || return 1
  fi
  if [ "$SSH_KNOWN_HOSTS" != /root/.ssh/known_hosts ]; then
    SYNC_FAILURE_DETAIL=export_known_hosts_path_invalid
    die "Dropbear requires the default SSH known_hosts path" || return 1
  fi
  if ! timeout 15 ssh -i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=yes \
    "$REMOTE_HOST" "$REMOTE_COMMAND" >"$destination"; then
    SYNC_FAILURE_DETAIL=export_ssh_failed
    die "sidecar export SSH failed" || return 1
  fi
  if [ ! -s "$destination" ]; then
    SYNC_FAILURE_DETAIL=export_empty
    die "sidecar export is empty" || return 1
  fi
  if [ "$(wc -c <"$destination")" -gt 65536 ]; then
    SYNC_FAILURE_DETAIL=export_too_large
    die "sidecar export is too large" || return 1
  fi
}

pull_reserve_export() {
  local destination="$1"
  if ! { [ -f "$SSH_KEY" ] && [ ! -L "$SSH_KEY" ]; }; then
    return 1
  fi
  if [ ! -f "$SSH_KNOWN_HOSTS" ] || [ "$SSH_KNOWN_HOSTS" != /root/.ssh/known_hosts ]; then
    return 1
  fi
  if ! timeout 15 ssh -i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=yes \
    "$REMOTE_HOST" "$RESERVE_REMOTE_COMMAND" >"$destination"; then
    return 1
  fi
  [ -s "$destination" ] && [ "$(wc -c <"$destination")" -le 131072 ]
}

ingest_reserve_observation() {
  local source="$TMP_DIR/reserve-candidates.tsv" report="$TMP_DIR/emergency-reserve.out" result
  [ "$CFIP_AUTO_SYNC_RESERVE_ENABLED" = 1 ] || return 0
  if ! pull_reserve_export "$source"; then
    log "reserve observation skipped: restricted reserve export unavailable"
    return 0
  fi
  if ! timeout 180 env CFST_EMERGENCY_RESERVE_SOURCE_FILE="$source" \
    "$RESERVE_SCRIPT" emergency-reserve 8>&9 >"$report" 2>&1; then
    log "reserve observation skipped: emergency reserve import failed"
    return 0
  fi
  result="$(awk -F '\t' -v source="$source" 'NF == 9 && $2 == source && $3 ~ /^[0-9]+$/ && $9 ~ /^(updated|already_processed|no_candidates)$/ {print $9}' "$report")"
  case "$result" in
    updated|already_processed|no_candidates) log "reserve observation result: $result" ;;
    *) log "reserve observation skipped: no confirmed import report" ;;
  esac
}

current_epoch() {
  date +%s
}

watchlist_limit() {
  local limit=$((CFIP_AUTO_SYNC_MAX_CANARIES - 1))
  [ "$limit" -le 2 ] || limit=2
  [ "$limit" -ge 0 ] || limit=0
  printf '%s\n' "$limit"
}

validate_watchlist() {
  local count=0 candidate days minimum average observed epoch status extra now
  [ -e "$WATCHLIST_FILE" ] || return 0
  [ -f "$WATCHLIST_FILE" ] && [ ! -L "$WATCHLIST_FILE" ] \
    || die "candidate watchlist must be a regular non-symlink file"
  [ "$(wc -c <"$WATCHLIST_FILE")" -le 4096 ] || die "candidate watchlist is unexpectedly large"
  [ "$(head -n 1 "$WATCHLIST_FILE")" = $'candidate_ip\tconsecutive_pass_days\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tlast_observed_epoch\tstatus' ] \
    || die "candidate watchlist header is invalid"
  now="$(current_epoch)"
  while IFS=$'\t' read -r candidate days minimum average observed epoch status extra; do
    [ -n "$candidate" ] || continue
    [ -z "${extra:-}" ] || die "candidate watchlist has extra fields"
    "$GATE_SCRIPT" validate-candidate "$candidate" >/dev/null \
      || die "candidate watchlist contains a non-Cloudflare IPv4"
    [[ "$days" =~ ^[0-9]+$ ]] && [ "$days" -ge 1 ] || die "candidate watchlist streak is invalid"
    [[ "$minimum" =~ ^[0-9]+([.][0-9]+)?$ ]] || die "candidate watchlist minimum is invalid"
    [[ "$average" =~ ^[0-9]+([.][0-9]+)?$ ]] || die "candidate watchlist average is invalid"
    [[ "$epoch" =~ ^[0-9]+$ ]] && [ "$epoch" -le "$((now + 300))" ] \
      || die "candidate watchlist timestamp is invalid"
    [ "$status" = retained ] || die "candidate watchlist status is invalid"
    count=$((count + 1))
    [ "$count" -le 2 ] || die "candidate watchlist contains more than two entries"
  done < <(tail -n +2 "$WATCHLIST_FILE")
}

build_canary_plan() {
  local current_records="$1" output="$2" source_epoch retained_limit now count=0
  local candidate days minimum average observed epoch status extra primary1 primary2 primary3
  local -a primary_names=()
  local seen=""
  read -r -a primary_names <<<"$CFIP_AUTO_SYNC_PRIMARY_RECORDS"
  [ "${#primary_names[@]}" -eq 3 ] || die "exactly three primary records are required"
  primary1="$(record_content "$current_records" "${primary_names[0]}")"
  primary2="$(record_content "$current_records" "${primary_names[1]}")"
  primary3="$(record_content "$current_records" "${primary_names[2]}")"
  [ -n "$primary1" ] && [ -n "$primary2" ] && [ -n "$primary3" ] \
    || die "cannot resolve all primary record contents"
  source_epoch="$(awk -F '\t' 'NR == 2 {print $2; exit}' "$STAGING_FILE")"
  printf 'candidate_ip\tsource_export_epoch\tsource\n' >"$output"
  [ -n "$source_epoch" ] || return 0
  retained_limit="$(watchlist_limit)"
  now="$(current_epoch)"
  validate_watchlist
  if [ "$retained_limit" -gt 0 ] && [ -s "$WATCHLIST_FILE" ]; then
    while IFS=$'\t' read -r candidate days minimum average observed epoch status extra; do
      [ -n "$candidate" ] || continue
      [ "$((now - epoch))" -le "$CFIP_AUTO_SYNC_WATCHLIST_MAX_AGE_SECONDS" ] || continue
      case "$candidate" in "$primary1"|"$primary2"|"$primary3") continue ;; esac
      case " $seen " in *" $candidate "*) continue ;; esac
      printf '%s\t%s\tretained\n' "$candidate" "$source_epoch" >>"$output"
      seen="$seen $candidate"
      count=$((count + 1))
      [ "$count" -lt "$retained_limit" ] || break
    done < <(tail -n +2 "$WATCHLIST_FILE")
  fi
  while IFS=$'\t' read -r _schema epoch _observed candidate _rest; do
    [ -n "$candidate" ] || continue
    case "$candidate" in "$primary1"|"$primary2"|"$primary3") continue ;; esac
    case " $seen " in *" $candidate "*) continue ;; esac
    printf '%s\t%s\tstaging\n' "$candidate" "$epoch" >>"$output"
    seen="$seen $candidate"
    count=$((count + 1))
    [ "$count" -lt "$CFIP_AUTO_SYNC_MAX_CANARIES" ] || break
  done < <(tail -n +2 "$STAGING_FILE")
}

run_canaries() {
  local plan="$1" count=0 candidate _epoch _source
  while IFS=$'\t' read -r candidate _epoch _source; do
    [ -n "$candidate" ] || continue
    CFIP_ROUTER_CANARY_PARENT_LOCK_HELD=1 \
      CFIP_ROUTER_CANARY_ALLOWED_FILE="$plan" "$GATE_SCRIPT" canary "$candidate"
    count=$((count + 1))
    [ "$count" -lt "$CFIP_AUTO_SYNC_MAX_CANARIES" ] || break
  done < <(tail -n +2 "$plan")
}

refresh_watchlist() {
  local plan="$1" temporary="$WATCHLIST_FILE.tmp.$$" rows="$WATCHLIST_FILE.rows.$$"
  local candidate source_epoch source result observed minimum average status
  local previous days previous_min previous_avg previous_observed previous_epoch previous_status
  local now current_date previous_date retained_limit
  retained_limit="$(watchlist_limit)"
  mkdir -p "$(dirname "$WATCHLIST_FILE")"
  : >"$rows"
  now="$(current_epoch)"
  while IFS=$'\t' read -r candidate source_epoch source; do
    [ -n "$candidate" ] || continue
    result="$(awk -F '\t' -v ip="$candidate" -v epoch="$source_epoch" \
      '$2 == ip && $3 == epoch {row=$0} END {print row}' "$CANARY_HISTORY_FILE")"
    [ -n "$result" ] || die "candidate canary result is missing from history"
    IFS=$'\t' read -r observed _candidate _source_epoch _round1 _round2 minimum average \
      _http1 _http2 _bytes1 _bytes2 status _path <<<"$result"
    [ "$status" = pass ] || continue
    previous=""
    if [ -s "$WATCHLIST_FILE" ]; then
      previous="$(awk -F '\t' -v ip="$candidate" 'NR > 1 && $1 == ip {print; exit}' "$WATCHLIST_FILE")"
    fi
    days=1
    if [ -n "$previous" ]; then
      IFS=$'\t' read -r _candidate days previous_min previous_avg previous_observed previous_epoch previous_status <<<"$previous"
      current_date="${observed%% *}"
      previous_date="${previous_observed%% *}"
      if [ "$current_date" = "$previous_date" ]; then
        minimum="$(awk -v a="$previous_min" -v b="$minimum" 'BEGIN {printf "%.2f", a < b ? a : b}')"
      elif [ "$((now - previous_epoch))" -le "$CFIP_AUTO_SYNC_WATCHLIST_MAX_AGE_SECONDS" ]; then
        days=$((days + 1))
        minimum="$(awk -v a="$previous_min" -v b="$minimum" 'BEGIN {printf "%.2f", a < b ? a : b}')"
        average="$(awk -v old="$previous_avg" -v current="$average" -v days="$days" \
          'BEGIN {printf "%.2f", ((old * (days - 1)) + current) / days}')"
      else
        days=1
      fi
    fi
    printf '%s\t%s\t%s\t%s\t%s\t%s\tretained\n' \
      "$candidate" "$days" "$minimum" "$average" "$observed" "$now" >>"$rows"
  done < <(tail -n +2 "$plan")
  printf 'candidate_ip\tconsecutive_pass_days\twindow_min_MBps\twindow_avg_MBps\tlast_observed_at\tlast_observed_epoch\tstatus\n' >"$temporary"
  if [ "$retained_limit" -gt 0 ]; then
    rank_watchlist_rows "$retained_limit" <"$rows" >>"$temporary"
  fi
  chmod 600 "$temporary"
  mv -f "$temporary" "$WATCHLIST_FILE"
  rm -f "$rows"
}

run_primary_canaries() {
  local current_records="$1" name candidate seen=""
  local -a primary_names=()
  read -r -a primary_names <<<"$CFIP_AUTO_SYNC_PRIMARY_RECORDS"
  [ "${#primary_names[@]}" -eq 3 ] || die "exactly three primary records are required"
  for name in "${primary_names[@]}"; do
    candidate="$(record_content "$current_records" "$name")"
    [ -n "$candidate" ] || die "cannot determine current primary record content"
    case " $seen " in *" $candidate "*) continue ;; esac
    CFIP_ROUTER_CANARY_PARENT_LOCK_HELD=1 \
      "$GATE_SCRIPT" primary-canary "$candidate"
    seen="$seen $candidate"
  done
}
choose_qualified_candidates() {
  local output="$1" plan="${2:-$STAGING_FILE}"
  [ -s "$QUALIFIED_FILE" ] || { : >"$output"; return 0; }
  awk -F '\t' '
    NR == FNR {
      if (FNR == 1) {candidate_column=($1 == "candidate_ip" ? 1 : 4); next}
      current[$candidate_column]=1
      next
    }
    FNR > 1 && current[$1] && $7 == "competition_qualified" {
      print $1 "\t" $2 "\t" $4 "\t" $5
    }
  ' "$plan" "$QUALIFIED_FILE" \
    | rank_candidate_rows 2 >"$output"
}

rank_watchlist_rows() {
  local limit="$1"
  awk -F '\t' -v limit="$limit" '
    function better(a, b) {
      if (days[a] != days[b]) return days[a] > days[b]
      if (minimum[a] != minimum[b]) return minimum[a] > minimum[b]
      if (average[a] != average[b]) return average[a] > average[b]
      return candidate[a] < candidate[b]
    }
    function swap(a, b, value) {
      value=row[a]; row[a]=row[b]; row[b]=value
      value=candidate[a]; candidate[a]=candidate[b]; candidate[b]=value
      value=days[a]; days[a]=days[b]; days[b]=value
      value=minimum[a]; minimum[a]=minimum[b]; minimum[b]=value
      value=average[a]; average[a]=average[b]; average[b]=value
    }
    NF >= 4 {
      count++
      row[count]=$0
      candidate[count]=$1
      days[count]=$2+0
      minimum[count]=$3+0
      average[count]=$4+0
    }
    END {
      for (i=1; i<=count; i++) {
        best=i
        for (j=i+1; j<=count; j++) if (better(j, best)) best=j
        if (best != i) swap(i, best)
      }
      for (i=1; i<=count && i<=limit; i++) print row[i]
    }
  '
}

rank_candidate_rows() {
  local limit="$1"
  awk -F '\t' -v limit="$limit" '
    function better(a, b) {
      if (minimum[a] != minimum[b]) return minimum[a] > minimum[b]
      if (average[a] != average[b]) return average[a] > average[b]
      if (days[a] != days[b]) return days[a] > days[b]
      return candidate[a] < candidate[b]
    }
    function swap(a, b, value) {
      value=row[a]; row[a]=row[b]; row[b]=value
      value=candidate[a]; candidate[a]=candidate[b]; candidate[b]=value
      value=days[a]; days[a]=days[b]; days[b]=value
      value=minimum[a]; minimum[a]=minimum[b]; minimum[b]=value
      value=average[a]; average[a]=average[b]; average[b]=value
    }
    NF >= 4 {
      count++
      row[count]=$0
      candidate[count]=$1
      days[count]=$2+0
      minimum[count]=$3+0
      average[count]=$4+0
    }
    END {
      for (i=1; i<=count; i++) {
        best=i
        for (j=i+1; j<=count; j++) if (better(j, best)) best=j
        if (best != i) swap(i, best)
      }
      for (i=1; i<=count && i<=limit; i++) print row[i]
    }
  '
}

record_content() {
  local records_file="$1" name="$2"
  awk -F '\t' -v name="$name" '$1 == name {print $2; exit}' "$records_file"
}

primary_records_have_duplicates() {
  local current_records="$1"
  local -a primary_names=()
  local name ip seen=""
  read -r -a primary_names <<<"$CFIP_AUTO_SYNC_PRIMARY_RECORDS"
  for name in "${primary_names[@]}"; do
    ip="$(record_content "$current_records" "$name")"
    [ -n "$ip" ] || return 1
    case " $seen " in
      *" $ip "*) return 0 ;;
      *) seen="$seen $ip" ;;
    esac
  done
  return 1
}

GLOBAL_DEDUPE_REQUIRED=0
GLOBAL_DEDUPE_READY=0
GLOBAL_DEDUPE_TARGET=""
GLOBAL_DEDUPE_REASON=""

choose_pending_global_dedupe_target() {
  local current_records="$1" qualified="$2" output="$3"
  local configured="${CF_RECORD_NAMES:-${CF_RECORD_NAME:-}}"
  local -a record_names=() primary_names=() competition_names=()
  local name ip current_ip seen="" duplicate_target="" duplicate_ip=""
  local candidate days minimum average safe

  GLOBAL_DEDUPE_REQUIRED=0
  GLOBAL_DEDUPE_READY=0
  GLOBAL_DEDUPE_TARGET=""
  GLOBAL_DEDUPE_REASON=""
  : >"$output"

  read -r -a record_names <<<"$(printf '%s' "$configured" | tr ', ' '\n\n' | sed '/^$/d' | tr '\n' ' ')"
  read -r -a primary_names <<<"$CFIP_AUTO_SYNC_PRIMARY_RECORDS"
  read -r -a competition_names <<<"$CFIP_AUTO_SYNC_RECORDS"
  [ "${#record_names[@]}" -eq 5 ] || die "global duplicate planner requires exactly five configured slots"
  [ "${#primary_names[@]}" -eq 3 ] || die "exactly three primary records are required"
  [ "${#competition_names[@]}" -eq 2 ] || die "exactly two competition records are required"

  # Preserve the earliest configured occurrence and repair only the later
  # duplicate. A one-record transition cannot safely replace an earlier slot
  # while its value is still exposed elsewhere.
  for name in "${record_names[@]}"; do
    current_ip="$(record_content "$current_records" "$name")"
    [ -n "$current_ip" ] || die "cannot determine all five slot contents"
    case " $seen " in
      *" $current_ip "*)
        if [ -z "$duplicate_target" ]; then
          duplicate_target="$name"
          duplicate_ip="$current_ip"
        fi
        ;;
      *) seen="$seen $current_ip" ;;
    esac
  done
  [ -n "$duplicate_target" ] || return 0

  for name in "${primary_names[@]}"; do
    if [ "$name" = "$duplicate_target" ]; then
      # Primary duplicate repair remains owned by build_primary_targets.
      GLOBAL_DEDUPE_REASON="primary_duplicate_requires_primary_planner"
      return 0
    fi
  done
  for name in "${competition_names[@]}"; do
    [ "$name" = "$duplicate_target" ] && break
  done
  [ "$name" = "$duplicate_target" ] || {
    GLOBAL_DEDUPE_REASON="duplicate_target_is_outside_primary_or_competition_slots"
    return 0
  }

  GLOBAL_DEDUPE_REQUIRED=1
  GLOBAL_DEDUPE_TARGET="$duplicate_target"
  GLOBAL_DEDUPE_REASON="duplicate_competition_slot_has_no_safe_qualified_replacement"

  # qualified is the current-cycle competition qualification output. It is
  # already ranked by the existing quality order; skip candidates exposed in
  # any of the other four slots and take the first safe one.
  while IFS=$'\t' read -r candidate days minimum average; do
    [ -n "$candidate" ] || continue
    safe=1
    for name in "${record_names[@]}"; do
      [ "$name" = "$duplicate_target" ] && continue
      current_ip="$(record_content "$current_records" "$name")"
      [ "$current_ip" != "$candidate" ] || { safe=0; break; }
    done
    [ "$safe" -eq 1 ] || continue
    decimal_at_least "$minimum" "$CFIP_AUTO_SYNC_MIN_MBPS" || continue
    printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$duplicate_target" "$candidate" \
      "$duplicate_ip" "$minimum" "$average" global_dedupe >"$output"
    GLOBAL_DEDUPE_READY=1
    GLOBAL_DEDUPE_REASON="safe_qualified_replacement_available"
    return 0
  done < <(rank_candidate_rows 1000 <"$qualified")
}

build_competition_targets() {
  local current_records="$1" qualified="$2" output="$3"
  local -a competition_names=() primary_names=() challengers=() mins=() avgs=()
  local name ip days minimum average desired source index
  local current_name current_ip occupied="" qualified_seen=0 blocked_by_occupied=0
  COMPETITION_TARGETS_BLOCKED_BY_DEDUPE=0
  read -r -a competition_names <<<"$CFIP_AUTO_SYNC_RECORDS"
  read -r -a primary_names <<<"$CFIP_AUTO_SYNC_PRIMARY_RECORDS"
  [ "${#competition_names[@]}" -eq 2 ] || die "exactly two competition records are required"
  [ "${#primary_names[@]}" -eq 3 ] || die "exactly three primary records are required"
  for current_name in "${primary_names[@]}" "${competition_names[@]}"; do
    current_ip="$(record_content "$current_records" "$current_name")"
    [ -n "$current_ip" ] || die "cannot resolve all five configured slot contents"
    occupied="$occupied $current_ip"
  done

  while IFS=$'\t' read -r ip days minimum average; do
    [ -n "$ip" ] || continue
    qualified_seen=1
    case " $occupied " in
      *" $ip "*) blocked_by_occupied=1; continue ;;
    esac
    challengers+=("$ip"); mins+=("$minimum"); avgs+=("$average")
    [ "${#challengers[@]}" -ge 2 ] && break
  done <"$qualified"
  if [ "$qualified_seen" -eq 1 ] && [ "${#challengers[@]}" -eq 0 ] && [ "$blocked_by_occupied" -eq 1 ]; then
    COMPETITION_TARGETS_BLOCKED_BY_DEDUPE=1
  fi

  : >"$output"
  for index in 0 1; do
    name="${competition_names[$index]}"
    if [ "$index" -lt "${#challengers[@]}" ]; then
      desired="${challengers[$index]}"; minimum="${mins[$index]}"; average="${avgs[$index]}"; source=challenger
    else
      desired="$(record_content "$current_records" "$name")"
      minimum="-"; average="-"; source=retained
    fi
    printf '%s\t%s\t%s\t%s\t%s\n' "$name" "$desired" "$minimum" "$average" "$source" >>"$output"
  done
}

PRIMARY_BASELINE_READY=0
PRIMARY_REPAIR_REQUIRED=0
PRIMARY_REPAIR_READY=0
PRIMARY_REPAIR_TARGET=""
PRIMARY_REPAIR_REASON=""
COMPETITION_TRANSITION_STATE=none
COMPETITION_TARGETS_BLOCKED_BY_DEDUPE=0

primary_ip_is_qualified() {
  local candidate="$1" primary_qualified="$2" competition_qualified="$3"
  awk -F '\t' -v ip="$candidate" -v primary_file="$primary_qualified" \
      -v competition_file="$competition_qualified" '
    FILENAME == primary_file && FNR > 1 && $1 == ip && $7 == "primary_baseline_qualified" {found=1}
    FILENAME == competition_file && FNR > 1 && $1 == ip && $7 == "competition_qualified" {found=1}
    END {exit found ? 0 : 1}
  ' "$primary_qualified" "$competition_qualified"
}

primary_slot_is_degraded() {
  local candidate="$1"
  [ -s "$PRIMARY_CANARY_HISTORY_FILE" ] || return 1
  awk -F '\t' -v ip="$candidate" -v floor="$CFIP_AUTO_SYNC_PRIMARY_MIN_MBPS" '
    NR == 1 || $2 != ip {next}
    {
      day=substr($1, 1, 10)
      if (!(day in day_index)) {
        day_index[day]=++day_count
        day_order[day_count]=day
      }
      day_number=day_index[day]
      if ($12 != "pass" || ($6 + 0) < (floor + 0)) bad[day_number]=1
      if ($8 != "200" || $9 != "200" || ($10 + 0) < 20000000 || ($11 + 0) < 20000000)
        hard[day_number]=1
    }
    END {
      if (day_count < 1) exit 1
      latest=day_index[day_order[day_count]]
      if (hard[latest]) exit 0
      if (day_count < 2) exit 1
      previous=day_index[day_order[day_count - 1]]
      exit (bad[latest] && bad[previous]) ? 0 : 1
    }
  ' "$PRIMARY_CANARY_HISTORY_FILE"
}

select_primary_repair_candidate() {
  local current_records="$1" primary_qualified="$2" competition_qualified="$3" output="$4"
  awk -F '\t' -v current_file="$current_records" -v primary_file="$primary_qualified" \
      -v competition_file="$competition_qualified" -v primary_min="$CFIP_AUTO_SYNC_PRIMARY_MIN_MBPS" '
    FILENAME == current_file {
      occupied[$2]=1
      next
    }
    FILENAME == primary_file && FNR > 1 && $7 == "primary_baseline_qualified" {
      if (($4 + 0) >= (primary_min + 0)) add($1, $2, $4, $5, "primary_history")
      next
    }
    FILENAME == competition_file && FNR > 1 && $7 == "competition_qualified" {
      if (($4 + 0) >= (primary_min + 0)) add($1, $2, $4, $5, "competition_history")
      next
    }
    function add(ip, days, minimum, average, source) {
      if (ip == "" || (ip in occupied)) return
      if (!(ip in minimums) || (minimum + 0) > minimums[ip] ||
          ((minimum + 0) == minimums[ip] && (average + 0) > averages[ip]) ||
          ((minimum + 0) == minimums[ip] && (average + 0) == averages[ip] && (days + 0) > days_by_ip[ip])) {
        days_by_ip[ip]=days + 0
        minimums[ip]=minimum + 0
        averages[ip]=average + 0
        sources[ip]=source
      }
    }
    END {
      for (ip in minimums)
        printf "%s\t%d\t%.2f\t%.2f\t%s\n", ip, days_by_ip[ip], minimums[ip], averages[ip], sources[ip]
    }
  ' "$current_records" "$primary_qualified" "$competition_qualified" \
    | rank_candidate_rows 1 >"$output"
}

build_primary_targets() {
  local current_records="$1" primary_qualified="$2" competition_qualified="$3" output="$4"
  local pool="$output.pool.$$" ranked="$output.ranked.$$" rc=0 index=0 name pool_rows
  local repair_candidate_file="$output.repair.$$" repair_row=""
  local degraded_target="" current_candidate repair_candidate repair_days repair_min repair_avg repair_source
  local -a primary_names=() winners=() mins=() avgs=() sources=()
  read -r -a primary_names <<<"$CFIP_AUTO_SYNC_PRIMARY_RECORDS"
  [ "${#primary_names[@]}" -eq 3 ] || die "exactly three primary records are required"
  : >"$output"
  PRIMARY_BASELINE_READY=0
  PRIMARY_REPAIR_REQUIRED=0
  PRIMARY_REPAIR_READY=0
  PRIMARY_REPAIR_TARGET=""
  PRIMARY_REPAIR_REASON=""

  # A degraded primary gets first claim on a safe, already qualified
  # candidate. This prevents the competition planner from consuming the only
  # good candidate while a slow primary remains exposed.
  for name in "${primary_names[@]}"; do
    current_candidate="$(record_content "$current_records" "$name")"
    [ -n "$current_candidate" ] || die "cannot resolve all primary record contents"
    if ! primary_ip_is_qualified "$current_candidate" "$primary_qualified" "$competition_qualified" \
       && primary_slot_is_degraded "$current_candidate"; then
      PRIMARY_REPAIR_REQUIRED=1
      if [ -z "$degraded_target" ]; then
        degraded_target="$name"
        PRIMARY_REPAIR_TARGET="$name"
      fi
    fi
  done
  if [ -n "$degraded_target" ]; then
    select_primary_repair_candidate "$current_records" "$primary_qualified" \
      "$competition_qualified" "$repair_candidate_file"
    repair_row="$(head -n 1 "$repair_candidate_file" 2>/dev/null || true)"
    if [ -n "$repair_row" ]; then
      IFS=$'\t' read -r repair_candidate repair_days repair_min repair_avg repair_source <<<"$repair_row"
      for name in "${primary_names[@]}"; do
        current_candidate="$(record_content "$current_records" "$name")"
        if [ "$name" = "$degraded_target" ]; then
          printf '%s\t%s\t%s\t%s\tdegraded_repair\n' "$name" "$repair_candidate" \
            "$repair_min" "$repair_avg" >>"$output"
        else
          printf '%s\t%s\t\t\tdegraded_hold\n' "$name" "$current_candidate" >>"$output"
        fi
      done
      PRIMARY_REPAIR_READY=1
      PRIMARY_REPAIR_REASON="degraded_primary_slot_needs_priority_repair"
    else
      PRIMARY_REPAIR_REASON="degraded_primary_slot_has_no_safe_qualified_replacement"
    fi
    rm -f "$repair_candidate_file"
    return 0
  fi

  awk -F '\t' -v current_file="$current_records" -v primary_file="$primary_qualified" \
      -v competition_file="$competition_qualified" -v primary_names="$CFIP_AUTO_SYNC_PRIMARY_RECORDS" \
      -v competition_names="$CFIP_AUTO_SYNC_RECORDS" -v primary_min="$CFIP_AUTO_SYNC_PRIMARY_MIN_MBPS" \
      -v improvement="$CFIP_AUTO_SYNC_PRIMARY_IMPROVEMENT_PERCENT" '
    FILENAME == current_file {records[$1]=$2; next}
    FILENAME == primary_file {
      if (FNR > 1 && $7 == "primary_baseline_qualified") {
        p_days[$1]=$2+0; p_min[$1]=$4+0; p_avg[$1]=$5+0
      }
      next
    }
    FILENAME == competition_file {
      if (FNR > 1 && $7 == "competition_qualified") {
        c_days[$1]=$2+0; c_min[$1]=$4+0; c_avg[$1]=$5+0
      }
      next
    }
    END {
      primary_count=split(primary_names, primary_record, /[ ]+/)
      competition_count=split(competition_names, competition_record, /[ ]+/)
      weak_min=""
      for (i=1; i<=primary_count; i++) {
        ip=records[primary_record[i]]
        if (ip == "") exit 4
        current_count[ip]++
        if (current_count[ip] > 1) duplicate_primary=1
        current_primary[ip]=1
      }
      for (i=1; i<=primary_count; i++) {
        ip=records[primary_record[i]]
        valid_current=0
        if (ip in p_min) {
          pool[ip]=1; days[ip]=p_days[ip]; minimum[ip]=p_min[ip]; average[ip]=p_avg[ip]; source[ip]="primary_history"
          valid_current=1
        } else if ((ip in c_min) && c_min[ip] >= primary_min) {
          pool[ip]=1; days[ip]=c_days[ip]; minimum[ip]=c_min[ip]; average[ip]=c_avg[ip]; source[ip]="competition_history"
          valid_current=1
        } else if (duplicate_primary && current_count[ip] > 1) {
          # Keep one incumbent reference while replacing its later duplicate.
          # A missing qualification means it is below the primary gate; every
          # replacement still has to satisfy primary_min and is therefore safer.
          pool[ip]=1; days[ip]=0; minimum[ip]=0; average[ip]=0; source[ip]="duplicate_incumbent"
        } else exit 3
        if (valid_current && (weak_min == "" || minimum[ip] < weak_min)) weak_min=minimum[ip]
      }
      for (ip in p_min) {
        pool[ip]=1; days[ip]=p_days[ip]; minimum[ip]=p_min[ip]; average[ip]=p_avg[ip]; source[ip]="primary_history"
      }
      for (i=1; i<=competition_count; i++) {
        ip=records[competition_record[i]]
        if (ip == "" || (ip in current_primary) || !(ip in c_min)) continue
        if (c_min[ip] < primary_min) continue
        if (duplicate_primary) {
          if (weak_min != "" && c_min[ip] <= weak_min) continue
          pool[ip]=1; days[ip]=c_days[ip]; minimum[ip]=c_min[ip]; average[ip]=c_avg[ip]; source[ip]="duplicate_repair"
        } else {
          if ((c_min[ip] * 100) + 0.0001 < weak_min * (100 + improvement)) continue
          pool[ip]=1; days[ip]=c_days[ip]; minimum[ip]=c_min[ip]; average[ip]=c_avg[ip]; source[ip]="challenger"
        }
      }
      if (duplicate_primary) {
        # Duplicate repair may need a qualified competition candidate that is
        # no longer exposed in auto3/auto4; otherwise the repair pool can be
        # smaller than three even though a safe replacement is available.
        for (ip in c_min) {
          if ((ip in current_primary) || c_min[ip] < primary_min || (weak_min != "" && c_min[ip] <= weak_min)) continue
          pool[ip]=1; days[ip]=c_days[ip]; minimum[ip]=c_min[ip]; average[ip]=c_avg[ip]; source[ip]="duplicate_repair"
        }
      }
      for (ip in pool)
        printf "%s\t%d\t%.2f\t%.2f\t%s\n", ip, days[ip], minimum[ip], average[ip], source[ip]
    }
  ' "$current_records" "$primary_qualified" "$competition_qualified" >"$pool" || rc=$?
  case "$rc" in
    0) ;;
    3) rm -f "$pool" "$ranked"; return 0 ;;
    4) rm -f "$pool" "$ranked"; die "cannot resolve all primary record contents" ;;
    *) rm -f "$pool" "$ranked"; die "cannot build primary ranking pool" ;;
  esac

  pool_rows="$(awk 'END {print NR + 0}' "$pool")"
  rank_candidate_rows "$pool_rows" <"$pool" >"$ranked"
  [ "$(awk 'END {print NR + 0}' "$ranked")" -ge 3 ] \
    || { rm -f "$pool" "$ranked"; return 0; }
  while IFS=$'\t' read -r candidate days minimum average source; do
    winners+=("$candidate"); mins+=("$minimum"); avgs+=("$average"); sources+=("$source")
  done <"$ranked"
  local duplicate_primary=0 seen_current="" current_candidate row
  for name in "${primary_names[@]}"; do
    current_candidate="$(record_content "$current_records" "$name")"
    case " $seen_current " in
      *" $current_candidate "*) duplicate_primary=1 ;;
      *) seen_current="$seen_current $current_candidate" ;;
    esac
  done
  if [ "$duplicate_primary" -eq 1 ]; then
    local assigned="" selected_candidate selected_days selected_min selected_avg selected_source
    local row primary_name other_primary same_count
    : >"$output"

    # Preserve every currently unique, still-qualified primary first. This
    # prevents a duplicate repair from stealing a healthy slot merely because
    # that slot appears later in the configured record order.
    for primary_name in "${primary_names[@]}"; do
      current_candidate="$(record_content "$current_records" "$primary_name")"
      same_count=0
      for other_primary in "${primary_names[@]}"; do
        other_current="$(record_content "$current_records" "$other_primary")"
        [ "$other_current" = "$current_candidate" ] && same_count=$((same_count + 1))
      done
      [ "$same_count" -eq 1 ] || continue
      row="$(awk -F '\t' -v ip="$current_candidate" '$1 == ip {print; exit}' "$ranked")"
      [ -n "$row" ] || { rm -f "$pool" "$ranked"; return 0; }
      IFS=$'\t' read -r selected_candidate selected_days selected_min selected_avg selected_source <<<"$row"
      printf '%s\t%s\t%s\t%s\t%s\n' "$primary_name" "$selected_candidate" "$selected_min" \
        "$selected_avg" "$selected_source" >>"$output"
      assigned="$assigned $selected_candidate"
    done

    # Keep the first occurrence of each duplicated current IP, then replace
    # only later duplicates with the best unassigned qualified candidate.
    for name in "${primary_names[@]}"; do
      current_candidate="$(record_content "$current_records" "$name")"
      same_count=0
      for other_primary in "${primary_names[@]}"; do
        other_current="$(record_content "$current_records" "$other_primary")"
        [ "$other_current" = "$current_candidate" ] && same_count=$((same_count + 1))
      done
      [ "$same_count" -gt 1 ] || continue
      case " $assigned " in
        *" $current_candidate "*)
          selected_candidate=""; selected_days=""; selected_min=""; selected_avg=""; selected_source=""
          while IFS=$'\t' read -r candidate days minimum average source; do
            case " $assigned " in *" $candidate "*) continue ;; esac
            selected_candidate="$candidate"; selected_days="$days"; selected_min="$minimum"
            selected_avg="$average"; selected_source="$source"; break
          done <"$ranked"
          if [ -z "$selected_candidate" ]; then
            while IFS=$'\t' read -r candidate days minimum average source; do
              case " $assigned " in *" $candidate "*) continue ;; esac
              selected_candidate="$candidate"; selected_days="$days"; selected_min="$minimum"
              selected_avg="$average"; selected_source="$source"; break
            done <"$ranked"
          fi
          [ -n "$selected_candidate" ] || { rm -f "$pool" "$ranked"; return 0; }
          printf '%s\t%s\t%s\t%s\t%s\n' "$name" "$selected_candidate" "$selected_min" \
            "$selected_avg" "$selected_source" >>"$output"
          assigned="$assigned $selected_candidate"
          ;;
        *)
          row="$(awk -F '\t' -v ip="$current_candidate" '$1 == ip {print; exit}' "$ranked")"
          if [ -z "$row" ]; then
            rm -f "$pool" "$ranked"
            return 0
          fi
          IFS=$'\t' read -r selected_candidate selected_days selected_min selected_avg selected_source <<<"$row"
          printf '%s\t%s\t%s\t%s\t%s\n' "$name" "$selected_candidate" "$selected_min" \
            "$selected_avg" "$selected_source" >>"$output"
          assigned="$assigned $selected_candidate"
          ;;
      esac
    done
    PRIMARY_BASELINE_READY=1
    rm -f "$pool" "$ranked"
    return 0
  fi
  for index in 0 1 2; do
    name="${primary_names[$index]}"
    printf '%s\t%s\t%s\t%s\t%s\n' "$name" "${winners[$index]}" "${mins[$index]}" \
      "${avgs[$index]}" "${sources[$index]}" >>"$output"
  done
  rm -f "$pool" "$ranked"
  PRIMARY_BASELINE_READY=1
}
choose_pending_target() {
  local current_records="$1" targets="$2" output="$3"
  local name desired minimum average source current index other mismatch=0 same_set=1
  local desired_count current_count conflict
  local -a names=() desireds=() minimums=() averages=() sources=() currents=()
  COMPETITION_TRANSITION_STATE=none
  : >"$output"
  while IFS=$'\t' read -r name desired minimum average source; do
    current="$(record_content "$current_records" "$name")"
    [ -n "$current" ] || die "cannot determine current target record content"
    names+=("$name"); desireds+=("$desired"); minimums+=("$minimum")
    averages+=("$average"); sources+=("$source"); currents+=("$current")
    [ "$current" = "$desired" ] || mismatch=1
  done <"$targets"
  [ "$mismatch" -eq 1 ] || return 0

  # Keep the existing permutation when only slot order changed. A ranking
  # label is not worth temporarily exposing the same IP in both slots.
  for desired in "${desireds[@]}"; do
    desired_count=0; current_count=0
    for other in "${desireds[@]}"; do
      [ "$other" = "$desired" ] && desired_count=$((desired_count + 1))
    done
    for other in "${currents[@]}"; do
      [ "$other" = "$desired" ] && current_count=$((current_count + 1))
    done
    [ "$desired_count" -eq "$current_count" ] || { same_set=0; break; }
  done
  if [ "$same_set" -eq 1 ]; then
    COMPETITION_TRANSITION_STATE=order_only
    return 0
  fi

  for index in "${!names[@]}"; do
    [ "${currents[$index]}" != "${desireds[$index]}" ] || continue
    conflict=0
    for other in "${!names[@]}"; do
      [ "$other" = "$index" ] && continue
      [ "${currents[$other]}" = "${desireds[$index]}" ] && { conflict=1; break; }
    done
    [ "$conflict" -eq 0 ] || continue
    printf '%s\t%s\t%s\t%s\t%s\t%s\n' \
      "${names[$index]}" "${desireds[$index]}" "${currents[$index]}" \
      "${minimums[$index]}" "${averages[$index]}" "${sources[$index]}" >"$output"
    COMPETITION_TRANSITION_STATE=ready
    return 0
  done
  COMPETITION_TRANSITION_STATE=blocked
}

# Veto only a routine swap. Missing or degraded incumbents keep the existing plan.
competition_retention() {
  local pending=$1 plan=$2 probes=$3 started=$4 slot next_ip incumbent minimum avg source
  IFS=$'\t' read -r slot next_ip incumbent minimum avg source <"$pending"
  [[ $source == challenger && $next_ip != "$incumbent" ]] || return 0
  awk -F '\t' -v a="$incumbent" -v b="$next_ip" -v start="$started" \
      -v floor="$CFIP_AUTO_SYNC_MIN_MBPS" -v proposed="$minimum" '
    FILENAME==ARGV[1] {
      if (FNR>1) { planned[$1]++; epoch[$1]=$2 }
      next
    }
    FILENAME==ARGV[2] {
      if ($1>=start && ($2==a || $2==b)) {
        seen[$2]++
        if (NF==5 && $5=="pass" && $3==epoch[$2]) { at[$2]=$1; speed[$2]=$4 }
      }
      next
    }
    FNR>1 && ($1==a || $1==b) {
      rows[$1]++
      if (NF==8 && $7=="competition_qualified" && $8=="router_isolated_xray" &&
          $6==at[$1] && $2>=3 && $3>=3) window[$1]=$4
    }
    function comparable(ip) {
      return planned[ip]==1 && seen[ip]==1 && rows[ip]==1 &&
             window[ip]+0>=floor && speed[ip]+0>=window[ip]+0
    }
    END {
      if (!comparable(a) || !comparable(b) || epoch[a]!=epoch[b] || window[b]+0!=proposed+0) exit
      # Work in hundredths, the precision recorded by the gate. An exact 25% gain qualifies.
      if (int(window[b]*100+.5)*4 < int(window[a]*100+.5)*5 &&
          int(speed[b]*100+.5)*4 < int(speed[a]*100+.5)*5)
        printf "measured_incumbent_retained,challenger=%s,window=%.2f/%.2f,round=%.2f/%.2f,gain_pct=25", b,window[a],window[b],speed[a],speed[b]
    }
  ' "$plan" "$probes" "$QUALIFIED_FILE"
}

assert_competition_update_safe() {
  local current_records="$1" target="$2" candidate="$3"
  local name current configured="${CF_RECORD_NAMES:-${CF_RECORD_NAME:-}}"
  local -a record_names=()
  DUPLICATE_GUARD_REASON=""
  read -r -a record_names <<<"$(printf '%s' "$configured" | tr ', ' '\n\n' | sed '/^$/d' | tr '\n' ' ')"
  [ "${#record_names[@]}" -eq 5 ] || die "global duplicate check requires exactly five configured slots"
  for name in "${record_names[@]}"; do
    [ "$name" = "$target" ] && continue
    current="$(record_content "$current_records" "$name")"
    [ -n "$current" ] || die "cannot determine current slot content for global duplicate check"
    if [ "$current" = "$candidate" ]; then
      DUPLICATE_GUARD_REASON="duplicate_with=$name"
      return 1
    fi
  done
}

assert_record_snapshot_unchanged() {
  local expected="$1" actual="$2" name expected_ip actual_ip configured="${CF_RECORD_NAMES:-${CF_RECORD_NAME:-}}"
  local -a record_names=()
  read -r -a record_names <<<"$(printf '%s' "$configured" | tr ', ' '\n\n' | sed '/^$/d' | tr '\n' ' ')"
  [ "${#record_names[@]}" -eq 5 ] || die "snapshot check requires exactly five configured slots"
  for name in "${record_names[@]}"; do
    expected_ip="$(record_content "$expected" "$name")"
    actual_ip="$(record_content "$actual" "$name")"
    [ -n "$expected_ip" ] && [ -n "$actual_ip" ] \
      || die "cannot compare complete five-slot Cloudflare snapshot"
    [ "$expected_ip" = "$actual_ip" ] \
      || die "Cloudflare slot changed concurrently before update: $name"
  done
}

verify_record_transition() {
  local before="$1" after="$2" target="$3" candidate="$4"
  local name before_ip after_ip configured="${CF_RECORD_NAMES:-${CF_RECORD_NAME:-}}"
  local -a record_names=()
  read -r -a record_names <<<"$(printf '%s' "$configured" | tr ', ' '\n\n' | sed '/^$/d' | tr '\n' ' ')"
  [ "${#record_names[@]}" -eq 5 ] || die "transition check requires exactly five configured slots"
  for name in "${record_names[@]}"; do
    before_ip="$(record_content "$before" "$name")"
    after_ip="$(record_content "$after" "$name")"
    [ -n "$before_ip" ] && [ -n "$after_ip" ] \
      || die "cannot verify complete five-slot Cloudflare transition"
    if [ "$name" = "$target" ]; then
      [ "$after_ip" = "$candidate" ] || die "Cloudflare target content mismatch after update"
    else
      [ "$after_ip" = "$before_ip" ] \
        || die "unexpected Cloudflare slot changed during update: $name"
      [ "$after_ip" != "$candidate" ] \
        || die "post-update five-slot verification found a duplicate with $name"
    fi
  done
}

choose_pending_primary_target() {
  local current_records="$1" targets="$2" output="$3"
  local name desired minimum average source current other_name other_current
  local -a primary_names=() competition_names=()
  read -r -a primary_names <<<"$CFIP_AUTO_SYNC_PRIMARY_RECORDS"
  read -r -a competition_names <<<"$CFIP_AUTO_SYNC_RECORDS"
  : >"$output"
  while IFS=$'\t' read -r name desired minimum average source; do
    current="$(record_content "$current_records" "$name")"
    [ -n "$current" ] || die "cannot determine current primary target record content"
    [ "$current" != "$desired" ] || continue
    # A one-record update cannot safely swap two primary slots. Reject a
    # desired IP that is currently held by another primary record, otherwise
    # the update would create a duplicate exposed primary slot.
    for other_name in "${primary_names[@]}"; do
      [ "$other_name" = "$name" ] && continue
      other_current="$(record_content "$current_records" "$other_name")"
      [ -n "$other_current" ] || die "cannot determine current primary record content"
      [ "$other_current" = "$desired" ] && continue 2
    done
    for other_name in "${competition_names[@]}"; do
      other_current="$(record_content "$current_records" "$other_name")"
      [ -n "$other_current" ] || die "cannot determine current competition record content"
      [ "$other_current" = "$desired" ] && continue 2
    done
    printf '%s\t%s\t%s\t%s\t%s\t%s\n' \
      "$name" "$desired" "$current" "$minimum" "$average" "$source" >"$output"
    return 0
  done <"$targets"
}

plan_primary_repair_transition() {
  local current_records="$1" qualified_file="$2" competition_targets="$3" pending="$4"

  # A primary replacement may need a primary-grade candidate (>=4.0 MB/s),
  # while the pool only has a competition-grade candidate outside the five
  # exposed slots. Put that safer candidate in auto3/auto4 first so an already
  # qualified competition candidate is released for the next natural cycle.
  # This remains a single competition-slot transition.
  build_competition_targets "$current_records" "$qualified_file" "$competition_targets"
  choose_pending_target "$current_records" "$competition_targets" "$pending"
  [ -s "$pending" ]
}

validate_target_records() {
  local configured="${CF_RECORD_NAMES:-${CF_RECORD_NAME:-}}" target found
  local -a competition=() primary=()
  [ -n "$configured" ] || die "configured Cloudflare record list is empty"
  read -r -a competition <<<"$CFIP_AUTO_SYNC_RECORDS"
  read -r -a primary <<<"$CFIP_AUTO_SYNC_PRIMARY_RECORDS"
  [ "${#competition[@]}" -eq 2 ] || die "exactly two competition records must be configured"
  [ "${#primary[@]}" -eq 3 ] || die "exactly three primary records must be configured"
  for target in "${primary[@]}" "${competition[@]}"; do
    found=0
    for record in $(printf '%s\n' "$configured" | tr ', ' '\n\n' | sed '/^$/d'); do
      [ "$target" = "$record" ] && found=1
    done
    [ "$found" -eq 1 ] || die "automatic sync target is outside configured record list: $target"
  done
  for target in "${primary[@]}"; do
    case " $CFIP_AUTO_SYNC_RECORDS " in *" $target "*) die "primary and competition records must be disjoint" ;; esac
  done
}
collect_current_records() {
  local output="$1" configured="${CF_RECORD_NAMES:-${CF_RECORD_NAME:-}}" record response
  : >"$output"
  for record in $(printf '%s\n' "$configured" | tr ', ' '\n\n' | sed '/^$/d'); do
    response="$TMP_DIR/record-$(printf '%s' "$record" | sha256sum | awk '{print $1}').json"
    cf_get_record "$record" "$response" || die "cannot read Cloudflare record: $record"
    printf '%s\t%s\n' "$record" "$(jq -r '.result[0].content' "$response")" >>"$output"
  done
}

collect_current_records_safe() {
  local output="$1" configured="${CF_RECORD_NAMES:-${CF_RECORD_NAME:-}}" record response content identity baseline
  local identities="$output.ids"
  : >"$identities" || return 1
  : >"$output"
  for record in $(printf '%s\n' "$configured" | tr ', ' '\n\n' | sed '/^$/d'); do
    response="$TMP_DIR/rollback-record-$(printf '%s' "$record" | sha256sum | awk '{print $1}').json"
    cf_get_record "$record" "$response" || return 1
    identity=$(jq -ce '.result[0] | select(.ttl == 60 and .proxied == false) |
      [.id,.name,.type,.content,.modified_on,.ttl,.proxied]' "$response") || return 1
    jq -er '.result[0].id' "$response" >>"$identities" || return 1
    # The target gets a new version after PATCH; its receipt is checked separately.
    baseline="$response.identity"
    if [ "$output" = "$TMP_DIR/locked.tsv" ]; then
      printf '%s\n' "$identity" >"$baseline" || return 1
    elif [ "$record" != "$ROLLBACK_RECORD_NAME" ] || [ "$WRITE_PHASE" = sending ]; then
      [ -f "$baseline" ] && [ "$(cat "$baseline")" = "$identity" ] || return 1
    fi
    content="$(jq -r '.result[0].content // empty' "$response")"
    [ -n "$content" ] || return 1
    printf '%s\t%s\n' "$record" "$content" >>"$output"
  done
  awk 'seen[$0]++ {exit 1} END {if (NR != 5) exit 1}' "$identities" &&
    awk -F '\t' 'seen[$2]++ {exit 1} END {if (NR != 5) exit 1}' "$output"
}

rollback_snapshot_matches() {
  local expected="$1" actual="$2" name expected_ip actual_ip
  local configured="${CF_RECORD_NAMES:-${CF_RECORD_NAME:-}}"
  for name in $(printf '%s\n' "$configured" | tr ', ' '\n\n' | sed '/^$/d'); do
    expected_ip="$(record_content "$expected" "$name")"
    actual_ip="$(record_content "$actual" "$name")"
    [ -n "$expected_ip" ] && [ "$expected_ip" = "$actual_ip" ] || return 1
  done
}

commit_verified_update() {
  local target_kind="$1" target="$ROLLBACK_RECORD_NAME" candidate="$APPLIED_CONTENT"
  local previous_content="$ROLLBACK_CONTENT" target_source="$2" candidate_min="$3" candidate_avg="$4"
  if ! owns_transition; then
    UPDATE_APPLIED=0
    die "DNS ownership changed during verification"
  fi
  # Reporting failures must not undo a verified update.
  UPDATE_APPLIED=0
  write_phase verified
  printf 'last_record=%s\nlast_candidate=%s\nlast_source=%s\nupdated_at=%s\n' \
    "$target" "$candidate" "$target_source" "$(date '+%F %T')" >"$STATE_FILE.tmp.$$"
  chmod 600 "$STATE_FILE.tmp.$$"
  mv -f "$STATE_FILE.tmp.$$" "$STATE_FILE"
  local status=updated
  if [ "$target_kind" = primary ]; then status=primary_updated; fi
  write_report "$status" "$candidate" "$target" "$previous_content" \
    "source=${target_source}_min=${candidate_min:-n/a}_avg=${candidate_avg:-n/a}"
  persist_path "$STATE_FILE" && persist_path "$REPORT_FILE" && persist_path "$HISTORY_FILE" \
    || die "cannot persist verified DNS result"
  SYNC_EVENT_REPORTING=0
  write_phase committed
  archive_write
  log "Cloudflare $target_kind slot sync complete: record=$target; PassWall was not stopped or restarted"
}

run_sync() {
  local canary_started retention
  local export_file qualified_file current_records competition_targets primary_targets pending row_count canary_plan
  local target candidate previous_content candidate_min candidate_avg target_source target_kind=""
  local current_response record_id baseline_pids baseline_listeners baseline_passwall verify_response apply_enabled
  local prepatch_records postpatch_records

  SYNC_TASK_ID="$(date '+%Y%m%dT%H%M%S')-$$"
  SYNC_EVENT_REPORTING=1
  SYNC_FAILURE_STAGE=config
  load_config
  for command in awk bash curl flock jq ln netstat pidof sha256sum ssh timeout; do need_cmd "$command"; done
  [ -x "$GATE_SCRIPT" ] || die "router candidate gate is not executable"
  validate_target_records
  mkdir -p "$APP_DIR"
  [ ! -L "$LOCK_FILE" ] && { [ ! -e "$LOCK_FILE" ] || [ -f "$LOCK_FILE" ]; } || die "unsafe sync lock"
  exec 9>>"$LOCK_FILE"
  flock -n 9 || die "another sidecar auto sync is running"
  SYNC_FAILURE_STAGE=preflight
  if main_project_lock_busy; then
    die "main CFIP project lock is busy"
  fi
  if main_project_lock_busy "$PASSWALL_OBSERVE_LOCK"; then
    die "PassWall observation lock is busy"
  fi

  baseline_pids="$(snapshot_xray_pids)"
  baseline_listeners="$(snapshot_xray_listeners)"
  baseline_passwall="$(sha256sum /etc/config/passwall | awk '{print $1}')"
  [ -n "$baseline_pids" ] || die "no active PassWall Xray process"
  [ -n "$baseline_listeners" ] || die "no active PassWall Xray listener"
  SYNC_FAILURE_STAGE=http_gate_before
  http_gate || die "HTTP gate failed before sidecar sync"

  SYNC_FAILURE_STAGE=prepare
  TMP_DIR="$(mktemp -d /tmp/cfip-sidecar-auto-sync.XXXXXX)"
  chmod 700 "$TMP_DIR"
  export_file="$TMP_DIR/candidates.tsv"
  qualified_file="$TMP_DIR/qualified.tsv"
  current_records="$TMP_DIR/current-records.tsv"
  competition_targets="$TMP_DIR/competition-targets.tsv"
  primary_targets="$TMP_DIR/primary-targets.tsv"
  pending="$TMP_DIR/pending-target.tsv"
  canary_plan="$TMP_DIR/canary-plan.tsv"

  SYNC_FAILURE_STAGE=export
  pull_export "$export_file"
  ingest_reserve_observation
  CFIP_IMPORT_MAX_AGE_SECONDS="$CFIP_AUTO_SYNC_EXPORT_MAX_AGE_SECONDS" \
    "$GATE_SCRIPT" import "$export_file"
  row_count="$(awk 'NR > 1 {count++} END {print count + 0}' "$STAGING_FILE")"
  collect_current_records "$current_records"
  : >"$qualified_file"
  if [ "$row_count" -gt 0 ]; then
    build_canary_plan "$current_records" "$canary_plan"
    canary_started="$(date '+%F %T')"
    run_canaries "$canary_plan"
    "$GATE_SCRIPT" qualify --emit-probes >"$TMP_DIR/competition-probes.tsv"
    refresh_watchlist "$canary_plan"
    choose_qualified_candidates "$qualified_file" "$canary_plan"
  fi
  SYNC_FAILURE_STAGE=qualification
  run_primary_canaries "$current_records"
  "$GATE_SCRIPT" primary-qualify >/dev/null

  build_primary_targets "$current_records" "$PRIMARY_QUALIFIED_FILE" "$QUALIFIED_FILE" "$primary_targets"
  if [ "$PRIMARY_REPAIR_REQUIRED" -eq 1 ]; then
    if [ "$PRIMARY_REPAIR_READY" -eq 1 ]; then
      choose_pending_primary_target "$current_records" "$primary_targets" "$pending"
      [ ! -s "$pending" ] || target_kind=primary
    fi
    if [ ! -s "$pending" ]; then
      if plan_primary_repair_transition "$current_records" "$qualified_file" \
         "$competition_targets" "$pending"; then
        target_kind=competition
        PRIMARY_REPAIR_REASON="safe_competition_transition_available"
      fi
    fi
    if [ ! -s "$pending" ]; then
      write_report awaiting_primary_repair_candidate "" "$PRIMARY_REPAIR_TARGET" "" \
        "$PRIMARY_REPAIR_REASON"
      log "degraded primary repair has priority; no safe single-record replacement is available"
      return 0
    fi
  elif [ "$PRIMARY_BASELINE_READY" -eq 1 ] && primary_records_have_duplicates "$current_records"; then
    choose_pending_primary_target "$current_records" "$primary_targets" "$pending"
    [ ! -s "$pending" ] || target_kind=primary
  fi
  if [ ! -s "$pending" ] && [ "$PRIMARY_REPAIR_REQUIRED" -eq 0 ]; then
    if ! primary_records_have_duplicates "$current_records"; then
      choose_pending_global_dedupe_target "$current_records" "$qualified_file" "$pending"
      if [ "$GLOBAL_DEDUPE_REQUIRED" -eq 1 ]; then
        if [ -s "$pending" ]; then
          target_kind=competition
        else
          write_report awaiting_safe_competition_transition "" "$GLOBAL_DEDUPE_TARGET" "" \
            "global_dedupe:$GLOBAL_DEDUPE_REASON"
          log "existing five-slot duplicate has no safe current-cycle replacement; no Cloudflare write"
          return 0
        fi
      fi
    fi
  fi
  if [ ! -s "$pending" ] && [ "$PRIMARY_REPAIR_REQUIRED" -eq 0 ]; then
    build_competition_targets "$current_records" "$qualified_file" "$competition_targets"
    choose_pending_target "$current_records" "$competition_targets" "$pending"
    if [ -s "$pending" ]; then
      target_kind=competition
      if [ "$row_count" -gt 0 ]; then
        retention="$(competition_retention "$pending" "$canary_plan" "$TMP_DIR/competition-probes.tsv" "$canary_started")"
        if [ -n "$retention" ]; then
          IFS=$'\t' read -r target candidate previous_content _ <"$pending"
          write_report already_present "$previous_content" "$target" "" "$retention"
          return 0
        fi
      fi
    fi
  fi
  if [ ! -s "$pending" ] && [ "$PRIMARY_BASELINE_READY" -eq 1 ]; then
    choose_pending_primary_target "$current_records" "$primary_targets" "$pending"
    [ ! -s "$pending" ] || target_kind=primary
  fi

  if [ ! -s "$pending" ]; then
    if [ "$PRIMARY_REPAIR_REQUIRED" -eq 1 ]; then
      write_report awaiting_primary_repair_candidate "" "$PRIMARY_REPAIR_TARGET" "" \
        "$PRIMARY_REPAIR_REASON"
      log "degraded primary repair has priority; no safe single-record replacement is available"
    elif [ "$PRIMARY_BASELINE_READY" -ne 1 ]; then
      write_report awaiting_primary_baseline "" "" "" primary_records_need_three_distinct_days_on_router_isolated_xray
      log "primary records have not completed the consecutive three-day same-path baseline"
    elif [ "$COMPETITION_TARGETS_BLOCKED_BY_DEDUPE" -eq 1 ]; then
      write_report awaiting_safe_competition_transition "" "" "" all_qualified_competition_candidates_are_already_exposed_in_the_five_slot_set
      log "qualified competition candidates are already exposed in the five-slot set; no safe single-record update"
    elif [ "$row_count" -eq 0 ]; then
      write_report no_candidate "" "" "" sidecar_export_has_no_3.5_MBps_observation_candidate
      log "sidecar export has no observation candidate; primary and competition slots are already safe"
    elif [ ! -s "$qualified_file" ]; then
      write_report awaiting_multiday_gate "" "" "" candidate_not_yet_qualified_for_competition
      log "observation candidates have not completed the consecutive three-day router gate"
    elif [ "$COMPETITION_TRANSITION_STATE" = blocked ]; then
      write_report awaiting_safe_competition_transition "" "" "" no_safe_single_record_competition_update
      log "competition target change has no safe single-record transition"
    elif [ "$COMPETITION_TRANSITION_STATE" = order_only ]; then
      candidate="$(awk -F '\t' 'NR == 1 {print $1}' "$qualified_file")"
      write_report already_present "$candidate" "" "" competition_slots_already_contain_ranked_target_set
      log "competition slots already contain the ranked target set; ordering-only swap skipped"
    else
      candidate="$(awk -F '\t' 'NR == 1 {print $1}' "$qualified_file")"
      write_report already_present "$candidate" "" "" competition_and_primary_slots_already_match_ranked_targets
      log "competition and primary slots already match the ranked targets"
    fi
    return 0
  fi

  IFS=$'\t' read -r target candidate previous_content candidate_min candidate_avg target_source <"$pending"
  if [ "$target_kind" = competition ] && [ "$target_source" = challenger ]; then
    decimal_at_least "$candidate_min" "$CFIP_AUTO_SYNC_MIN_MBPS" \
      || die "qualified challenger is below automatic sync threshold"
  fi
  if [ "$target_kind" = competition ]; then
    if ! assert_competition_update_safe "$current_records" "$target" "$candidate" "$target_source"; then
      record_duplicate_guard_rejection "$candidate" "$target" "$previous_content" ""
      return 0
    fi
  elif [ "$target_kind" = primary ]; then
    if ! assert_competition_update_safe "$current_records" "$target" "$candidate" "$target_source"; then
      record_duplicate_guard_rejection "$candidate" "$target" "$previous_content" ""
      return 0
    fi
  fi
  if [ "$target_kind" = primary ]; then
    decimal_at_least "$candidate_min" "$CFIP_AUTO_SYNC_PRIMARY_MIN_MBPS" \
      || die "primary target is below the automatic primary threshold"
    apply_enabled="$CFIP_AUTO_SYNC_PRIMARY_PROMOTION_APPLY"
  else
    apply_enabled="$CFIP_AUTO_SYNC_APPLY"
  fi
  if [ "$apply_enabled" -ne 1 ]; then
    if [ "$target_kind" = primary ]; then
      write_report primary_planned "$candidate" "$target" "$previous_content" "source=$target_source"
      log "primary slot plan ready but primary promotion apply is disabled"
    else
      write_report planned "$candidate" "$target" "$previous_content" "source=$target_source"
      log "competition slot plan ready but apply is disabled"
    fi
    return 0
  fi

  SYNC_FAILURE_STAGE=cloudflare_preupdate
  current_response="$TMP_DIR/target-current.json"
  cf_get_record "$target" "$current_response" || die "cannot refresh target record before update"
  record_id="$(jq -r '.result[0].id' "$current_response")"
  [ -n "$record_id" ] && [ "$record_id" != null ] || die "target record id is missing"
  [ "$(jq -r '.result[0].content' "$current_response")" = "$previous_content" ] \
    || die "target record changed concurrently"
  prepatch_records="$TMP_DIR/prepatch-records.tsv"
  collect_current_records "$prepatch_records"
  assert_record_snapshot_unchanged "$current_records" "$prepatch_records"
  ROLLBACK_SNAPSHOT_FILE="$prepatch_records"
  if ! assert_competition_update_safe "$prepatch_records" "$target" "$candidate" "$target_source"; then
    record_duplicate_guard_rejection "$candidate" "$target" "$previous_content" "_after_refresh"
    return 0
  fi

  ROLLBACK_RECORD_ID="$record_id"
  ROLLBACK_RECORD_NAME="$target"
  ROLLBACK_CONTENT="$previous_content"
  APPLIED_CONTENT="$candidate"
  SYNC_FAILURE_STAGE=cloudflare_patch
  begin_write
  SYNC_FAILURE_STAGE=postpatch_record_verification
  postpatch_records="$TMP_DIR/postpatch-records.tsv"
  collect_current_records "$postpatch_records"
  verify_record_transition "$prepatch_records" "$postpatch_records" \
    "$target" "$candidate" "$target_source"

  [ "$(snapshot_xray_pids)" = "$baseline_pids" ] || die "PassWall Xray PID changed"
  [ "$(snapshot_xray_listeners)" = "$baseline_listeners" ] || die "PassWall Xray listeners changed"
  [ "$(sha256sum /etc/config/passwall | awk '{print $1}')" = "$baseline_passwall" ] \
    || die "PassWall configuration changed"
  SYNC_FAILURE_STAGE=http_gate_after
  http_gate || die "HTTP gate failed after Cloudflare update"

  SYNC_FAILURE_STAGE=success_finalize
  commit_verified_update "$target_kind" "$target_source" "${candidate_min:-}" "${candidate_avg:-}"
}
status_command() {
  if ! writer_enabled; then echo dns_writer=disabled
  elif [ -e "$WRITE_PENDING" ] || [ -L "$WRITE_PENDING" ]; then echo dns_writer=manual_review
  elif ! external_write_guard; then echo dns_writer=external_exclusion_missing
  else echo dns_writer=ready; fi
  [ -r "$AUTO_CONFIG_FILE" ] && echo auto_config=present || echo auto_config=missing
  [ -r "$REPORT_FILE" ] && tail -n 1 "$REPORT_FILE" || echo report=missing
  (crontab -l 2>/dev/null || true) | grep -F "$APP_DIR/sidecar-auto-sync.sh" || true
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  case "${1:-run}" in
    run) run_sync ;;
    status) status_command ;;
    *) echo "Usage: $0 {run|status}" >&2; exit 2 ;;
  esac
fi
