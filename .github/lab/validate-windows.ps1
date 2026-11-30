[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidateSet('amd64','arm64')]
    [string] $Architecture,
    [Parameter(Mandatory)] [string] $Python,
    [Parameter(Mandatory)] [string] $BundleV1,
    [Parameter(Mandatory)] [string] $BundleV2
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$osArchitecture = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString().ToLowerInvariant()
$native = if ($osArchitecture -eq 'x64') { 'amd64' } else { $osArchitecture }
if (-not $IsWindows -or $native -ne $Architecture) { throw 'A arquitetura nativa do Windows não corresponde ao ensaio.' }
$pythonMachine = (& $Python -c 'import platform; print(platform.machine().lower())').Trim()
if ($pythonMachine -eq 'x86_64') { $pythonMachine = 'amd64' }
if ($LASTEXITCODE -ne 0 -or $pythonMachine -ne $Architecture) { throw 'Use Python nativo da arquitetura do ensaio.' }
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Execute a aceitação em conta descartável sem elevação.'
}
Get-CimInstance -Class Win32_OperatingSystem | Select-Object Caption,Version,BuildNumber | ConvertTo-Json -Compress
"architecture=$native powershell=$($PSVersionTable.PSVersion)"
& $Python --version

$root = Join-Path $env:LOCALAPPDATA ('HubICG-Station-Lab-' + [guid]::NewGuid().ToString('N'))
$target = Join-Path $root 'station'
$uninstallSubkey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\HubICGStation'
$userKey = "HKCU:\$uninstallSubkey"
$machineKey = "HKLM:\$uninstallSubkey"
if ((Test-Path -LiteralPath $userKey) -or (Test-Path -LiteralPath $machineKey)) {
    throw 'O laboratório precisa começar com o registro de desinstalação ausente.'
}
New-Item -ItemType Directory -Path $root | Out-Null

