#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
OLD_RELEASE=21864781e990ab2c40d56afcc4e48fd4a08e6a21
OLD_READER_SHA256=373ccbca200c675f03ab10f29331f4bd05587bd9a25a08dba5853c8185a130e8
OLD_WRAPPER_SHA256=650d5a5f1a8ab5ff11db5a085a692ab136d0bd0f27bc9a8deadcdb9c9c6f0fc8
CANDIDATE_READER_SHA256=684eda232072d3679dc88f43d23bae775289142bb7b9172e42d8ddfffd8b2a59
CURRENT_WRAPPER=/usr/local/sbin/cfip-root-maintenance-v1
CURRENT_READER=/usr/local/libexec/cfip-sidecar/read-cfip-reserve-export
BACKUPS=/var/backups/cfip-root-maintenance
EXPORT=/var/lib/cfip-sidecar-export/reserve-candidates.latest.tsv
BOOTSTRAP=$ROOT/tools/cfip-110-root-maintenance-bootstrap.sh

fail() {
  printf 'reader-upgrade-fixture: %s\n' "$*" >&2
  exit 1
}

expect_failure() {
  local marker=$1 output rc=0
  shift
  output=$("$@" 2>&1) || rc=$?
  if (( rc == 0 )) || [[ $output != *"$marker"* ]]; then
    printf 'expected failure containing %s; got rc=%s output:\n%s\n' \
      "$marker" "$rc" "$output" >&2
    exit 1
  fi
  printf '%s\n' "$output"
}

reader_backup_count() {
  find "$BACKUPS" -mindepth 1 -maxdepth 1 -type d -name 'reader-*' | wc -l
}

assert_reader_rollback() {
  local marker=$1 before_count=$2 output backup_dir
  shift 2
  output=$(expect_failure "$marker" "$@")
  [[ $(reader_backup_count) == $((before_count + 1)) ]] ||
    fail 'failed reader deployment did not retain exactly one rollback backup'
  backup_dir=$(sed -n 's/^CFIP_READER_ROLLBACK=//p' <<<"$output")
  [[ $backup_dir == "$BACKUPS"/reader-* ]] || fail 'rollback omitted its backup path'
  cmp -s "$backup_dir/read-cfip-reserve-export" /fixture/old-reader ||
    fail 'reader rollback backup does not contain the prior bytes'
  [[ $(stat -c %u:%g:%a "$CURRENT_READER") == 0:0:755 ]] ||
    fail 'reader rollback did not preserve owner and mode'
  cmp -s "$CURRENT_READER" /fixture/old-reader ||
    fail 'reader rollback did not restore the prior bytes'
}

run_reader() {
  SSH_ORIGINAL_COMMAND='cfip-root-maintenance-v1 deploy-reader' bash "$CURRENT_WRAPPER"
}

run_reader_fail_postcheck() {
  MOCK_FAIL_POSTCHECK=1 run_reader
}

check_no_service_mutations() {
  if grep -E '(^| )(start|restart|stop|reload|enable|disable|try-restart)( |$)' \
    /tmp/cfip-systemctl.log; then
    fail 'a service-changing systemctl operation was issued'
  fi
}

