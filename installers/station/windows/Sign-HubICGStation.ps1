<# .SYNOPSIS Authenticode-signs staged PowerShell sources before package hashing. #>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$InputDirectory,
    [Parameter(Mandatory = $true)][string]$CertificateThumbprint,
    [Parameter(Mandatory = $true)][ValidatePattern('^https://')][string]$TimestampServer
)

$ErrorActionPreference = 'Stop'
$certificate = Get-Item -LiteralPath ("Cert:\CurrentUser\My\" + $CertificateThumbprint)
if (-not $certificate.HasPrivateKey) { throw 'O certificado Authenticode nao possui chave privada acessivel.' }
if ($certificate.NotAfter -le (Get-Date)) { throw 'O certificado Authenticode esta expirado.' }

$names = @('Invoke-HubICGStationPackage.ps1', 'Uninstall-HubICGStation.ps1')
foreach ($name in $names) {
    $path = Join-Path $InputDirectory $name
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Script ausente no staging: $path" }
    $result = Set-AuthenticodeSignature -LiteralPath $path -Certificate $certificate `
        -HashAlgorithm SHA256 -TimestampServer $TimestampServer -IncludeChain All
    if ($result.Status -ne 'Valid') { throw "Falha ao assinar ${path}: $($result.StatusMessage)" }
    $verification = Get-AuthenticodeSignature -LiteralPath $path
    if ($verification.Status -ne 'Valid') { throw "Assinatura nao validou apos escrita: $path" }
}
