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

$requiredPaths = @($sidecarScript, $reserveExporter)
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
$dispatcherB64 = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes($dispatcherTemplate))

$remote = @'
#!/bin/bash
set -Eeuo pipefail
umask 077

APP=/opt/cfip-sidecar
SIDECAR_SCRIPT="$APP/cfip-sidecar.sh"
CONFIG=/etc/cfip-sidecar/sidecar.env
EXPORT_DIR=/var/lib/cfip-sidecar-export
RESERVE_EXPORT="$EXPORT_DIR/reserve-candidates.latest.tsv"
LIBEXEC=/usr/local/libexec/cfip-sidecar
RESERVE_EXPORTER="$APP/export-reserve-candidates.py"
RESERVE_READER="$LIBEXEC/read-cfip-reserve-export"
FORMAL_BACKUP="$LIBEXEC/read-cfip-export-formal"
RESERVE_EXPORTER_SHA='__RESERVE_EXPORTER_SHA__'
SIDECAR_SCRIPT_SHA='__SIDECAR_SCRIPT_SHA__'

stage="/tmp/cfip-reserve-sidecar-stage-$$-$(date +%s)"
backup=""
installed=0
completed=0
had_exporter=0
had_sidecar=0
had_reader=0
had_formal=0
had_formal_backup=0
had_config=0
formal_path=/usr/local/sbin/read-cfip-export

cleanup() {
  rm -rf "$stage"
}

restore_file() {
  target="$1"
  saved="$2"
  existed="$3"
  if [ "$existed" = 1 ]; then
    install -o root -g root -m 0755 "$saved" "$target"
  else
    rm -f "$target"
  fi
}

rollback() {
  rc=$?
  trap - EXIT INT TERM
  rollback_failed=0
  if [ "$rc" -ne 0 ] && [ "$installed" -eq 1 ] && [ -n "$backup" ]; then
    restore_file "$SIDECAR_SCRIPT" "$backup/cfip-sidecar.sh" "$had_sidecar" || rollback_failed=1
    restore_file "$RESERVE_EXPORTER" "$backup/export-reserve-candidates.py" "$had_exporter" || rollback_failed=1
    restore_file "$RESERVE_READER" "$backup/read-cfip-reserve-export" "$had_reader" || rollback_failed=1
    restore_file "$formal_path" "$backup/read-cfip-export" "$had_formal" || rollback_failed=1
    restore_file "$FORMAL_BACKUP" "$backup/read-cfip-export-formal" "$had_formal_backup" || rollback_failed=1
    if [ "$had_config" -eq 1 ]; then
      install -o root -g root -m 0600 "$backup/sidecar.env" "$CONFIG" || rollback_failed=1
    else
      rm -f "$CONFIG" || rollback_failed=1
    fi
    if [ "$rollback_failed" -eq 0 ]; then
      printf 'CFIP_RESERVE_INSTALL_ROLLBACK=PASS:%s\n' "$backup" >&2
    else
      printf 'CFIP_RESERVE_INSTALL_ROLLBACK=FAILED:%s\n' "$backup" >&2
    fi
  fi
  cleanup
  [ "$rollback_failed" = 0 ] 2>/dev/null || exit 90
  exit "$rc"
}
trap rollback EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [ "${1:-}" = "--self-test" ]; then
  test "$(id -u)" -ge 0
  tmp="$(mktemp)"
  trap 'rm -f "$tmp"' EXIT INT TERM
  printf '%s' '__RESERVE_EXPORTER_B64__' | base64 -d >"$tmp"
  test "$(sha256sum "$tmp" | awk '{print $1}')" = "$RESERVE_EXPORTER_SHA"
  printf '%s' '__SIDECAR_SCRIPT_B64__' | base64 -d >"$tmp"
  test "$(sha256sum "$tmp" | awk '{print $1}')" = "$SIDECAR_SCRIPT_SHA"
  bash -n "$tmp"
  rm -f "$tmp"
  printf 'CFIP_RESERVE_BOOTSTRAP_SELFTEST=PASS\n'
  exit 0
fi