prepare_scoped_fixture() {
  # Only for a fresh, network-disabled container. Keep the production pins in the source intact.
  [[ -f /.dockerenv && $(hostname -s) == ollama-server && $(stat -f -c %T /fixture) == tmpfs && ! -e $CURRENT_WRAPPER ]] || fail 'scoped fixture requires a fresh container with /fixture on tmpfs'
  local manifest=/fixture/reader-manifest source=$BOOTSTRAP pin synthetic_pin
  BOOTSTRAP=/fixture/bootstrap.sh
  printf '#!/bin/sh\nexit 1\n' >/fixture/old-reader
  printf '#!/bin/bash\nexit 64\n' >/fixture/old-wrapper
  OLD_WRAPPER_SHA256=$(sha256sum /fixture/old-wrapper | cut -d' ' -f1)
  OLD_READER_SHA256=$(sha256sum /fixture/old-reader | cut -d' ' -f1)
  local release_dir=/fixture/remote/$OLD_RELEASE/sidecar
  mkdir -p "$release_dir" /fixture/remote/main/sidecar
  cat >"$release_dir/read-cfip-reserve-export.sh" <<'READER'
#!/bin/sh
f=/var/lib/cfip-sidecar-export/reserve-candidates.latest.tsv
awk -F '\t' 'NF != 15 { exit 1 } END { if (!NR) exit 1 }' "$f" && cat "$f"
READER
  CANDIDATE_READER_SHA256=$(sha256sum "$release_dir/read-cfip-reserve-export.sh" | cut -d' ' -f1)
  printf '%s\n' "$OLD_RELEASE" "$CANDIDATE_READER_SHA256  read-cfip-reserve-export.sh" "previous_sha256=$OLD_READER_SHA256" >"$manifest"
  cp "$manifest" /fixture/remote/main/sidecar/approved-reader-release.txt
  pin=7da66a1af8722f399e0433264ec72d4ec567e2ed61ffb01e30f710f7b153ea67
  synthetic_pin=$(sha256sum "$manifest" | cut -d' ' -f1)
  sed -e "s/^READER_MANIFEST_SHA256=$pin$/READER_MANIFEST_SHA256=$synthetic_pin/" \
    -e "s/650d5a5f1a8ab5ff11db5a085a692ab136d0bd0f27bc9a8deadcdb9c9c6f0fc8/$OLD_WRAPPER_SHA256/" "$source" >"$BOOTSTRAP"
  sed -n '/^  cat <<.WRAPPER_BODY.$/,/^WRAPPER_BODY$/{ /^  cat <<.WRAPPER_BODY.$/d; /^WRAPPER_BODY$/d; p; }' "$BOOTSTRAP" >/fixture/current-wrapper
}

test_first_install() {
  local original=$ROOT/tools/cfip-110-root-maintenance-bootstrap.sh
  local rule=/etc/sudoers.d/cfip-root-maintenance-v1 auth=/home/ollama/.ssh/authorized_keys key before after output
  install -d -m 0755 /etc/sudoers.d
  install -d -o ollama -g ollama -m 0700 /home/ollama /home/ollama/.ssh
  runuser -u ollama -- sh -c 'umask 077; printf "# existing key file\n" >"$1"' sh "$auth"
  key=$(sha256sum "$auth")
  exec 7>>"$BACKUPS/upgrade.lock"; flock -n 7
  expect_failure CFIP_READER_CHANNEL_BLOCKED=upgrade_busy bash "$original" install
  flock -u 7; exec 7>&-
  MOCK_SUDO_FAIL_SELFTEST=1 expect_failure CFIP_ROOT_CHANNEL_BOOTSTRAP_ROLLBACK bash "$original" install
  [[ ! -e $CURRENT_WRAPPER && ! -e $rule && $(sha256sum "$auth") == "$key" ]] || fail 'first-install rollback changed the baseline'
  printf '# pre-existing rule\n' >"$rule"
  expect_failure CFIP_ROOT_CHANNEL_BLOCKED=unrecognized_installation bash "$original" install
  [[ ! -e $CURRENT_WRAPPER && $(cat "$rule") == '# pre-existing rule' ]] || fail 'partial installation was overwritten'
  rm -- "$rule"
  output=$(bash "$original" install)
  [[ $output == *CFIP_ROOT_CHANNEL_KEY=installed* && $output == *CFIP_ROOT_CHANNEL_INSTALL=PASS* ]] || fail 'first install failed'
  before=$(stat -c '%i:%u:%g:%a:%Y' "$auth" "$CURRENT_WRAPPER" "$rule"; sha256sum "$auth" "$CURRENT_WRAPPER" "$rule"; ls -A "$BACKUPS")
  output=$(bash "$original" install)
  [[ $output == *CFIP_ROOT_CHANNEL_KEY=already_present* && $output != *CFIP_ROOT_CHANNEL_BACKUP=* ]] || fail 'repeat install was not idempotent'
  after=$(stat -c '%i:%u:%g:%a:%Y' "$auth" "$CURRENT_WRAPPER" "$rule"; sha256sum "$auth" "$CURRENT_WRAPPER" "$rule"; ls -A "$BACKUPS")
  [[ $before == "$after" ]] || fail 'repeat install changed the baseline'
  printf '# unknown wrapper\n' >"$CURRENT_WRAPPER"
  expect_failure CFIP_ROOT_CHANNEL_BLOCKED=unrecognized_installation bash "$original" install
  grep -Fxq '# unknown wrapper' "$CURRENT_WRAPPER" || fail 'unknown wrapper was overwritten'
  rm -- "$CURRENT_WRAPPER" "$rule"
  echo 'first install, repeat install and rollback: PASS'
}

