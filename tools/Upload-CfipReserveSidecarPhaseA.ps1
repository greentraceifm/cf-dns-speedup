param(
    [switch]$SelfTest,
    [switch]$BuildOnly
)

$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

$root = Split-Path -Parent $PSScriptRoot
$sidecarScript = Join-Path $root 'sidecar\cfip-sidecar.sh'
$reserveExporter = Join-Path $root 'sidecar\export-reserve-candidates.py'
$authMigrator = Join-Path $PSScriptRoot 'cfip-authorized-keys-migrate.py'
$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMdd-HHmmss')
$remoteName = "cfip-reserve-sidecar-bootstrap-$stamp.sh"

if ($SelfTest -and $BuildOnly) {
    throw 'Use either -SelfTest or -BuildOnly, not both.'
}
if (-not ($SelfTest -or $BuildOnly)) {
    throw 'No approved .110 delivery entry exists. Use -BuildOnly to create the verified root installer; do not use the read-only ollama-server SSH identity for file upload.'
}

$gitBashCandidates = @(
    (Join-Path $env:ProgramFiles 'Git\bin\bash.exe'),
    (Join-Path ${env:ProgramFiles(x86)} 'Git\bin\bash.exe')
)
$gitCommand = Get-Command git.exe -ErrorAction SilentlyContinue
if ($gitCommand) {
    $gitRoot = Split-Path -Parent (Split-Path -Parent $gitCommand.Source)
    $gitBashCandidates += Join-Path $gitRoot 'bin\bash.exe'
}
$bash = $gitBashCandidates |
    Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } |
    Select-Object -First 1
if (-not $bash) {
    throw 'Git for Windows Bash was not found; refusing the Windows WSL bash.exe shim.'
}

$requiredPaths = @($sidecarScript, $reserveExporter, $authMigrator)
foreach ($path in $requiredPaths) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required file is missing: $path"
    }
}

function Get-Sha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

$reserveSha = Get-Sha256 $reserveExporter
$sidecarSha = Get-Sha256 $sidecarScript
$sidecarB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($sidecarScript))
$reserveB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($reserveExporter))
$authMigratorB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($authMigrator))

$reserveReader = @'
#!/bin/sh
set -eu

file=/var/lib/cfip-sidecar-export/reserve-candidates.latest.tsv
header="$(printf '%b' 'schema_version\texported_epoch\tobserved_at\tcandidate_ip\tdirect_MBps\tround1_MBps\tround2_MBps\tmin_MBps\tavg_MBps\thttp1\thttp2\tbytes1\tbytes2\tstatus\treserve_tier')"

test -f "$file"
test ! -L "$file"
bytes=$(wc -c <"$file" | tr -d ' ')
test "$bytes" -gt 0
test "$bytes" -le 131072
test "$(head -n 1 "$file")" = "$header"

awk -F '\t' '
  NR == 1 { next }
  {
    if (NR > 13 || NF != 15 || $1 != "cfip-sidecar-reserve-v1" ||
        $2 !~ /^[0-9]+$/ || $4 !~ /^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$/ ||
        $5 !~ /^[0-9]+([.][0-9]+)?$/ || $6 !~ /^[0-9]+([.][0-9]+)?$/ ||
        $7 !~ /^[0-9]+([.][0-9]+)?$/ || $8 !~ /^[0-9]+([.][0-9]+)?$/ ||
        $9 !~ /^[0-9]+([.][0-9]+)?$/ || $10 !~ /^(000|[1-5][0-9][0-9])$/ ||
        $11 !~ /^(000|[1-5][0-9][0-9])$/ || $12 !~ /^[0-9]+$/ ||
        $13 !~ /^[0-9]+$/ || ($14 != "observation" && $14 != "failed") ||
        ($15 != "emergency_observation" && $15 != "failed_observation") ||
        ($14 == "observation" && $15 != "emergency_observation") ||
        ($14 == "failed" && $15 != "failed_observation")) {
      bad = 1
      exit
    }
    rows++
  }
  END { exit(bad ? 1 : (rows > 0 ? 0 : 1)) }
' "$file"

cat "$file"
'@

$formalReader = @'
#!/bin/sh
set -eu

