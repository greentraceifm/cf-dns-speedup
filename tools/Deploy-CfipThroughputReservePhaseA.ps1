$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$files = @(
    (Join-Path $root 'cf-dns-speedup.sh'),
    (Join-Path $root 'router-candidate-gate.sh'),
    (Join-Path $root 'sidecar-auto-sync.sh')
)
$testFiles = @(
    (Join-Path $root 'tests\test-sidecar-auto-sync-plan.sh'),
    (Join-Path $root 'tests\test-reserve-sync-integration.sh'),
    (Join-Path $root 'tests\test-router-candidate-gate.sh'),
    (Join-Path $root 'tests\test-passwall-path-audit.sh'),
    (Join-Path $root 'tests\test-emergency-reserve.sh'),
    (Join-Path $root 'tests\assert-real-flock.sh'),
    (Join-Path $root 'tests\test-main-project-lock.sh'),
    (Join-Path $root 'tests\test-lock-coordination.sh'),
    (Join-Path $root 'tests\test-sidecar-gate-lock-bridge.sh')
)
$testAssets = @((Join-Path $root 'sidecar-auto-sync.example.env'))
$identity = Join-Path $env:USERPROFILE '.ssh\openclaw_ubuntu_20261003'
$knownHosts = Join-Path $env:USERPROFILE '.ssh\known_hosts'
$ssh = (Get-Command ssh.exe -ErrorAction Stop).Source
$scp = (Get-Command scp.exe -ErrorAction Stop).Source
$openClaw = 'ubuntu@192.168.1.140'
$vm36Tool = '/home/ubuntu/.openclaw/tools/cfip-vm36-ssh.sh'
$expectedOld = @{
    'cf-dns-speedup.sh' = 'ff135c70018cfcc4d4687570184771e607fc77eda7f34906fa1caf610709d15a'
    'router-candidate-gate.sh' = '70c22067c456abcb9f659625b1012cd68cbdff086b74661fa700cb7bb926793b'
    'sidecar-auto-sync.sh' = '00f3b9258f6c90e0d74345ab2d4ff6115fa493f4709f3b715b887db6a0eb5f4e'
}

foreach ($path in ($files + $testFiles + $testAssets + @($identity, $knownHosts))) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required file is missing: $path"
    }
}

function Get-Sha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

