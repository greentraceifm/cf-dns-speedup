#!/usr/bin/env bash
set -Eeuo pipefail

# Run all fixture mutations inside a disposable Linux container. The production
# script keeps its real absolute paths and its authorized_keys allowlist.
if [[ ${1:-} != fixture ]]; then
  root=$(cd "$(dirname "$0")/.." && pwd)
  if [[ -n ${MSYSTEM:-} ]] && command -v cygpath >/dev/null 2>&1; then
    root=$(cygpath -am "$root")
    export MSYS_NO_PATHCONV=1
  fi
  exec docker run --rm --network none --cap-drop ALL --cap-add CHOWN --security-opt no-new-privileges \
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
  /var/backups/cfip-sidecar /home/ollama/.ssh /usr/local/sbin
touch /opt/cfip-sidecar/{cfip-sidecar.sh,export-candidates.py} /etc/cfip-sidecar/sidecar.env
chmod 755 /opt/cfip-sidecar/{cfip-sidecar.sh,export-candidates.py}
chmod 0755 /usr/local /usr/local/sbin
cat >/usr/bin/systemctl <<'STUB'
#!/bin/sh
printf '%s\n' "$*" >>"${MOCK_SYSTEMCTL_LOG:-/tmp/cfip-systemctl.log}"
case "$*" in
  'is-enabled cfip-sidecar.timer') echo enabled ;;
  'is-active cfip-sidecar.timer') echo active ;;
  'show cfip-sidecar.service -p LoadState --value') echo loaded ;;
  'show cfip-sidecar.service -p ActiveState --value')
    if [ "${MOCK_FAIL_POSTCHECK:-0}" = 1 ] && [ -x /usr/local/sbin/read-cfip-export ]; then
      echo activating
    else
      echo "${MOCK_SERVICE:-inactive}"
    fi ;;
  *) exit 64 ;;
esac
STUB
chmod 755 /usr/bin/systemctl

rm -rf /usr/local/libexec
keys=/home/ollama/.ssh/authorized_keys
printf '%s\n' 'command="cat /var/lib/cfip-sidecar-export/candidates.latest.tsv" ssh-ed25519 QUFBQQ== fixture' >"$keys"

fakebin=/tmp/cfip-missing-wc-bin
mkdir -p "$fakebin"
for command_name in awk base64 bash cat chmod chown cp grep head install mkdir mktemp mv python3 rm rmdir sh sha256sum stat systemctl tr; do
  ln -s "$(command -v "$command_name")" "$fakebin/$command_name"
done
expect 127 missing_command:wc env PATH="$fakebin" bash /package.sh --preflight

expect 0 CFIP_RESERVE_PREFLIGHT=PASS bash /package.sh --preflight
[[ ! -e /usr/local/libexec ]]

ln -s /tmp /usr/local/libexec
expect 1 libexec_parent_not_directory bash /package.sh --preflight
rm /usr/local/libexec
mkdir -m 0775 /usr/local/libexec
expect 1 libexec_parent_writable_by_group_or_other bash /package.sh --preflight
chmod 0755 /usr/local/libexec
chown 1000:1000 /usr/local/libexec
expect 1 libexec_parent_not_root_owned bash /package.sh --preflight
chown root:root /usr/local/libexec
rm -rf /usr/local/libexec

expect 1 service_not_inactive env MOCK_SERVICE=activating bash /package.sh --preflight

before=$(sha256sum "$keys" /etc/cfip-sidecar/sidecar.env /opt/cfip-sidecar/*)
MOCK_SYSTEMCTL_LOG=/tmp/cfip-systemctl-preflight.log expect 0 CFIP_RESERVE_PREFLIGHT=PASS bash /package.sh --preflight
[[ $before = "$(sha256sum "$keys" /etc/cfip-sidecar/sidecar.env /opt/cfip-sidecar/*)" ]]
[[ ! -e /usr/local/sbin/read-cfip-export && ! -e /usr/local/libexec/cfip-sidecar ]]
[[ ! -e /usr/local/libexec ]]
[[ -z $(find /var/backups/cfip-sidecar /tmp \
  \( -name 'reserve-phase-a-*' -o -name 'cfip-reserve-sidecar-stage-*' \) -print) ]]

# Rollback removes directories created by this invocation and preserves existing ones.
expect 1 CFIP_RESERVE_INSTALL_ROLLBACK=PASS env MOCK_FAIL_POSTCHECK=1 bash /package.sh install
[[ ! -e /usr/local/libexec && ! -e /usr/local/sbin/read-cfip-export ]]
[[ $before = "$(sha256sum "$keys" /etc/cfip-sidecar/sidecar.env /opt/cfip-sidecar/*)" ]]
mkdir -m 0755 /usr/local/libexec
expect 1 CFIP_RESERVE_INSTALL_ROLLBACK=PASS env MOCK_FAIL_POSTCHECK=1 bash /package.sh install
[[ -d /usr/local/libexec && ! -e /usr/local/libexec/cfip-sidecar ]]
rmdir /usr/local/libexec

expect 0 CFIP_RESERVE_INSTALL=PASS bash /package.sh install
reserve_file=/var/lib/cfip-sidecar-export/reserve-candidates.latest.tsv
reader=/usr/local/libexec/cfip-sidecar/read-cfip-reserve-export
printf '%s\n' $'schema_version\texported_epoch\tobserved_at\tcandidate_ip\tdirect_MBps\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\treserve_tier' >"$reserve_file"
"$reader" | cmp - "$reserve_file"
printf 'malformed\n' >>"$reserve_file"
if "$reader" >/dev/null; then echo "reader accepted malformed row" >&2; exit 1; fi
printf 'invalid_header\n' >"$reserve_file"
if "$reader" >/dev/null; then echo "reader accepted invalid header" >&2; exit 1; fi
[[ $(stat -c '%u:%g:%a' /usr/local/libexec) = 0:0:755 ]]
[[ $(stat -c '%u:%g:%a' /usr/local/libexec/cfip-sidecar) = 0:0:755 ]]
[[ -x /usr/local/sbin/read-cfip-export ]]
grep -q '^SIDECAR_RESERVE_ENABLED=1$' /etc/cfip-sidecar/sidecar.env
grep -q 'command="/usr/local/sbin/read-cfip-export"' "$keys"
if grep -Eq '(^| )(start|restart|stop|reload)( |$)' /tmp/cfip-systemctl*.log; then exit 1; fi

truncate -s 0 "$keys"
expect 1 'CFIP_RESERVE_INSTALL_ERROR=phase=authorized_keys_inspect;' \
  bash /package.sh --preflight
echo CFIP_RESERVE_PREFLIGHT_FIXTURE=PASS
