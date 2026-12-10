#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
TEST_TMP="$(mktemp -d)"
trap 'rm -rf "$TEST_TMP"' EXIT

# shellcheck disable=SC1090
. "$ROOT/sidecar-auto-sync.sh"

TMP_DIR="$TEST_TMP"
RESERVE_SCRIPT="$TEST_TMP/fake-cf-dns-speedup.sh"
RESERVE_CALLS="$TEST_TMP/calls"
RESERVE_SOURCE="$TEST_TMP/reserve.tsv"
export RESERVE_CALLS
exec 9>"$TEST_TMP/sidecar.lock"
timeout() {
  [ "$1" = 180 ] || return 64
  shift
  "$@"
}
cat >"$RESERVE_SCRIPT" <<'EOF'
#!/usr/bin/env bash
set -Eeuo pipefail
test -s "$CFST_EMERGENCY_RESERVE_SOURCE_FILE"
printf '%s\n' "$*" >>"$RESERVE_CALLS"
printf 'now\t%s\t0\t0\t0\t0\t0\t0\tno_candidates\n' "$CFST_EMERGENCY_RESERVE_SOURCE_FILE"
EOF
chmod 700 "$RESERVE_SCRIPT"

pull_reserve_export() {
  printf 'cfip-sidecar-reserve-v1\t1785000000\t2026-07-29 03:30:00\t104.17.1.20\t8.00\t2.60\t2.40\t2.40\t2.50\t200\t200\t20000000\t20000000\tobservation\temergency_observation\n' >"$1"
}

CFIP_AUTO_SYNC_RESERVE_ENABLED=1
ingest_reserve_observation >"$TEST_TMP/import.log"
grep -q 'result: no_candidates' "$TEST_TMP/import.log"
[ "$(cat "$RESERVE_CALLS")" = "emergency-reserve" ] \
  || { echo "reserve importer was not called" >&2; exit 1; }
[ -s "$TMP_DIR/reserve-candidates.tsv" ] \
  || { echo "reserve export was not staged" >&2; exit 1; }

RESERVE_SCRIPT=/bin/true
ingest_reserve_observation >"$TEST_TMP/import.log"
grep -q 'no confirmed import report' "$TEST_TMP/import.log"

: >"$RESERVE_CALLS"
pull_reserve_export() { return 1; }
ingest_reserve_observation
[ ! -s "$RESERVE_CALLS" ] \
  || { echo "reserve importer ran after a failed restricted pull" >&2; exit 1; }

echo "reserve sync integration test passed"
