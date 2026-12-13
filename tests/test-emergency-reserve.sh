#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

MAIN_LINE="$(grep -n '^main ' "$ROOT/cf-dns-speedup.sh" | tail -n 1 | cut -d: -f1)"
[ -n "$MAIN_LINE" ] || { echo "cannot find main entrypoint" >&2; exit 1; }
head -n "$((MAIN_LINE - 1))" "$ROOT/cf-dns-speedup.sh" > "$TMP_DIR/lib.sh"

APP_DIR="$TMP_DIR/app"
CONFIG_FILE="$TMP_DIR/config.env"
LOCK_DIR="$TMP_DIR/lock"
EMERGENCY_RESERVE_SOURCE_FILE="$TMP_DIR/reserve.tsv"
EMERGENCY_RESERVE_HISTORY_FILE="$TMP_DIR/history.tsv"
EMERGENCY_RESERVE_POOL_FILE="$TMP_DIR/pool.tsv"
EMERGENCY_RESERVE_REPORT_FILE="$TMP_DIR/report.tsv"
TEST_OCCUPIED_FILE="$TMP_DIR/occupied.txt"
CFST_EMERGENCY_RESERVE_SOURCE_FILE="$TMP_DIR/reserve.tsv"
CFST_EMERGENCY_RESERVE_HISTORY_FILE="$TMP_DIR/history.tsv"
CFST_EMERGENCY_RESERVE_POOL_FILE="$TMP_DIR/pool.tsv"
CFST_EMERGENCY_RESERVE_REPORT_FILE="$TMP_DIR/report.tsv"
CFST_EMERGENCY_RESERVE_REQUIRED_DAYS=3
CFST_EMERGENCY_RESERVE_MIN_MBPS=2.0
CFST_EMERGENCY_RESERVE_MAX_AGE_SECONDS=21600
CFST_EMERGENCY_RESERVE_QUALIFICATION_MAX_AGE_SECONDS=345600
CFST_EMERGENCY_RESERVE_LIMIT=12
export APP_DIR CONFIG_FILE LOCK_DIR EMERGENCY_RESERVE_SOURCE_FILE EMERGENCY_RESERVE_HISTORY_FILE
export EMERGENCY_RESERVE_POOL_FILE EMERGENCY_RESERVE_REPORT_FILE TEST_OCCUPIED_FILE
export CFST_EMERGENCY_RESERVE_SOURCE_FILE CFST_EMERGENCY_RESERVE_HISTORY_FILE
export CFST_EMERGENCY_RESERVE_POOL_FILE CFST_EMERGENCY_RESERVE_REPORT_FILE
export CFST_EMERGENCY_RESERVE_REQUIRED_DAYS CFST_EMERGENCY_RESERVE_MIN_MBPS
export CFST_EMERGENCY_RESERVE_MAX_AGE_SECONDS CFST_EMERGENCY_RESERVE_QUALIFICATION_MAX_AGE_SECONDS
export CFST_EMERGENCY_RESERVE_LIMIT

. "$TMP_DIR/lib.sh"
acquire_lock() { :; }
if type -P jq >/dev/null; then
  jq() {
    # Match the router's jq build without Oniguruma.
    if [[ ${!#} =~ (test|match|capture|sub|gsub|scan)[[:space:]]*\( ]]; then return 5; fi
    command jq "$@"
  }
else
  jq() {
    case "$1" in
      -e) grep -q '"success":true' ;;
      -r) sed -n 's/.*"content":"\([^"]*\)".*/\1/p' ;;
      *) return 2 ;;
    esac
  }
