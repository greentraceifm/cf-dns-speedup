$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$speedup = Join-Path $root 'cf-dns-speedup.sh'
$identity = Join-Path $env:USERPROFILE '.ssh\openclaw_ubuntu_20261003'
$knownHosts = Join-Path $env:USERPROFILE '.ssh\known_hosts'
$ssh = (Get-Command ssh.exe -ErrorAction Stop).Source
$scp = (Get-Command scp.exe -ErrorAction Stop).Source
$openClaw = 'ubuntu@192.168.1.140'
$vm36Tool = '/home/ubuntu/.openclaw/tools/cfip-vm36-ssh.sh'
$expectedOldSha = '9bae77541faf0e0632d3268876417e3729a8eab5633b91dd425543c8c9de5a30'

foreach ($path in @($speedup, $identity, $knownHosts)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required file is missing: $path"
    }
}

function Get-Sha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

$newSha = Get-Sha256 $speedup
if ($newSha -eq $expectedOldSha) {
    throw 'Local script still matches the pre-fix production hash.'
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

$localPayload = Join-Path $env:TEMP ("cfip-runtime-health-" + [guid]::NewGuid().ToString('N') + '.sh')
$remotePayload = '/tmp/cfip-runtime-health-' + [guid]::NewGuid().ToString('N') + '.sh'
$compressed = Join-Path $env:TEMP ("cfip-runtime-health-script-" + [guid]::NewGuid().ToString('N') + '.gz')
try {
    $bytes = [IO.File]::ReadAllBytes($speedup)
    $memory = New-Object IO.MemoryStream
    try {
        $gzip = New-Object IO.Compression.GZipStream($memory, [IO.Compression.CompressionMode]::Compress)
        $gzip.Write($bytes, 0, $bytes.Length)
        $gzip.Dispose()
        [IO.File]::WriteAllBytes($compressed, $memory.ToArray())
    }
    finally {
        $memory.Dispose()
    }
    $scriptB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($compressed))

    $remote = @'
set -eu
umask 077
app=/root/cf-dns-speedup
old_sha=__OLD_SHA__
new_sha=__NEW_SHA__
stage=/tmp/cfip-runtime-health-stage
backup=""
installed=0
cleanup() { rm -rf "$stage"; }
rollback() {
  rc=$?
  if [ "$rc" -ne 0 ] && [ "$installed" -eq 1 ] && [ -n "$backup" ]; then
    cp -p "$backup/cf-dns-speedup.sh" "$app/cf-dns-speedup.sh"
    chmod 700 "$app/cf-dns-speedup.sh"
    echo "VM36_RUNTIME_HEALTH_ROLLBACK=$backup" >&2
  fi
  cleanup
  exit "$rc"
}
trap rollback EXIT INT TERM
test -d "$app"
test "$(sha256sum "$app/cf-dns-speedup.sh" | awk '{print $1}')" = "$old_sha"
for lock in /tmp/cfip-sidecar-auto-sync.lock /tmp/cfip-candidate-gate.lock /tmp/cf-dns-speedup.lock /tmp/cf-dns-speedup-passwall-node-observe.lock; do
  if [ -e "$lock" ]; then flock -n "$lock" -c true; fi
done
before_xray=$(ps w | awk '/[x]ray run -c \/tmp\/etc\/passwall\/acl\/default\/global.json/ {print $1; exit}')
before_cron=$(crontab -l 2>/dev/null || true)
for port in 1070 1041 11400 15353; do netstat -lnptu 2>/dev/null | grep -Eq "[:.]$port[[:space:]]"; done
stamp=$(date +%Y%m%d-%H%M%S)
backup="/root/openwrt-backup/cfip-runtime-health-fix-$stamp"
mkdir -p "$backup"
chmod 700 "$backup"
cp -p "$app/cf-dns-speedup.sh" "$backup/cf-dns-speedup.sh"
chmod 600 "$backup/cf-dns-speedup.sh"
printf '%s  %s\n' "$old_sha" cf-dns-speedup.sh >"$backup/SHA256SUMS"
(cd "$app" && sha256sum -c "$backup/SHA256SUMS") >/dev/null
echo "VM36_RUNTIME_HEALTH_STEP=backup_ok"
rm -rf "$stage"
mkdir -p "$stage"
chmod 700 "$stage"
printf '%s' '__SCRIPT_B64__' | base64 -d | gzip -dc >"$stage/cf-dns-speedup.sh"
chmod 700 "$stage/cf-dns-speedup.sh"
test "$(sha256sum "$stage/cf-dns-speedup.sh" | awk '{print $1}')" = "$new_sha"
bash -n "$stage/cf-dns-speedup.sh"
echo "VM36_RUNTIME_HEALTH_STEP=stage_ok"
cp -p "$stage/cf-dns-speedup.sh" "$app/cf-dns-speedup.sh.new"
chmod 700 "$app/cf-dns-speedup.sh.new"
mv -f "$app/cf-dns-speedup.sh.new" "$app/cf-dns-speedup.sh"
installed=1
test "$(sha256sum "$app/cf-dns-speedup.sh" | awk '{print $1}')" = "$new_sha"
bash -n "$app/cf-dns-speedup.sh"
echo "VM36_RUNTIME_HEALTH_STEP=installed"
post=$stage/postflight.out
(cd "$app" && ./cf-dns-speedup.sh passwall-node-degradation) >"$post" 2>&1
cat "$post"
grep -Eq '^runtime_fallback[[:space:]]+auto\.greentraceifm\.top[[:space:]]+' "$post"
after_xray=$(ps w | awk '/[x]ray run -c \/tmp\/etc\/passwall\/acl\/default\/global.json/ {print $1; exit}')
after_cron=$(crontab -l 2>/dev/null || true)
test "$before_xray" = "$after_xray"
test "$before_cron" = "$after_cron"
for port in 1070 1041 11400 15353; do netstat -lnptu 2>/dev/null | grep -Eq "[:.]$port[[:space:]]"; done
trap - EXIT INT TERM
printf 'VM36_RUNTIME_HEALTH=PASS\n'
printf 'VM36_RUNTIME_HEALTH_BACKUP=%s\n' "$backup"
printf 'VM36_RUNTIME_HEALTH_SHA=%s\n' "$new_sha"
printf 'VM36_PASSWALL_RESTART=0\nVM36_DNS_CHANGED=0\nVM36_CRON_CHANGED=0\nVM36_CLOUDFLARE_WRITE=0\n'
cleanup
'@

    $remote = $remote.Replace('__OLD_SHA__', $expectedOldSha)
    $remote = $remote.Replace('__NEW_SHA__', $newSha)
    $remote = $remote.Replace('__SCRIPT_B64__', $scriptB64)
    $remote = $remote.TrimStart([char]0xFEFF, [char]0x0D, [char]0x0A)
    [IO.File]::WriteAllBytes($localPayload, [Text.Encoding]::ASCII.GetBytes($remote))

    & $scp @($sshOptions + @($localPayload, ("{0}:{1}" -f $openClaw, $remotePayload))) 2>&1
    if ($LASTEXITCODE -ne 0) { throw 'Upload to .140 failed; VM36 was not changed.' }
    $remoteCommand = "cat '$remotePayload' | $vm36Tool --stdin; rc=`$?; rm -f '$remotePayload'; exit `$rc"
    $output = @(& $ssh @sshOptions $openClaw $remoteCommand 2>&1)
    $output | ForEach-Object { Write-Output "$_" }
    if ($LASTEXITCODE -ne 0) { throw 'VM36 deployment or postflight failed.' }
}
finally {
    Remove-Item -LiteralPath $localPayload, $compressed -Force -ErrorAction SilentlyContinue
    & $ssh @sshOptions $openClaw "rm -f '$remotePayload'" 2>$null | Out-Null
}