run_fixture() {
  [[ -f /.dockerenv && -f /fixture/current-wrapper && -f /fixture/old-reader ]] ||
    fail 'fixture mode requires the isolated Linux container and mounted sources'
  command -v flock >/dev/null || fail 'native flock is required'
  command -v runuser >/dev/null || fail 'runuser is required'
  useradd --system --no-create-home --shell /usr/sbin/nologin ollama
  cp -a /fixture/remote /tmp/cfip-remote
  export MOCK_SYSTEMCTL_LOG=/tmp/cfip-systemctl.log
  export MOCK_CURL_LOG=/tmp/cfip-curl.log
  : >"$MOCK_SYSTEMCTL_LOG"
  chmod 0666 "$MOCK_SYSTEMCTL_LOG"
  : >"$MOCK_CURL_LOG"

  cat >/usr/bin/curl <<'MOCK'
#!/bin/bash
set -Eeuo pipefail
output=''
url=''
while (($#)); do
  case $1 in
    --output) output=$2; shift 2 ;;
    https://*) url=$1; shift ;;
    *) shift ;;
  esac
done
prefix=https://raw.githubusercontent.com/greentraceifm/cf-dns-speedup/
[[ $url == "$prefix"* && -n $output ]] || exit 22
printf '%s\n' "$url" >>"$MOCK_CURL_LOG"
source="/tmp/cfip-remote/${url#"$prefix"}"
[[ -f $source ]] || exit 22
cp -- "$source" "$output"
MOCK

  cat >/usr/bin/systemctl <<'MOCK'
#!/bin/bash
set -Eeuo pipefail
printf '%s\n' "$*" >>"$MOCK_SYSTEMCTL_LOG"
case "$*" in
  'is-enabled cfip-sidecar.timer') echo enabled ;;
  'is-active cfip-sidecar.timer') echo active ;;
  'show -p LoadState --value cfip-sidecar.service') echo loaded ;;
  'show -p ActiveState --value cfip-sidecar.service')
    count=0
    [[ ! -f /tmp/cfip-active-check-count ]] ||
      read -r count </tmp/cfip-active-check-count
    count=$((count + 1))
    printf '%s\n' "$count" >/tmp/cfip-active-check-count
    if [[ ${MOCK_FAIL_POSTCHECK:-0} == 1 && $count -ge 2 ]]; then
      echo activating
    else
      echo "${MOCK_SERVICE:-inactive}"
    fi
    ;;
  'show -p ActiveState -p Result -p ExecMainStatus cfip-sidecar.service')
    printf 'ActiveState=inactive\nResult=success\nExecMainStatus=0\n'
    ;;
  'show -p ActiveState -p UnitFileState cfip-sidecar.timer')
    printf 'ActiveState=active\nUnitFileState=enabled\n'
    ;;
  *) exit 64 ;;
esac
MOCK

  cat >/usr/bin/sudo <<'MOCK'
#!/bin/bash
set -Eeuo pipefail
[[ $1 == -n ]] || exit 64
shift
if [[ ${MOCK_SUDO_FAIL_SELFTEST:-0} == 1 &&
      ${SSH_ORIGINAL_COMMAND:-} == 'cfip-root-maintenance-v1 self-test' ]]; then
  exit 86
fi
exec "$@"
MOCK

  if [[ ${1:-} == scoped ]]; then
    ln -s /usr/local/bin/python3 /usr/bin/python3
    # Package-specific binaries are stubbed. Native runuser, flock, coreutils and Python remain in use.
    printf '#!/bin/sh\nexit 0\n' >/usr/bin/visudo
    cp /usr/bin/visudo /usr/bin/ssh-keygen
    chmod 0755 /usr/bin/visudo /usr/bin/ssh-keygen
  else
    cat >/usr/bin/python3 <<'MOCK'
