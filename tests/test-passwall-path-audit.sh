#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT
MAIN_LINE="$(grep -n '^main ' "$ROOT/cf-dns-speedup.sh" | tail -n 1 | cut -d: -f1)"
[ -n "$MAIN_LINE" ] || { echo "cannot find main entrypoint" >&2; exit 1; }
head -n "$((MAIN_LINE - 1))" "$ROOT/cf-dns-speedup.sh" > "$TMP_DIR/lib.sh"
. "$TMP_DIR/lib.sh"

APP_DIR="$TMP_DIR/app"
LOCK_DIR="$TMP_DIR/lock"
PASSWALL_PATH_AUDIT_REPORT_FILE="$TMP_DIR/path-audit.tsv"
CFST_PASSWALL_PATH_AUDIT_URLS='https://example.test/a https://example.test/b'
CFST_PASSWALL_SOCKS_HOST='127.0.0.1:1070'
CFST_PASSWALL_PATH_AUDIT_CONNECT_TIMEOUT=1
CFST_PASSWALL_PATH_AUDIT_TIMEOUT=3
acquire_lock() { :; }
curl() {
  case "${!#}" in
    https://example.test/a) printf '200\t10485760\t4.000000\t2621440\n' ;;
    https://example.test/b) printf '200\t10000000\t5.000000\t2000000\n' ;;
    *) return 22 ;;
  esac
  for arg in "$@"; do
    [ "$arg" != "-k" ] || { echo "insecure TLS bypass used" >&2; return 1; }
  done
}

passwall_path_audit_command > "$TMP_DIR/result.tsv"
[ "$(wc -l < "$PASSWALL_PATH_AUDIT_REPORT_FILE")" -eq 3 ] || { echo "path audit did not test both URLs" >&2; exit 1; }
awk -F '\t' 'NR==2 && $3=="200" && $4=="10485760" && $7=="2.50" && $8=="ok" && $9=="passwall_socks" {ok=1} END{exit ok?0:1}' "$PASSWALL_PATH_AUDIT_REPORT_FILE"
awk -F '\t' 'NR==3 && $3=="200" && $4=="10000000" && $7=="1.91" && $8=="ok" {ok=1} END{exit ok?0:1}' "$PASSWALL_PATH_AUDIT_REPORT_FILE"

CFST_PASSWALL_PATH_AUDIT_URLS='http://invalid.example/'
if (passwall_path_audit_command) >/dev/null 2>&1; then
  echo "non-HTTPS audit URL was accepted" >&2
  exit 1
fi
CFST_PASSWALL_PATH_AUDIT_URLS='https://example.test/b'
CFST_PASSWALL_PATH_AUDIT_MIN_BYTES=20000000
passwall_path_audit_command >/dev/null
awk -F '\t' 'NR==2 && $3=="200" && $8=="failed" {ok=1} END{exit ok?0:1}' "$PASSWALL_PATH_AUDIT_REPORT_FILE" \
  || { echo "short successful response was incorrectly accepted as a complete throughput sample" >&2; exit 1; }
echo "PassWall path audit test passed"
