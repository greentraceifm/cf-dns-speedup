#!/bin/bash
set -Eeuo pipefail
umask 077

# This public key is intentionally the only key added by this bootstrap.
# The matching private key remains on .140 and is never stored in this repo.
MAINT_PUBLIC_KEY='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIChhJBM808BA7y8dkHqJD6Mz7BOX/swLZrfrUhgPnzjS cfip-110-root-maint-20261207'
AUTH_FILE=/home/ollama/.ssh/authorized_keys
WRAPPER=/usr/local/sbin/cfip-root-maintenance-v1
SUDOERS=/etc/sudoers.d/cfip-root-maintenance-v1
BACKUP_PARENT=/var/backups/cfip-root-maintenance
bootstrap_backup=""
bootstrap_had_auth=0
bootstrap_had_sudoers=0
bootstrap_had_wrapper=0

die() {
  printf 'CFIP_ROOT_CHANNEL_BLOCKED=%s\n' "$1" >&2
  exit "${2:-1}"
}

restore_bootstrap_file() {
  local target=$1
  local saved=$2
  local existed=$3
  local temp="${target}.rollback.$$"
  if [ "$existed" = 1 ]; then
    cp -p -- "$saved" "$temp"
    mv -f -- "$temp" "$target"
  else
    rm -f -- "$target"
  fi
}

bootstrap_rollback() {
  local rc=$?
  trap - EXIT
  if [ "$rc" -ne 0 ] && [ -n "$bootstrap_backup" ]; then
    restore_bootstrap_file "$AUTH_FILE" "$bootstrap_backup/authorized_keys" "$bootstrap_had_auth" ||
      true
    restore_bootstrap_file "$WRAPPER" "$bootstrap_backup/wrapper" "$bootstrap_had_wrapper" ||
      true
    restore_bootstrap_file "$SUDOERS" "$bootstrap_backup/sudoers" "$bootstrap_had_sudoers" ||
      true
    printf 'CFIP_ROOT_CHANNEL_BOOTSTRAP_ROLLBACK=%s\n' "$bootstrap_backup" >&2
  fi
  exit "$rc"
}

