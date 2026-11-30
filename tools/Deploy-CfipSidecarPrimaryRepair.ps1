$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$sidecar = Join-Path $root 'sidecar-auto-sync.sh'
$test = Join-Path $root 'tests\test-sidecar-auto-sync-plan.sh'
$identity = Join-Path $env:USERPROFILE '.ssh\openclaw_ubuntu_20261003'
$knownHosts = Join-Path $env:USERPROFILE '.ssh\known_hosts'
$ssh = (Get-Command ssh.exe -ErrorAction Stop).Source
$scp = (Get-Command scp.exe -ErrorAction Stop).Source
$openClaw = 'ubuntu@192.168.1.140'
$vm36Tool = '/home/ubuntu/.openclaw/tools/cfip-vm36-ssh.sh'
$expectedOldSha = '19657248a418f4fd8a532983c579d5bfd612526aac34f74900c475c28a0b78b0'

foreach ($path in @($sidecar, $test, $identity, $knownHosts)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required file is missing: $path"
    }
}

function Get-Sha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

$sidecarSha = Get-Sha256 $sidecar
if ($sidecarSha -eq $expectedOldSha) {
    throw 'Local sidecar-auto-sync.sh is still the pre-fix version.'
}
Write-Output "sidecar-auto-sync.sh=$sidecarSha"
Write-Output "test-sidecar-auto-sync-plan.sh=$(Get-Sha256 $test)"

$sshOptions = @(
    '-F', 'NUL',
    '-i', $identity,
    '-o', 'IdentitiesOnly=yes',
    '-o', 'BatchMode=yes',
    '-o', 'StrictHostKeyChecking=yes',
    '-o', "UserKnownHostsFile=$knownHosts",
    '-o', 'ConnectTimeout=10'
)

$check = @(& $ssh @sshOptions $openClaw "$vm36Tool --check" 2>&1)
if ($LASTEXITCODE -ne 0 -or ($check -notmatch 'VM36_KEY_AUTH=PASS')) {
    $check | ForEach-Object { Write-Output "$_" }
    throw 'VM36 protected-key preflight failed; no production change was attempted.'
}
$check | ForEach-Object { Write-Output "$_" }

function Invoke-RemotePayload([string]$Text) {
    $localPayload = Join-Path $env:TEMP ("cfip-primary-repair-" + [guid]::NewGuid().ToString('N') + '.sh')
    $remotePayload = '/tmp/cfip-primary-repair-' + [guid]::NewGuid().ToString('N') + '.sh'
    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        [IO.File]::WriteAllBytes($localPayload, [Text.Encoding]::ASCII.GetBytes($Text))
        $scpArgs = $sshOptions + @($localPayload, ("{0}:{1}" -f $openClaw, $remotePayload))
        $scpOutput = @(& $scp @scpArgs 2>&1)
        if ($LASTEXITCODE -ne 0) {
            $scpOutput | ForEach-Object { Write-Output "$_" }
            throw 'Upload to .140 failed; VM36 was not contacted.'
        }
        $remoteCommand = "cat '$remotePayload' | $vm36Tool --stdin; rc=`$?; rm -f '$remotePayload'; exit `$rc"
        $output = @(& $ssh @sshOptions $openClaw $remoteCommand 2>&1)
        $exitCode = $LASTEXITCODE
        $output | ForEach-Object { Write-Output "$_" }
        if ($exitCode -ne 0) {
            throw "VM36 fixed-entry command failed with exit code $exitCode."
        }
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
        Remove-Item -LiteralPath $localPayload -Force -ErrorAction SilentlyContinue
        & $ssh @sshOptions $openClaw "rm -f '$remotePayload'" 2>$null | Out-Null
    }
}