#!/bin/sh
test "$1" = -I && test "$2" = -c && test -f "$4" &&
  test "$(cat "$4")" = pass
MOCK
  fi
  chmod 0755 /usr/bin/curl /usr/bin/systemctl /usr/bin/sudo /usr/bin/python3

  install -d -m 0755 /usr/local/sbin /usr/local/libexec/cfip-sidecar \
    /opt/cfip-sidecar /run/cfip-sidecar /var/lib/cfip-sidecar-export \
    /etc/cfip-sidecar
  install -d -m 0700 "$BACKUPS"
  printf 'SIDECAR_RUN_DIR=/run/cfip-sidecar\n' >/etc/cfip-sidecar/sidecar.env
  printf '#!/bin/sh\nexit 0\n' >/opt/cfip-sidecar/cfip-sidecar.sh
  printf 'pass\n' >/opt/cfip-sidecar/export-reserve-candidates.py
  chmod 0755 /opt/cfip-sidecar/cfip-sidecar.sh /opt/cfip-sidecar/export-reserve-candidates.py
  if [[ ${1:-} == scoped ]]; then
    test_first_install
    check_no_service_mutations
    [[ ! -s $MOCK_CURL_LOG ]] || fail 'first install attempted a download'
    : >"$MOCK_SYSTEMCTL_LOG"
  fi
  install -m 0755 /fixture/old-wrapper "$CURRENT_WRAPPER"
  install -m 0755 /fixture/old-reader "$CURRENT_READER"

  [[ $(sha256sum "$CURRENT_WRAPPER" | cut -d' ' -f1) == "$OLD_WRAPPER_SHA256" ]] ||
    fail 'historical wrapper fixture has the wrong digest'
  [[ $(sha256sum "$CURRENT_READER" | cut -d' ' -f1) == "$OLD_READER_SHA256" ]] ||
    fail 'historical reader fixture has the wrong digest'

  mv /usr/bin/sudo /tmp/cfip-sudo-disabled
  expect_failure CFIP_READER_CHANNEL_BLOCKED=missing_dependency_sudo \
    bash "$BOOTSTRAP" upgrade-channel
  mv /tmp/cfip-sudo-disabled /usr/bin/sudo
  cmp -s "$CURRENT_WRAPPER" /fixture/old-wrapper ||
    fail 'upgrade dependency preflight changed the installed wrapper'
  [[ -z $(find "$BACKUPS" -mindepth 1 -maxdepth 1 -type d -name 'upgrade-*' -print -quit) ]] ||
    fail 'upgrade dependency preflight created a backup'
  [[ ! -s /tmp/cfip-systemctl.log && ! -s /tmp/cfip-curl.log ]] ||
    fail 'upgrade dependency preflight performed service or download operations'

  # Upgrade is exercised on its own before the deploy-reader cases.
  : >/tmp/cfip-systemctl.log
  chmod 0666 /tmp/cfip-systemctl.log
  : >/tmp/cfip-curl.log
  resolver_before=$(sha256sum /etc/resolv.conf)
  exec 7>>"$BACKUPS/upgrade.lock"
  flock -n 7
  expect_failure CFIP_READER_CHANNEL_BLOCKED=upgrade_busy \
    bash "$BOOTSTRAP" upgrade-channel
  flock -u 7
  exec 7>&-
  cmp -s "$CURRENT_WRAPPER" /fixture/old-wrapper ||
    fail 'busy upgrade lock changed the installed wrapper'
  [[ -z $(find "$BACKUPS" -mindepth 1 -maxdepth 1 -type d -name 'upgrade-*' -print -quit) ]] ||
    fail 'busy upgrade lock created a backup'
  check_no_service_mutations
  [[ ! -s /tmp/cfip-curl.log ]] || fail 'busy upgrade lock fetched a release'
  [[ $(sha256sum /etc/resolv.conf) == "$resolver_before" ]] ||
    fail 'busy upgrade lock changed the resolver configuration'

  bash "$BOOTSTRAP" upgrade-channel |
    grep -F 'CFIP_ROOT_CHANNEL_UPGRADE=PASS'
  cmp -s "$CURRENT_WRAPPER" /fixture/current-wrapper ||
    fail 'upgrade did not install the exact candidate wrapper'
  [[ $(find "$BACKUPS" -mindepth 1 -maxdepth 1 -type d -name 'upgrade-*' | wc -l) == 1 ]] ||
    fail 'successful upgrade did not create exactly one backup'
  cmp -s "$(find "$BACKUPS" -mindepth 2 -maxdepth 2 -type f -name wrapper | head -n 1)" \
    /fixture/old-wrapper || fail 'successful upgrade backup does not contain the prior wrapper'
  check_no_service_mutations
  [[ ! -s /tmp/cfip-curl.log ]] || fail 'upgrade unexpectedly fetched a release'
  [[ $(sha256sum /etc/resolv.conf) == "$resolver_before" ]] ||
    fail 'upgrade changed the resolver configuration'

  : >/tmp/cfip-systemctl.log
  chmod 0666 /tmp/cfip-systemctl.log
  bash "$BOOTSTRAP" upgrade-channel |
    grep -F 'CFIP_ROOT_CHANNEL_UPGRADE=PASS'
  [[ $(find "$BACKUPS" -mindepth 1 -maxdepth 1 -type d -name 'upgrade-*' | wc -l) == 1 ]] ||
    fail 'idempotent upgrade created an unnecessary backup'
  check_no_service_mutations

  successful_backup=$(find "$BACKUPS" -mindepth 2 -maxdepth 2 -type f -name wrapper | head -n 1)
  install -m 0755 /fixture/old-wrapper "$CURRENT_WRAPPER"
  : >/tmp/cfip-systemctl.log
  chmod 0666 /tmp/cfip-systemctl.log
  : >/tmp/cfip-curl.log
  MOCK_SUDO_FAIL_SELFTEST=1 expect_failure CFIP_CHANNEL_ROLLBACK \
    bash "$BOOTSTRAP" upgrade-channel
  cmp -s "$CURRENT_WRAPPER" /fixture/old-wrapper ||
    fail 'failed upgrade did not restore the exact prior wrapper'
  [[ $(stat -c %u:%g:%a "$CURRENT_WRAPPER") == 0:0:755 ]] ||
    fail 'failed upgrade did not restore wrapper ownership and mode'
  cmp -s "$successful_backup" /fixture/old-wrapper ||
    fail 'failed-upgrade rollback source was not preserved'
  [[ $(find "$BACKUPS" -mindepth 1 -maxdepth 1 -type d -name 'upgrade-*' | wc -l) == 2 ]] ||
    fail 'failed upgrade did not preserve its rollback backup'
  check_no_service_mutations
  [[ ! -s /tmp/cfip-curl.log ]] || fail 'failed upgrade fetched a release'
  [[ $(sha256sum /etc/resolv.conf) == "$resolver_before" ]] ||
    fail 'failed upgrade changed the resolver configuration'
  : >/tmp/cfip-systemctl.log
  chmod 0666 /tmp/cfip-systemctl.log
  : >/tmp/cfip-curl.log
  bash "$BOOTSTRAP" upgrade-channel |
    grep -F 'CFIP_ROOT_CHANNEL_UPGRADE=PASS'
  cmp -s "$CURRENT_WRAPPER" /fixture/current-wrapper ||
    fail 'wrapper could not be upgraded after rollback'
  check_no_service_mutations
  [[ ! -s /tmp/cfip-curl.log ]] || fail 'post-rollback upgrade fetched a release'
  [[ $(sha256sum /etc/resolv.conf) == "$resolver_before" ]] ||
    fail 'post-rollback upgrade changed the resolver configuration'

  manifest=/tmp/cfip-remote/main/sidecar/approved-reader-release.txt
  release=$(head -n 1 /fixture/reader-manifest)
  release_reader="/tmp/cfip-remote/$release/sidecar/read-cfip-reserve-export.sh"
  cp /fixture/reader-manifest "$manifest"
  header='schema_version	exported_epoch	observed_at	candidate_ip	direct_MBps	round1_MBps	round2_MBps	min_MBps	avg_MBps	http1	http2	bytes1	bytes2	status	reserve_tier'
  valid_row='cfip-sidecar-reserve-v1	1765000000	2026-12-10 12:00:00	173.245.48.1	3.5	3.5	3.5	3.5	3.5	200	200	200000	200000	observation	emergency_observation'
  backup_count=$(reader_backup_count)

  curl_path=/usr/bin/curl
  mv "$curl_path" /tmp/cfip-curl-disabled
  expect_failure CFIP_ROOT_CHANNEL_ERROR=missing_dependency_curl run_reader
  mv /tmp/cfip-curl-disabled "$curl_path"
  [[ $(sha256sum "$CURRENT_READER" | cut -d' ' -f1) == "$OLD_READER_SHA256" ]] ||
    fail 'dependency preflight changed the installed reader'

  expect_failure CFIP_ROOT_CHANNEL_ERROR=missing_reserve_export run_reader
  [[ ! -e $EXPORT && $(reader_backup_count) == "$backup_count" ]] ||
    fail 'missing-export preflight mutated the installation'

  printf '%s\n' "$header" >"$EXPORT"
  exec 7>>"$BACKUPS/upgrade.lock"; flock -n 7
  expect_failure CFIP_ROOT_CHANNEL_ERROR=upgrade_busy run_reader
  flock -u 7; exec 7>&-
  mv "$CURRENT_READER" "$CURRENT_READER.saved"; ln -s "$CURRENT_READER.saved" "$CURRENT_READER"
  expect_failure CFIP_ROOT_CHANNEL_ERROR=unsafe_owner_or_link run_reader
  mv -Tf "$CURRENT_READER.saved" "$CURRENT_READER"
  printf '%s\n' 'malformed release manifest' >"$manifest"
  expect_failure CFIP_ROOT_CHANNEL_ERROR=reader_manifest_digest_mismatch run_reader
  cp /fixture/reader-manifest "$manifest"

  sed 's/^previous_sha256=.*/previous_sha256=0000000000000000000000000000000000000000000000000000000000000000/' \
    /fixture/reader-manifest >"$manifest"
  expect_failure CFIP_ROOT_CHANNEL_ERROR=reader_manifest_digest_mismatch run_reader
  cp /fixture/reader-manifest "$manifest"

  cp "$release_reader" /tmp/cfip-reader-release-good
  printf '%s\n' 'corrupt release bytes' >"$release_reader"
  expect_failure CFIP_ROOT_CHANNEL_ERROR=reader_digest_mismatch run_reader
  mv /tmp/cfip-reader-release-good "$release_reader"
  [[ $(sha256sum "$CURRENT_READER" | cut -d' ' -f1) == "$OLD_READER_SHA256" ]] ||
    fail 'manifest rejection changed the installed reader'

  printf '#!/bin/sh\nexit 0\n' >"$CURRENT_READER"
  chmod 0755 "$CURRENT_READER"
  expect_failure CFIP_ROOT_CHANNEL_ERROR=unrecognized_reader run_reader
  install -m 0755 /fixture/old-reader "$CURRENT_READER"

  printf '%s\n' "$header" >"$EXPORT"
  exec 8>>/run/cfip-sidecar/sidecar.lock
  flock -n 8
  expect_failure CFIP_ROOT_CHANNEL_ERROR=sidecar_busy run_reader
  flock -u 8
  exec 8>&-
  [[ $(sha256sum "$CURRENT_READER" | cut -d' ' -f1) == "$OLD_READER_SHA256" ]] ||
    fail 'busy-lock rejection changed the installed reader'

  MOCK_SERVICE=active
  export MOCK_SERVICE
  expect_failure CFIP_ROOT_CHANNEL_ERROR=service_busy run_reader
  unset MOCK_SERVICE
  [[ $(sha256sum "$CURRENT_READER" | cut -d' ' -f1) == "$OLD_READER_SHA256" ]] ||
    fail 'busy-service rejection changed the installed reader'

  output=''
  rc=0
  output=$(run_reader 2>&1) || rc=$?
  (( rc == 0 )) || fail "valid empty export deployment failed (rc=$rc): $output"
  [[ $output == *'CFIP_READER_DEPLOY=PASS'* ]] ||
    fail "valid empty export was not deployed: $output"
  installed_reader_sha=$(sha256sum "$CURRENT_READER" | cut -d' ' -f1)
  [[ $installed_reader_sha == "$CANDIDATE_READER_SHA256" ]] ||
    fail "valid empty export installed reader digest $installed_reader_sha, expected $CANDIDATE_READER_SHA256"
  [[ $(stat -c %a "$CURRENT_READER") == 755 ]] || fail 'reader mode is not 0755'
  backup_count=$(reader_backup_count)

  # An unchanged, independently pinned manifest remains idempotent.
  output=$(run_reader 2>&1)
  [[ $output == *'CFIP_READER_DEPLOY=already_current'* ]] ||
    fail "current reader was not idempotent: $output"
  [[ $(reader_backup_count) == "$backup_count" ]] ||
    fail 'idempotent reader deployment created an unnecessary backup'
  cp /fixture/reader-manifest "$manifest"

  printf '%s\n%s\n' "$header" "$valid_row" >"$EXPORT"
  "$CURRENT_READER" | cmp -s - "$EXPORT" ||
    fail 'installed reader rejected a valid non-empty export'
  output=$(run_reader 2>&1)
  [[ $output == *'CFIP_READER_DEPLOY=already_current'* ]] ||
    fail "valid non-empty export failed its postcheck: $output"

  install -m 0755 /fixture/old-reader "$CURRENT_READER"
  printf '%s\nmalformed-row\n' "$header" >"$EXPORT"
  backup_count=$(reader_backup_count)
  assert_reader_rollback CFIP_ROOT_CHANNEL_ERROR=reader_postcheck_failed \
    "$backup_count" run_reader

  : >"$EXPORT"
  backup_count=$(reader_backup_count)
  assert_reader_rollback CFIP_ROOT_CHANNEL_ERROR=reader_postcheck_failed \
    "$backup_count" run_reader

  printf '%s\n' "$header" >"$EXPORT"
  rm -f /tmp/cfip-active-check-count
  backup_count=$(reader_backup_count)
  assert_reader_rollback CFIP_ROOT_CHANNEL_ERROR=service_busy \
    "$backup_count" run_reader_fail_postcheck

  output=$(run_reader 2>&1)
  [[ $output == *'CFIP_READER_DEPLOY=PASS'* ]] ||
    fail "reader did not recover after rollback: $output"
  check_no_service_mutations
  [[ $(sha256sum /etc/resolv.conf) == "$resolver_before" ]] ||
    fail 'reader fixture changed the resolver configuration'
  [[ -z $(find /usr/local/libexec/cfip-sidecar \
    -mindepth 1 -maxdepth 1 -type d -name '.reader-*' -print -quit) ]] ||
    fail 'reader staging directory leaked'
  echo 'cfip-110-reader-upgrade-linux: PASS'
}

