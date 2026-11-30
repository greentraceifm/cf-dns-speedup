$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$speedup = Join-Path $root 'cf-dns-speedup.sh'
$identity = Join-Path $env:USERPROFILE '.ssh\openclaw_ubuntu_20261003'
$knownHosts = Join-Path $env:USERPROFILE '.ssh\known_hosts'
$ssh = (Get-Command ssh.exe -ErrorAction Stop).Source
$scp = (Get-Command scp.exe -ErrorAction Stop).Source
$openClaw = 'ubuntu@192.168.1.140'
$vm36Tool = '/home/ubuntu/.openclaw/tools/cfip-vm36-ssh.sh'
$expectedOldSha = '3fcdec7a6eb1c0da699b42fc8efce2abde61500c449b072c87431504c0c4b76b'

foreach ($path in @($speedup, $identity, $knownHosts)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required file is missing: $path"
    }
}

function Get-Sha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

$newSha = Get-Sha256 $speedup
Write-Output "cf-dns-speedup.sh=$newSha"
if ($newSha -eq $expectedOldSha) {
    throw 'Local cf-dns-speedup.sh is still the pre-fix version.'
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

function Invoke-RemotePayload([string]$Text) {
    $localPayload = Join-Path $env:TEMP ("cfip-runtime-fallback-" + [guid]::NewGuid().ToString('N') + '.sh')
    $remotePayload = '/tmp/cfip-runtime-fallback-' + [guid]::NewGuid().ToString('N') + '.sh'
    try {
        [IO.File]::WriteAllBytes($localPayload, [Text.Encoding]::ASCII.GetBytes($Text))
        $scpArgs = $sshOptions + @($localPayload, ("{0}:{1}" -f $openClaw, $remotePayload))
        & $scp @scpArgs 2>&1
        if ($LASTEXITCODE -ne 0) {
            throw 'Upload to .140 failed; VM36 was not contacted.'
        }
        $remoteCommand = "cat '$remotePayload' | $vm36Tool --stdin; rc=`$?; rm -f '$remotePayload'; exit `$rc"
        $remoteOutput = @(& $ssh @sshOptions $openClaw $remoteCommand 2>&1)
        $remoteOutput | ForEach-Object { Write-Output "$_" }
        $exitCode = $LASTEXITCODE
        if ($exitCode -ne 0) {
            throw "VM36 fixed-entry command failed with exit code $exitCode."
        }
    }
    finally {
        Remove-Item -LiteralPath $localPayload -Force -ErrorAction SilentlyContinue
        & $ssh @sshOptions $openClaw "rm -f '$remotePayload'" 2>$null | Out-Null
    }
}

$speedupB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($speedup))
$remote = @'
set -eu
umask 077

app=/root/cf-dns-speedup
old_sha=__OLD_SHA__
new_sha=__NEW_SHA__
stage=/tmp/cfip-passwall-runtime-fallback-stage
backup=""
installed=0
verified=0

cleanup() {
  rm -rf "$stage"
}

rollback() {
  rc=$?
  if [ "$rc" -ne 0 ] && [ "$installed" -eq 1 ] && [ -n "$backup" ]; then
    cp -p "$backup/cf-dns-speedup.sh" "$app/cf-dns-speedup.sh"
    chmod 700 "$app/cf-dns-speedup.sh"
    echo "VM36_RUNTIME_FALLBACK_ROLLBACK=$backup" >&2
  fi
  cleanup
  exit "$rc"
}
trap rollback EXIT INT TERM

test -d "$app"
test "$(sha256sum "$app/cf-dns-speedup.sh" | awk '{print $1}')" = "$old_sha"
if awk_result=$(awk -v speed=2.64 -v min=6.5 'BEGIN { if (speed >= min) print "ok"; else print "degraded" }' 2>&1); then
  printf 'VM36_AWK_PREFLIGHT_OUTPUT=%s\n' "$awk_result"
else
  awk_rc=$?
  printf 'VM36_AWK_PREFLIGHT_ERROR=%s\n' "$awk_result"
  exit "$awk_rc"
fi
test "$awk_result" = degraded
echo "VM36_RUNTIME_FALLBACK_STEP=awk_preflight_ok"

