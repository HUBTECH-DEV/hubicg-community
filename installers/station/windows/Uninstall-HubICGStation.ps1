<# .SYNOPSIS Removes HubICG Station program files for the current user while preserving configuration. #>
[CmdletBinding()]
param(
    [string]$Target = (Join-Path $env:LOCALAPPDATA 'Programs\HubICG\Station'),
    [string]$Python = '',
    [switch]$AllowUnsignedTestPackage,
    [switch]$AllowElevatedPerUser
)

$ErrorActionPreference = 'Stop'
$adapter = Join-Path $Target 'app\Invoke-HubICGStationPackage.ps1'
if (-not (Test-Path -LiteralPath $adapter -PathType Leaf)) {
    throw "Adaptador instalado ausente: $adapter"
}
& $adapter -Operation remove -Target $Target -Python $Python `
    -AllowUnsignedTestPackage:$AllowUnsignedTestPackage `
    -AllowElevatedPerUser:$AllowElevatedPerUser
exit $LASTEXITCODE
