#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"

# Git Bash may resolve python3 to the nonfunctional Windows Store alias.
if [[ -z ${PYTHON_BIN:-} ]]; then
  PYTHON_BIN=python3
  if ! python3 -c 'import sys; sys.exit(sys.version_info.major != 3)' >/dev/null 2>&1; then
    PYTHON_BIN=python
  fi
fi
"$PYTHON_BIN" -c 'import sys; sys.exit(sys.version_info.major != 3)' || {
  echo "Python 3 required for regression tests (set PYTHON_BIN)" >&2
  exit 1
}
export PYTHON_BIN

bash "$ROOT/tests/run-regression-tests.sh"
bash "$ROOT/tests/test-passwall-path-audit.sh"
bash "$ROOT/tests/test-emergency-reserve.sh"
bash "$ROOT/tests/test-reserve-sync-integration.sh"
bash "$ROOT/tests/test-reserve-audit.sh"
bash "$ROOT/tests/test-stable-live-audit.sh"
bash "$ROOT/tests/test-router-candidate-gate.sh"
bash "$ROOT/tests/test-main-project-lock.sh"
bash "$ROOT/tests/test-lock-coordination.sh"
bash "$ROOT/tests/test-sidecar-gate-lock-bridge.sh"
bash "$ROOT/tests/test-router-canary-plan.sh"
bash "$ROOT/tests/test-router-canary-mock.sh"
bash "$ROOT/tests/test-vm36-paired-probe.sh"
bash "$ROOT/tests/test-vm36-health.sh"
"$PYTHON_BIN" -B "$ROOT/tests/test_cfip_health.py"
bash "$ROOT/tests/test-profile-drill-limits.sh"
bash "$ROOT/tests/test-cfip-counter.sh"
if command -v busybox >/dev/null; then bash "$ROOT/tests/test-cfip-counter.sh" busybox; fi
bash "$ROOT/tests/test-cfip-observer.sh"
bash "$ROOT/tests/test-sidecar-auto-sync-plan.sh"
"$PYTHON_BIN" -B "$ROOT/tests/test-midrange-replay.py"
"$PYTHON_BIN" -B "$ROOT/tests/test_replay_emergency_decision.py"
"$PYTHON_BIN" -B "$ROOT/tests/test_cfip_v2.py"
"$PYTHON_BIN" -B "$ROOT/tests/test_cfip_rotation.py"
"$PYTHON_BIN" -B "$ROOT/tests/test_cfip_rotation_watch.py"
"$PYTHON_BIN" -B "$ROOT/tests/test_cfip_qualification.py"
"$PYTHON_BIN" -B "$ROOT/tests/test_cfip_v3.py"
"$PYTHON_BIN" -B "$ROOT/tests/test_cfip_flow_v2.py"
"$PYTHON_BIN" -B "$ROOT/tests/test_cfip_retest_plan.py"
"$PYTHON_BIN" -B "$ROOT/tests/test_cfip_path_review.py"
"$PYTHON_BIN" -B "$ROOT/tests/test_cfip_path_shape.py"
"$PYTHON_BIN" -B "$ROOT/tests/test_cfip_dispatch_audit.py"
bash "$ROOT/sidecar/tests/run-tests.sh"

echo "all project regression tests passed"
