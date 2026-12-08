$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
try { chcp 65001 > $null } catch {}
$utf8 = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8

$root = Split-Path -Parent $PSScriptRoot
$scriptPath = Join-Path $root 'cf-dns-speedup.sh'
$identity = Join-Path $env:USERPROFILE '.ssh\openclaw_ubuntu_20261003'
$knownHosts = Join-Path $env:USERPROFILE '.ssh\known_hosts'
$ssh = (Get-Command ssh.exe -ErrorAction Stop).Source
$scp = (Get-Command scp.exe -ErrorAction Stop).Source
$openClaw = 'ubuntu@192.168.1.140'
$vm36Tool = '/home/ubuntu/.openclaw/tools/cfip-vm36-ssh.sh'
$expectedOldSha = 'ff135c70018cfcc4d4687570184771e607fc77eda7f34906fa1caf610709d15a'

foreach ($path in @($scriptPath, $identity, $knownHosts)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required file is missing: $path"
    }
}

function Get-Sha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

$newSha = Get-Sha256 $scriptPath
Write-Output "cf-dns-speedup.sh=$newSha"
if ($newSha -eq $expectedOldSha) {
    throw 'Local cf-dns-speedup.sh still matches the production version.'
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
    throw 'VM36 protected-key preflight failed; VM36 was not changed.'
}
$check | ForEach-Object { Write-Output "$_" }

$scriptB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($scriptPath))
$remote = @'
set -eu
umask 077
app=/root/cf-dns-speedup
old_sha=__OLD_SHA__
new_sha=__NEW_SHA__
stage=/tmp/cfip-passwall-runtime-mapping-stage
backup=""
installed=0
rollback_failed=0

cleanup() { rm -rf "$stage"; }
rollback() {
  rc=$?
  trap - EXIT INT TERM
  if [ "$rc" -ne 0 ] && [ "$installed" -eq 1 ] && [ -n "$backup" ]; then
    if ! cp -p "$backup/cf-dns-speedup.sh" "$app/cf-dns-speedup.sh" \
      || ! chmod 700 "$app/cf-dns-speedup.sh" \
      || [ "$(sha256sum "$app/cf-dns-speedup.sh" | awk '{print $1}')" != "$old_sha" ]; then
      rollback_failed=1
      printf 'VM36_RUNTIME_MAPPING_ROLLBACK=FAILED:%s\n' "$backup" >&2
    else
      printf 'VM36_RUNTIME_MAPPING_ROLLBACK=PASS:%s\n' "$backup" >&2
    fi
  fi
  cleanup
  if [ "$rollback_failed" -eq 1 ]; then exit 90; fi
  exit "$rc"
}
trap rollback EXIT INT TERM

test -d "$app"
test "$(sha256sum "$app/cf-dns-speedup.sh" | awk '{print $1}')" = "$old_sha"
for lock in /tmp/cfip-sidecar-auto-sync.lock /tmp/cfip-candidate-gate.lock /tmp/cf-dns-speedup.lock /tmp/cf-dns-speedup-passwall-node-observe.lock; do
  if [ -L "$lock" ] || { [ -e "$lock" ] && [ ! -f "$lock" ]; }; then
    echo "VM36_RUNTIME_MAPPING_BLOCKED=unsafe_lock_path:$lock" >&2
    exit 1
  fi
done
exec 7>/tmp/cfip-sidecar-auto-sync.lock
flock -n 7
exec 8>/tmp/cfip-candidate-gate.lock
flock -n 8
exec 9>/tmp/cf-dns-speedup.lock
flock -n 9
exec 10>/tmp/cf-dns-speedup-passwall-node-observe.lock
flock -n 10

before_xray=$(pidof xray 2>/dev/null | tr ' ' '\n' | sed '/^$/d' | sort -n)
before_passwall=$(sha256sum /etc/config/passwall 2>/dev/null | awk '{print $1}')
before_cron=$(crontab -l 2>/dev/null || true)
for port in 1070 1041 11400 15353; do
  netstat -lnptu 2>/dev/null | grep -Eq "[:.]$port[[:space:]]"
done

rm -rf "$stage"
mkdir -p "$stage"
chmod 700 "$stage"
printf '%s' '__SCRIPT_B64__' | base64 -d >"$stage/cf-dns-speedup.sh"
chmod 700 "$stage/cf-dns-speedup.sh"
test "$(sha256sum "$stage/cf-dns-speedup.sh" | awk '{print $1}')" = "$new_sha"
bash -n "$stage/cf-dns-speedup.sh"
echo VM36_RUNTIME_MAPPING_STEP=stage_ok