file=/var/lib/cfip-sidecar-export/candidates.latest.tsv
test -f "$file"
test ! -L "$file"
bytes=$(wc -c <"$file" | tr -d ' ')
test "$bytes" -gt 0
test "$bytes" -le 65536
exec /bin/cat -- "$file"
'@

$dispatcherTemplate = @'
#!/bin/sh
# CFIP_RESERVE_DISPATCH_V1
set -eu

formal=/usr/local/libexec/cfip-sidecar/read-cfip-export-formal
case "${SSH_ORIGINAL_COMMAND:-}" in
  ''|read-cfip-export) SSH_ORIGINAL_COMMAND=read-cfip-export exec "$formal" ;;
  read-cfip-reserve-export) exec /usr/local/libexec/cfip-sidecar/read-cfip-reserve-export ;;
  *)
    printf '%s\n' 'restricted command rejected' >&2
    exit 126
    ;;
esac
'@

$reserveReaderB64 = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes($reserveReader))
$formalReaderB64 = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes($formalReader))
$dispatcherB64 = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes($dispatcherTemplate))

$remote = @'
#!/bin/bash
set -Eeuo pipefail
umask 077
PYTHON_BIN="${PYTHON_BIN:-python3}"

APP=/opt/cfip-sidecar
SIDECAR_SCRIPT="$APP/cfip-sidecar.sh"
CONFIG=/etc/cfip-sidecar/sidecar.env
EXPORT_DIR=/var/lib/cfip-sidecar-export
RESERVE_EXPORT="$EXPORT_DIR/reserve-candidates.latest.tsv"
LIBEXEC=/usr/local/libexec/cfip-sidecar
RESERVE_EXPORTER="$APP/export-reserve-candidates.py"
RESERVE_READER="$LIBEXEC/read-cfip-reserve-export"
FORMAL_READER="$LIBEXEC/read-cfip-export-formal"
RESERVE_EXPORTER_SHA='__RESERVE_EXPORTER_SHA__'
SIDECAR_SCRIPT_SHA='__SIDECAR_SCRIPT_SHA__'

stage=""
backup=""
installed=0
had_exporter=0
had_sidecar=0
had_reader=0
had_formal=0
had_formal_reader=0
had_config=0
had_auth=0
created_libexec=0
created_libexec_parent=0
auth_file=""
auth_sha256=""
formal_path=/usr/local/sbin/read-cfip-export
install_phase="startup"

trap 'printf "CFIP_RESERVE_INSTALL_ERROR=phase=%s;line=%s;rc=%s\n" "$install_phase" "$LINENO" "$?" >&2' ERR

blocked() {
  printf 'CFIP_RESERVE_INSTALL_BLOCKED=%s\n' "$1" >&2
  exit "${2:-1}"
}