wrapper_body() {
  cat <<'EOF'
#!/bin/bash
set -Eeuo pipefail
umask 077
test "$#" -eq 0 || exit 126
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
unset BASH_ENV ENV CDPATH

APP=/opt/cfip-sidecar
SIDECAR_SCRIPT="$APP/cfip-sidecar.sh"
RESERVE_EXPORTER="$APP/export-reserve-candidates.py"
BACKUP_PARENT=/var/backups/cfip-root-maintenance
MAX_BUNDLE_BYTES=2097152

die() {
  printf 'CFIP_ROOT_CHANNEL_ERROR=%s\n' "$1" >&2
  exit "${2:-1}"
}

check_systemd() {
  test "$(systemctl is-enabled cfip-sidecar.timer 2>/dev/null)" = enabled ||
    die timer_not_enabled
  test "$(systemctl is-active cfip-sidecar.timer 2>/dev/null)" = active ||
    die timer_not_active
  test "$(systemctl show cfip-sidecar.service -p LoadState --value 2>/dev/null)" = loaded ||
    die service_not_loaded
}

check_target() {
  local path=$1
  test -f "$path" && test ! -L "$path" || die "target_not_regular:$path"
  test "$(stat -c '%u:%g' "$path")" = 0:0 || die "target_not_root_owned:$path"
  local mode
  mode=$(stat -c '%a' "$path")
  (( (8#$mode & 022) == 0 )) || die "target_group_or_other_writable:$path"
}

status() {
  printf 'CFIP_ROOT_CHANNEL=active\n'
  printf 'CFIP_ROOT_CHANNEL_UID=%s\n' "$(id -u)"
  printf 'CFIP_ROOT_CHANNEL_WRAPPER_SHA256='
  sha256sum "$0" | awk '{print $1}'
  printf 'SIDECAR_TIMER_ENABLED='
  systemctl is-enabled cfip-sidecar.timer 2>/dev/null || true
  printf 'SIDECAR_TIMER_ACTIVE='
  systemctl is-active cfip-sidecar.timer 2>/dev/null || true
  printf 'SIDECAR_SERVICE_ACTIVE='
  systemctl is-active cfip-sidecar.service 2>/dev/null || true
  printf 'SIDECAR_SERVICE_RESULT='
  systemctl show cfip-sidecar.service -p Result --value 2>/dev/null || true
  for path in "$SIDECAR_SCRIPT" "$RESERVE_EXPORTER"; do
    check_target "$path"
    printf 'FILE_SHA256 %s=' "$path"
    sha256sum "$path" | awk '{print $1}'
  done
  printf 'CFIP_ROOT_CHANNEL_RESTARTED=0\n'
}

self_test() {
  check_target "$SIDECAR_SCRIPT"
  check_target "$RESERVE_EXPORTER"
  check_systemd
  bash -n "$SIDECAR_SCRIPT"
  python3 -c 'import ast, pathlib, sys; ast.parse(pathlib.Path(sys.argv[1]).read_text())' \
    "$RESERVE_EXPORTER"
  printf 'CFIP_ROOT_CHANNEL_SELFTEST=PASS\n'
}

parse_bundle() {
  local stage=$1
  cat >"$stage/parse-bundle.py" <<'PY'
import base64
import hashlib
import os
import re
import sys

stage = sys.argv[1]
max_bytes = int(sys.argv[2])
allowed = {
    "sidecar": "cfip-sidecar.sh",
    "reserve-exporter": "export-reserve-candidates.py",
}
name_re = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
header = sys.stdin.buffer.readline().rstrip(b"\n")
if header != b"CFIP_ROOT_MAINTENANCE_BUNDLE_V1":
    raise SystemExit("bundle_header_invalid")

seen = set()
total = 0
ended = False
for raw in sys.stdin.buffer:
    if raw == b"END\n":
        ended = True
        break
    raw = raw.rstrip(b"\n")
    parts = raw.split(b"\t", 3)
    if len(parts) != 4 or parts[0] != b"file":
        raise SystemExit("bundle_record_invalid")
    try:
        name = parts[1].decode("ascii")
        expected = parts[2].decode("ascii")
    except UnicodeDecodeError:
        raise SystemExit("bundle_record_non_ascii")
    if name not in allowed or not name_re.fullmatch(name):
        raise SystemExit("bundle_name_not_allowed")
    if name in seen:
        raise SystemExit("bundle_duplicate_name")
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise SystemExit("bundle_hash_invalid")
    try:
        data = base64.b64decode(parts[3], validate=True)
    except Exception as exc:
        raise SystemExit("bundle_base64_invalid") from exc
    if not data or len(data) > 524288:
        raise SystemExit("bundle_file_size_invalid")
    total += len(data)
    if total > max_bytes:
        raise SystemExit("bundle_size_limit")
    if hashlib.sha256(data).hexdigest() != expected:
        raise SystemExit("bundle_hash_mismatch")
    path = os.path.join(stage, allowed[name])
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    seen.add(name)

if not ended:
    raise SystemExit("bundle_end_missing")
if not seen:
    raise SystemExit("bundle_empty")
PY
  /usr/bin/python3 "$stage/parse-bundle.py" "$stage" "$MAX_BUNDLE_BYTES"
  rm -f -- "$stage/parse-bundle.py"
}

restore_one() {
  local target=$1
  local saved=$2
  local marker=$3
  if [ "$marker" = present ]; then
    local temp="${target}.rollback.$$"
    cp -p -- "$saved" "$temp"
    mv -f -- "$temp" "$target"
  else
    rm -f -- "$target"
  fi
}

deploy_sidecar() {
  check_systemd
  check_target "$SIDECAR_SCRIPT"
  check_target "$RESERVE_EXPORTER"

  local stage backup rc=0
  stage=$(mktemp -d /tmp/cfip-root-maintenance-stage-XXXXXXXX)
  backup=$(mktemp -d "$BACKUP_PARENT/deploy-XXXXXXXX")
  chmod 700 "$stage" "$backup"

  if parse_bundle "$stage"; then
    :
  else
    rc=$?
    rm -rf -- "$stage" "$backup"
    die "bundle_parse_failed:$rc" "$rc"
  fi

  local sidecar_present=0 exporter_present=0
  if [ -e "$stage/cfip-sidecar.sh" ]; then
    sidecar_present=1
    bash -n "$stage/cfip-sidecar.sh" || die sidecar_syntax_invalid
    cp -p -- "$SIDECAR_SCRIPT" "$backup/cfip-sidecar.sh"
    install -o root -g root -m 0755 "$stage/cfip-sidecar.sh" "$SIDECAR_SCRIPT.new"
  fi
  if [ -e "$stage/export-reserve-candidates.py" ]; then
    exporter_present=1
    python3 -c 'import ast, pathlib, sys; ast.parse(pathlib.Path(sys.argv[1]).read_text())' \
      "$stage/export-reserve-candidates.py" || die exporter_syntax_invalid
    cp -p -- "$RESERVE_EXPORTER" "$backup/export-reserve-candidates.py"
    install -o root -g root -m 0755 "$stage/export-reserve-candidates.py" \
      "$RESERVE_EXPORTER.new"
  fi

  test "$sidecar_present" -eq 1 || test "$exporter_present" -eq 1 ||
    die bundle_has_no_deployable_file

  trap 'rc=$?; trap - EXIT; if [ "$rc" -ne 0 ]; then
    [ -e "$backup/cfip-sidecar.sh" ] && restore_one "$SIDECAR_SCRIPT" "$backup/cfip-sidecar.sh" present || true
    [ -e "$backup/export-reserve-candidates.py" ] && restore_one "$RESERVE_EXPORTER" "$backup/export-reserve-candidates.py" present || true
    rm -f -- "$SIDECAR_SCRIPT.new" "$RESERVE_EXPORTER.new"
    printf "CFIP_ROOT_CHANNEL_ROLLBACK=%s\n" "$backup" >&2
  fi
  rm -rf -- "$stage"
  exit "$rc"' EXIT

  [ "$sidecar_present" -eq 0 ] || mv -f -- "$SIDECAR_SCRIPT.new" "$SIDECAR_SCRIPT"
  [ "$exporter_present" -eq 0 ] || mv -f -- "$RESERVE_EXPORTER.new" "$RESERVE_EXPORTER"

  bash -n "$SIDECAR_SCRIPT"
  python3 -c 'import ast, pathlib, sys; ast.parse(pathlib.Path(sys.argv[1]).read_text())' \
    "$RESERVE_EXPORTER"
  check_target "$SIDECAR_SCRIPT"
  check_target "$RESERVE_EXPORTER"
  check_systemd

  trap - EXIT
  rm -rf -- "$stage"
  printf 'CFIP_ROOT_CHANNEL_DEPLOY=PASS\n'
  printf 'CFIP_ROOT_CHANNEL_BACKUP=%s\n' "$backup"
  printf 'CFIP_ROOT_CHANNEL_RESTARTED=0\n'
}

case "${SSH_ORIGINAL_COMMAND:-}" in
  "cfip-root-maintenance-v1 status") status ;;
  "cfip-root-maintenance-v1 self-test") self_test ;;
  "cfip-root-maintenance-v1 deploy-sidecar") deploy_sidecar ;;
  *) die unsupported_command 126 ;;