$sidecarB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($sidecar))
$testB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($test))
$remote = @'
set -eu
umask 077
app=/root/cf-dns-speedup
stage=""
backup=""
installed=0
cleanup() { [ -z "$stage" ] || rm -rf "$stage"; }
rollback() {
  rc=$?
  if [ "$rc" -ne 0 ] && [ "$installed" -eq 1 ] && [ -n "$backup" ]; then
    cp -p "$backup/sidecar-auto-sync.sh" "$app/sidecar-auto-sync.sh.rollback.$$"
    chmod 700 "$app/sidecar-auto-sync.sh.rollback.$$"
    mv -f "$app/sidecar-auto-sync.sh.rollback.$$" "$app/sidecar-auto-sync.sh"
    echo "VM36_PRIMARY_REPAIR_ROLLBACK=restored" >&2
  fi
  cleanup
  exit "$rc"
}
trap rollback EXIT INT TERM

test -d "$app"
test -x "$app/router-candidate-gate.sh"
test "$(sha256sum "$app/sidecar-auto-sync.sh" | awk '{print $1}')" = "__OLD_SHA__"
file_state() {
  if [ -f "$1" ]; then
    sha256sum "$1" | awk '{print $1}'
  else
    printf 'missing'
  fi
}
baseline_app_config="$(file_state "$app/config.env")"
baseline_auto_config="$(file_state "$app/sidecar-auto-sync.env")"
stage="$(mktemp -d /tmp/cfip-primary-repair-stage.XXXXXX)"
mkdir -p "$stage/tests"
chmod 700 "$stage" "$stage/tests"
cp -p "$app/router-candidate-gate.sh" "$stage/router-candidate-gate.sh"
printf '%s' '__SIDECAR_B64__' | base64 -d >"$stage/sidecar-auto-sync.sh"
printf '%s' '__TEST_B64__' | base64 -d >"$stage/tests/test-sidecar-auto-sync-plan.sh"
chmod 700 "$stage/sidecar-auto-sync.sh" "$stage/tests/test-sidecar-auto-sync-plan.sh"
bash -n "$stage/sidecar-auto-sync.sh"
bash "$stage/tests/test-sidecar-auto-sync-plan.sh"
echo VM36_PRIMARY_REPAIR_STEP=stage_tests_ok

snapshot_xray_pids() {
  pidof xray 2>/dev/null | tr ' ' '\n' | sed '/^$/d' | sort -n
}
snapshot_xray_listeners() {
  netstat -lntp 2>/dev/null | awk 'NR > 2 && /xray/ {print $4 "|" $7}' | sort
}
snapshot_state() {
  for state in sidecar-auto-sync.latest.tsv sidecar-auto-sync-history.tsv sidecar-auto-sync.state     router-primary-canary-history.tsv router-primary-canary.latest.tsv     router-primary-baseline-qualified.tsv router-candidate-competition-qualified.tsv; do
    test ! -f "$app/$state" || sha256sum "$app/$state"
  done | sha256sum | awk '{print $1}'
}
http_gate() {
  test "$(curl -4 -L -sS -o /dev/null --connect-timeout 8 --max-time 15 -w '%{http_code}' https://www.google.com/generate_204)" = 204
  test "$(curl -4 -L -sS -o /dev/null --connect-timeout 8 --max-time 15 -w '%{http_code}' https://www.youtube.com/generate_204)" = 204
}
copy_optional() { test ! -e "$1" || cp -p "$1" "$2"; }

exec 7>/tmp/cf-dns-speedup.lock; flock -n 7
exec 8>/tmp/cfip-candidate-gate.lock; flock -n 8
exec 9>/tmp/cfip-sidecar-auto-sync.lock; flock -n 9
exec 10>/tmp/cf-dns-speedup-passwall-node-observe.lock; flock -n 10

