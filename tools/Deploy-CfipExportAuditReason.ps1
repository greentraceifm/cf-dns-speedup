$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

$root = Split-Path -Parent $PSScriptRoot
$scriptPath = Join-Path $root 'sidecar-auto-sync.sh'
$gatePath = Join-Path $root 'router-candidate-gate.sh'
$testPath = Join-Path $root 'tests\test-sidecar-auto-sync-plan.sh'
$identity = Join-Path $env:USERPROFILE '.ssh\openclaw_ubuntu_20261003'
$knownHosts = Join-Path $env:USERPROFILE '.ssh\known_hosts'
$ssh = (Get-Command ssh.exe -ErrorAction Stop).Source
$scp = (Get-Command scp.exe -ErrorAction Stop).Source
$openClaw = 'ubuntu@192.168.1.140'
$vm36Tool = '/home/ubuntu/.openclaw/tools/cfip-vm36-ssh.sh'
$expectedOldSha = 'cd4572f6918072d8fa9a48470b0bfa14b9cddb0f6c85b3b92dfb6745501a9fba'
$expectedGateSha = '9bf42ab79245c8f6058cfc508bb4d75884ca54dc638477e2874f369bad2e1b4c'

foreach ($path in @($scriptPath, $gatePath, $testPath, $identity, $knownHosts)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required file is missing: $path"
    }
}

function Get-Sha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

$newSha = Get-Sha256 $scriptPath
Write-Output "sidecar-auto-sync.sh=$newSha"
if ($newSha -eq $expectedOldSha) {
    throw 'Local sidecar-auto-sync.sh is still the pre-fix version.'
}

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

$scriptB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($scriptPath))
$gateB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($gatePath))
$testB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($testPath))
$remote = @'
set -eu
umask 077
app=/root/cf-dns-speedup
stage=/tmp/cfip-export-audit-fix-stage
backup=""
installed=0

cleanup() {
  rm -rf "$stage"
}

rollback() {
  rc=$?
  trap - EXIT INT TERM
  if [ "$rc" -ne 0 ] && [ "$installed" -eq 1 ] && [ -n "$backup" ]; then
    cp -p "$backup/sidecar-auto-sync.sh" "$app/sidecar-auto-sync.sh"
    chmod 700 "$app/sidecar-auto-sync.sh"
    echo "CFIP_EXPORT_AUDIT_ROLLBACK=restored" >&2
  fi
  cleanup
  exit "$rc"
}
trap rollback EXIT INT TERM

test -d "$app"
test "$(sha256sum "$app/sidecar-auto-sync.sh" | awk '{print $1}')" = '__OLD_SHA__'
test "$(sha256sum "$app/router-candidate-gate.sh" | awk '{print $1}')" = '__GATE_SHA__'

for lock in /tmp/cf-dns-speedup.lock /tmp/cfip-candidate-gate.lock /tmp/cfip-sidecar-auto-sync.lock /tmp/cf-dns-speedup-passwall-node-observe.lock; do
  exec 7>"$lock"
  flock -n 7
  exec 7>&-
done

before_xray=$(pidof xray 2>/dev/null | tr ' ' '\n' | sed '/^$/d' | sort -n)
before_passwall=$(sha256sum /etc/config/passwall | awk '{print $1}')
before_cron=$( (crontab -l 2>/dev/null || true) | sha256sum | awk '{print $1}')
before_report=$(sha256sum "$app/sidecar-auto-sync.latest.tsv" | awk '{print $1}')
for port in 1070 1041 11400 15353; do
  netstat -lnptu 2>/dev/null | grep -Eq "[:.]$port[[:space:]]"
done

rm -rf "$stage"
mkdir -p "$stage/tests"
chmod 700 "$stage" "$stage/tests"
printf '%s' '__SCRIPT_B64__' | base64 -d >"$stage/sidecar-auto-sync.sh"
printf '%s' '__GATE_B64__' | base64 -d >"$stage/router-candidate-gate.sh"
printf '%s' '__TEST_B64__' | base64 -d >"$stage/tests/test-sidecar-auto-sync-plan.sh"
chmod 700 "$stage/sidecar-auto-sync.sh" "$stage/router-candidate-gate.sh" "$stage/tests/test-sidecar-auto-sync-plan.sh"
test "$(sha256sum "$stage/sidecar-auto-sync.sh" | awk '{print $1}')" = '__NEW_SHA__'
bash -n "$stage/sidecar-auto-sync.sh"
bash "$stage/tests/test-sidecar-auto-sync-plan.sh"
echo 'CFIP_EXPORT_AUDIT_STEP=isolated_test_pass'