if [ "${1:-}" != "install" ] || [ "$#" -ne 1 ]; then
  printf 'Usage: %s install\n' "$0" >&2
  exit 64
fi

test "$(id -u)" = 0
test -d "$APP"
test -d "$EXPORT_DIR"
test -f "$CONFIG"
test ! -L "$CONFIG"
test -x "$APP/cfip-sidecar.sh"
test -x "$APP/export-candidates.py"
test -x /usr/local/sbin/read-cfip-export
test ! -L /usr/local/sbin/read-cfip-export
test -x /usr/bin/systemctl

if systemctl is-active --quiet cfip-sidecar.service; then
  printf '%s\n' 'CFIP_RESERVE_INSTALL_BLOCKED=sidecar_active_retry_after_natural_task' >&2
  exit 1
fi
test "$(systemctl is-enabled cfip-sidecar.timer 2>/dev/null || true)" = enabled
test "$(systemctl is-active cfip-sidecar.timer 2>/dev/null || true)" = active

mkdir -p "$stage" "$LIBEXEC"
chmod 700 "$stage"
chown root:root "$LIBEXEC"
chmod 0755 "$LIBEXEC"
backup="$(mktemp -d /var/backups/cfip-sidecar/reserve-phase-a-XXXXXXXX)"
chmod 700 "$backup"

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
if [ -e "$formal_path" ]; then
  test -f "$formal_path" && test ! -L "$formal_path"
  had_formal=1
  cp -p "$formal_path" "$backup/read-cfip-export"
fi
if [ -e "$FORMAL_BACKUP" ]; then
  test -f "$FORMAL_BACKUP" && test ! -L "$FORMAL_BACKUP"
  had_formal_backup=1
  cp -p "$FORMAL_BACKUP" "$backup/read-cfip-export-formal"
fi
if [ -e "$CONFIG" ]; then
  had_config=1
  cp -p "$CONFIG" "$backup/sidecar.env"
fi
(cd "$backup" && sha256sum * > SHA256SUMS)

