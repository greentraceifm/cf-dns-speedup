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