check_reader_dir() {
  local path=$1 label=$2 mode
  test -d "$path" && test ! -L "$path" || blocked "${label}_not_directory"
  test "$(stat -c '%u' "$path")" = 0 || blocked "${label}_not_root_owned"
  mode=$(stat -c '%a' "$path")
  (( (8#$mode & 022) == 0 )) || blocked "${label}_writable_by_group_or_other"
  (( (8#$mode & 001) != 0 )) || blocked "${label}_not_traversable"
}

check_systemd() {
  test "$(systemctl is-enabled cfip-sidecar.timer)" = enabled || blocked timer_not_enabled
  test "$(systemctl is-active cfip-sidecar.timer)" = active || blocked timer_not_active
  test "$(systemctl show cfip-sidecar.service -p LoadState --value)" = loaded || blocked service_not_loaded
  test "$(systemctl show cfip-sidecar.service -p ActiveState --value)" = inactive || blocked service_not_inactive
}

cleanup() {
  [ -z "$stage" ] || rm -rf -- "$stage"
}

cleanup_new_files() {
  rm -f -- \
    "$SIDECAR_SCRIPT.new" \
    "$RESERVE_EXPORTER.new" \
    "$RESERVE_READER.new" \
    "$FORMAL_READER.new" \
    "$formal_path.new" \
    "$CONFIG.new"
}

restore_file() {
  target="$1"
  saved="$2"
  existed="$3"
  if [ "$existed" = 1 ]; then
    test -f "$saved"
    test ! -L "$saved"
    restore_tmp="$target.rollback.$$"
    test ! -e "$restore_tmp"
    cp -a -- "$saved" "$restore_tmp"
    mv -f -- "$restore_tmp" "$target"
  else
    rm -f -- "$target"
  fi
}

rollback() {
  rc=$?
  trap - EXIT INT TERM ERR
  rollback_failed=0
  if [ "$installed" -eq 1 ]; then
    cleanup_new_files
  fi
  if [ "$rc" -ne 0 ] && [ "$installed" -eq 1 ] && [ -n "$backup" ]; then
    if [ "$had_auth" -eq 1 ]; then
      saved_auth_path="$(cat "$backup/authorized_keys.path")"
      case "$saved_auth_path" in
        /home/ollama/.ssh/authorized_keys|/root/.ssh/authorized_keys) ;;
        *) rollback_failed=1; saved_auth_path="" ;;
      esac
      if [ -n "$saved_auth_path" ]; then
        auth_tmp="$saved_auth_path.rollback.$$"
        if test ! -e "$auth_tmp" && cp -a -- "$backup/authorized_keys" "$auth_tmp"; then
          if ! mv -f -- "$auth_tmp" "$saved_auth_path"; then
            rollback_failed=1
            rm -f -- "$auth_tmp"
          fi
        else
          rollback_failed=1
          rm -f -- "$auth_tmp"
        fi
      fi
    fi
    restore_file "$SIDECAR_SCRIPT" "$backup/cfip-sidecar.sh" "$had_sidecar" || rollback_failed=1
    restore_file "$RESERVE_EXPORTER" "$backup/export-reserve-candidates.py" "$had_exporter" || rollback_failed=1
    restore_file "$RESERVE_READER" "$backup/read-cfip-reserve-export" "$had_reader" || rollback_failed=1
    restore_file "$formal_path" "$backup/read-cfip-export" "$had_formal" || rollback_failed=1
    restore_file "$FORMAL_READER" "$backup/read-cfip-export-formal" "$had_formal_reader" || rollback_failed=1
    if [ "$had_config" -eq 1 ]; then
      restore_file "$CONFIG" "$backup/sidecar.env" 1 || rollback_failed=1
    else
      restore_file "$CONFIG" "$backup/sidecar.env" 0 || rollback_failed=1
    fi
    if [ "$created_libexec" -eq 1 ]; then
      rmdir "$LIBEXEC" || rollback_failed=1
    fi
    if [ "$created_libexec_parent" -eq 1 ]; then
      rmdir /usr/local/libexec || rollback_failed=1
    fi
    if [ "$rollback_failed" -eq 0 ]; then
      printf 'CFIP_RESERVE_INSTALL_ROLLBACK=PASS:%s\n' "$backup" >&2
    else
      printf 'CFIP_RESERVE_INSTALL_ROLLBACK=FAILED:%s\n' "$backup" >&2
    fi
  fi
  if [ "$rc" -ne 0 ] && [ -n "$backup" ]; then
    printf 'CFIP_RESERVE_INSTALL_BACKUP_RETAINED=%s\n' "$backup" >&2
  fi
  cleanup
  [ "$rollback_failed" = 0 ] 2>/dev/null || exit 90
  exit "$rc"
}
trap rollback EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [ "${1:-}" = "--self-test" ]; then
  install_phase="self_test"
  test_dir="$(mktemp -d)"
  trap 'rm -rf -- "$test_dir"' EXIT INT TERM
  printf '%s' '__RESERVE_EXPORTER_B64__' | base64 -d >"$test_dir/export-reserve-candidates.py"
  printf '%s' '__SIDECAR_SCRIPT_B64__' | base64 -d >"$test_dir/cfip-sidecar.sh"
  printf '%s' '__RESERVE_READER_B64__' | base64 -d >"$test_dir/read-cfip-reserve-export"
  printf '%s' '__FORMAL_READER_B64__' | base64 -d >"$test_dir/read-cfip-export-formal"
  printf '%s' '__DISPATCHER_B64__' | base64 -d >"$test_dir/read-cfip-export"
  printf '%s' '__AUTH_MIGRATOR_B64__' | base64 -d >"$test_dir/cfip-authorized-keys-migrate.py"
  test "$(sha256sum "$test_dir/export-reserve-candidates.py" | awk '{print $1}')" = "$RESERVE_EXPORTER_SHA"
  test "$(sha256sum "$test_dir/cfip-sidecar.sh" | awk '{print $1}')" = "$SIDECAR_SCRIPT_SHA"
  bash -n "$test_dir/cfip-sidecar.sh"
  sh -n "$test_dir/read-cfip-reserve-export"
  sh -n "$test_dir/read-cfip-export-formal"
  sh -n "$test_dir/read-cfip-export"
  "$PYTHON_BIN" -c 'import ast, pathlib, sys; ast.parse(pathlib.Path(sys.argv[1]).read_text())' "$test_dir/export-reserve-candidates.py"
  "$PYTHON_BIN" -c 'import ast, pathlib, sys; ast.parse(pathlib.Path(sys.argv[1]).read_text())' "$test_dir/cfip-authorized-keys-migrate.py"
  "$PYTHON_BIN" "$test_dir/cfip-authorized-keys-migrate.py" --self-test
  rm -rf -- "$test_dir"
  trap - EXIT INT TERM
  printf 'CFIP_RESERVE_BOOTSTRAP_SELFTEST=PASS\n'
  exit 0
fi

case "${1:-}:$#" in
  --preflight:1|install:1) ;;
  *) printf 'Usage: %s --preflight | install\n' "$0" >&2; exit 64 ;;
esac

install_phase="preflight"
missing_commands=()
command -v "$PYTHON_BIN" >/dev/null 2>&1 || missing_commands+=("$PYTHON_BIN")
for required_cmd in awk base64 bash cat chmod chown cp grep head install mkdir mktemp mv rm rmdir sh sha256sum stat systemctl tr wc; do
  command -v "$required_cmd" >/dev/null 2>&1 || missing_commands+=("$required_cmd")
done
if [ "${#missing_commands[@]}" -gt 0 ]; then
  for missing_command in "${missing_commands[@]}"; do
    printf 'CFIP_RESERVE_INSTALL_BLOCKED=missing_command:%s\n' "$missing_command" >&2
  done
  exit 127
fi
test "$EUID" = 0 || blocked root_required
test -d "$APP" || blocked app_dir_missing
test -d "$EXPORT_DIR" || blocked export_dir_missing
test -f "$CONFIG" && test ! -L "$CONFIG" || blocked config_missing_or_symlink
test -x "$SIDECAR_SCRIPT" || blocked sidecar_not_executable
test -x "$APP/export-candidates.py" || blocked exporter_not_executable
test -x /usr/bin/systemctl || blocked systemctl_not_executable
check_reader_dir /usr/local local_parent
check_reader_dir /usr/local/sbin sbin_parent
if [ -e /usr/local/libexec ] || [ -L /usr/local/libexec ]; then
  check_reader_dir /usr/local/libexec libexec_parent
fi
if [ -e "$LIBEXEC" ] || [ -L "$LIBEXEC" ]; then
  check_reader_dir "$LIBEXEC" libexec
  test "$(stat -c '%g' "$LIBEXEC")" = 0 || blocked libexec_not_root_group
fi
test -d /var/backups/cfip-sidecar || blocked backup_parent_missing

install_phase="systemd_gate"
check_systemd

install_phase="target_checks"
if [ -e "$formal_path" ] || [ -L "$formal_path" ]; then
  test -f "$formal_path" && test ! -L "$formal_path" || blocked invalid_formal_reader
  grep -q 'CFIP_RESERVE_DISPATCH_V1' "$formal_path" || {
    printf '%s\n' 'CFIP_RESERVE_INSTALL_BLOCKED=unexpected_existing_formal_reader' >&2
    exit 1
  }
fi
for new_path in \
  "$SIDECAR_SCRIPT.new" \
  "$RESERVE_EXPORTER.new" \
  "$RESERVE_READER.new" \
  "$FORMAL_READER.new" \
  "$formal_path.new" \
  "$CONFIG.new"; do
  test ! -e "$new_path" && test ! -L "$new_path" || {
    printf '%s\n' "CFIP_RESERVE_INSTALL_BLOCKED=stale_temp_path:$new_path" >&2
    exit 1
  }
done
if [ "$1" = "--preflight" ]; then
  install_phase="authorized_keys_inspect"
  printf '%s' '__AUTH_MIGRATOR_B64__' | base64 -d | "$PYTHON_BIN" -B - inspect \
    /home/ollama/.ssh/authorized_keys /root/.ssh/authorized_keys >/dev/null
  printf 'CFIP_RESERVE_PREFLIGHT=PASS\n'
  exit 0
fi
install_phase="stage_setup"
stage="$(mktemp -d /tmp/cfip-reserve-sidecar-stage-XXXXXXXX)"
chmod 0700 "$stage"
backup="$(mktemp -d /var/backups/cfip-sidecar/reserve-phase-a-XXXXXXXX)"
chmod 700 "$backup"

install_phase="payload_decode"
printf '%s' '__RESERVE_EXPORTER_B64__' | base64 -d >"$stage/export-reserve-candidates.py"
printf '%s' '__RESERVE_READER_B64__' | base64 -d >"$stage/read-cfip-reserve-export"
printf '%s' '__FORMAL_READER_B64__' | base64 -d >"$stage/read-cfip-export-formal"
printf '%s' '__DISPATCHER_B64__' | base64 -d >"$stage/read-cfip-export"
printf '%s' '__AUTH_MIGRATOR_B64__' | base64 -d >"$stage/cfip-authorized-keys-migrate.py"
printf '%s' '__SIDECAR_SCRIPT_B64__' | base64 -d >"$stage/cfip-sidecar.sh"
chmod 0755 "$stage"/*
install_phase="payload_validation"
test "$(sha256sum "$stage/cfip-sidecar.sh" | awk '{print $1}')" = "$SIDECAR_SCRIPT_SHA"
test "$(sha256sum "$stage/export-reserve-candidates.py" | awk '{print $1}')" = "$RESERVE_EXPORTER_SHA"
bash -n "$stage/cfip-sidecar.sh"
sh -n "$stage/read-cfip-reserve-export"
sh -n "$stage/read-cfip-export-formal"
sh -n "$stage/read-cfip-export"
"$PYTHON_BIN" -c 'import ast, pathlib, sys; ast.parse(pathlib.Path(sys.argv[1]).read_text())' "$stage/export-reserve-candidates.py"
"$PYTHON_BIN" "$stage/cfip-authorized-keys-migrate.py" --self-test
install_phase="authorized_keys_inspect"
auth_file="$("$PYTHON_BIN" "$stage/cfip-authorized-keys-migrate.py" inspect /home/ollama/.ssh/authorized_keys /root/.ssh/authorized_keys)"
test -n "$auth_file"
case "$auth_file" in
  /home/ollama/.ssh/authorized_keys|/root/.ssh/authorized_keys) ;;
  *) printf '%s\n' 'CFIP_RESERVE_INSTALL_BLOCKED=unexpected_authorized_keys_path' >&2; exit 1 ;;
esac
install_phase="backup"
cp -a -- "$auth_file" "$backup/authorized_keys"
auth_sha256="$(sha256sum "$auth_file" | awk '{print $1}')"
printf '%s\n' "$auth_file" >"$backup/authorized_keys.path"
printf '%s\n' "$auth_sha256" >"$backup/authorized_keys.sha256"
had_auth=1

if [ -e "$RESERVE_EXPORTER" ]; then
  test -f "$RESERVE_EXPORTER" && test ! -L "$RESERVE_EXPORTER"
  had_exporter=1
  cp -p "$RESERVE_EXPORTER" "$backup/export-reserve-candidates.py"
fi
if [ -e "$SIDECAR_SCRIPT" ]; then
  test -f "$SIDECAR_SCRIPT" && test ! -L "$SIDECAR_SCRIPT"
  had_sidecar=1
  cp -p "$SIDECAR_SCRIPT" "$backup/cfip-sidecar.sh"
fi
if [ -e "$RESERVE_READER" ]; then
  test -f "$RESERVE_READER" && test ! -L "$RESERVE_READER"
  had_reader=1
  cp -p "$RESERVE_READER" "$backup/read-cfip-reserve-export"
fi
if [ -e "$FORMAL_READER" ]; then
  test -f "$FORMAL_READER" && test ! -L "$FORMAL_READER"
  had_formal_reader=1
  cp -p "$FORMAL_READER" "$backup/read-cfip-export-formal"
fi
if [ -e "$formal_path" ]; then
  test -f "$formal_path" && test ! -L "$formal_path"
  had_formal=1
  cp -p "$formal_path" "$backup/read-cfip-export"
fi
if [ -e "$CONFIG" ]; then
  had_config=1
  cp -p "$CONFIG" "$backup/sidecar.env"
fi
(cd "$backup" && sha256sum * > SHA256SUMS && sha256sum -c SHA256SUMS >/dev/null)

install_phase="install_files"
installed=1
if [ ! -d /usr/local/libexec ]; then
  mkdir -m 0755 /usr/local/libexec
  created_libexec_parent=1
  chown root:root /usr/local/libexec
  chmod =0755 /usr/local/libexec
fi
if [ ! -d "$LIBEXEC" ]; then
  mkdir -m 0755 "$LIBEXEC"
  created_libexec=1
  chown root:root "$LIBEXEC"
  chmod =0755 "$LIBEXEC"
fi
install -o root -g root -m 0755 "$stage/cfip-sidecar.sh" "$SIDECAR_SCRIPT.new"
mv -f "$SIDECAR_SCRIPT.new" "$SIDECAR_SCRIPT"
install -o root -g root -m 0755 "$stage/export-reserve-candidates.py" "$RESERVE_EXPORTER.new"
mv -f "$RESERVE_EXPORTER.new" "$RESERVE_EXPORTER"
install -o root -g root -m 0755 "$stage/read-cfip-reserve-export" "$RESERVE_READER.new"
mv -f "$RESERVE_READER.new" "$RESERVE_READER"
install -o root -g root -m 0755 "$stage/read-cfip-export-formal" "$FORMAL_READER.new"
mv -f "$FORMAL_READER.new" "$FORMAL_READER"
install -o root -g root -m 0755 "$stage/read-cfip-export" "$formal_path.new"
mv -f "$formal_path.new" "$formal_path"

cfg_tmp="$CONFIG.new"
awk '
  BEGIN {
    keys["SIDECAR_RESERVE_ENABLED"] = 1
    keys["SIDECAR_RESERVE_MIN_MBPS"] = 1
    keys["SIDECAR_RESERVE_CANDIDATE_LIMIT"] = 1
    keys["SIDECAR_RESERVE_EXPORT_LIMIT"] = 1
  }
  {
    key = $0
    sub(/=.*/, "", key)
    if (key in keys) next
    print
  }
  END {
    print "SIDECAR_RESERVE_ENABLED=1"
    print "SIDECAR_RESERVE_MIN_MBPS=2.0"
    print "SIDECAR_RESERVE_CANDIDATE_LIMIT=12"
    print "SIDECAR_RESERVE_EXPORT_LIMIT=12"
  }
