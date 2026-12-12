#!/usr/bin/env bash
set -Eeuo pipefail
. "$(dirname "$0")/../sidecar-auto-sync.sh"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
printf 'auto\tA\nauto1\tB\nauto2\tC\nauto3\tD\nauto4\tE\n' >"$tmp/before"
sed 's/auto3.D$/auto3\tF/' "$tmp/before" >"$tmp/written"
rollback_write_matches "$tmp/before" "$tmp/written" auto3 F
for change in 's/auto3.F$/auto3\tG/' 's/auto4.E$/auto4\tD/' '/auto2/d' 's/auto1/auto2/'; do
  sed "$change" "$tmp/written" >"$tmp/changed"
  if rollback_write_matches "$tmp/before" "$tmp/changed" auto3 F; then
    echo "rollback would overwrite a conflicting snapshot" >&2
    exit 1
  fi
done
# Another writer can change the record between readback and rollback. The
# review build must never issue an unconditional mutation, even on attempt one.
printf 'G\n' >"$tmp/current"
curl() {
  printf 'attempt\n' >>"$tmp/calls"
  return 1
}
for method in PATCH PUT POST DELETE; do
  if cf_request "$method" 'https://example.invalid' "$tmp/reply" "$tmp/payload"; then exit 1; fi
done
[ ! -e "$tmp/calls" ]
[ "$(cat "$tmp/current")" = G ]
if bash "$(dirname "$0")/../sidecar-auto-sync.sh" run >"$tmp/entry" 2>&1; then exit 1; fi
grep -Fq 'review planner is offline only' "$tmp/entry"

exercise_cleanup() (
  TMP_DIR="$tmp/scratch-$1"; mkdir "$TMP_DIR"
  UPDATE_APPLIED=1; SYNC_EVENT_REPORTING=1
  ROLLBACK_RECORD_ID=record; ROLLBACK_RECORD_NAME=auto3; ROLLBACK_CONTENT=D
  APPLIED_CONTENT=F; ROLLBACK_SNAPSHOT_FILE="$tmp/before"
  local scenario="$1"
  collect_current_records_safe() {
    if [ "$scenario" = unchanged ]; then cp "$tmp/before" "$1"
    elif [[ $1 == */rollback-before.tsv ]]; then cp "$tmp/written" "$1"
    elif [ "$scenario" = lost_ack ]; then cp "$tmp/before" "$1"
    else sed 's/auto3.F$/auto3\tG/' "$tmp/written" >"$1"; fi
  }
  cf_patch_content() { echo attempt >>"$tmp/rollback-$scenario"; return 1; }
  append_history_event() { printf '%s\n' "$*" >"$tmp/history-$scenario"; }
  trap cleanup EXIT
  exit 1
)
for scenario in lost_ack conflict unchanged; do
  exercise_cleanup "$scenario" || :
done
[ "$(wc -l <"$tmp/rollback-lost_ack")" -eq 1 ]
grep -q '^failed_rolled_back .*rollback_api_result=unconfirmed' "$tmp/history-lost_ack"
[ "$(wc -l <"$tmp/rollback-conflict")" -eq 1 ]
grep -q '^rollback_failed ' "$tmp/history-conflict"
[ ! -e "$tmp/rollback-unchanged" ]
grep -q '^failed .*original_snapshot_present' "$tmp/history-unchanged"
echo "rollback ownership test passed"