if [[ ${1:-} == scoped-fixture ]]; then
  prepare_scoped_fixture
  run_fixture scoped
  exit 0
elif [[ ${1:-} == fixture ]]; then
  run_fixture
  exit 0
fi

command -v docker >/dev/null || fail 'Docker is required for the isolated Linux fixture'
command -v git >/dev/null || fail 'Git is required to recover historical fixture bytes'
if python3 --version >/dev/null 2>&1; then
  PYTHON=python3
elif python --version >/dev/null 2>&1; then
  PYTHON=python
else
  fail 'Python 3 is required to extract the embedded historical reader'
fi
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT

"$PYTHON" - "$ROOT" "$tmp" "$OLD_RELEASE" <<'PY'
import base64
import hashlib
import pathlib
import re
import subprocess
import sys

root = pathlib.Path(sys.argv[1])
fixture = pathlib.Path(sys.argv[2])
old_release = sys.argv[3]

def git_show(revision):
    return subprocess.run(
        ["git", "-C", str(root), "show", revision],
        check=True,
        capture_output=True,
    ).stdout

def extract_wrapper(source, label):
    match = re.search(rb"(?ms)^  cat <<'WRAPPER_BODY'\n(.*?)^WRAPPER_BODY$", source)
    if not match:
        raise SystemExit(f"could not extract {label} fixture wrapper")
    return match.group(1)

