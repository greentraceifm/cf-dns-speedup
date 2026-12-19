#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"

export APP_DIR=/root/cf-dns-speedup
export CONFIG_FILE="$APP_DIR/config.env"
export CFIP_ROUTER_CANARY_XRAY_BIN=/tmp/etc/passwall/bin/xray
export CFIP_ROUTER_CANARY_RUNTIME_JSON=/tmp/etc/passwall/acl/default/global.json
export CFIP_ROUTER_CANARY_RUNTIME_JSON_FALLBACK=/tmp/etc/passwall/acl/default/global.json
export CFIP_ROUTER_CANARY_PASSWALL_CONFIG=/etc/config/passwall

exec bash "$ROOT/tools/vm36-paired-probe.sh" "$@"