' "$CONFIG" >"$cfg_tmp"
chmod 0600 "$cfg_tmp"
chown root:root "$cfg_tmp"
mv -f "$cfg_tmp" "$CONFIG"

install_phase="postcheck"
test "$(sha256sum "$SIDECAR_SCRIPT" | awk '{print $1}')" = "$SIDECAR_SCRIPT_SHA"
test "$(sha256sum "$RESERVE_EXPORTER" | awk '{print $1}')" = "$RESERVE_EXPORTER_SHA"
test -x "$RESERVE_READER"
test -x "$FORMAL_READER"
grep -q 'CFIP_RESERVE_DISPATCH_V1' "$formal_path"
grep -q '^SIDECAR_RESERVE_ENABLED=1$' "$CONFIG"
grep -q '^SIDECAR_RESERVE_MIN_MBPS=2.0$' "$CONFIG"
grep -q '^SIDECAR_RESERVE_CANDIDATE_LIMIT=12$' "$CONFIG"
grep -q '^SIDECAR_RESERVE_EXPORT_LIMIT=12$' "$CONFIG"
check_systemd

install_phase="authorized_keys_migrate"
auth_result="$("$PYTHON_BIN" "$stage/cfip-authorized-keys-migrate.py" migrate "$auth_file" --expected-sha256 "$auth_sha256")"
test "$("$PYTHON_BIN" "$stage/cfip-authorized-keys-migrate.py" inspect /home/ollama/.ssh/authorized_keys /root/.ssh/authorized_keys)" = "$auth_file"