$sha = @{}
foreach ($path in $files) {
    $sha[(Split-Path -Leaf $path)] = Get-Sha256 $path
    Write-Output "$(Split-Path -Leaf $path)=$($sha[(Split-Path -Leaf $path)])"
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
    $localPayload = Join-Path $env:TEMP ("cfip-throughput-reserve-" + [guid]::NewGuid().ToString('N') + '.sh')
    $remotePayload = '/tmp/cfip-throughput-reserve-' + [guid]::NewGuid().ToString('N') + '.sh'
    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        [IO.File]::WriteAllBytes($localPayload, [Text.Encoding]::ASCII.GetBytes($Text))
        $scpOutput = @(& $scp ($sshOptions + @($localPayload, ("{0}:{1}" -f $openClaw, $remotePayload))) 2>&1)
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

$encoded = @{}
foreach ($path in $files) {
    $encoded[(Split-Path -Leaf $path)] = [Convert]::ToBase64String([IO.File]::ReadAllBytes($path))
}
foreach ($path in $testFiles) {
    $encoded[(Split-Path -Leaf $path)] = [Convert]::ToBase64String([IO.File]::ReadAllBytes($path))
}
foreach ($path in $testAssets) {
    $encoded[(Split-Path -Leaf $path)] = [Convert]::ToBase64String([IO.File]::ReadAllBytes($path))
}

$remote = @'
set -eu
umask 077

app=/root/cf-dns-speedup
stage=/tmp/cfip-throughput-reserve-stage-$$-$(date +%s)
stage_created=0
backup=""
installed=0
LAST_STAGE=bootstrap
old_speedup='__OLD_CF_DNS_SPEEDUP_SHA__'
old_gate='__OLD_ROUTER_GATE_SHA__'
old_sync='__OLD_SIDECAR_SYNC_SHA__'

cleanup() {
  if [ "$stage_created" -eq 1 ] && [ -n "$stage" ] && [ -d "$stage" ]; then
    rm -rf "$stage"
  fi
}
rollback() {
  rc=$?
  rollback_failed=0
  trap - 0 INT TERM
  if [ "$rc" -ne 0 ]; then
    printf 'VM36_THROUGHPUT_RESERVE_FAILURE_RC=%s\n' "$rc" >&2
    printf 'VM36_THROUGHPUT_RESERVE_FAILURE_STAGE=%s\n' "$LAST_STAGE" >&2
  fi
  if [ "$rc" -ne 0 ] && [ "$installed" -eq 1 ] && [ -n "$backup" ]; then
    LAST_STAGE=rollback
    for file in cf-dns-speedup.sh router-candidate-gate.sh sidecar-auto-sync.sh; do
      if ! cp -p "$backup/$file" "$app/$file" || ! chmod 700 "$app/$file"; then
        rollback_failed=1
      fi
    done
    if [ "$rollback_failed" -eq 0 ]; then
      echo "VM36_THROUGHPUT_RESERVE_ROLLBACK=PASS:$backup" >&2
    else
      echo "VM36_THROUGHPUT_RESERVE_ROLLBACK=FAILED:$backup" >&2
    fi
  fi
  cleanup
  if [ "$rollback_failed" -eq 1 ]; then
    exit 90
  fi
  exit "$rc"
}
trap rollback 0
trap 'LAST_STAGE=signal_int; exit 130' INT
trap 'LAST_STAGE=signal_term; exit 143' TERM

LAST_STAGE=app_preflight
test -d "$app"
for file in cf-dns-speedup.sh router-candidate-gate.sh sidecar-auto-sync.sh; do
  test -x "$app/$file"
done
test "$(sha256sum "$app/cf-dns-speedup.sh" | awk '{print $1}')" = "$old_speedup"
test "$(sha256sum "$app/router-candidate-gate.sh" | awk '{print $1}')" = "$old_gate"
test "$(sha256sum "$app/sidecar-auto-sync.sh" | awk '{print $1}')" = "$old_sync"

reserve_values=""
LAST_STAGE=reserve_disabled_preflight
if [ -r "$app/sidecar-auto-sync.env" ]; then
  reserve_values="$(awk -F= '$1 == "CFIP_AUTO_SYNC_RESERVE_ENABLED" {gsub(/[[:space:]\047\042]/, "", $2); print $2}' "$app/sidecar-auto-sync.env")"
fi
case "$reserve_values" in
  ""|0) ;;
  *) echo "VM36 reserve flag is not safely disabled" >&2; exit 1 ;;
esac
echo "VM36_THROUGHPUT_RESERVE_STEP=reserve_disabled_preflight"

LAST_STAGE=lock_sidecar_auto_sync
exec 7>/tmp/cfip-sidecar-auto-sync.lock
flock -n 7
LAST_STAGE=lock_candidate_gate
exec 8>/tmp/cfip-candidate-gate.lock
flock -n 8
LAST_STAGE=lock_cf_dns_speedup
exec 9>/tmp/cf-dns-speedup.lock
flock -n 9
LAST_STAGE=lock_passwall_observe
exec 10>/tmp/cf-dns-speedup-passwall-node-observe.lock
flock -n 10

