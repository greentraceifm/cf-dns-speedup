$ErrorActionPreference = 'Stop'

$ssh = (Get-Command ssh.exe -ErrorAction Stop).Source
$scp = (Get-Command scp.exe -ErrorAction Stop).Source
$identity = Join-Path $env:USERPROFILE '.ssh\openclaw_ubuntu_20261003'
$knownHosts = Join-Path $env:USERPROFILE '.ssh\known_hosts'
$openClaw = 'ubuntu@192.168.1.140'
$vm36Tool = '/home/ubuntu/.openclaw/tools/cfip-vm36-ssh.sh'

foreach ($path in @($identity, $knownHosts)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required SSH file is missing: $path"
    }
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

$remoteScript = @'
set -eu
APP=/root/cf-dns-speedup
printf 'VM36_DEPLOYED_HASHES_BEGIN\n'
sha256sum "$APP/cf-dns-speedup.sh" "$APP/router-candidate-gate.sh" "$APP/sidecar-auto-sync.sh"
printf 'VM36_DEPLOYED_HASHES_END\n'

reserve_flag=0
if [ -r "$APP/sidecar-auto-sync.env" ]; then
  reserve_flag=$(awk -F= '$1 == "CFIP_AUTO_SYNC_RESERVE_ENABLED" {gsub(/[[:space:]\047\042]/, "", $2); print $2}' "$APP/sidecar-auto-sync.env")
  reserve_flag=${reserve_flag:-0}
fi
test "$reserve_flag" = 0
printf 'VM36_RESERVE_ENABLED=0\n'

cron=$(crontab -l 2>/dev/null | grep 'sidecar-auto-sync' || true)
test "$(printf '%s\n' "$cron" | grep -c 'sidecar-auto-sync' || true)" = 1
case "$cron" in
  '35 4 * * * timeout 1800 /root/cf-dns-speedup/sidecar-auto-sync.sh run >> /root/cf-dns-speedup/sidecar-auto-sync.log 2>&1') ;;
  *) echo 'VM36_CFIP_CRON=UNEXPECTED' >&2; exit 1 ;;
esac
if crontab -l 2>/dev/null | grep -q '06:30'; then
  echo 'VM36_OLD_0630_CRON=PRESENT' >&2
  exit 1
fi
printf 'VM36_CFIP_CRON=EXPECTED_0435_ONLY\n'

for lock in /tmp/cfip-sidecar-auto-sync.lock /tmp/cfip-candidate-gate.lock /tmp/cf-dns-speedup.lock /tmp/cf-dns-speedup-passwall-node-observe.lock; do
  flock -n "$lock" -c true
done
printf 'VM36_PROJECT_LOCKS=FREE\n'
printf 'VM36_POST_DEPLOY_AUDIT=PASS\n'
'@

$localPayload = Join-Path $env:TEMP ("cfip-post-deploy-audit-" + [guid]::NewGuid().ToString('N') + '.sh')
$remotePayload = '/tmp/cfip-post-deploy-audit-' + [guid]::NewGuid().ToString('N') + '.sh'
$previousErrorActionPreference = $ErrorActionPreference
try {
    [IO.File]::WriteAllBytes($localPayload, [Text.Encoding]::ASCII.GetBytes($remoteScript))

    $ErrorActionPreference = 'Continue'
    $scpOutput = @(& $scp ($sshOptions + @($localPayload, ("{0}:{1}" -f $openClaw, $remotePayload))) 2>&1)
    $scpExitCode = $LASTEXITCODE
    $scpOutput | ForEach-Object { Write-Output "$_" }
    if ($scpExitCode -ne 0) {
        throw "Upload to .140 failed with exit code $scpExitCode."
    }

    $remoteCommand = "cat '$remotePayload' | $vm36Tool --stdin; rc=`$?; rm -f '$remotePayload'; exit `$rc"
    $sshOutput = @(& $ssh @sshOptions $openClaw $remoteCommand 2>&1)
    $sshExitCode = $LASTEXITCODE
    $sshOutput | ForEach-Object { Write-Output "$_" }
    if ($sshExitCode -ne 0) {
        throw "Protected VM36 post-deployment audit failed with exit code $sshExitCode."
    }
}
finally {
    $ErrorActionPreference = $previousErrorActionPreference
    Remove-Item -LiteralPath $localPayload -Force -ErrorAction SilentlyContinue
    & $ssh @sshOptions $openClaw "rm -f '$remotePayload'" 2>$null | Out-Null
}
