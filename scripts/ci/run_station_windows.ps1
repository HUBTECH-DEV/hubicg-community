param([Parameter(Mandatory)][ValidateSet('amd64','arm64')][string]$Architecture)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$python = (Get-Command python).Source
$pwsh = (Get-Command pwsh).Source
$work = Join-Path $env:PUBLIC ("HubICGNativeLab-" + [Guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory $work
$evidence = Join-Path $env:GITHUB_WORKSPACE 'lab-evidence'
$null = New-Item -ItemType Directory -Force $evidence
$env:PYTHONPATH = Join-Path $env:GITHUB_WORKSPACE 'src'
$env:PYTHONDONTWRITEBYTECODE = '1'
$reference = $env:GITHUB_SHA
$stamp = '2026-11-30T17:30:00Z'
foreach ($item in @(@('v1','1.0.0'),@('v2','2.0.0'))) {
    & $python installers/station/windows/build_windows_packages.py --source "tests/fixtures/station/windows/$($item[0])" --output (Join-Path $work $item[0]) --version $item[1] --community-commit $reference --created-at $stamp --architecture $Architecture
    if ($LASTEXITCODE -ne 0) { throw 'Windows bundle build failed' }
}
Copy-Item 'scripts/ci/validate_station_windows.ps1' (Join-Path $work 'validate.ps1')
$worker = @'
param([string]$Work,[string]$Architecture,[string]$Python)
$ErrorActionPreference = 'Stop'
$adapter = Join-Path $Work 'validate.ps1'
$v1 = Join-Path $Work "v1/HubICG-Station-Windows-$Architecture-1.0.0-test.zip"
$v2 = Join-Path $Work "v2/HubICG-Station-Windows-$Architecture-2.0.0-test.zip"
$log = Join-Path $Work 'lifecycle.log'
$result = 1
try {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $profileKey = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$($identity.User.Value)"
    $profilePath = (Get-ItemProperty -LiteralPath $profileKey -Name ProfileImagePath).ProfileImagePath
    $env:USERPROFILE = [Environment]::ExpandEnvironmentVariables($profilePath)
    $env:LOCALAPPDATA = Join-Path $env:USERPROFILE 'AppData\Local'
    $env:APPDATA = Join-Path $env:USERPROFILE 'AppData\Roaming'
    $env:TEMP = Join-Path $env:LOCALAPPDATA 'Temp'
    $env:TMP = $env:TEMP
    New-Item -ItemType Directory -Path $env:TEMP -Force | Out-Null
    & $adapter -Architecture $Architecture -Python $Python -BundleV1 $v1 -BundleV2 $v2 *>&1 | Out-File -Encoding utf8 $log
    $result = 0
} catch {
    ($_ | Out-String) | Out-File -Encoding utf8 -Append $log
} finally {
    Set-Content -LiteralPath (Join-Path $Work 'exit.txt') -Value $result
}
exit $result
'@
Set-Content -LiteralPath (Join-Path $work 'worker.ps1') -Value $worker
$user = 'station_lab'
$password = ([Guid]::NewGuid().ToString('N') + 'kT1!')
$securePassword = ConvertTo-SecureString -AsPlainText $password -Force
try {
    $null = New-LocalUser -Name $user -Password $securePassword
    $localUser = Get-LocalUser -Name $user
    $users = Get-LocalGroup -SID 'S-1-5-32-545'
    if (-not (Get-LocalGroupMember -Group $users.Name | Where-Object SID -EQ $localUser.SID)) {
        Add-LocalGroupMember -Group $users.Name -Member $localUser
    }
    & icacls $work /grant ("$user" + ':(OI)(CI)M') /T | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not grant access to the disposable test directory' }
    $service = Get-Service -Name seclogon
    if ($service.Status -ne 'Running') { Start-Service -Name seclogon }
    $credential = [pscredential]::new("$env:COMPUTERNAME\$user", $securePassword)
    $workerArguments = "-NoProfile -NonInteractive -File `"$work\worker.ps1`" -Work `"$work`" -Architecture $Architecture -Python `"$python`""
    $process = Start-Process -FilePath $pwsh -WorkingDirectory $work -ArgumentList $workerArguments -Credential $credential -LoadUserProfile -PassThru
    $exitPath = Join-Path $work 'exit.txt'
    for ($i = 0; $i -lt 120; $i++) {
        if ($process.HasExited -or (Test-Path -LiteralPath $exitPath)) { break }
        Start-Sleep -Seconds 2
    }
    $sourceLog = Join-Path $work 'lifecycle.log'
    if (Test-Path -LiteralPath $sourceLog) {
        Copy-Item -LiteralPath $sourceLog $evidence
        Get-Content -LiteralPath $sourceLog
    }
    if (-not (Test-Path -LiteralPath $exitPath)) {
        if (-not $process.HasExited) { Stop-Process -Id $process.Id }
        throw "Worker exit status was not recorded. ExitCode=$($process.ExitCode)"
    }
    if ([int](Get-Content -LiteralPath $exitPath) -ne 0) { throw 'Native Windows lab failed' }
    Copy-Item -LiteralPath (Join-Path $work 'v2\station-package-manifest.json') -Destination $evidence
    Copy-Item -LiteralPath (Join-Path $work 'v2\SHA256SUMS') -Destination $evidence
    Copy-Item -LiteralPath (Join-Path $work "v2\HubICG-Station-Windows-$Architecture-2.0.0-test.zip") -Destination $evidence
} finally {
    if (Get-LocalUser -Name $user -ErrorAction SilentlyContinue) {
        Remove-LocalUser -Name $user
    }
    if (Test-Path -LiteralPath $work) {
        Remove-Item -LiteralPath $work -Recurse -Force
    }
}
