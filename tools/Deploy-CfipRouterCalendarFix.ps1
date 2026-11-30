$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
try { chcp 65001 > $null } catch {}
$utf8 = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8
if (Get-Variable PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}

$root = Split-Path -Parent $PSScriptRoot
$gatePath = Join-Path $root 'router-candidate-gate.sh'
$testPath = Join-Path $root 'tests\test-router-candidate-gate.sh'
$identity = Join-Path $env:USERPROFILE '.ssh\openclaw_ubuntu_20261003'
$knownHosts = Join-Path $env:USERPROFILE '.ssh\known_hosts'
$ssh = (Get-Command ssh.exe -ErrorAction Stop).Source
$scp = (Get-Command scp.exe -ErrorAction Stop).Source
$openClaw = 'ubuntu@192.168.1.140'
$vm36Tool = '/home/ubuntu/.openclaw/tools/cfip-vm36-ssh.sh'
$expectedOldGate = 'f0a9153f574e0c807cf3873eb00d07eb0b8c482b75264e2450aec9f9b12e90ec'
$testOnly = $args -contains '--test-only'

foreach ($path in @($gatePath, $testPath, $identity, $knownHosts)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required file is missing: $path"
    }
}

function Get-Sha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

$newGateSha = Get-Sha256 $gatePath
if ($newGateSha -eq $expectedOldGate) {
    throw 'Local router-candidate-gate.sh is not the calendar-continuity fix.'
}
Write-Output "ROUTER_GATE_NEW_SHA256=$newGateSha"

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

$gateB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($gatePath))
$testB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($testPath))
$remote = @'
set -eu
umask 077
app=/root/cf-dns-speedup
stage="$(mktemp -d /tmp/cfip-router-calendar.XXXXXX)"
backup=""
installed=0

cleanup() {
  case "$stage" in
    /tmp/cfip-router-calendar.*) rm -rf "$stage" ;;
    *) return 1 ;;
  esac
}

rollback_on_failure() {
  rc=$?
  trap - EXIT INT TERM
  if [ "$rc" -ne 0 ] && [ "$installed" -eq 1 ] && [ -n "$backup" ]; then
    cp -p "$backup/router-candidate-gate.sh" "$app/router-candidate-gate.sh.rollback.$$"
    chmod 700 "$app/router-candidate-gate.sh.rollback.$$"
    mv -f "$app/router-candidate-gate.sh.rollback.$$" "$app/router-candidate-gate.sh"
    echo "CFIP_ROUTER_CALENDAR_ROLLBACK=restored" >&2
  fi
  cleanup
  exit "$rc"
}
trap rollback_on_failure EXIT INT TERM

mkdir -p "$stage/tests"
chmod 700 "$stage" "$stage/tests"
printf '%s' '__GATE_B64__' | base64 -d >"$stage/router-candidate-gate.sh"
printf '%s' '__TEST_B64__' | base64 -d >"$stage/tests/test-router-candidate-gate.sh"
chmod 700 "$stage/router-candidate-gate.sh"
chmod 700 "$stage/tests/test-router-candidate-gate.sh"
test "$(sha256sum "$stage/router-candidate-gate.sh" | awk '{print $1}')" = '__NEW_GATE_SHA__'
bash -n "$stage/router-candidate-gate.sh"
bash -n "$stage/tests/test-router-candidate-gate.sh"
bash "$stage/tests/test-router-candidate-gate.sh"

snapshot_pids() {
  pidof xray 2>/dev/null | tr ' ' '\n' | sed '/^$/d' | sort -n
}
snapshot_listeners() {
  netstat -lntp 2>/dev/null | awk 'NR > 2 && /xray/ {print $4 "|" $7}' | sort
}
snapshot_dns() {
  for name in auto.greentraceifm.top auto1.greentraceifm.top auto2.greentraceifm.top auto3.greentraceifm.top auto4.greentraceifm.top; do
    for server in 127.0.0.1 192.168.1.1; do
      answer=$(nslookup "$name" "$server" 2>&1 | awk '/^Address [0-9]*: / {a=$3} /^Address: / {a=$2} END {if (a != "") print a; else print "NO_ANSWER"}')
      printf '%s\t%s\t%s\n' "$name" "$server" "$answer"
    done
  done
}
http_gate() {
  attempt=1
  while [ "$attempt" -le 3 ]; do
    google="$(curl -4 -L -sS -o /dev/null --connect-timeout 8 --max-time 15 -w '%{http_code}' https://www.google.com/generate_204 || true)"
    youtube="$(curl -4 -L -sS -o /dev/null --connect-timeout 8 --max-time 15 -w '%{http_code}' https://www.youtube.com/generate_204 || true)"
    if [ "$google" = 204 ] && [ "$youtube" = 204 ]; then return 0; fi
    echo "CFIP_HTTP_GATE_ATTEMPT=$attempt GOOGLE=$google YOUTUBE=$youtube" >&2
    [ "$attempt" -lt 3 ] || return 1
    sleep 2
    attempt=$((attempt + 1))
  done
}

exec 7>/tmp/cf-dns-speedup.lock
flock -n 7
exec 8>/tmp/cfip-candidate-gate.lock
flock -n 8
exec 9>/tmp/cfip-sidecar-auto-sync.lock
flock -n 9
exec 10>/tmp/cf-dns-speedup-passwall-node-observe.lock
flock -n 10

