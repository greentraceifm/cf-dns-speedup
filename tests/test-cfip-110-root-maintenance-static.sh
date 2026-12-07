#!/bin/bash
set -Eeuo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
BOOTSTRAP="$ROOT/tools/cfip-110-root-maintenance-bootstrap.sh"
OPENCLAW="$ROOT/tools/cfip-110-maintenance-on-openclaw.sh"

test -x "$BOOTSTRAP"
test -x "$OPENCLAW"
bash -n "$BOOTSTRAP"
bash -n "$OPENCLAW"
grep -Fq 'MAINT_PUBLIC_KEY=' "$BOOTSTRAP"
grep -Fq 'from=\"192.168.1.140\"' "$BOOTSTRAP"
grep -Fq 'no-port-forwarding' "$BOOTSTRAP"
grep -Fq 'NOPASSWD: /usr/local/sbin/cfip-root-maintenance-v1' "$BOOTSTRAP"
grep -Fq 'env_keep += "SSH_ORIGINAL_COMMAND"' "$BOOTSTRAP"
grep -Fq 'CFIP_ROOT_MAINTENANCE_BUNDLE_V1' "$BOOTSTRAP"
grep -Fq 'bundle_name_not_allowed' "$BOOTSTRAP"
grep -Fq 'CFIP_ROOT_CHANNEL_ROLLBACK=' "$BOOTSTRAP"
grep -Fq 'cfip-root-maintenance-v1 status' "$OPENCLAW"
grep -Fq 'StrictHostKeyChecking=yes' "$OPENCLAW"
grep -Fq 'PasswordAuthentication=no' "$OPENCLAW"
grep -Fq 'GlobalKnownHostsFile=/dev/null' "$OPENCLAW"
grep -Fq 'key_permissions' "$OPENCLAW"
printf 'cfip-110-root-maintenance-static: PASS\n'
