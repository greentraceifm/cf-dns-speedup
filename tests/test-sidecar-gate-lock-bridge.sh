#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
TEST_TMP="$(mktemp -d)"
trap 'rm -rf "$TEST_TMP"' EXIT

if ! command -v flock >/dev/null 2>&1; then
  echo "sidecar gate lock bridge test skipped: real flock is unavailable"
  exit 0
fi

MAIN_LINE="$(grep -n '^main ' "$ROOT/router-candidate-gate.sh" | tail -n 1 | cut -d: -f1)"
[ -n "$MAIN_LINE" ]
head -n "$((MAIN_LINE - 1))" "$ROOT/router-candidate-gate.sh" >"$TEST_TMP/gate-lib.sh"

(
  export CFIP_ROUTER_CANARY_SIDECAR_LOCK_FILE="$TEST_TMP/sidecar.lock"
  # shellcheck disable=SC1091
  . "$TEST_TMP/gate-lib.sh"
  exec 9>"$TEST_TMP/sidecar.lock"
  flock -n 9

  set +e
  CFIP_ROUTER_CANARY_PARENT_LOCK_HELD=1 assert_no_project_lock
  parent_rc=$?
  assert_no_project_lock
  standalone_rc=$?
  set -e

  if [ "$parent_rc" -ne 0 ]; then
    echo "sidecar parent lock was rejected by nested canary gate" >&2
    exit 1
  fi
  if [ "$standalone_rc" -eq 0 ]; then
    echo "standalone canary gate ignored an active sidecar lock" >&2
    exit 1
  fi
)

echo "sidecar gate lock bridge tests passed"
