# Windows package adapter

This directory contains the Windows-only adapter for the common Station
lifecycle engine. It does not change `hubicg.station.event/1`,
`hubicg.station.answers/1`, the public `hubicg.station.package-manifest/1`, or
the internal `hubicg.station.package/1` contracts.

## Distribution shape

`build_windows_packages.py` creates two deterministic source bundles:

- `HubICG-Station-Windows-amd64-<version>-test.zip`
- `HubICG-Station-Windows-arm64-<version>-test.zip`

Each delivery bundle contains the per-user PowerShell adapter, the common
Python 3.11+ lifecycle engine, the public release manifest and exactly one
architecture-selected payload ZIP. The payload contains `station-package.json`
and files below `payload/app/` and `payload/config/`.

This order is security-significant:

1. the adapter selects only the Windows artifact matching the process
   architecture;
2. the common engine checks `package-manifest/1`, `event/1`, `answers/1`, OS,
   architecture, size and SHA-256;
3. only after the outer artifact hash matches does the engine open the ZIP;
4. it checks `package/1`, the exact entry set and every inner file hash before
   materializing a disposable staging directory;
5. the common transactional install/upgrade/rollback/remove path takes over.

The packages are source bundles, not MSI/MSIX. They require Windows 10/11 and
Python 3.11+ for the current user. Native Windows execution remains mandatory
before release.

## Reproducible laboratory build

Use only a new or empty disposable output directory. The command below builds
synthetic fixtures, not a release:

```powershell
py -3.11 installers/station/windows/build_windows_packages.py `
  --source tests/fixtures/station/windows/v1 `
  --output .context/i03w/packages-v1 `
  --version 1.0.0 `
  --community-commit d81f18d86b30c23f10f832f945ba36bc9b66ee29 `
  --created-at 2026-11-30T12:00:00-03:00
```

The manifest records `d81f18d...` as the workspace base. Because I03W is an
uncommitted local diff by instruction, that value is not a claim that the
artifact bytes exist in that commit. The artifact and bundle bytes are pinned
by `station-package-manifest.json` and `SHA256SUMS`; release provenance must be
created only after authorized integration.

## Current-user lifecycle

Extract the matching delivery bundle to a fresh directory, verify
`SHA256SUMS`, then diagnose before applying:

```powershell
.\Invoke-HubICGStationPackage.ps1 -Operation elevation
.\Invoke-HubICGStationPackage.ps1 -Operation diagnose
.\Invoke-HubICGStationPackage.ps1 -Operation plan-install
.\Invoke-HubICGStationPackage.ps1 -Operation install
.\Invoke-HubICGStationPackage.ps1 -Operation configure
```

The default target is
`%LOCALAPPDATA%\Programs\HubICG\Station`. Installation does not require
elevation. A mutating operation launched as administrator is refused by
default because `%LOCALAPPDATA%` may belong to a different security context;
`-AllowElevatedPerUser` is an explicit laboratory override.

Successful install and upgrade register the uninstaller only under
`HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\HubICGStation`.
No machine-wide registry or Program Files location is used. Removal invokes
the common engine and unregisters the HKCU entry; files tracked as
configuration remain under `<target>\config`.

Upgrade, rollback and removal use the same adapter:

```powershell
.\Invoke-HubICGStationPackage.ps1 -Operation plan-upgrade
.\Invoke-HubICGStationPackage.ps1 -Operation upgrade
.\Invoke-HubICGStationPackage.ps1 -Operation rollback -BackupId <id>
.\Invoke-HubICGStationPackage.ps1 -Operation remove
```

## Authenticode

Unsigned packages fail closed. `-AllowUnsignedTestPackage` exists only for
synthetic, disposable tests and prints a warning. It must not be used for a
release.

For a signed build, copy `Invoke-HubICGStationPackage.ps1` and
`Uninstall-HubICGStation.ps1` to a disposable staging directory on Windows.
Run `Sign-HubICGStation.ps1` with a code-signing certificate from
`Cert:\CurrentUser\My` and an HTTPS RFC 3161 timestamp service. Verify both
scripts return `Valid` from `Get-AuthenticodeSignature`, then pass that staging
directory to `build_windows_packages.py --scripts-dir`. Signing must occur
before the internal manifest and ZIP hashes are generated.

Authenticode signs the PowerShell entry points, not a ZIP container. The
public manifest pins the inner artifact, `SHA256SUMS` pins the delivery ZIP,
and an authorized release must publish/sign those checksum and provenance
materials through the approved release channel. A `signatureBundleRef` may be
recorded only when that external evidence actually exists.

See [the Windows validation runbook](../../../docs/runbooks/station-windows-package-validation.md)
for the AMD64 and ARM64 acceptance matrix.