backup=/root/openwrt-backup/cfip-export-audit-fix-$(date +%Y%m%d-%H%M%S)
mkdir -p "$backup"
chmod 700 "$backup"
cp -p "$app/sidecar-auto-sync.sh" "$backup/sidecar-auto-sync.sh"
chmod 600 "$backup/sidecar-auto-sync.sh"
printf '%s  %s\n' '__OLD_SHA__' sidecar-auto-sync.sh >"$backup/SHA256SUMS"
(cd "$backup" && sha256sum -c SHA256SUMS) >/dev/null
echo 'CFIP_EXPORT_AUDIT_STEP=backup_ok'

cp -p "$stage/sidecar-auto-sync.sh" "$app/sidecar-auto-sync.sh.new"
chmod 700 "$app/sidecar-auto-sync.sh.new"
mv -f "$app/sidecar-auto-sync.sh.new" "$app/sidecar-auto-sync.sh"
installed=1
test "$(sha256sum "$app/sidecar-auto-sync.sh" | awk '{print $1}')" = '__NEW_SHA__'
bash -n "$app/sidecar-auto-sync.sh"

after_xray=$(pidof xray 2>/dev/null | tr ' ' '\n' | sed '/^$/d' | sort -n)
after_passwall=$(sha256sum /etc/config/passwall | awk '{print $1}')
after_cron=$( (crontab -l 2>/dev/null || true) | sha256sum | awk '{print $1}')
after_report=$(sha256sum "$app/sidecar-auto-sync.latest.tsv" | awk '{print $1}')
test "$before_xray" = "$after_xray"
test "$before_passwall" = "$after_passwall"
test "$before_cron" = "$after_cron"
test "$before_report" = "$after_report"
for port in 1070 1041 11400 15353; do
  netstat -lnptu 2>/dev/null | grep -Eq "[:.]$port[[:space:]]"
done

installed=0
trap - EXIT INT TERM
cleanup
printf 'CFIP_EXPORT_AUDIT_DEPLOY=PASS\n'
printf 'CFIP_EXPORT_AUDIT_BACKUP=%s\n' "$backup"
printf 'CFIP_EXPORT_AUDIT_SHA=%s\n' '__NEW_SHA__'
printf 'CFIP_PASSWALL_RESTARTED=0\nCFIP_CRON_CHANGED=0\nCFIP_DNS_CHANGED=0\nCFIP_CLOUDFLARE_WRITE=0\nCFIP_SYNC_MANUALLY_RUN=0\n'
'@

$remote = $remote.Replace('__SCRIPT_B64__', $scriptB64)
$remote = $remote.Replace('__GATE_B64__', $gateB64)
$remote = $remote.Replace('__TEST_B64__', $testB64)
$remote = $remote.Replace('__OLD_SHA__', $expectedOldSha)
$remote = $remote.Replace('__GATE_SHA__', $expectedGateSha)
$remote = $remote.Replace('__NEW_SHA__', $newSha)
$remote = $remote.TrimStart([char]0xFEFF, [char]0x0D, [char]0x0A)

$localPayload = Join-Path $env:TEMP ("cfip-export-audit-fix-" + [guid]::NewGuid().ToString('N') + '.sh')
$remotePayload = '/tmp/cfip-export-audit-fix-' + [guid]::NewGuid().ToString('N') + '.sh'
try {
    [IO.File]::WriteAllBytes($localPayload, [Text.Encoding]::ASCII.GetBytes($remote))
    $scpArgs = $sshOptions + @($localPayload, ("{0}:{1}" -f $openClaw, $remotePayload))
    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $uploadOutput = @(& $scp @scpArgs 2>&1)
        $uploadCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    $uploadOutput | ForEach-Object { Write-Output "$_" }
    if ($uploadCode -ne 0) {
        throw 'Upload to .140 failed; VM36 was not changed.'
    }
    $command = "cat '$remotePayload' | $vm36Tool --stdin; rc=`$?; rm -f '$remotePayload'; exit `$rc"
    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $remoteOutput = @(& $ssh @sshOptions $openClaw $command 2>&1)
        $remoteCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    $remoteOutput | ForEach-Object { Write-Output "$_" }
    if ($remoteCode -ne 0) {
        throw "VM36 fixed-entry deployment failed with exit code $remoteCode."
    }
}
finally {
    Remove-Item -LiteralPath $localPayload -Force -ErrorAction SilentlyContinue
    & $ssh @sshOptions $openClaw "rm -f '$remotePayload'" 2>$null | Out-Null
}
