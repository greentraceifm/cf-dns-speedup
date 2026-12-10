#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
TEST_TMP="$(mktemp -d)"
trap 'rm -rf "$TEST_TMP"' EXIT

if ! command -v flock >/dev/null 2>&1; then
  echo "sidecar gate lock bridge test skipped: real flock is unavailable"
  exit 0
fi

ENTRY_LINE="$(grep -n '^[[:space:]]*if \[ "\${BASH_SOURCE' "$ROOT/router-candidate-gate.sh" | tail -n 1 | cut -d: -f1)"
[ -n "$ENTRY_LINE" ]
head -n "$((ENTRY_LINE - 1))" "$ROOT/router-candidate-gate.sh" >"$TEST_TMP/gate-lib.sh"

export CFIP_ROUTER_CANARY_SIDECAR_LOCK_FILE="$TEST_TMP/sidecar.lock"
# shellcheck disable=SC1091
. "$TEST_TMP/gate-lib.sh"
exec 9>"$TEST_TMP/sidecar.lock"
flock -n 9

CFIP_ROUTER_CANARY_PARENT_LOCK_HELD=1
if [ "$CFIP_ROUTER_CANARY_PARENT_LOCK_HELD" != 1 ] \
  && main_project_lock_busy "$SIDECAR_SYNC_LOCK"; then
  echo "sidecar parent lock was rejected by nested canary gate" >&2
  exit 1
fi

unset CFIP_ROUTER_CANARY_PARENT_LOCK_HELD
if [ "${CFIP_ROUTER_CANARY_PARENT_LOCK_HELD:-0}" != 1 ] \
  && main_project_lock_busy "$SIDECAR_SYNC_LOCK"; then
  :
else
  echo "standalone canary gate ignored an active sidecar lock" >&2
  exit 1
fi

echo "sidecar gate lock bridge tests passed"

sed '/^main "\$@"/,$d' "$ROOT/cf-dns-speedup.sh" >"$TEST_TMP/main-lib.sh"
export APP_DIR="$TEST_TMP/app" LOCK_DIR="$TEST_TMP/main.lock" CFIP_AUTO_SYNC_LOCK_FILE="$TEST_TMP/sidecar.lock"
export CFIP_CANDIDATE_GATE_LOCK="$TEST_TMP/candidate.lock" CFST_PASSWALL_NODE_OBSERVE_LOCK="$TEST_TMP/observe.lock"
probe='source "$1"; acquire_lock reserve_import; echo RESERVE_LOCK_ACQUIRED; release_lock'
run_probe() { bash -c "$probe" bash "$TEST_TMP/main-lib.sh"; }
[[ $(run_probe 8>&9) == *RESERVE_LOCK_ACQUIRED* ]]
[[ $(run_probe 8>&-) != *RESERVE_LOCK_ACQUIRED* ]]
[[ $(run_probe 8>"$TEST_TMP/other.lock") != *RESERVE_LOCK_ACQUIRED* ]]
[[ $(run_probe 8>"$CFIP_AUTO_SYNC_LOCK_FILE") != *RESERVE_LOCK_ACQUIRED* ]]
exec 7>"$CFIP_CANDIDATE_GATE_LOCK"
flock -n 7
[[ $(run_probe 8>&9) != *RESERVE_LOCK_ACQUIRED* ]]
if flock -n "$CFIP_AUTO_SYNC_LOCK_FILE" -c true; then echo 'parent lock was released' >&2; exit 1; fi
echo 'reserve importer parent and external lock tests passed'