baseline_pids="$(snapshot_pids)"
baseline_listeners="$(snapshot_listeners)"
baseline_passwall="$(sha256sum /etc/config/passwall | awk '{print $1}')"
baseline_cron="$( (crontab -l 2>/dev/null || true) | sha256sum | awk '{print $1}')"
baseline_report="$(sha256sum "$app/sidecar-auto-sync.latest.tsv" | awk '{print $1}')"
snapshot_dns >"$stage/dns.before"
test -n "$baseline_pids"
test -n "$baseline_listeners"
for port in 1070 1041 11400 15353; do
  netstat -lntp 2>/dev/null | grep -Eq "[:.]$port[[:space:]]"
done
http_gate

if [ '__TEST_ONLY__' = 1 ]; then
  echo CFIP_ROUTER_CALENDAR_BUSYBOX_TEST=PASS
  exit 0
fi

test "$(sha256sum "$app/router-candidate-gate.sh" | awk '{print $1}')" = '__OLD_GATE_SHA__'

backup="/root/openwrt-backup/cfip-router-calendar-fix-$(date +%Y%m%d-%H%M%S)-$$"
mkdir -p "$backup"
chmod 700 "$backup"
cp -p "$app/router-candidate-gate.sh" "$backup/router-candidate-gate.sh"
chmod 600 "$backup/router-candidate-gate.sh"
sha256sum "$backup/router-candidate-gate.sh" >"$backup/SHA256SUMS"
sha256sum -c "$backup/SHA256SUMS" >/dev/null
echo CFIP_ROUTER_CALENDAR_STEP=backup_ok

cp -p "$stage/router-candidate-gate.sh" "$app/router-candidate-gate.sh.new"
chmod 700 "$app/router-candidate-gate.sh.new"
test "$(sha256sum "$app/router-candidate-gate.sh.new" | awk '{print $1}')" = '__NEW_GATE_SHA__'
mv -f "$app/router-candidate-gate.sh.new" "$app/router-candidate-gate.sh"
installed=1

bash -n "$app/router-candidate-gate.sh"
test "$(sha256sum "$app/router-candidate-gate.sh" | awk '{print $1}')" = '__NEW_GATE_SHA__'
test "$(snapshot_pids)" = "$baseline_pids"
test "$(snapshot_listeners)" = "$baseline_listeners"
test "$(sha256sum /etc/config/passwall | awk '{print $1}')" = "$baseline_passwall"
test "$( (crontab -l 2>/dev/null || true) | sha256sum | awk '{print $1}')" = "$baseline_cron"
test "$(sha256sum "$app/sidecar-auto-sync.latest.tsv" | awk '{print $1}')" = "$baseline_report"
snapshot_dns >"$stage/dns.after"
cmp -s "$stage/dns.before" "$stage/dns.after"
http_gate

installed=0
echo CFIP_ROUTER_CALENDAR_DEPLOY=PASS
echo CFIP_ROUTER_CALENDAR_BACKUP="$backup"
echo CFIP_ROUTER_CALENDAR_SHA256='__NEW_GATE_SHA__'
echo CFIP_PASSWALL_RESTARTED=0
echo CFIP_CRON_CHANGED=0
echo CFIP_DNS_CHANGED=0
echo CFIP_CLOUDFLARE_WRITE=0
echo CFIP_SYNC_MANUALLY_RUN=0
'@

$remote = $remote.Replace('__GATE_B64__', $gateB64)
$remote = $remote.Replace('__TEST_B64__', $testB64)
$remote = $remote.Replace('__OLD_GATE_SHA__', $expectedOldGate)
$remote = $remote.Replace('__NEW_GATE_SHA__', $newGateSha)
$remote = $remote.Replace('__TEST_ONLY__', [int]$testOnly)
$remote = $remote.TrimStart([char]0xFEFF, [char]0x0D, [char]0x0A)

$localPayload = Join-Path $env:TEMP ("cfip-router-calendar-" + [guid]::NewGuid().ToString('N') + '.sh')
$remotePayload = '/tmp/cfip-router-calendar-' + [guid]::NewGuid().ToString('N') + '.sh'
try {
    [IO.File]::WriteAllBytes($localPayload, [Text.Encoding]::ASCII.GetBytes($remote))
    $scpArgs = $sshOptions + @($localPayload, ("{0}:{1}" -f $openClaw, $remotePayload))
    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $upload = @(& $scp @scpArgs 2>&1)
        $uploadCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    if ($uploadCode -ne 0) {
        $upload | ForEach-Object { Write-Output "$_" }
        throw 'Upload to .140 failed; VM36 was not changed.'
    }
    $command = "cat '$remotePayload' | $vm36Tool --stdin; rc=`$?; rm -f '$remotePayload'; exit `$rc"
    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $output = @(& $ssh @sshOptions $openClaw $command 2>&1)
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    $output | ForEach-Object { Write-Output "$_" }
    if ($exitCode -ne 0) {
        throw "VM36 fixed-entry command failed with exit code $exitCode."
    }
}
finally {
    Remove-Item -LiteralPath $localPayload -Force -ErrorAction SilentlyContinue
    & $ssh @sshOptions $openClaw "rm -f '$remotePayload'" 2>$null | Out-Null
}