install_phase="complete"
trap - EXIT INT TERM
cleanup
printf 'CFIP_RESERVE_INSTALL=PASS\n'
printf 'CFIP_RESERVE_BACKUP=%s\n' "$backup"
printf 'CFIP_RESERVE_EXPORTER_SHA=%s\n' "$RESERVE_EXPORTER_SHA"
printf '%s\n' "$auth_result"
printf 'CFIP_RESERVE_ENABLED=1\n'
printf 'CFIP_SIDECAR_STARTED=0\n'
printf 'CFIP_CRON_CHANGED=0\n'
printf 'CFIP_DNS_CHANGED=0\n'
printf 'CFIP_PASSWALL_CHANGED=0\n'
'@

$remote = $remote.Replace('__RESERVE_EXPORTER_B64__', $reserveB64)
$remote = $remote.Replace('__SIDECAR_SCRIPT_B64__', $sidecarB64)
$remote = $remote.Replace('__AUTH_MIGRATOR_B64__', $authMigratorB64)
$remote = $remote.Replace('__RESERVE_READER_B64__', $reserveReaderB64)
$remote = $remote.Replace('__FORMAL_READER_B64__', $formalReaderB64)
$remote = $remote.Replace('__DISPATCHER_B64__', $dispatcherB64)
$remote = $remote.Replace('__RESERVE_EXPORTER_SHA__', $reserveSha)
$remote = $remote.Replace('__SIDECAR_SCRIPT_SHA__', $sidecarSha)
$remote = $remote.TrimStart([char]0xFEFF, [char]0x0D, [char]0x0A)

