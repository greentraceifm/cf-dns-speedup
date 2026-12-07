param(
    [switch]$Status,
    [switch]$SelfTest,
    [switch]$DeploySidecar
)

$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

if ((@($Status, $SelfTest, $DeploySidecar | Where-Object { $_ })).Count -ne 1) {
    throw 'Choose exactly one of -Status, -SelfTest, or -DeploySidecar.'
}

$ssh = (Get-Command ssh.exe -ErrorAction Stop).Source
$identity = Join-Path $env:USERPROFILE '.ssh\openclaw_ubuntu_20261003'
$knownHosts = Join-Path $env:USERPROFILE '.ssh\known_hosts'
$openClaw = 'ubuntu@192.168.1.140'
$openClawTool = '/home/ubuntu/.openclaw/tools/cfip-110-maintenance-on-openclaw.sh'
$root = Split-Path -Parent $PSScriptRoot

foreach ($path in @($identity, $knownHosts)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required local SSH file is missing: $path"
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

function Invoke-OpenClaw([string[]]$Arguments, [string]$InputText = $null) {
    $psi = [System.Diagnostics.ProcessStartInfo]::new()
    $psi.FileName = $ssh
    foreach ($argument in $Arguments) {
        [void]$psi.ArgumentList.Add($argument)
    }
    $psi.UseShellExecute = $false
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $process = [System.Diagnostics.Process]::new()
    $process.StartInfo = $psi
    [void]$process.Start()
    if ($null -ne $InputText) {
        $process.StandardInput.Write($InputText)
    }
    $process.StandardInput.Close()
    $stdout = $process.StandardOutput.ReadToEnd()
    $stderr = $process.StandardError.ReadToEnd()
    $process.WaitForExit()
    if ($stdout) { Write-Output $stdout.TrimEnd() }
    if ($stderr) { Write-Error $stderr.TrimEnd() }
    if ($process.ExitCode -ne 0) {
        throw "OpenClaw maintenance command failed with exit code $($process.ExitCode)."
    }
}

if ($Status) {
    Invoke-OpenClaw ($sshOptions + @($openClaw, "$openClawTool --status"))
    exit 0
}
if ($SelfTest) {
    Invoke-OpenClaw ($sshOptions + @($openClaw, "$openClawTool --self-test"))
    exit 0
}

$bundle = New-Object System.Collections.Generic.List[string]
$bundle.Add('CFIP_ROOT_MAINTENANCE_BUNDLE_V1')
foreach ($entry in @(
    @{ Name = 'sidecar'; Path = Join-Path $root 'sidecar\cfip-sidecar.sh' },
    @{ Name = 'reserve-exporter'; Path = Join-Path $root 'sidecar\export-reserve-candidates.py' }
)) {
    if (-not (Test-Path -LiteralPath $entry.Path -PathType Leaf)) {
        throw "Bundle source is missing: $($entry.Path)"
    }
    $bytes = [IO.File]::ReadAllBytes($entry.Path)
    if ($bytes.Length -gt 524288) {
        throw "Bundle source is too large: $($entry.Path)"
    }
    $hash = (Get-FileHash -LiteralPath $entry.Path -Algorithm SHA256).Hash.ToLowerInvariant()
    $encoded = [Convert]::ToBase64String($bytes)
    $bundle.Add("file`t$($entry.Name)`t$hash`t$encoded")
}
$bundle.Add('END')
$bundleText = ($bundle -join "`n") + "`n"
Invoke-OpenClaw ($sshOptions + @($openClaw, "$openClawTool --deploy-sidecar")) $bundleText