baseline_pids="$(snapshot_xray_pids)"
baseline_listeners="$(snapshot_xray_listeners)"
baseline_passwall="$(sha256sum /etc/config/passwall | awk '{print $1}')"
baseline_cron="$( (crontab -l 2>/dev/null || true) | sha256sum | awk '{print $1}')"
baseline_state="$(snapshot_state)"
cron="$(crontab -l 2>/dev/null || true)"
test "$(printf '%s\n' "$cron" | grep -Fc '35 4 * * * timeout 1800 /root/cf-dns-speedup/sidecar-auto-sync.sh run')" -eq 1
test "$(printf '%s\n' "$cron" | grep -Fc '30 6')" -eq 0
test -n "$baseline_pids"
test -n "$baseline_listeners"
for port in 1070 1041 11400 15353; do
  netstat -lntp 2>/dev/null | grep -Eq "[:.]$port[[:space:]]"
done
http_gate
echo VM36_PRIMARY_REPAIR_STEP=runtime_gate_ok

backup="/root/openwrt-backup/cfip-primary-repair-$(date +%Y%m%d-%H%M%S)-$$"
mkdir -p "$backup"
chmod 700 "$backup"
cp -p "$app/sidecar-auto-sync.sh" "$backup/sidecar-auto-sync.sh"
copy_optional "$app/config.env" "$backup/config.env"
copy_optional "$app/sidecar-auto-sync.env" "$backup/sidecar-auto-sync.env"
(crontab -l 2>/dev/null || true) >"$backup/crontab.txt"
for state in sidecar-auto-sync.latest.tsv sidecar-auto-sync-history.tsv sidecar-auto-sync.state   router-primary-canary-history.tsv router-primary-canary.latest.tsv   router-primary-baseline-qualified.tsv router-candidate-competition-qualified.tsv; do
  copy_optional "$app/$state" "$backup/$state"
done
chmod 600 "$backup"/*
sha256sum "$backup"/* >"$backup/SHA256SUMS"
sha256sum -c "$backup/SHA256SUMS" >/dev/null
echo VM36_PRIMARY_REPAIR_STEP=backup_ok

cp -p "$stage/sidecar-auto-sync.sh" "$app/sidecar-auto-sync.sh.new"
chmod 700 "$app/sidecar-auto-sync.sh.new"
mv -f "$app/sidecar-auto-sync.sh.new" "$app/sidecar-auto-sync.sh"
installed=1
test "$(sha256sum "$app/sidecar-auto-sync.sh" | awk '{print $1}')" = "__SIDECAR_SHA__"
bash -n "$app/sidecar-auto-sync.sh"
test "$(snapshot_xray_pids)" = "$baseline_pids"
test "$(snapshot_xray_listeners)" = "$baseline_listeners"
test "$(sha256sum /etc/config/passwall | awk '{print $1}')" = "$baseline_passwall"
test "$(file_state "$app/config.env")" = "$baseline_app_config"
test "$(file_state "$app/sidecar-auto-sync.env")" = "$baseline_auto_config"
test "$( (crontab -l 2>/dev/null || true) | sha256sum | awk '{print $1}')" = "$baseline_cron"
test "$(snapshot_state)" = "$baseline_state"
for port in 1070 1041 11400 15353; do
  netstat -lntp 2>/dev/null | grep -Eq "[:.]$port[[:space:]]"
done
http_gate

installed=0
echo VM36_PRIMARY_REPAIR=PASS
echo VM36_PRIMARY_REPAIR_BACKUP="$backup"
echo VM36_PRIMARY_REPAIR_SHA=__SIDECAR_SHA__
echo VM36_PASSWALL_RESTART=0
echo VM36_CRON_CHANGED=0
echo VM36_CLOUDFLARE_WRITE=0
echo VM36_DNS_CHANGED=0
'@

$remote = $remote.Replace('__OLD_SHA__', $expectedOldSha)
$remote = $remote.Replace('__SIDECAR_B64__', $sidecarB64)
$remote = $remote.Replace('__TEST_B64__', $testB64)
$remote = $remote.Replace('__SIDECAR_SHA__', $sidecarSha)
$remote = $remote.TrimStart([char]0xFEFF, [char]0x0D, [char]0x0A)
Invoke-RemotePayload $remote
