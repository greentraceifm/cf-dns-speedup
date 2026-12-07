#!/usr/bin/env bash
set -Eeuo pipefail

# Run all fixture mutations inside a disposable Linux container. The production
# script keeps its real absolute paths and its authorized_keys allowlist.
if [[ ${1:-} != fixture ]]; then
  root=$(cd "$(dirname "$0")/.." && pwd)
  exec docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
    -v "$root/tools/cfip-reserve-sidecar-bootstrap.sh:/package.sh:ro" \
    -v "$root/tests/test-reserve-bootstrap-preflight.sh:/fixture.sh:ro" \
    python:3.12-slim-bookworm bash /fixture.sh fixture
fi
[[ -f /.dockerenv && -f /package.sh && $0 = /fixture.sh ]]

expect() {
  local code=$1 message=$2 output rc=0
  shift 2
  output=$("$@" 2>&1) || rc=$?
  if [[ $rc != "$code" || $output != *"$message"* ]]; then
    printf 'expected rc=%s marker=%s; got rc=%s output=%s\n' "$code" "$message" "$rc" "$output" >&2
    exit 1
  fi
}

expect 127 'missing_command:cfip-absent' env PYTHON_BIN=cfip-absent bash /package.sh --preflight

mkdir -p /opt/cfip-sidecar /etc/cfip-sidecar /var/lib/cfip-sidecar-export \
  /var/backups/cfip-sidecar /home/ollama/.ssh /usr/local/libexec
touch /opt/cfip-sidecar/{cfip-sidecar.sh,export-candidates.py} /etc/cfip-sidecar/sidecar.env
chmod 755 /opt/cfip-sidecar/{cfip-sidecar.sh,export-candidates.py}
cat >/usr/bin/systemctl <<'STUB'
#!/bin/sh
case "$*" in
  'is-enabled cfip-sidecar.timer') echo enabled ;;
  'is-active cfip-sidecar.timer') echo active ;;
  'show cfip-sidecar.service -p LoadState --value') echo loaded ;;
  'show cfip-sidecar.service -p ActiveState --value') echo "${MOCK_SERVICE:-inactive}" ;;
  *) exit 64 ;;
esac
STUB
chmod 755 /usr/bin/systemctl

rm -rf /usr/local/libexec
expect 1 libexec_parent_missing bash /package.sh --preflight
mkdir -p /usr/local/libexec
expect 1 service_not_inactive env MOCK_SERVICE=activating bash /package.sh --preflight

keys=/home/ollama/.ssh/authorized_keys
printf '%s\n' 'command="cat /var/lib/cfip-sidecar-export/candidates.latest.tsv" ssh-ed25519 QUFBQQ== fixture' >"$keys"
before=$(sha256sum "$keys" /etc/cfip-sidecar/sidecar.env /opt/cfip-sidecar/*)
expect 0 CFIP_RESERVE_PREFLIGHT=PASS bash /package.sh --preflight
[[ $before = "$(sha256sum "$keys" /etc/cfip-sidecar/sidecar.env /opt/cfip-sidecar/*)" ]]
[[ ! -e /usr/local/sbin/read-cfip-export && ! -e /usr/local/libexec/cfip-sidecar ]]
[[ -z $(find /var/backups/cfip-sidecar /tmp \
  \( -name 'reserve-phase-a-*' -o -name 'cfip-reserve-sidecar-stage-*' \) -print) ]]

truncate -s 0 "$keys"
expect 1 'CFIP_RESERVE_INSTALL_ERROR=phase=authorized_keys_inspect;' \
  bash /package.sh --preflight
echo CFIP_RESERVE_PREFLIGHT_FIXTURE=PASS