esac
EOF
}

write_authorized_key() {
  local path=$1
  local key_line=$2
  /usr/bin/python3 - "$path" "$key_line" <<'PY'
import os
import pathlib
import stat
import sys
import tempfile

path = pathlib.Path(sys.argv[1])
key_line = sys.argv[2].encode("ascii")
if path.is_symlink() or not path.is_file():
    raise SystemExit("authorized_keys_missing_or_symlink")
original = path.stat()
data = path.read_bytes()
lines = data.splitlines(keepends=True)
try:
    blob = key_line.split(b" ssh-ed25519 ", 1)[1].split()[0]
except IndexError as exc:
    raise SystemExit("maintenance_key_line_invalid") from exc
same_blob = [line for line in lines if blob in line.split()]
if same_blob:
    if any(line.rstrip(b"\r\n") == key_line for line in same_blob):
        print("CFIP_ROOT_CHANNEL_KEY=already_present")
        raise SystemExit(0)
    raise SystemExit("maintenance_key_exists_with_different_options")
new_data = data
if new_data and not new_data.endswith(b"\n"):
    new_data += b"\n"
new_data += key_line + b"\n"
fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.cfip-root-", dir=str(path.parent))
temp = pathlib.Path(temp_name)
try:
    os.fchown(fd, original.st_uid, original.st_gid)
    os.fchmod(fd, stat.S_IMODE(original.st_mode))
    with os.fdopen(fd, "wb", closefd=True) as handle:
        handle.write(new_data)
        handle.flush()
        os.fsync(handle.fileno())
    fd = -1
    os.replace(temp, path)
    directory_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
    after = path.stat()
    if after.st_uid != original.st_uid or after.st_gid != original.st_gid:
        raise SystemExit("authorized_keys_owner_changed")
    if stat.S_IMODE(after.st_mode) != stat.S_IMODE(original.st_mode):
        raise SystemExit("authorized_keys_mode_changed")
    print("CFIP_ROOT_CHANNEL_KEY=installed")
finally:
    if fd >= 0:
        os.close(fd)
    try:
        temp.unlink()
    except FileNotFoundError:
        pass
PY
}

