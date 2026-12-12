#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"

bash "$ROOT/tests/run-regression-tests.sh"
bash "$ROOT/tests/test-passwall-path-audit.sh"
bash "$ROOT/tests/test-emergency-reserve.sh"
bash "$ROOT/tests/test-reserve-sync-integration.sh"
bash "$ROOT/tests/test-router-candidate-gate.sh"
bash "$ROOT/tests/test-main-project-lock.sh"
bash "$ROOT/tests/test-lock-coordination.sh"
bash "$ROOT/tests/test-sidecar-gate-lock-bridge.sh"
bash "$ROOT/tests/test-router-canary-plan.sh"
bash "$ROOT/tests/test-router-canary-mock.sh"
bash "$ROOT/tests/test-vm36-paired-probe.sh"
bash "$ROOT/tests/test-sidecar-auto-sync-plan.sh"
python3 -B "$ROOT/tests/test-midrange-replay.py"
python3 -B "$ROOT/tests/test_replay_emergency_decision.py"
bash "$ROOT/sidecar/tests/run-tests.sh"

echo "all project regression tests passed"