for lock in /tmp/cfip-sidecar-auto-sync.lock /tmp/cfip-candidate-gate.lock /tmp/cf-dns-speedup.lock /tmp/cf-dns-speedup-passwall-node-observe.lock; do
  if [ -e "$lock" ]; then
    flock -n "$lock" -c true
  fi
done

before_tcp=$(uci -q get passwall.@global[0].tcp_node 2>/dev/null || true)
before_xray=$(pidof xray 2>/dev/null | cut -d ' ' -f1)
before_cron=$(crontab -l 2>/dev/null || true)
for port in 1070 1041 11400 15353; do
  netstat -lnptu 2>/dev/null | grep -Eq "[:.]$port[[:space:]]"
done

stamp=$(date +%Y%m%d-%H%M%S)
backup="/root/openwrt-backup/cfip-passwall-runtime-fallback-$stamp"
mkdir -p "$backup"
chmod 700 "$backup"
cp -p "$app/cf-dns-speedup.sh" "$backup/cf-dns-speedup.sh"
chmod 600 "$backup/cf-dns-speedup.sh"
printf '%s  %s\n' "$old_sha" cf-dns-speedup.sh >"$backup/SHA256SUMS"
(cd "$app" && sha256sum -c "$backup/SHA256SUMS") >/dev/null
echo "VM36_RUNTIME_FALLBACK_STEP=backup_ok"

rm -rf "$stage"
mkdir -p "$stage"
chmod 700 "$stage"
printf '%s' '__SCRIPT_B64__' | base64 -d >"$stage/cf-dns-speedup.sh"
chmod 700 "$stage/cf-dns-speedup.sh"
test "$(sha256sum "$stage/cf-dns-speedup.sh" | awk '{print $1}')" = "$new_sha"
bash -n "$stage/cf-dns-speedup.sh"
echo "VM36_RUNTIME_FALLBACK_STEP=stage_ok"

cp -p "$stage/cf-dns-speedup.sh" "$app/cf-dns-speedup.sh.new"
chmod 700 "$app/cf-dns-speedup.sh.new"
mv -f "$app/cf-dns-speedup.sh.new" "$app/cf-dns-speedup.sh"
installed=1
test "$(sha256sum "$app/cf-dns-speedup.sh" | awk '{print $1}')" = "$new_sha"
bash -n "$app/cf-dns-speedup.sh"
echo "VM36_RUNTIME_FALLBACK_STEP=installed"

check="$stage/passwall-node-check.out"
if ! (cd "$app" && ./cf-dns-speedup.sh passwall-node-check) >"$check" 2>&1; then
  cat "$check"
  exit 1
fi
cat "$check"
grep -Eq '^runtime_fallback[[:space:]]+runtime[[:space:]]+auto\.greentraceifm\.top[[:space:]]+unknown' "$app/passwall-node-benchmark.latest.tsv"

after_tcp=$(uci -q get passwall.@global[0].tcp_node 2>/dev/null || true)
after_xray=$(pidof xray 2>/dev/null | cut -d ' ' -f1)
after_cron=$(crontab -l 2>/dev/null || true)
test "$before_tcp" = "$after_tcp"
test "$before_xray" = "$after_xray"
test "$before_cron" = "$after_cron"
for port in 1070 1041 11400 15353; do
  netstat -lnptu 2>/dev/null | grep -Eq "[:.]$port[[:space:]]"
done

verified=1
trap - EXIT INT TERM
printf 'VM36_RUNTIME_FALLBACK=PASS\n'
printf 'VM36_RUNTIME_FALLBACK_BACKUP=%s\n' "$backup"
printf 'VM36_RUNTIME_FALLBACK_SHA=%s\n' "$new_sha"
printf 'VM36_PASSWALL_RESTART=0\nVM36_DNS_CHANGED=0\nVM36_CRON_CHANGED=0\nVM36_CLOUDFLARE_WRITE=0\n'
printf 'PASSWALL_NODE_REPORT_BEGIN\n'
cat "$app/passwall-node-benchmark.latest.tsv"
printf 'PASSWALL_NODE_REPORT_END\n'
'@

$remote = $remote.Replace('__OLD_SHA__', $expectedOldSha)
$remote = $remote.Replace('__NEW_SHA__', $newSha)
$remote = $remote.Replace('__SCRIPT_B64__', $speedupB64)
$remote = $remote.TrimStart([char]0xFEFF, [char]0x0D, [char]0x0A)

Invoke-RemotePayload $remote
