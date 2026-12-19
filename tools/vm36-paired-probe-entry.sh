#!/usr/bin/env bash
set -Eeuo pipefail

BASE_DIR="${CFIP_VM36_PROBE_BASE:-/opt/cfip-vm36-probe-v1}"
[[ -d "$BASE_DIR" ]] || {
  printf 'CFIP_VM36_PROBE_BASE_MISSING=%s\n' "$BASE_DIR" >&2
  exit 66
}

export APP_DIR=/root/cf-dns-speedup
export CONFIG_FILE="$APP_DIR/config.env"
export CFIP_ROUTER_CANARY_XRAY_BIN=/tmp/etc/passwall/bin/xray
export CFIP_ROUTER_CANARY_RUNTIME_JSON=/tmp/etc/passwall/acl/default/global.json
export CFIP_ROUTER_CANARY_RUNTIME_JSON_FALLBACK=/tmp/etc/passwall/acl/default/global.json
export CFIP_ROUTER_CANARY_PASSWALL_CONFIG=/etc/config/passwall

exec bash "$BASE_DIR/tools/vm36-paired-probe.sh" "$@"
