#!/usr/bin/env bash
set -Eeuo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
base=$(mktemp -d)
trap 'rm -rf "$base"' EXIT
for mode in ttl proxy duplicate_id pre_version other_version refused stopped pending unguarded lost_guard lost_restore disk_intent disk_confirm disk_archive pre_changed pre_other collision timeout bad_reply third_party other_slot newer stop_after restore_fail verify_fail restored_newer restore term killed report_fail success; do
  export APP_DIR="$base/$mode"
  mkdir "$APP_DIR"
  rc=0
  { bash -seu -o pipefail -- "$repo" "$mode" <<'SH' >"$APP_DIR/log" 2>&1 || rc=$?
source "$1/sidecar-auto-sync.sh"
mode=$2
if [[ $mode != unguarded ]]; then
  external_write_guard() {
    [[ $mode != lost_guard || $WRITE_PHASE != sending ]] &&
      [[ $mode != lost_restore || $WRITE_PHASE != restoring ]]
  }
fi
if [[ $mode == disk_* ]]; then
  persist_path() {
    [[ $mode != disk_intent || $1 != "$APP_DIR" ]] &&
      [[ $mode != disk_confirm || $WRITE_PHASE != sending ]] &&
      [[ $mode != disk_archive || $1 != "$APP_DIR/dns-write-history" ]]
  }
fi
TMP_DIR=$(mktemp -d "$APP_DIR/work.XXXXXXXX")
CF_RECORD_NAMES="auto auto1 auto2 auto3 auto4"
ROLLBACK_RECORD_ID=rec3
ROLLBACK_RECORD_NAME=auto3
ROLLBACK_CONTENT=192.0.2.4
APPLIED_CONTENT=192.0.2.6
ROLLBACK_SNAPSHOT_FILE="$APP_DIR/before"
SYNC_TASK_ID=test
SYNC_EVENT_REPORTING=1
printf 'auto\t192.0.2.1\nauto1\t192.0.2.2\nauto2\t192.0.2.3\nauto3\t192.0.2.4\nauto4\t192.0.2.5\n' >"$ROLLBACK_SNAPSHOT_FILE"
cp "$ROLLBACK_SNAPSHOT_FILE" "$APP_DIR/slots"
[[ $mode == refused ]] || echo sidecar-auto-sync >"$APP_DIR/dns-write.owner"
if [[ $mode == stopped ]]; then touch "$WRITE_STOP"; fi
if [[ $mode == pending ]]; then echo prior >"$WRITE_PENDING"; fi
version=before
cf_request() {
  local slot ip
  if [[ $1 == GET ]]; then
    slot=${2##*name=}
    ip=$(record_content "$APP_DIR/slots" "$slot")
    local v=before id="rec${slot#auto}" ttl=60 proxy=false
    if [[ $slot == auto3 ]]; then v=$version; fi
    if [[ $slot == auto1 ]]; then
      case $mode in
        ttl) ttl=300;;
        proxy) proxy=true;;
        duplicate_id) id=rec3;;
        pre_version) if [[ $WRITE_PHASE == sending ]]; then v=new; fi;;
        other_version) if [[ $WRITE_PHASE == confirmed ]]; then v=new; fi;;
      esac
    fi
    jq -n --arg ip "$ip" --arg v "$v" --arg name "$slot" --arg id "$id" --argjson ttl "$ttl" --argjson proxy "$proxy" \
      '{result:[{id:$id,name:$name,type:"A",content:$ip,modified_on:$v,ttl:$ttl,proxied:$proxy}]}' >"$3"
  else
    ip=$(jq -er .content "$4")
    echo "$ip" >>"$APP_DIR/requests"
    if [[ $ip == "$ROLLBACK_CONTENT" && $mode == restore_fail ]]; then return 1; fi
    if [[ $ip != "$ROLLBACK_CONTENT" || $mode != verify_fail ]]; then
      sed -i "s/^auto3.*/auto3\t$ip/" "$APP_DIR/slots"
    fi
    version=after
    if [[ $mode == restored_newer && $ip == "$ROLLBACK_CONTENT" ]]; then version=newer; fi
    [[ $mode != timeout ]] || return 1
    [[ $mode != bad_reply ]] || ip=192.0.2.99
    jq -n --arg ip "$ip" '{result:{id:"rec3",name:"auto3",type:"A",content:$ip,modified_on:"after",ttl:60,proxied:false}}' >"$3"
  fi
}
cf_get_record auto3 "$TMP_DIR/target-current.json"
if [[ $mode == pre_changed ]]; then version=newer; fi
if [[ $mode == pre_other ]]; then sed -i 's/^auto1.*/auto1\t192.0.2.6/' "$APP_DIR/slots"; fi
if [[ $mode == collision ]]; then
  mkdir "$APP_DIR/dns-write-history"
  echo original >"$APP_DIR/dns-write-history/test.tsv"
