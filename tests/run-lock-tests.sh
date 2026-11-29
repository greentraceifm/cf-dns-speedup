#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"

if ! command -v flock >/dev/null 2>&1; then
  echo "strict lock test suite requires a native flock implementation" >&2
  exit 2
fi

export CFIP_REQUIRE_REAL_FLOCK=1

bash "$ROOT/tests/test-main-project-lock.sh"
bash "$ROOT/tests/test-lock-coordination.sh"
bash "$ROOT/sidecar/tests/test_resource_contracts.sh"

echo "strict lock test suite passed with real flock"