snapshot_xray_pids() { pidof xray 2>/dev/null | tr ' ' '\n' | sed '/^$/d' | sort -n; }
snapshot_listeners() { netstat -lntp 2>/dev/null | awk 'NR > 2 && /xray/ {print $4 "|" $7}' | sort; }
snapshot_dns() {
  for name in auto auto1 auto2 auto3 auto4; do
    value="$(nslookup "$name.greentraceifm.top" 127.0.0.1 2>/dev/null | awk '
      /^Name:[[:space:]]/ {seen_name=1; next}
      seen_name && /^Address([[:space:]][0-9]+)?:[[:space:]]/ {
        sub(/^Address([[:space:]][0-9]+)?:[[:space:]]*/, "", $0)
        print
        exit
      }
    ' || true)"
    printf '%s\t%s\n' "$name" "$value"
    printf '%s\n' "$value" | awk -F. 'NF != 4 {exit 1} {for(i=1;i<=4;i++) if($i !~ /^[0-9]+$/ || $i+0>255) exit 1}'
  done
}
http_gate() {
  test "$(curl -4 -L -sS -o /dev/null --connect-timeout 8 --max-time 15 -w '%{http_code}' https://www.google.com/generate_204)" = 204
  test "$(curl -4 -L -sS -o /dev/null --connect-timeout 8 --max-time 15 -w '%{http_code}' https://www.youtube.com/generate_204)" = 204
}

baseline_pids="$(snapshot_xray_pids)"
baseline_listeners="$(snapshot_listeners)"
LAST_STAGE=baseline_runtime_snapshot
baseline_passwall="$(sha256sum /etc/config/passwall 2>/dev/null | awk '{print $1}')"
baseline_cron="$( (crontab -l 2>/dev/null || true) | sha256sum | awk '{print $1}')"
baseline_dns="$stage/baseline-dns.tsv"
mkdir "$stage"
stage_created=1
LAST_STAGE=baseline_dns_snapshot
snapshot_dns >"$baseline_dns"
test -n "$baseline_pids"
test -n "$baseline_listeners"
for port in 1070 1041 11400 15353; do
  netstat -lntp 2>/dev/null | grep -Eq "[:.]$port[[:space:]]"
done
http_gate
LAST_STAGE=runtime_gate_complete
echo "VM36_THROUGHPUT_RESERVE_STEP=runtime_gate_ok"