fi
begin_write
case $mode in
  third_party) sed -i 's/^auto3.*/auto3\t192.0.2.7/' "$APP_DIR/slots";;
  other_slot) sed -i 's/^auto1.*/auto1\t192.0.2.7/' "$APP_DIR/slots";;
  newer) version=newer;;
  stop_after) touch "$WRITE_STOP";;
  term) kill -TERM "$BASHPID";;
  killed) kill -KILL "$BASHPID";;
  success|report_fail)
    if [[ $mode == report_fail ]]; then REPORT_FILE="$APP_DIR/nonexistent/report"; fi
    commit_verified_update competition fixture 4 5
    exit 0;;
esac
exit 1
SH
  } 2>"$APP_DIR/child-status"
  count=0
  if [[ -f $APP_DIR/requests ]]; then count=$(wc -l <"$APP_DIR/requests"); fi
  check() {
    if [[ $rc != "$1" || $count != "$2" ]] || ! grep -q "$3" "$APP_DIR/sidecar-auto-sync-history.tsv"; then
      echo "unexpected result: $mode rc=$rc count=$count" >&2
      cat "$APP_DIR/log" >&2
      exit 1
    fi
  }
  case $mode in
    ttl|proxy|duplicate_id) check 1 0 rollback=not_required;;
    pre_version) check 1 0 rollback=manual_review;;
    other_version) check 1 1 rollback=ownership_unknown;;
    refused|stopped|pending|pre_changed|pre_other|unguarded|disk_intent) check 1 0 rollback=not_required;;
    lost_guard) check 1 0 rollback=manual_review;;
    disk_confirm) check 1 1 rollback=manual_review;;
    lost_restore) check 1 1 rollback_failed;;
    disk_archive) check 1 2 failed_rolled_back;;
    collision) check 1 0 rollback=not_required
      grep -qx original "$APP_DIR/dns-write-history/test.tsv";;
    killed)
      [[ $rc == 137 && $count == 1 ]]
      grep -q $'\tconfirmed\t' "$APP_DIR/dns-write.pending"
      if bash -c 'source "$1/sidecar-auto-sync.sh"; begin_write' _ "$repo" >"$APP_DIR/restart" 2>&1; then exit 1; fi
      grep -q 'unresolved DNS transaction' "$APP_DIR/restart"
      [[ $(wc -l <"$APP_DIR/requests") == 1 ]];;
    report_fail) check 1 1 rollback=manual_review;;
    timeout|bad_reply) check 1 1 rollback=manual_review
      grep -q $'\tmanual_review\t' "$APP_DIR/sidecar-auto-sync-history.tsv";;
    third_party|other_slot|newer|stop_after) check 1 1 rollback=ownership_unknown;;
    restore_fail|verify_fail|restored_newer) check 1 2 rollback_failed;;
    restore|term)
      expected=1
      if [[ $mode == term ]]; then expected=143; fi
      check "$expected" 2 failed_rolled_back
      cmp "$APP_DIR/before" "$APP_DIR/slots"
      [[ ! -e "$APP_DIR/dns-write.pending" ]];;
    success) check 0 1 $'\tupdated\t'
      grep -qx last_candidate=192.0.2.6 "$APP_DIR/sidecar-auto-sync.state"
      [[ ! -e $APP_DIR/dns-write.pending ]];;
  esac
  case $mode in
    ttl|proxy|duplicate_id|refused|stopped|pre_changed|pre_other|collision|unguarded)
      [[ ! -e $APP_DIR/dns-write.pending ]];;
    restore|term|success)
      phases=$(cut -f2 "$APP_DIR/dns-write-history/test.tsv" | paste -sd, -)
      if [[ $mode == success ]]; then
        [[ $phases == sending,confirmed,verified,committed ]]
      else
        [[ $phases == sending,confirmed,restoring,restored ]]
      fi;;
    *) [[ -s $APP_DIR/dns-write.pending ]];;
  esac
done
(
  source <(sed '/^main "\$@"/d' "$repo/cf-dns-speedup.sh")
  APP_DIR="$base/legacy"
  mkdir "$APP_DIR"
  curl() { printf 'called\n' >>"$APP_DIR/calls"; }
  exec 8>>"$APP_DIR/dns-write.lock"
  flock -n 8
  if cf_api PATCH mock 2>/dev/null; then exit 1; fi
  exec 8>&-
  for marker in owner pending stop; do
    touch "$APP_DIR/dns-write.$marker"
    for method in DELETE POST PUT PATCH; do
      if cf_api "$method" mock 2>/dev/null; then exit 1; fi
    done
    rm "$APP_DIR/dns-write.$marker"
  done
  [[ ! -e $APP_DIR/calls ]]
)
(
  source "$repo/sidecar-auto-sync.sh"
  curl() { echo call >>"$base/calls"; cat >/dev/null; printf 503; }
  if cf_request PATCH mock "$base/response" "$base/payload"; then exit 1; fi
  [[ $(wc -l <"$base/calls") == 1 ]]
)
echo "DNS transaction guards passed"