self_test() {
  command -v bash >/dev/null 2>&1
  tmp=$(mktemp)
  wrapper_body >"$tmp"
  bash -n "$tmp"
  rm -f -- "$tmp"
  printf 'CFIP_ROOT_CHANNEL_BOOTSTRAP_SELFTEST=PASS\n'
}

install_channel() {
  test "$(id -u)" = 0 || die root_required
  id ollama >/dev/null 2>&1 || die ollama_user_missing
  test -d /home/ollama/.ssh || die ollama_ssh_dir_missing
  test -f "$AUTH_FILE" && test ! -L "$AUTH_FILE" || die authorized_keys_missing_or_symlink
  test -d /usr/local/sbin && test ! -L /usr/local/sbin || die sbin_invalid
  test -d /etc/sudoers.d && test ! -L /etc/sudoers.d || die sudoers_dir_invalid
  mkdir -p "$BACKUP_PARENT"
  chmod 700 "$BACKUP_PARENT"
  backup=$(mktemp -d "$BACKUP_PARENT/bootstrap-XXXXXXXX")
  chmod 700 "$backup"
  cp -p -- "$AUTH_FILE" "$backup/authorized_keys"
  bootstrap_backup=$backup
  bootstrap_had_auth=1
  if [ -e "$SUDOERS" ]; then
    cp -p -- "$SUDOERS" "$backup/sudoers"
    bootstrap_had_sudoers=1
  fi
  if [ -e "$WRAPPER" ]; then
    cp -p -- "$WRAPPER" "$backup/wrapper"
    bootstrap_had_wrapper=1
  fi
  trap bootstrap_rollback EXIT

  tmp_wrapper=$(mktemp)
  wrapper_body >"$tmp_wrapper"
  install -o root -g root -m 0755 "$tmp_wrapper" "$WRAPPER"
  rm -f -- "$tmp_wrapper"

  tmp_sudoers=$(mktemp)
  cat >"$tmp_sudoers" <<EOF
Defaults!/usr/local/sbin/cfip-root-maintenance-v1 env_keep += "SSH_ORIGINAL_COMMAND"
Defaults!/usr/local/sbin/cfip-root-maintenance-v1 !use_pty
ollama ALL=(root) NOPASSWD: /usr/local/sbin/cfip-root-maintenance-v1
EOF
  chmod 440 "$tmp_sudoers"
  chown root:root "$tmp_sudoers"
  visudo -cf "$tmp_sudoers" >/dev/null
  install -o root -g root -m 0440 "$tmp_sudoers" "$SUDOERS"
  rm -f -- "$tmp_sudoers"
  visudo -c >/dev/null

  key_line="from=\"192.168.1.140\",no-agent-forwarding,no-port-forwarding,no-X11-forwarding,no-pty,command=\"/usr/bin/sudo -n /usr/local/sbin/cfip-root-maintenance-v1\" $MAINT_PUBLIC_KEY"
  key_result=$(write_authorized_key "$AUTH_FILE" "$key_line")
  printf '%s\n' "$key_result"
  ssh-keygen -lf <(printf '%s\n' "$MAINT_PUBLIC_KEY") >/dev/null
  printf 'CFIP_ROOT_CHANNEL_INSTALL=PASS\n'
  printf 'CFIP_ROOT_CHANNEL_BACKUP=%s\n' "$backup"
  printf 'CFIP_ROOT_CHANNEL_RESTARTED=0\n'
  trap - EXIT
}

case "${1:-}" in
  --self-test) self_test ;;
  install) install_channel ;;
  *)
    printf 'Usage: %s --self-test | install\n' "$0" >&2
    exit 64
    ;;
esac