LAST_STAGE=stage_payload_decode
mkdir -p "$stage/tests"
printf '%s' '__CF_DNS_SPEEDUP_B64__' | base64 -d >"$stage/cf-dns-speedup.sh"
printf '%s' '__ROUTER_GATE_B64__' | base64 -d >"$stage/router-candidate-gate.sh"
printf '%s' '__SIDECAR_SYNC_B64__' | base64 -d >"$stage/sidecar-auto-sync.sh"
printf '%s' '__SYNC_TEST_B64__' | base64 -d >"$stage/tests/test-sidecar-auto-sync-plan.sh"
printf '%s' '__RESERVE_TEST_B64__' | base64 -d >"$stage/tests/test-reserve-sync-integration.sh"
printf '%s' '__GATE_TEST_B64__' | base64 -d >"$stage/tests/test-router-candidate-gate.sh"
printf '%s' '__PATH_AUDIT_TEST_B64__' | base64 -d >"$stage/tests/test-passwall-path-audit.sh"
printf '%s' '__RESERVE_STATE_TEST_B64__' | base64 -d >"$stage/tests/test-emergency-reserve.sh"
printf '%s' '__ASSERT_FLOCK_B64__' | base64 -d >"$stage/tests/assert-real-flock.sh"
printf '%s' '__MAIN_LOCK_TEST_B64__' | base64 -d >"$stage/tests/test-main-project-lock.sh"
printf '%s' '__LOCK_COORDINATION_TEST_B64__' | base64 -d >"$stage/tests/test-lock-coordination.sh"
printf '%s' '__LOCK_BRIDGE_TEST_B64__' | base64 -d >"$stage/tests/test-sidecar-gate-lock-bridge.sh"
printf '%s' '__SYNC_CONFIG_FIXTURE_B64__' | base64 -d >"$stage/sidecar-auto-sync.example.env"
chmod 700 "$stage"/*.sh "$stage/tests"/*.sh
LAST_STAGE=stage_shell_syntax
for file in cf-dns-speedup.sh router-candidate-gate.sh sidecar-auto-sync.sh; do
  bash -n "$stage/$file"
done
LAST_STAGE=stage_test_sync_plan
bash "$stage/tests/test-sidecar-auto-sync-plan.sh"
LAST_STAGE=stage_test_reserve_integration
bash "$stage/tests/test-reserve-sync-integration.sh"
LAST_STAGE=stage_test_candidate_gate
for test_file in test-router-candidate-gate.sh test-passwall-path-audit.sh test-emergency-reserve.sh; do
  bash "$stage/tests/$test_file"
done
export CFIP_REQUIRE_REAL_FLOCK=1
LAST_STAGE=stage_test_main_lock
bash "$stage/tests/test-main-project-lock.sh"
LAST_STAGE=stage_test_lock_coordination
bash "$stage/tests/test-lock-coordination.sh"
LAST_STAGE=stage_test_lock_bridge
bash "$stage/tests/test-sidecar-gate-lock-bridge.sh"
LAST_STAGE=stage_tests_complete
echo "VM36_THROUGHPUT_RESERVE_STEP=stage_tests_ok"

LAST_STAGE=backup_create
backup="/root/openwrt-backup/cfip-throughput-reserve-phase-a-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$backup"
chmod 700 "$backup"
for file in cf-dns-speedup.sh router-candidate-gate.sh sidecar-auto-sync.sh; do
  cp -p "$app/$file" "$backup/$file"
  chmod 600 "$backup/$file"
done
(cd "$backup" && sha256sum *.sh > SHA256SUMS)
(cd "$backup" && sha256sum -c SHA256SUMS) >/dev/null
LAST_STAGE=backup_verified
echo "VM36_THROUGHPUT_RESERVE_STEP=backup_ok"

installed=1
LAST_STAGE=install_script_files
for file in cf-dns-speedup.sh router-candidate-gate.sh sidecar-auto-sync.sh; do
  cp -p "$stage/$file" "$app/$file.new"
  chmod 700 "$app/$file.new"
done
mv -f "$app/cf-dns-speedup.sh.new" "$app/cf-dns-speedup.sh"
mv -f "$app/router-candidate-gate.sh.new" "$app/router-candidate-gate.sh"
mv -f "$app/sidecar-auto-sync.sh.new" "$app/sidecar-auto-sync.sh"

LAST_STAGE=verify_installed_hashes
test "$(sha256sum "$app/cf-dns-speedup.sh" | awk '{print $1}')" = '__CF_DNS_SPEEDUP_SHA__'
test "$(sha256sum "$app/router-candidate-gate.sh" | awk '{print $1}')" = '__ROUTER_GATE_SHA__'
test "$(sha256sum "$app/sidecar-auto-sync.sh" | awk '{print $1}')" = '__SIDECAR_SYNC_SHA__'
for file in cf-dns-speedup.sh router-candidate-gate.sh sidecar-auto-sync.sh; do
  LAST_STAGE=verify_installed_syntax
  bash -n "$app/$file"
done

LAST_STAGE=verify_xray_unchanged
test "$(snapshot_xray_pids)" = "$baseline_pids"
LAST_STAGE=verify_listeners_unchanged
test "$(snapshot_listeners)" = "$baseline_listeners"
LAST_STAGE=verify_passwall_unchanged
test "$(sha256sum /etc/config/passwall 2>/dev/null | awk '{print $1}')" = "$baseline_passwall"
LAST_STAGE=verify_cron_unchanged
test "$( (crontab -l 2>/dev/null || true) | sha256sum | awk '{print $1}')" = "$baseline_cron"
for port in 1070 1041 11400 15353; do
  netstat -lntp 2>/dev/null | grep -Eq "[:.]$port[[:space:]]"
done
after_dns="$stage/after-dns.tsv"
LAST_STAGE=verify_dns_unchanged
snapshot_dns >"$after_dns"
cmp -s "$baseline_dns" "$after_dns"
LAST_STAGE=verify_http
http_gate

reserve_values=""
LAST_STAGE=verify_reserve_disabled
if [ -r "$app/sidecar-auto-sync.env" ]; then
  reserve_values="$(awk -F= '$1 == "CFIP_AUTO_SYNC_RESERVE_ENABLED" {gsub(/[[:space:]\047\042]/, "", $2); print $2}' "$app/sidecar-auto-sync.env")"
fi
case "$reserve_values" in
  ""|0) ;;
  *) echo "VM36 reserve flag changed during deployment" >&2; exit 1 ;;
esac

installed=0
LAST_STAGE=complete
echo "VM36_THROUGHPUT_RESERVE=PASS"
echo "VM36_THROUGHPUT_RESERVE_BACKUP=$backup"
echo "VM36_PASSWALL_RESTART=0"
echo "VM36_DNS_CHANGED=0"
echo "VM36_CRON_CHANGED=0"
echo "VM36_CLOUDFLARE_WRITE=0"
echo "VM36_RESERVE_ENABLED=0"
'@

$remote = $remote.Replace('__CF_DNS_SPEEDUP_B64__', $encoded['cf-dns-speedup.sh'])
$remote = $remote.Replace('__ROUTER_GATE_B64__', $encoded['router-candidate-gate.sh'])
$remote = $remote.Replace('__SIDECAR_SYNC_B64__', $encoded['sidecar-auto-sync.sh'])
$remote = $remote.Replace('__SYNC_TEST_B64__', $encoded['test-sidecar-auto-sync-plan.sh'])
$remote = $remote.Replace('__RESERVE_TEST_B64__', $encoded['test-reserve-sync-integration.sh'])
$remote = $remote.Replace('__GATE_TEST_B64__', $encoded['test-router-candidate-gate.sh'])
$remote = $remote.Replace('__PATH_AUDIT_TEST_B64__', $encoded['test-passwall-path-audit.sh'])
$remote = $remote.Replace('__RESERVE_STATE_TEST_B64__', $encoded['test-emergency-reserve.sh'])
$remote = $remote.Replace('__ASSERT_FLOCK_B64__', $encoded['assert-real-flock.sh'])
$remote = $remote.Replace('__MAIN_LOCK_TEST_B64__', $encoded['test-main-project-lock.sh'])
$remote = $remote.Replace('__LOCK_COORDINATION_TEST_B64__', $encoded['test-lock-coordination.sh'])
$remote = $remote.Replace('__LOCK_BRIDGE_TEST_B64__', $encoded['test-sidecar-gate-lock-bridge.sh'])
$remote = $remote.Replace('__SYNC_CONFIG_FIXTURE_B64__', $encoded['sidecar-auto-sync.example.env'])
$remote = $remote.Replace('__CF_DNS_SPEEDUP_SHA__', $sha['cf-dns-speedup.sh'])
$remote = $remote.Replace('__ROUTER_GATE_SHA__', $sha['router-candidate-gate.sh'])
$remote = $remote.Replace('__SIDECAR_SYNC_SHA__', $sha['sidecar-auto-sync.sh'])
$remote = $remote.Replace('__OLD_CF_DNS_SPEEDUP_SHA__', $expectedOld['cf-dns-speedup.sh'])
$remote = $remote.Replace('__OLD_ROUTER_GATE_SHA__', $expectedOld['router-candidate-gate.sh'])
$remote = $remote.Replace('__OLD_SIDECAR_SYNC_SHA__', $expectedOld['sidecar-auto-sync.sh'])
$remote = $remote.TrimStart([char]0xFEFF, [char]0x0D, [char]0x0A)

Invoke-RemotePayload $remote