printf '%s' '__RESERVE_EXPORTER_B64__' | base64 -d >"$stage/export-reserve-candidates.py"
printf '%s' '__RESERVE_READER_B64__' | base64 -d >"$stage/read-cfip-reserve-export"
printf '%s' '__DISPATCHER_B64__' | base64 -d >"$stage/read-cfip-export"
printf '%s' '__SIDECAR_SCRIPT_B64__' | base64 -d >"$stage/cfip-sidecar.sh"
chmod 0755 "$stage"/*
test "$(sha256sum "$stage/cfip-sidecar.sh" | awk '{print $1}')" = "$SIDECAR_SCRIPT_SHA"
test "$(sha256sum "$stage/export-reserve-candidates.py" | awk '{print $1}')" = "$RESERVE_EXPORTER_SHA"
bash -n "$stage/cfip-sidecar.sh"
bash -n "$stage/read-cfip-reserve-export"
bash -n "$stage/read-cfip-export"
python3 -m py_compile "$stage/export-reserve-candidates.py"
auth_found=0
auth_matches=0
for auth in /home/ollama/.ssh/authorized_keys /root/.ssh/authorized_keys; do
  if [ -f "$auth" ] && grep -Fq 'command="/usr/local/sbin/read-cfip-export"' "$auth"; then
    auth_found=1
    auth_matches=$((auth_matches + 1))
  fi
done
test "$auth_found" = 1
test "$auth_matches" = 1

installed=1
install -o root -g root -m 0755 "$stage/cfip-sidecar.sh" "$SIDECAR_SCRIPT.new"
mv -f "$SIDECAR_SCRIPT.new" "$SIDECAR_SCRIPT"
install -o root -g root -m 0755 "$stage/export-reserve-candidates.py" "$RESERVE_EXPORTER.new"
mv -f "$RESERVE_EXPORTER.new" "$RESERVE_EXPORTER"
install -o root -g root -m 0755 "$stage/read-cfip-reserve-export" "$RESERVE_READER.new"
mv -f "$RESERVE_READER.new" "$RESERVE_READER"
if [ "$had_formal_backup" -eq 0 ]; then
  install -o root -g root -m 0755 "$formal_path" "$FORMAL_BACKUP.new"
  mv -f "$FORMAL_BACKUP.new" "$FORMAL_BACKUP"
fi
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

test "$(sha256sum "$SIDECAR_SCRIPT" | awk '{print $1}')" = "$SIDECAR_SCRIPT_SHA"
test "$(sha256sum "$RESERVE_EXPORTER" | awk '{print $1}')" = "$RESERVE_EXPORTER_SHA"
test -x "$RESERVE_READER"
grep -q 'CFIP_RESERVE_DISPATCH_V1' "$formal_path"
grep -q '^SIDECAR_RESERVE_ENABLED=1$' "$CONFIG"
grep -q '^SIDECAR_RESERVE_MIN_MBPS=2.0$' "$CONFIG"
grep -q '^SIDECAR_RESERVE_CANDIDATE_LIMIT=12$' "$CONFIG"
grep -q '^SIDECAR_RESERVE_EXPORT_LIMIT=12$' "$CONFIG"
test "$(systemctl is-enabled cfip-sidecar.timer 2>/dev/null || true)" = enabled
test "$(systemctl is-active cfip-sidecar.timer 2>/dev/null || true)" = active
if systemctl is-active --quiet cfip-sidecar.service; then
  printf '%s\n' 'CFIP_RESERVE_INSTALL_FAILED=sidecar_became_active_unexpectedly' >&2
  exit 1
fi

completed=1
trap - EXIT INT TERM
cleanup
printf 'CFIP_RESERVE_INSTALL=PASS\n'
printf 'CFIP_RESERVE_BACKUP=%s\n' "$backup"
printf 'CFIP_RESERVE_EXPORTER_SHA=%s\n' "$RESERVE_EXPORTER_SHA"
printf 'CFIP_RESERVE_ENABLED=1\n'
printf 'CFIP_SIDECAR_STARTED=0\n'
printf 'CFIP_CRON_CHANGED=0\n'
printf 'CFIP_DNS_CHANGED=0\n'
printf 'CFIP_PASSWALL_CHANGED=0\n'
'@

$remote = $remote.Replace('__RESERVE_EXPORTER_B64__', $reserveB64)
$remote = $remote.Replace('__SIDECAR_SCRIPT_B64__', $sidecarB64)
$remote = $remote.Replace('__RESERVE_READER_B64__', $reserveReaderB64)
$remote = $remote.Replace('__DISPATCHER_B64__', $dispatcherB64)
$remote = $remote.Replace('__RESERVE_EXPORTER_SHA__', $reserveSha)
$remote = $remote.Replace('__SIDECAR_SCRIPT_SHA__', $sidecarSha)
$remote = $remote.TrimStart([char]0xFEFF, [char]0x0D, [char]0x0A)

$localBootstrap = Join-Path $env:TEMP $remoteName
[IO.File]::WriteAllBytes($localBootstrap, [Text.Encoding]::ASCII.GetBytes($remote))

try {
    & $bash -n $localBootstrap
    if ($LASTEXITCODE -ne 0) { throw 'Generated bootstrap failed bash -n.' }
    $selfTestOutput = @(& $bash $localBootstrap --self-test 2>&1)
    $selfTestOutput | ForEach-Object { Write-Output "$_" }
    if ($LASTEXITCODE -ne 0 -or ($selfTestOutput -notmatch 'CFIP_RESERVE_BOOTSTRAP_SELFTEST=PASS')) {
        throw 'Generated bootstrap self-test failed.'
    }

    Write-Output "CFIP_RESERVE_BOOTSTRAP_SHA256=$(Get-Sha256 $localBootstrap)"
    Write-Output "BOOTSTRAP_PATH=$localBootstrap"
    Write-Output 'BOOTSTRAP_UPLOAD_PERFORMED=0'
    Write-Output 'ROOT_INSTALL_PERFORMED=0'
}
finally {
    if (-not $BuildOnly) {
        Remove-Item -LiteralPath $localBootstrap -Force -ErrorAction SilentlyContinue
    }
}