fi
CF_API_TOKEN=test-token
CF_ZONE_ID=test-zone
CF_RECORD_NAMES='auto auto1'
IP_VERSION=ipv4
CF_API_TEST_LOG="$TMP_DIR/cf-api.log"
cf_api() {
  printf '%s\n' "$2" >> "$CF_API_TEST_LOG"
  case "$2" in
    *name=auto1) printf '{"success":true,"result":[{"name":"auto1","type":"A","content":"104.17.1.21"}]}\n' ;;
    *) printf '{"success":true,"result":[{"name":"auto","type":"A","content":"104.17.1.20"}]}\n' ;;
  esac
}
occupied_result="$(emergency_reserve_occupied_ips | sort)"
[ "$occupied_result" = $'104.17.1.20\n104.17.1.21' ] || { echo "active Cloudflare slot lookup returned unexpected addresses" >&2; exit 1; }
[ "$(wc -l < "$CF_API_TEST_LOG")" -eq 2 ] || { echo "reserve exclusion did not query every managed slot" >&2; exit 1; }
LOG_FILE="$TMP_DIR/dns.log"
if type -P jq >/dev/null; then
  cf_api() { printf '%s\n' "$bad"; }
  for bad in \
    '{"success":true,"result":[{"name":"other","type":"A","content":"104.17.1.21"}]}' \
    '{"success":true,"result":[{"name":"auto","type":"AAAA","content":"104.17.1.21"}]}' \
    '{"success":true,"result":[{"name":"auto","type":"A","content":"104.17.1.21"},{}]}' \
    '{"success":true,"result":[{"name":"auto","type":"A","content":"104.17.1.21\n"}]}' \
    '{"success":true,"result":[{"name":"auto","type":"A","content":"104.17.1.21\n104.17.1.22"}]}' \
    '{"success":true,"result":[{"name":"auto","type":"A","content":"104.17.1.\u000021"}]}' \
    '{"success":true,"result":[{"name":"auto","type":"A","content":"104.17.1.256"}]}' \
    '{"success":true,"result":[{"name":"auto","type":"A","content":"104.17.1.01"}]}' \
    '{"success":true,"result":[{"name":"auto","type":"A","content":"104.17.1.21"}],"result_info":{"total_count":2}}' \
    '{"success":true,"result":[{"name":"auto","type":"A","content":"104.17.1.21"}]}{}'; do
    if (CF_RECORD_NAMES=auto; emergency_reserve_occupied_ips) >/dev/null 2>&1; then exit 1; fi
  done
fi
cf_api() {
  test "$1" = GET || return 99
  printf 'get\n' >>"$TMP_DIR/attempts"
  if [ "$(wc -l <"$TMP_DIR/attempts")" = 2 ]; then
    printf '{"success":true,"result":[{"name":"auto","type":"A","content":"104.17.1.21"}]}\n'
    return 0
  fi
  printf '{"success":true,"result":[{"name":"auto","type":"A","content":"104.17.1.99"}]}\n'
  return 56
}
if (emergency_reserve_occupied_ips) >"$TMP_DIR/partial" 2>/dev/null; then exit 1; fi
test "$(wc -l <"$TMP_DIR/attempts")" = 3
test "$(cat "$TMP_DIR/partial")" = 104.17.1.21
cf_api() {
  test "$1" = GET || return 99
  printf 'get\n' >>"$TMP_DIR/recovered"
  case "$(wc -l <"$TMP_DIR/recovered")" in
    1) printf '{"success":true,"result":[{"name":"auto","type":"A","content":"104.17.1.99"}]}\n'; return 28 ;;
    2) printf '{"success":true,"result":[{"name":"auto","type":"A","content":"104.17.1.20"}]}\n' ;;
    3) printf '{"success":true,"result":[{"name":"auto1","type":"A","content":"104.17.1.21"}]}\n' ;;
    *) return 99 ;;
  esac
}
test "$(emergency_reserve_occupied_ips)" = $'104.17.1.20\n104.17.1.21'
test "$(wc -l <"$TMP_DIR/recovered")" = 3
cf_api() { printf '{"success":false,"result":[]}\n'; }
if (emergency_reserve_command) >/dev/null 2>&1; then exit 1; fi
test ! -e "$EMERGENCY_RESERVE_HISTORY_FILE"
test -z "$(find "$APP_DIR" -name 'emergency-reserve-occupied.tmp.*')"
if (emergency_reserve_occupied_ips) >/dev/null 2>&1; then
  echo "reserve exclusion did not fail closed when Cloudflare GET failed" >&2
  exit 1