$localBootstrap = Join-Path $env:TEMP $remoteName
[IO.File]::WriteAllBytes($localBootstrap, [Text.Encoding]::ASCII.GetBytes($remote))
$pythonCommand = Get-Command python.exe -ErrorAction SilentlyContinue
if (-not $pythonCommand) {
    throw 'A real Python interpreter was not found; refusing the Python Store execution alias.'
}
$pythonPath = $pythonCommand.Source
$pythonDrive = $pythonPath.Substring(0, 1).ToLowerInvariant()
$pythonBashPath = "/$pythonDrive/" + ($pythonPath.Substring(3) -replace '\\', '/')
$previousPythonBin = $env:PYTHON_BIN
$env:PYTHON_BIN = $pythonBashPath

try {
    & $bash -n $localBootstrap
    if ($LASTEXITCODE -ne 0) { throw 'Generated bootstrap failed bash -n.' }
    $selfTestOutput = @(& $bash $localBootstrap --self-test 2>&1)
    $selfTestOutput | ForEach-Object { Write-Output "$_" }
    if ($LASTEXITCODE -ne 0 -or -not ($selfTestOutput -match 'CFIP_RESERVE_BOOTSTRAP_SELFTEST=PASS')) {
        throw 'Generated bootstrap self-test failed.'
    }

    Write-Output "CFIP_RESERVE_BOOTSTRAP_SHA256=$(Get-Sha256 $localBootstrap)"
    Write-Output "BOOTSTRAP_PATH=$localBootstrap"
    Write-Output 'BOOTSTRAP_UPLOAD_PERFORMED=0'
    Write-Output 'ROOT_INSTALL_PERFORMED=0'
}
finally {
    if ($null -eq $previousPythonBin) {
        Remove-Item Env:PYTHON_BIN -ErrorAction SilentlyContinue
    }
    else {
        $env:PYTHON_BIN = $previousPythonBin
    }
    if (-not $BuildOnly) {
        Remove-Item -LiteralPath $localBootstrap -Force -ErrorAction SilentlyContinue
    }
}
