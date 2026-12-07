#!/bin/bash
set -Eeuo pipefail
umask 077
trap 'printf "CFIP_ROOT_CHANNEL_FAILED_LINE=%s RC=%s\n" "$LINENO" "$?" >&2' ERR
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH

MAINT_PUBLIC_KEY='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIChhJBM808BA7y8dkHqJD6Mz7BOX/swLZrfrUhgPnzjS cfip-110-root-maint-20261207'
AUTH=/home/ollama/.ssh/authorized_keys
WRAPPER=/usr/local/sbin/cfip-root-maintenance-v1
SUDOERS=/etc/sudoers.d/cfip-root-maintenance-v1
BACKUPS=/var/backups/cfip-root-maintenance

wrapper_body() {
  cat <<'WRAPPER_BODY'
#!/bin/bash
set -Eeuo pipefail
umask 077
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
test "$#" -eq 0 || exit 126
APP=/opt/cfip-sidecar
RUN=/run/cfip-sidecar
BACKUPS=/var/backups/cfip-root-maintenance
REPO=https://raw.githubusercontent.com/greentraceifm/cf-dns-speedup
files=(cfip-sidecar.sh export-reserve-candidates.py)

die() { printf 'CFIP_ROOT_CHANNEL_ERROR=%s\n' "$1" >&2; exit 1; }
protected() {
  local mode
  [[ ! -L $1 && $(stat -c %u:%g -- "$1") == 0:0 ]] || die unsafe_owner_or_link
  mode=$(stat -c %a -- "$1")
  (( (8#$mode & 022) == 0 )) || die unsafe_permissions
}
check_files() {
  local file
  protected "$APP"
  for file in "${files[@]}"; do
    [[ -f $APP/$file && -x $APP/$file ]] || die missing_executable
    protected "$APP/$file"
  done
}
check_systemd() {
  [[ $(systemctl is-enabled cfip-sidecar.timer) == enabled ]] || die timer_not_enabled
  [[ $(systemctl is-active cfip-sidecar.timer) == active ]] || die timer_not_active
  [[ $(systemctl show -p LoadState --value cfip-sidecar.service) == loaded ]] || die service_not_loaded
}
syntax() {
  bash -n "$1/cfip-sidecar.sh"
  python3 -I -c 'import ast,pathlib,sys; ast.parse(pathlib.Path(sys.argv[1]).read_bytes())' "$1/export-reserve-candidates.py"
}
fetch() {
  curl -q --fail --silent --show-error --proto '=https' --connect-timeout 5 --max-time 25 \
    --max-filesize "$3" --output "$2" "$REPO/$1"
  [[ -s $2 && $(stat -c %s "$2") -le $3 ]] || die invalid_download_size
}
deploy() (
  check_files
  check_systemd
  protected "$BACKUPS"
  stage=$(mktemp -d "$APP/.maintenance-XXXXXXXX")
  backup=''
  replacing=0
  cleanup() {
    rc=$?; trap - EXIT HUP INT TERM
    if (( replacing )); then
      for file in "${files[@]}"; do
        if ! cp -p -- "$backup/$file" "$stage/restore" || ! mv -T -- "$stage/restore" "$APP/$file"; then
          printf 'CFIP_ROOT_CHANNEL_ROLLBACK_FAILED=%s\n' "$backup" >&2; exit 1
        fi
      done
      printf 'CFIP_ROOT_CHANNEL_ROLLBACK=%s\n' "$backup" >&2
    fi
    rm -rf -- "$stage"; exit "$rc"
  }
  trap cleanup EXIT
  trap 'exit 1' HUP INT TERM
  fetch main/sidecar/approved-release.txt "$stage/manifest" 350
  mapfile -t manifest <"$stage/manifest"
  [[ ${#manifest[@]} == 3 && ${manifest[0]} =~ ^[0-9a-f]{40}$ ]] || die invalid_release
  release=${manifest[0]}
  for index in 0 1; do
    file=${files[index]}; line=${manifest[index+1]}; hash=${line%% *}
    [[ $hash =~ ^[0-9a-f]{64}$ && $line == "$hash  $file" ]] || die invalid_release_manifest
    fetch "$release/sidecar/$file" "$stage/$file" 524288
    [[ $(sha256sum "$stage/$file" | cut -d' ' -f1) == "$hash" ]] || die release_digest_mismatch
    chmod 0755 "$stage/$file"
  done
  syntax "$stage"
  # Use the same inode as the observation job. Refuse unknown local overrides.
  [[ -r /etc/cfip-sidecar/sidecar.env ]] || die missing_sidecar_config
  if grep -Eq '^[[:space:]]*(export[[:space:]]+)?SIDECAR_RUN_DIR=' /etc/cfip-sidecar/sidecar.env; then
    grep -Eq '^SIDECAR_RUN_DIR=/run/cfip-sidecar$' /etc/cfip-sidecar/sidecar.env || die unsupported_run_dir
    [[ $(grep -Ec '^[[:space:]]*(export[[:space:]]+)?SIDECAR_RUN_DIR=' /etc/cfip-sidecar/sidecar.env) == 1 ]] || die ambiguous_run_dir
  fi
  protected "$RUN"; [[ ! -L $RUN/sidecar.lock ]] || die unsafe_lock
  exec 9>>"$RUN/sidecar.lock"; flock -n 9 || die sidecar_busy
  [[ $(systemctl show -p ActiveState --value cfip-sidecar.service) == inactive ]] || die service_busy
  printf 'CFIP_ROOT_CHANNEL_RELEASE=%s\n' "$release"
  if cmp -s "$stage/${files[0]}" "$APP/${files[0]}" && cmp -s "$stage/${files[1]}" "$APP/${files[1]}"; then
    printf 'CFIP_ROOT_CHANNEL_DEPLOY=already_current\n'; exit 0
  fi
  backup=$(mktemp -d "$BACKUPS/deploy-XXXXXXXX")
  for file in "${files[@]}"; do cp -p -- "$APP/$file" "$backup/$file"; done
  replacing=1
  for file in "${files[@]}"; do mv -T -- "$stage/$file" "$APP/$file"; done
  check_files; syntax "$APP"; check_systemd
  replacing=0
  printf 'CFIP_ROOT_CHANNEL_DEPLOY=PASS\nCFIP_ROOT_CHANNEL_BACKUP=%s\nCFIP_ROOT_CHANNEL_RESTARTED=0\n' "$backup"
)
case ${SSH_ORIGINAL_COMMAND:-} in
  'cfip-root-maintenance-v1 status')
    check_files; printf 'CFIP_ROOT_CHANNEL=active\nCFIP_ROOT_CHANNEL_UID=%s\n' "$(id -u)"
    sha256sum "$0" "$APP/${files[0]}" "$APP/${files[1]}"
    systemctl show -p ActiveState -p Result -p ExecMainStatus cfip-sidecar.service
    systemctl show -p ActiveState -p UnitFileState cfip-sidecar.timer ;;
  'cfip-root-maintenance-v1 self-test')
    check_files; check_systemd; syntax "$APP"; printf 'CFIP_ROOT_CHANNEL_SELFTEST=PASS\n' ;;
  'cfip-root-maintenance-v1 deploy-sidecar') deploy </dev/null ;;
  *) die unsupported_command ;;
esac
WRAPPER_BODY
}

install_channel() (
  [[ $(id -u) == 0 ]] || { echo CFIP_ROOT_CHANNEL_BLOCKED=root_required >&2; exit 1; }
  for cmd in runuser visudo ssh-keygen curl flock python3 systemctl; do command -v "$cmd" >/dev/null; done
  install -d -o root -g root -m 0700 "$BACKUPS"
  backup=$(mktemp -d "$BACKUPS/bootstrap-XXXXXXXX")
  wrapper_body >"$backup/new-wrapper"; bash -n "$backup/new-wrapper"
  command_line="from=\"192.168.1.140\",restrict,command=\"/usr/bin/sudo -n $WRAPPER\" $MAINT_PUBLIC_KEY"
  # Read and change the user's SSH file as that user, never with root filesystem privileges.
  runuser -u ollama -- cat "$AUTH" >"$backup/authorized_keys"
  printf '%s\n' "Defaults!$WRAPPER env_keep += \"SSH_ORIGINAL_COMMAND\"" "Defaults!$WRAPPER !use_pty" \
    "ollama ALL=(root) NOPASSWD: $WRAPPER \"\"" >"$backup/new-sudoers"
  visudo -cf "$backup/new-sudoers" >/dev/null
  for path in "$WRAPPER" "$SUDOERS"; do
    [[ ! -L $path ]] || exit 1
    [[ ! -e $path ]] || cp -p -- "$path" "$backup/$(basename "$(dirname "$path")")-old"
  done
  rollback() {
    rc=$?; trap - EXIT HUP INT TERM
    if (( rc )); then
      for path in "$WRAPPER" "$SUDOERS"; do
        old="$backup/$(basename "$(dirname "$path")")-old"
        if [[ -f $old ]]; then cp -p -- "$old" "$path"; else rm -f -- "$path"; fi
      done
      printf 'CFIP_ROOT_CHANNEL_BOOTSTRAP_ROLLBACK=%s\n' "$backup" >&2
    fi
    exit "$rc"
  }
  trap rollback EXIT; trap 'exit 1' HUP INT TERM
  install -o root -g root -m 0755 "$backup/new-wrapper" "$WRAPPER"
  install -o root -g root -m 0440 "$backup/new-sudoers" "$SUDOERS"; visudo -c >/dev/null
  for op in status self-test; do
    runuser -u ollama -- env SSH_ORIGINAL_COMMAND="cfip-root-maintenance-v1 $op" \
      /usr/bin/sudo -n "$WRAPPER" >/dev/null
  done
  # Last mutation is atomic. On a refusal the original SSH file stays in place.
  runuser -u ollama -- python3 -I - "$AUTH" "$command_line" <<'PY'
import os, pathlib, stat, sys, tempfile
path = pathlib.Path(sys.argv[1]); key = sys.argv[2].encode('ascii')
if path.is_symlink() or not path.is_file() or path.stat().st_uid != os.getuid():
    sys.exit('authorized_keys_unsafe')
with path.open('rb') as handle:
    data = handle.read(); original = os.fstat(handle.fileno())
blob = key.split()[-2]
matches = [line for line in data.splitlines() if blob in line.split()]
if matches == [key]:
    print('CFIP_ROOT_CHANNEL_KEY=already_present'); sys.exit(0)
if matches:
    sys.exit('maintenance_key_has_conflicting_options')
fd, tmp = tempfile.mkstemp(dir=path.parent)
try:
    with os.fdopen(fd, 'wb') as handle:
        os.fchmod(handle.fileno(), stat.S_IMODE(original.st_mode) & 0o600)
        handle.write(data + (b'\n' if data and not data.endswith(b'\n') else b'') + key + b'\n')
        handle.flush(); os.fsync(handle.fileno())
    if path.is_symlink() or not os.path.samestat(path.stat(), original) or path.read_bytes() != data:
        sys.exit('authorized_keys_changed')
    os.replace(tmp, path)
finally:
    pathlib.Path(tmp).unlink(missing_ok=True)
print('CFIP_ROOT_CHANNEL_KEY=installed')
PY
  trap - EXIT HUP INT TERM
  printf 'CFIP_ROOT_CHANNEL_INSTALL=PASS\nCFIP_ROOT_CHANNEL_BACKUP=%s\nCFIP_ROOT_CHANNEL_RESTARTED=0\n' "$backup"
)
case ${1:-} in
  --self-test) wrapper_body | bash -n; printf 'CFIP_ROOT_CHANNEL_BOOTSTRAP_SELFTEST=PASS\n' ;;
  install) install_channel ;;
  *) exit 64 ;;
esac