backup="/root/openwrt-backup/cfip-passwall-runtime-mapping-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$backup"
chmod 700 "$backup"
cp -p "$app/cf-dns-speedup.sh" "$backup/cf-dns-speedup.sh"
chmod 600 "$backup/cf-dns-speedup.sh"
printf '%s  %s\n' "$old_sha" cf-dns-speedup.sh >"$backup/SHA256SUMS"
(cd "$backup" && sha256sum -c SHA256SUMS) >/dev/null
echo VM36_RUNTIME_MAPPING_STEP=backup_ok

cp -p "$stage/cf-dns-speedup.sh" "$app/cf-dns-speedup.sh.new"
chmod 700 "$app/cf-dns-speedup.sh.new"
mv -f "$app/cf-dns-speedup.sh.new" "$app/cf-dns-speedup.sh"
installed=1
test "$(sha256sum "$app/cf-dns-speedup.sh" | awk '{print $1}')" = "$new_sha"
bash -n "$app/cf-dns-speedup.sh"
echo VM36_RUNTIME_MAPPING_STEP=installed

post="$stage/postflight.out"
flock -u 9
exec 9>&-
(cd "$app" && CFST_PASSWALL_NODE_APPLY=0 ./cf-dns-speedup.sh passwall-node-benchmark) >"$post" 2>&1
cat "$post"
grep -qx 'source=runtime_mapped' "$post"
grep -q '^status=readonly_current_only$' "$post"
exec 9>/tmp/cf-dns-speedup.lock
flock -n 9

after_xray=$(pidof xray 2>/dev/null | tr ' ' '\n' | sed '/^$/d' | sort -n)
after_passwall=$(sha256sum /etc/config/passwall 2>/dev/null | awk '{print $1}')
after_cron=$(crontab -l 2>/dev/null || true)
test "$before_xray" = "$after_xray"
test "$before_passwall" = "$after_passwall"
test "$before_cron" = "$after_cron"
for port in 1070 1041 11400 15353; do
  netstat -lnptu 2>/dev/null | grep -Eq "[:.]$port[[:space:]]"
done

trap - EXIT INT TERM
cleanup
printf 'VM36_RUNTIME_MAPPING=PASS\n'
printf 'VM36_RUNTIME_MAPPING_BACKUP=%s\n' "$backup"
printf 'VM36_RUNTIME_MAPPING_SHA=%s\n' "$new_sha"
printf 'VM36_PASSWALL_RESTARTED=0\nVM36_DNS_CHANGED=0\nVM36_CRON_CHANGED=0\nVM36_CLOUDFLARE_WRITE=0\n'
'@

$remote = $remote.Replace('__OLD_SHA__', $expectedOldSha)
$remote = $remote.Replace('__NEW_SHA__', $newSha)
$remote = $remote.Replace('__SCRIPT_B64__', $scriptB64)
$remote = $remote.TrimStart([char]0xFEFF, [char]0x0D, [char]0x0A)

$localPayload = Join-Path $env:TEMP ("cfip-passwall-runtime-mapping-" + [guid]::NewGuid().ToString('N') + '.sh')
$remotePayload = '/tmp/cfip-passwall-runtime-mapping-' + [guid]::NewGuid().ToString('N') + '.sh'
try {
    [IO.File]::WriteAllBytes($localPayload, [Text.Encoding]::ASCII.GetBytes($remote))
    & $scp @($sshOptions + @($localPayload, ("{0}:{1}" -f $openClaw, $remotePayload))) 2>&1
    if ($LASTEXITCODE -ne 0) { throw 'Upload to .140 failed; VM36 was not changed.' }
    $command = "cat '$remotePayload' | $vm36Tool --stdin; rc=`$?; rm -f '$remotePayload'; exit `$rc"
    $output = @(& $ssh @sshOptions $openClaw $command 2>&1)
    $exitCode = $LASTEXITCODE
    $output | ForEach-Object { Write-Output "$_" }
    if ($exitCode -ne 0) {
        throw "VM36 runtime mapping deployment failed with exit code $exitCode."
    }
}
finally {
    Remove-Item -LiteralPath $localPayload -Force -ErrorAction SilentlyContinue
    & $ssh @sshOptions $openClaw "rm -f '$remotePayload'" 2>$null | Out-Null
}
