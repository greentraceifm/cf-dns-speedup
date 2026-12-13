[CmdletBinding(DefaultParameterSetName='Status')]
param(
    [Parameter(ParameterSetName='Status')][switch]$Status,
    [Parameter(Mandatory, ParameterSetName='SelfTest')][switch]$SelfTest,
    [Parameter(Mandatory, ParameterSetName='Deploy')][switch]$DeploySidecar,
    [Parameter(Mandatory, ParameterSetName='Reader')][switch]$DeployReader,
    [Parameter(Mandatory, ParameterSetName='Upgrade')][switch]$UpgradeSigned
)

$operation = switch ($PSCmdlet.ParameterSetName) {
    'Status'   { '--status' }
    'SelfTest' { '--self-test' }
    'Deploy'   { '--deploy-sidecar' }
    'Reader'   { '--deploy-reader' }
    'Upgrade'  {
        if (-not $UpgradeSigned) { throw 'UpgradeSigned must be enabled' }
        '--upgrade-signed'
    }
}
$identity = Join-Path $env:USERPROFILE '.ssh\openclaw_ubuntu_20261003'
$knownHosts = Join-Path $env:USERPROFILE '.ssh\known_hosts'
$options = @('-F','NUL','-T','-n','-i',$identity,'-o','IdentitiesOnly=yes',
    '-o','BatchMode=yes','-o','ForwardAgent=no','-o','ClearAllForwardings=yes',
    '-o','StrictHostKeyChecking=yes','-o',"UserKnownHostsFile=$knownHosts",'-o','ConnectTimeout=10')
& ssh.exe @options ubuntu@192.168.1.140 "/home/ubuntu/.openclaw/tools/cfip-110-maintenance-on-openclaw.sh $operation"
exit $LASTEXITCODE