fi
emergency_reserve_occupied_ips() {
  awk 'NF && $1 !~ /^#/ {print $1}' "$TEST_OCCUPIED_FILE"
}

printf '104.17.1.99\n' > "$TEST_OCCUPIED_FILE"
EPOCH_NOW="$(date +%s)"
HEADER=$'schema_version\texported_epoch\tobserved_at\tcandidate_ip\tdirect_MBps\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\treserve_tier'

write_source() {
  local observed="$1" epoch="$2" status="${3:-observation}" ip="${4:-104.17.1.20}"
  {
    printf '%s\n' "$HEADER"
    printf 'cfip-sidecar-reserve-v1\t%s\t%s 03:30:00\t%s\t8.00\t2.60\t2.40\t2.40\t2.50\t200\t200\t20971520\t20971520\t%s\t%s\n' \
      "$epoch" "$observed" "$ip" "$status" "$([ "$status" = observation ] && echo emergency_observation || echo failed_observation)"
  } > "$EMERGENCY_RESERVE_SOURCE_FILE"
}

write_source 2026-12-01 "$((EPOCH_NOW - 60))"
emergency_reserve_command >/dev/null
write_source 2026-12-02 "$((EPOCH_NOW - 50))"
emergency_reserve_command >/dev/null
write_source 2026-12-03 "$((EPOCH_NOW - 40))"
emergency_reserve_command >/dev/null

awk -F '\t' '$1 == "104.17.1.20" && $2 == 3 && $6 == "awaiting_passwall_gate" {found=1} END {exit found ? 0 : 1}' "$EMERGENCY_RESERVE_POOL_FILE" \
  || { echo "three distinct passing days should qualify the reserve candidate" >&2; exit 1; }

# A bounded export must not delete a previously qualified reserve candidate.
write_source 2026-12-04 "$((EPOCH_NOW - 30))" observation 104.17.1.99
emergency_reserve_command >/dev/null
awk -F '\t' '$1 == "104.17.1.20" && $2 == 3 && $6 == "awaiting_passwall_gate" {found=1} END {exit found ? 0 : 1}' "$EMERGENCY_RESERVE_POOL_FILE" \
  || { echo "qualified reserve candidate was lost when absent from the bounded export" >&2; exit 1; }

write_source 2026-12-05 "$((EPOCH_NOW - 20))" failed
emergency_reserve_command >/dev/null
if awk -F '\t' '$1 == "104.17.1.20" {found=1} END {exit found ? 0 : 1}' "$EMERGENCY_RESERVE_POOL_FILE"; then
  echo "failed day must reset reserve streak" >&2
  exit 1
fi
awk -F '\t' '$2 == "104.17.1.20" && $8 == "failed" {found=1} END {exit found ? 0 : 1}' "$EMERGENCY_RESERVE_HISTORY_FILE" \
  || { echo "failed reserve observation was not persisted" >&2; exit 1; }

write_source 2026-12-05 "$((EPOCH_NOW - 20))" observation 104.17.1.99
emergency_reserve_command >/dev/null
if awk -F '\t' '$1 == "104.17.1.99" {found=1} END {exit found ? 0 : 1}' "$EMERGENCY_RESERVE_POOL_FILE"; then
  echo "occupied DNS IP entered reserve pool" >&2
  exit 1
fi

# A three-day streak can begin just beyond 48 hours ago. The qualification
# window must retain it long enough to reach the third natural observation.
write_source() {
  local observed="$1" epoch="$2" status="${3:-observation}" ip="${4:-104.17.1.20}"
  {
    printf '%s\n' "$HEADER"
    printf 'cfip-sidecar-reserve-v1\t%s\t%s 03:30:00\t%s\t8.00\t2.60\t2.40\t2.40\t2.50\t200\t200\t20971520\t20971520\t%s\t%s\n' \
      "$epoch" "$observed" "$ip" "$status" "$([ "$status" = observation ] && echo emergency_observation || echo failed_observation)"
  } > "$EMERGENCY_RESERVE_SOURCE_FILE"
}
printf '2026-12-01 03:30:00\t104.17.1.30\t%s\t2.40\t2.50\t200\t200\tpass\tpass_two_http_rounds\n' \
  "$((EPOCH_NOW - 172801))" >> "$EMERGENCY_RESERVE_HISTORY_FILE"