old_wrapper = extract_wrapper(
    git_show("2186478^:tools/cfip-110-root-maintenance-bootstrap.sh"),
    "historical",
)
current_wrapper = extract_wrapper(
    (root / "tools/cfip-110-root-maintenance-bootstrap.sh").read_bytes(),
    "candidate",
)
old_bootstrap = git_show("2186478^:tools/cfip-reserve-sidecar-bootstrap.sh")
payloads = re.findall(
    rb"""printf '%s' '([A-Za-z0-9+/=]+)' \| base64 -d >"\$test_dir/read-cfip-reserve-export" """.rstrip(),
    old_bootstrap,
)
if len(payloads) != 1:
    raise SystemExit(f"expected one historical reader payload, found {len(payloads)}")
old_reader = base64.b64decode(payloads[0], validate=True)
if hashlib.sha256(old_wrapper).hexdigest() != "650d5a5f1a8ab5ff11db5a085a692ab136d0bd0f27bc9a8deadcdb9c9c6f0fc8":
    raise SystemExit("historical wrapper bytes do not match the recognized upgrade digest")
if hashlib.sha256(old_reader).hexdigest() != "373ccbca200c675f03ab10f29331f4bd05587bd9a25a08dba5853c8185a130e8":
    raise SystemExit("historical reader bytes do not match the previous digest")

