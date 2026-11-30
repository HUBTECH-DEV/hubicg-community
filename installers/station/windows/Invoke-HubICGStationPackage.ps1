<#
.SYNOPSIS
  Per-user Windows adapter for the HubICG Station package lifecycle.

.DESCRIPTION
  Selects the AMD64 or ARM64 ZIP from the public release manifest, diagnoses
  elevation and Authenticode, then delegates lifecycle behavior to the common
  Python engine. The common engine verifies the artifact hash before opening
  or extracting it and preserves user configuration during upgrade, rollback
  and removal.
#>
[CmdletBinding()]
param(
    [ValidateSet('elevation', 'diagnose', 'plan-install', 'install', 'configure', 'plan-upgrade', 'upgrade', 'rollback', 'remove')]
    [string]$Operation = 'diagnose',
    [string]$Manifest = (Join-Path $PSScriptRoot 'station-package-manifest.json'),
    [string]$Artifact = '',
    [string]$Target = (Join-Path $env:LOCALAPPDATA 'Programs\HubICG\Station'),
    [string]$Python = '',
    [string]$BackupId = '',
    [switch]$AllowUnsignedTestPackage,
    [switch]$AllowElevatedPerUser,
    [switch]$NoRegister
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0

function Test-IsElevated {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-NativeArchitecture {
    $value = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString().ToLowerInvariant()
    if ($value -eq 'x64') { return 'amd64' }
    if ($value -eq 'arm64') { return 'arm64' }
    throw "Arquitetura Windows sem pacote suportado: $value"
}

function Get-PythonCommand {
    if ($Python) { return @{ command = $Python; prefix = @() } }
    $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($launcher) { return @{ command = $launcher.Source; prefix = @('-3.11') } }
    foreach ($name in @('python.exe', 'python3.exe')) {
        $candidate = Get-Command $name -ErrorAction SilentlyContinue
        if ($candidate) { return @{ command = $candidate.Source; prefix = @() } }
    }
    throw 'Python 3.11+ nao encontrado no PATH do usuario. Instale-o antes de aplicar o pacote.'
}

function Assert-PythonVersion($PythonCommand) {
    $arguments = @($PythonCommand.prefix) + @('-c', 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)')
    & $PythonCommand.command @arguments
    if ($LASTEXITCODE -ne 0) { throw 'O motor de ciclo de vida exige Python 3.11 ou superior.' }
}

function Get-PythonArchitecture($PythonCommand) {
    $arguments = @($PythonCommand.prefix) + @('-c', 'import platform; print(platform.machine())')
    $raw = & $PythonCommand.command @arguments
    if ($LASTEXITCODE -ne 0) { throw 'Nao foi possivel identificar a arquitetura do Python.' }
    $value = ([string]($raw | Select-Object -Last 1)).Trim().ToLowerInvariant()
    if ($value -in @('amd64', 'x86_64')) { return 'amd64' }
    if ($value -in @('arm64', 'aarch64')) { return 'arm64' }
    throw "Arquitetura Python sem pacote suportado: $value"
}

function Assert-Authenticode {
    if ($AllowUnsignedTestPackage) {
        Write-Warning 'Pacote de teste sem exigencia de Authenticode; nao use esta opcao em distribuicao.'
        return
    }
    $scripts = @(
        (Join-Path $PSScriptRoot 'Invoke-HubICGStationPackage.ps1'),
        (Join-Path $PSScriptRoot 'Uninstall-HubICGStation.ps1')
    )
    foreach ($script in $scripts) {
        if (-not (Test-Path -LiteralPath $script -PathType Leaf)) { throw "Script de distribuicao ausente: $script" }
        $signature = Get-AuthenticodeSignature -LiteralPath $script
        if ($signature.Status -ne 'Valid') {
            throw "Authenticode invalido para ${script}: $($signature.Status). Pacotes de laboratorio exigem -AllowUnsignedTestPackage."
        }
    }
}

function Read-ReleaseManifest {
    if (-not (Test-Path -LiteralPath $Manifest -PathType Leaf)) { throw "Manifesto de release ausente: $Manifest" }
    $release = Get-Content -LiteralPath $Manifest -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($release.schema -ne 'hubicg.station.package-manifest/1') { throw 'Contrato de manifesto de release incompativel.' }
    if ($release.compatibility.stationEventContract -ne 'hubicg.station.event/1' -or
        $release.compatibility.stationAnswersContract -ne 'hubicg.station.answers/1') {
        throw 'Contratos event/1 ou answers/1 incompativeis.'
    }
    return $release
}

function Resolve-Artifact($Release, [string]$Architecture) {
    if ($Artifact) { return (Resolve-Path -LiteralPath $Artifact).Path }
    $matches = @($Release.artifacts | Where-Object { $_.os -eq 'windows' -and $_.arch -eq $Architecture -and $_.format -eq 'zip' })
    if ($matches.Count -ne 1) { throw "O manifesto deve conter exatamente um ZIP windows/$Architecture." }
    $candidate = Join-Path (Split-Path -Parent (Resolve-Path -LiteralPath $Manifest).Path) $matches[0].name
    if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) { throw "Artefato ausente: $candidate" }
    return $candidate
}

function Resolve-Engine {
    $bundleEngine = Join-Path $PSScriptRoot 'station_installer.py'
    if (Test-Path -LiteralPath $bundleEngine -PathType Leaf) { return $bundleEngine }
    $installedEngine = Join-Path $Target 'app\hubicg\station_installer.py'
    if (Test-Path -LiteralPath $installedEngine -PathType Leaf) { return $installedEngine }
    throw 'Motor comum station_installer.py ausente.'
}

function Set-UninstallRegistration($Release) {
    if ($NoRegister) { return }
    $key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\HubICGStation'
    $uninstaller = Join-Path $Target 'app\Uninstall-HubICGStation.ps1'
    if ($AllowUnsignedTestPackage) {
        $command = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "' + $uninstaller + '" -Target "' + $Target + '" -AllowUnsignedTestPackage'
    } else {
        $command = 'powershell.exe -NoProfile -ExecutionPolicy AllSigned -File "' + $uninstaller + '" -Target "' + $Target + '"'
    }
    New-Item -Path $key -Force | Out-Null
    New-ItemProperty -Path $key -Name DisplayName -Value 'HubICG Station' -PropertyType String -Force | Out-Null
    New-ItemProperty -Path $key -Name DisplayVersion -Value ([string]$Release.package.version) -PropertyType String -Force | Out-Null
    New-ItemProperty -Path $key -Name Publisher -Value 'HubTech' -PropertyType String -Force | Out-Null
    New-ItemProperty -Path $key -Name InstallLocation -Value $Target -PropertyType String -Force | Out-Null
    New-ItemProperty -Path $key -Name UninstallString -Value $command -PropertyType String -Force | Out-Null
    New-ItemProperty -Path $key -Name QuietUninstallString -Value $command -PropertyType String -Force | Out-Null
    New-ItemProperty -Path $key -Name NoModify -Value 1 -PropertyType DWord -Force | Out-Null
    New-ItemProperty -Path $key -Name NoRepair -Value 1 -PropertyType DWord -Force | Out-Null
}

function Remove-UninstallRegistration {
    if ($NoRegister) { return }
    Remove-Item -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\HubICGStation' -Recurse -Force -ErrorAction SilentlyContinue
}

$elevated = Test-IsElevated
if ($Operation -eq 'elevation') {
    [ordered]@{
        schema = 'hubicg.station.windows-elevation/1'
        elevated = $elevated
        scope = 'CurrentUser'
        target = $Target
        elevationRequired = $false
        applyAllowed = (-not $elevated) -or $AllowElevatedPerUser.IsPresent
    } | ConvertTo-Json -Compress
    exit 0
}

$mutating = $Operation -in @('install', 'configure', 'upgrade', 'rollback', 'remove')
if ($mutating -and $elevated -and -not $AllowElevatedPerUser) {
    throw 'Instalacao por usuario recusada em processo elevado. Reabra sem Executar como administrador ou use -AllowElevatedPerUser conscientemente.'
}

Assert-Authenticode
$pythonCommand = Get-PythonCommand
Assert-PythonVersion $pythonCommand
$runtimeArchitecture = Get-PythonArchitecture $pythonCommand
$engine = Resolve-Engine
$arguments = @($pythonCommand.prefix) + @($engine, '--target', $Target, '--json')
$release = $null

switch ($Operation) {
    'diagnose' {
        if (Test-Path -LiteralPath $Manifest -PathType Leaf) {
            $release = Read-ReleaseManifest
            $selectedArtifact = Resolve-Artifact $release $runtimeArchitecture
            $arguments += @('diagnose', '--manifest', $Manifest, '--artifact', $selectedArtifact)
        } else {
            $arguments += @('diagnose')
        }
    }
    'plan-install' {
        $release = Read-ReleaseManifest
        $selectedArtifact = Resolve-Artifact $release $runtimeArchitecture
        $arguments += @('plan', 'install', '--manifest', $Manifest, '--artifact', $selectedArtifact)
    }
    'install' {
        $release = Read-ReleaseManifest
        $selectedArtifact = Resolve-Artifact $release $runtimeArchitecture
        $arguments += @('install', '--manifest', $Manifest, '--artifact', $selectedArtifact)
    }
    'configure' {
        $release = Read-ReleaseManifest
        $selectedArtifact = Resolve-Artifact $release $runtimeArchitecture
        $arguments += @('configure', '--manifest', $Manifest, '--artifact', $selectedArtifact)
    }
    'plan-upgrade' {
        $release = Read-ReleaseManifest
        $selectedArtifact = Resolve-Artifact $release $runtimeArchitecture
        $arguments += @('plan', 'upgrade', '--manifest', $Manifest, '--artifact', $selectedArtifact)
    }
    'upgrade' {
        $release = Read-ReleaseManifest
        $selectedArtifact = Resolve-Artifact $release $runtimeArchitecture
        $arguments += @('upgrade', '--manifest', $Manifest, '--artifact', $selectedArtifact)
    }
    'rollback' {
        $arguments += @('rollback')
        if ($BackupId) { $arguments += @('--backup-id', $BackupId) }
    }
    'remove' { $arguments += @('remove') }
}

& $pythonCommand.command @arguments
$engineExit = $LASTEXITCODE
if ($engineExit -ne 0) { exit $engineExit }
if ($Operation -in @('install', 'upgrade')) { Set-UninstallRegistration $release }
if ($Operation -eq 'remove') { Remove-UninstallRegistration }
exit 0
