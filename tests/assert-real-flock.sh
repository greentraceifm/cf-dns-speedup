#!/usr/bin/env bash
set -Eeuo pipefail

assert_real_flock() (
  set -Eeuo pipefail

  local test_tmp="" test_lock="" probe_fd=""
  cleanup() {
    local status=$?
    trap - EXIT INT TERM HUP
    if [ -n "$probe_fd" ]; then
      flock -u "$probe_fd" 2>/dev/null || true
      exec {probe_fd}>&-
    fi
    if [ -n "$test_tmp" ]; then
      rm -rf -- "$test_tmp"
    fi
    exit "$status"
  }
  trap cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP

  if ! command -v flock >/dev/null 2>&1; then
    echo "real flock probe requires a flock command" >&2
    exit 2
  fi

  test_tmp="$(mktemp -d)"
  test_lock="$test_tmp/lock"
  exec {probe_fd}>"$test_lock"
  if ! flock -n "$probe_fd"; then
    echo "real flock probe could not acquire its first lock" >&2
    exit 2
  fi
  if flock -n "$test_lock" -c true >/dev/null 2>&1; then
    echo "flock command does not enforce cross-process exclusion" >&2
    exit 2
  fi
  flock -u "$probe_fd"
  exec {probe_fd}>&-
  probe_fd=""
  if ! flock -n "$test_lock" -c true >/dev/null 2>&1; then
    echo "real flock probe could not acquire after release" >&2
    exit 2
  fi
)