manifest_path = root / "sidecar/approved-reader-release.txt"
manifest = manifest_path.read_text(encoding="utf-8").splitlines()
if len(manifest) != 3 or manifest[0] != old_release:
    raise SystemExit("reader manifest must pin the expected three-line release")
candidate = (root / "sidecar/read-cfip-reserve-export.sh").read_bytes()
released_candidate = git_show(f"{manifest[0]}:sidecar/read-cfip-reserve-export.sh")
if hashlib.sha256(candidate).hexdigest() != manifest[1].split("  ", 1)[0]:
    raise SystemExit("working candidate reader bytes do not match the manifest digest")
if candidate != released_candidate:
    raise SystemExit("working candidate reader differs from the pinned release bytes")
if manifest[2] != f"previous_sha256={hashlib.sha256(old_reader).hexdigest()}":
    raise SystemExit("manifest previous digest does not match the historical reader")

(fixture / "old-wrapper").write_bytes(old_wrapper)
(fixture / "current-wrapper").write_bytes(current_wrapper)
(fixture / "old-reader").write_bytes(old_reader)
(fixture / "reader-manifest").write_bytes(("\n".join(manifest) + "\n").encode("utf-8"))
release = fixture / "remote" / manifest[0] / "sidecar"
release.mkdir(parents=True)
(release / "read-cfip-reserve-export.sh").write_bytes(candidate)
remote_manifest = fixture / "remote" / "main" / "sidecar"
remote_manifest.mkdir(parents=True)
(remote_manifest / "approved-reader-release.txt").write_bytes(
    ("\n".join(manifest) + "\n").encode("utf-8")
)
PY

# The fixture contains only repository blobs. CI creates it as a non-root user,
# and the isolated container deliberately has no DAC_OVERRIDE capability.
chmod -R a+rX "$tmp"
docker_args=(
  run --rm --network none --hostname ollama-server
  --cap-drop ALL --cap-add CHOWN --cap-add SETUID --cap-add SETGID
  --security-opt no-new-privileges
)
if [[ $(uname -s) == MINGW* || $(uname -s) == MSYS* ]]; then
  root_mount=$(cygpath -w "$ROOT")
  fixture_mount=$(cygpath -w "$tmp")
  MSYS_NO_PATHCONV=1 docker "${docker_args[@]}" \
    --mount "type=bind,src=$root_mount,dst=/workspace,readonly" \
    --mount "type=bind,src=$fixture_mount,dst=/fixture,readonly" \
    debian:bookworm-slim bash /workspace/tests/test-cfip-110-reader-upgrade-linux.sh fixture
else
  docker "${docker_args[@]}" \
    --mount "type=bind,src=$ROOT,dst=/workspace,readonly" \
    --mount "type=bind,src=$tmp,dst=/fixture,readonly" \
    debian:bookworm-slim bash /workspace/tests/test-cfip-110-reader-upgrade-linux.sh fixture
fi