function Expand-TestBundle([string]$archive, [string]$version) {
    $archive = (Resolve-Path -LiteralPath $archive).Path
    $directory = Join-Path $root $version
    $parent = Split-Path -Parent $archive
    $checksumLines = Get-Content -LiteralPath (Join-Path $parent 'SHA256SUMS')
    $archiveName = Split-Path -Leaf $archive
    $archiveHash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash
    if ("$archiveHash  $archiveName" -notin $checksumLines) {
        throw "O arquivo $archiveName diverge do SHA256SUMS externo."
    }
    "bundle_sha256=$archiveHash" | Write-Host
    Expand-Archive -LiteralPath $archive -DestinationPath $directory
    $manifestPath = Join-Path $directory 'station-package-manifest.json'
    $manifestHash = (Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash
    if ("$manifestHash  station-package-manifest.json" -notin $checksumLines) {
        throw 'O manifesto interno da entrega diverge do SHA256SUMS externo.'
    }
    return $directory
}

function Invoke-Station([string]$directory, [string]$operation, [bool]$allowUnsigned = $true) {
    $adapter = Join-Path $directory 'Invoke-HubICGStationPackage.ps1'
    $arguments = @('-NoProfile', '-File', $adapter, '-Operation', $operation, '-Target', $target, '-Python', $Python)
    if ($allowUnsigned) { $arguments += '-AllowUnsignedTestPackage' }
    $operationLog = Join-Path $root "$operation.log"
    # Run each adapter invocation in its own process because the adapter exits explicitly.
    $invocation = Start-Process -FilePath (Join-Path $PSHOME 'pwsh.exe') -ArgumentList (
        $arguments | ForEach-Object { '"' + $_ + '"' }
    ) -Wait -PassThru -NoNewWindow -RedirectStandardOutput $operationLog -RedirectStandardError "$operationLog.err"
    Get-Content -LiteralPath $operationLog | Write-Host
    Get-Content -LiteralPath "$operationLog.err" | Write-Host
    return $invocation.ExitCode
}

function Assert-Exit([int]$actual, [int]$expected, [string]$label) {
    if ($actual -ne $expected) { throw "Etapa $label retornou $actual, esperado $expected." }
}

$v1 = Expand-TestBundle $BundleV1 'v1'
$v2 = Expand-TestBundle $BundleV2 'v2'
Get-AuthenticodeSignature -LiteralPath (Join-Path $v1 'Invoke-HubICGStationPackage.ps1'), (Join-Path $v1 'Uninstall-HubICGStation.ps1') |
    Select-Object Status,StatusMessage | ConvertTo-Json -Compress
if ((Invoke-Station $v1 'diagnose' $false) -eq 0) { throw 'O pacote unsigned foi aceito pelo caminho estrito.' }

Assert-Exit (Invoke-Station $v1 'elevation') 0 'elevation'
Assert-Exit (Invoke-Station $v1 'diagnose') 0 'diagnose'
Assert-Exit (Invoke-Station $v1 'plan-install') 0 'plan-install'
if ((Test-Path -LiteralPath $target) -or (Test-Path -LiteralPath $userKey)) { throw 'Uma operação somente leitura gravou estado.' }

$tampered = Join-Path $root 'tampered-v1'
Copy-Item -LiteralPath $v1 -Destination $tampered -Recurse
$payload = Get-ChildItem -LiteralPath $tampered -Filter 'hubicg-station-windows-*.zip'
if (@($payload).Count -ne 1) { throw 'O teste precisa de um único payload.' }
$file = [IO.File]::Open($payload.FullName, [IO.FileMode]::Append)
try {
    $file.WriteByte(120)
} finally {
    $file.Dispose()
}
if ((Invoke-Station $tampered 'diagnose') -eq 0) { throw 'Payload adulterado foi aceito.' }
if ((Test-Path -LiteralPath $target) -or (Test-Path -LiteralPath $userKey)) { throw 'O payload adulterado gravou estado.' }
if (-not (Select-String -LiteralPath (Join-Path $root 'diagnose.log') -Pattern 'hash|integridade' -Quiet)) {
    throw 'A falha do payload adulterado não registrou integridade.'
}

Assert-Exit (Invoke-Station $v1 'install') 0 'install'
Assert-Exit (Invoke-Station $v1 'configure') 0 'configure'
if (-not (Test-Path -LiteralPath $userKey) -or (Test-Path -LiteralPath $machineKey)) { throw 'Registro por usuário incorreto.' }
Assert-Exit (Invoke-Station $v1 'install') 0 'install idempotente'
$setting = Join-Path $target 'config\settings.json'
Add-Content -LiteralPath $setting -Value ' ' -Encoding utf8
$configurationHash = (Get-FileHash -LiteralPath $setting -Algorithm SHA256).Hash
$versionFile = Join-Path $target 'app\release.txt'
$firstHash = (Get-FileHash -LiteralPath $versionFile -Algorithm SHA256).Hash

Assert-Exit (Invoke-Station $v2 'plan-upgrade') 0 'plan-upgrade'
Assert-Exit (Invoke-Station $v2 'upgrade') 0 'upgrade'
if ((Get-FileHash -LiteralPath $versionFile -Algorithm SHA256).Hash -eq $firstHash) { throw 'O upgrade não substituiu os bytes da aplicação.' }
if ((Get-FileHash -LiteralPath $setting -Algorithm SHA256).Hash -ne $configurationHash) { throw 'O upgrade alterou a configuração.' }

Assert-Exit (Invoke-Station $v2 'rollback') 0 'rollback'
if ((Get-FileHash -LiteralPath $versionFile -Algorithm SHA256).Hash -ne $firstHash) { throw 'O rollback não restaurou a aplicação.' }
if ((Get-FileHash -LiteralPath $setting -Algorithm SHA256).Hash -ne $configurationHash) { throw 'O rollback alterou a configuração.' }

Assert-Exit (Invoke-Station $v2 'remove') 0 'remove'
if ((Test-Path -LiteralPath $versionFile) -or (Test-Path -LiteralPath $userKey)) { throw 'A remoção deixou programa ou registro.' }
if ((Get-FileHash -LiteralPath $setting -Algorithm SHA256).Hash -ne $configurationHash) { throw 'A remoção alterou a configuração.' }
"native_lifecycle=passed; signature=unsigned-development; evidence=$root"
