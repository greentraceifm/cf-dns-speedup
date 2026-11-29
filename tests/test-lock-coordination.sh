#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
TEST_TMP="$(mktemp -d)"
ACTIVE_HOLDER_PID=""
ACTIVE_HOLDER_RELEASE=""
HOLDER_EXIT_STATUS=0

poll_holder_exit() {
  local pid="$1" seconds="$2"
  for ((i = 0; i < seconds; i++)); do
    if ! jobs -pr | grep -qx "$pid"; then
      if wait "$pid"; then
        HOLDER_EXIT_STATUS=0
      else
        HOLDER_EXIT_STATUS=$?
      fi
      return 0
    fi
    sleep 1
  done
  return 1
}

stop_active_holder() {
  local pid="$ACTIVE_HOLDER_PID"
  [ -n "$pid" ] || return 0

  : >"$ACTIVE_HOLDER_RELEASE" 2>/dev/null || true
  if ! poll_holder_exit "$pid" 3; then
    kill -TERM "$pid" 2>/dev/null || true
    if ! poll_holder_exit "$pid" 2; then
      kill -KILL "$pid" 2>/dev/null || true
      if wait "$pid"; then
        HOLDER_EXIT_STATUS=0
      else
        HOLDER_EXIT_STATUS=$?
      fi
    fi
  fi

  ACTIVE_HOLDER_PID=""
  ACTIVE_HOLDER_RELEASE=""
  if [ "$HOLDER_EXIT_STATUS" -ne 0 ]; then
    echo "lock holder exited with status $HOLDER_EXIT_STATUS" >&2
    return "$HOLDER_EXIT_STATUS"
  fi
}