CFST_EMERGENCY_RESERVE_QUALIFICATION_MAX_AGE_SECONDS=345600
write_source 2026-12-02 "$((EPOCH_NOW - 50))" observation 104.17.1.30
emergency_reserve_command >/dev/null
write_source 2026-12-03 "$((EPOCH_NOW - 60))" observation 104.17.1.30
emergency_reserve_command >/dev/null
awk -F '\t' '$1 == "104.17.1.30" && $2 == 3 && $6 == "awaiting_passwall_gate" {found=1} END {exit found ? 0 : 1}' "$EMERGENCY_RESERVE_POOL_FILE" \
  || { echo "three-day reserve streak was lost at the 48-hour boundary" >&2; exit 1; }

# Malformed rows must fail closed before mutating the persisted history.
history_before="$(sha256sum "$EMERGENCY_RESERVE_HISTORY_FILE")"
printf '%s\n' "$HEADER" > "$EMERGENCY_RESERVE_SOURCE_FILE"
emergency_reserve_command >/dev/null
awk -F '\t' 'NR==2 && $3==0 && $4==0 && $7==0 && $9=="no_candidates"{ok=1} END{exit !ok}' "$EMERGENCY_RESERVE_REPORT_FILE"
[ "$history_before" = "$(sha256sum "$EMERGENCY_RESERVE_HISTORY_FILE")" ]
printf '%s\n' 'invalid_header' > "$EMERGENCY_RESERVE_SOURCE_FILE"
if ( emergency_reserve_command ) >/dev/null 2>&1; then
  echo "invalid header-only export was accepted" >&2
  exit 1
fi
write_source 2026-12-04 "$((EPOCH_NOW - 30))" observation 104.17.1.31
awk 'NR == 2 {print} END {$0 = $0 "\textra-field"; print}' "$EMERGENCY_RESERVE_SOURCE_FILE" > "$TMP_DIR/malformed.tsv"
mv "$TMP_DIR/malformed.tsv" "$EMERGENCY_RESERVE_SOURCE_FILE"
if ( emergency_reserve_command ) >/dev/null 2>&1; then
  echo "malformed reserve row was accepted" >&2
  exit 1
fi
[ "$history_before" = "$(sha256sum "$EMERGENCY_RESERVE_HISTORY_FILE")" ] \
  || { echo "malformed multi-row export partially mutated history" >&2; exit 1; }

write_source 2026-02-30 "$((EPOCH_NOW - 20))" observation 104.17.1.31
if ( emergency_reserve_command ) >/dev/null 2>&1; then
  echo "invalid calendar date was accepted" >&2
  exit 1
fi
[ "$history_before" = "$(sha256sum "$EMERGENCY_RESERVE_HISTORY_FILE")" ] \
  || { echo "invalid calendar date mutated history" >&2; exit 1; }

write_source 2026-12-04 "$((EPOCH_NOW - 20))" observation 104.17.1.31
CFST_EMERGENCY_RESERVE_QUALIFICATION_MAX_AGE_SECONDS=172800
if ( emergency_reserve_command ) >/dev/null 2>&1; then
  echo "qualification window too short for required streak was accepted" >&2
  exit 1
fi
CFST_EMERGENCY_RESERVE_QUALIFICATION_MAX_AGE_SECONDS=345600
CFST_EMERGENCY_RESERVE_REQUIRED_DAYS=2
if ( emergency_reserve_command ) >/dev/null 2>&1; then
  echo "reserve streak below three natural days was accepted" >&2
  exit 1
fi
CFST_EMERGENCY_RESERVE_REQUIRED_DAYS=3

[ "$(head -n 1 "$EMERGENCY_RESERVE_POOL_FILE" | cut -f1)" = candidate_ip ]
[ "$(head -n 1 "$EMERGENCY_RESERVE_REPORT_FILE" | cut -f1)" = observed_at ]
echo "emergency reserve state test passed"