cleanup() {
  local status=$?
  trap - EXIT INT TERM HUP
  if [ -n "$ACTIVE_HOLDER_PID" ] && ! stop_active_holder; then
    [ "$status" -ne 0 ] || status=1
  fi
  rm -rf "$TEST_TMP"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

if [ "${CFIP_REQUIRE_REAL_FLOCK:-0}" = 1 ]; then
  # shellcheck disable=SC1091
  . "$ROOT/tests/assert-real-flock.sh"
  assert_real_flock
fi

if ! command -v flock >/dev/null 2>&1; then
  if [ "${CFIP_REQUIRE_REAL_FLOCK:-0}" = 1 ]; then
    echo "lock coordination test requires a real flock implementation" >&2
    exit 2
  fi
  echo "lock coordination test skipped: real flock is unavailable"
  exit 0
fi

MAIN_LINE="$(grep -n '^main ' "$ROOT/cf-dns-speedup.sh" | tail -n 1 | cut -d: -f1)"
[ -n "$MAIN_LINE" ]
head -n "$((MAIN_LINE - 1))" "$ROOT/cf-dns-speedup.sh" >"$TEST_TMP/lib.sh"

load_main_lock() {
  APP_DIR="$TEST_TMP/app"
  LOCK_DIR="$TEST_TMP/main.lock"
  CFIP_AUTO_SYNC_LOCK_FILE="$TEST_TMP/sync.lock"
  CFIP_CANDIDATE_GATE_LOCK="$TEST_TMP/gate.lock"
  CFST_PASSWALL_NODE_OBSERVE_LOCK="$TEST_TMP/observe.lock"
  LOCK_ACQUIRED=0
  # shellcheck disable=SC1090
  . "$TEST_TMP/lib.sh"
}

start_holder() {
  local lock="$1" label="$2"
  hold_ready="$TEST_TMP/$label.ready"
  hold_release="$TEST_TMP/$label.release"
  rm -f "$hold_ready" "$hold_release"
  bash -c '
    exec 8>"$1"
    if ! flock -n 8; then
      exit 73
    fi
    sleep_pid=""
    finish_holder() {
      trap - TERM INT HUP
      if [ -n "$sleep_pid" ]; then
        kill "$sleep_pid" 2>/dev/null || true
        wait "$sleep_pid" 2>/dev/null || true
      fi
      exit 0
    }
    trap finish_holder TERM INT HUP
    : >"$2"
    while [ ! -e "$3" ]; do
      sleep 1 8>&- &
      sleep_pid=$!
      wait "$sleep_pid" || true
      sleep_pid=""
    done
  ' _ "$lock" "$hold_ready" "$hold_release" &
  holder=$!
  ACTIVE_HOLDER_PID="$holder"
  ACTIVE_HOLDER_RELEASE="$hold_release"
  for _ in 1 2 3 4 5; do
    [ -e "$hold_ready" ] && return 0
    if ! jobs -pr | grep -qx "$holder"; then
      if wait "$holder"; then
        HOLDER_EXIT_STATUS=0
      else
        HOLDER_EXIT_STATUS=$?
      fi
      ACTIVE_HOLDER_PID=""
      ACTIVE_HOLDER_RELEASE=""
      echo "lock holder failed before acquiring $lock (status=$HOLDER_EXIT_STATUS)" >&2
      [ "$HOLDER_EXIT_STATUS" -ne 0 ] || HOLDER_EXIT_STATUS=1
      return "${HOLDER_EXIT_STATUS:-1}"
    fi
    sleep 1
  done
  if [ -e "$hold_ready" ]; then
    return 0
  fi
  echo "lock holder did not become ready within 5 seconds: $lock" >&2
  stop_active_holder || true
  return 124
}

stop_holder() {
  stop_active_holder
}

load_main_lock
acquire_lock
[ "$LOCK_ACQUIRED" = 1 ]
[ -f "$LOCK_DIR" ] && [ ! -L "$LOCK_DIR" ]
if flock -n "$LOCK_DIR" -c true; then
  echo "main project lock was not held" >&2
  exit 1
fi
release_lock
[ -f "$LOCK_DIR" ]
flock -n "$LOCK_DIR" -c true

start_holder "$LOCK_DIR" main
rm -f "$TEST_TMP/unexpected-acquire"
(
  load_main_lock
  acquire_lock
  [ "$LOCK_ACQUIRED" = 1 ] && touch "$TEST_TMP/unexpected-acquire"
)
[ ! -e "$TEST_TMP/unexpected-acquire" ] \
  || { echo "independent process acquired an active main lock" >&2; exit 1; }
stop_holder
load_main_lock
acquire_lock
[ "$LOCK_ACQUIRED" = 1 ]
release_lock

start_holder "$CANDIDATE_GATE_LOCK" candidate-gate
rm -f "$TEST_TMP/unexpected-acquire"
(
  load_main_lock
  acquire_lock
  [ "$LOCK_ACQUIRED" = 1 ] && touch "$TEST_TMP/unexpected-acquire"
)
[ ! -e "$TEST_TMP/unexpected-acquire" ] \
  || { echo "main project ignored an active candidate gate lock" >&2; exit 1; }
stop_holder

rm -f "$LOCK_DIR"
mkdir "$LOCK_DIR"
printf '99999999\n' >"$LOCK_DIR/pid"
acquire_lock
[ "$LOCK_ACQUIRED" = 1 ] && [ -f "$LOCK_DIR" ]
release_lock

start_holder "$SIDECAR_SYNC_LOCK" sidecar
rm -f "$TEST_TMP/unexpected-acquire"
(
  load_main_lock
  acquire_lock
  touch "$TEST_TMP/unexpected-acquire"
)
[ ! -e "$TEST_TMP/unexpected-acquire" ] \
  || { echo "main project ignored an active Sidecar lock" >&2; exit 1; }
stop_holder

start_holder "$PASSWALL_OBSERVE_LOCK" observe
rm -f "$TEST_TMP/unexpected-acquire"
(
  load_main_lock
  acquire_lock
  touch "$TEST_TMP/unexpected-acquire"
)
[ ! -e "$TEST_TMP/unexpected-acquire" ] \
  || { echo "main project ignored an active PassWall observation lock" >&2; exit 1; }
stop_holder

load_main_lock
exec 8>"$PASSWALL_OBSERVE_LOCK"
flock -n 8
CFST_PASSWALL_NODE_OBSERVE_OWNER=1 acquire_lock
[ "$LOCK_ACQUIRED" = 1 ]
release_lock
flock -u 8
exec 8>&-

echo "project lock coordination tests passed"
