# Windows Station package validation

## Purpose and evidence boundary

This runbook validates per-user Windows packaging without changing the common
lifecycle contracts or copying Enterprise/private material into Community.
Use synthetic fixtures and disposable Windows users/VM snapshots only.

Evidence classes must be recorded separately:

- **cross-built/simulated**: deterministic ZIP creation and the common engine
  exercised with a mocked Windows platform selector on disposable directories;
- **native unsigned laboratory**: PowerShell, HKCU and lifecycle execution on
  a clean Windows machine with `-AllowUnsignedTestPackage`;
- **native signed acceptance**: both architectures, trusted Authenticode
  chain, timestamp, clean install and the complete lifecycle;
- **pending**: anything not actually executed. Static source inspection is not
  native evidence.

I03W is not homologated until the native signed row passes independently on
clean AMD64 and ARM64 environments.

## Required matrix

| Environment | Package selector | Required result |
|---|---|---|
| Windows 10/11 AMD64, clean disposable user | `windows/amd64` | native lifecycle and signature evidence |
| Windows 11 ARM64, clean disposable user | `windows/arm64` | native lifecycle and signature evidence |

Record OS build, native/process architecture, PowerShell edition/version,
Python version/architecture and whether the process is elevated. Do not infer
ARM64 acceptance from x64 emulation or from the simulated selector.

## Before the test

1. Restore a clean VM snapshot or create a disposable local user.
2. Confirm the extracted bundle name and architecture.
3. Verify `SHA256SUMS` with `Get-FileHash -Algorithm SHA256`.
4. Verify both `.ps1` entry points with `Get-AuthenticodeSignature`. For signed
   acceptance, require `Status = Valid`, the expected signer, SHA-256 digest,
   a valid timestamp and a trusted chain. Save the full output.
5. Confirm Python 3.11+ matches the intended process architecture.
6. Use a new target under the disposable user's `%LOCALAPPDATA%`; never use a
   production or preexisting Station directory.

## Elevation and read-only gates

Run:

```powershell
.\Invoke-HubICGStationPackage.ps1 -Operation elevation
.\Invoke-HubICGStationPackage.ps1 -Operation diagnose
.\Invoke-HubICGStationPackage.ps1 -Operation plan-install
```

Expected:

- scope is `CurrentUser`, `elevationRequired` is false and the target is under
  the current `%LOCALAPPDATA%`;
- `diagnose` and `plan-install` create no target, log, registry entry, staging
  or temporary extraction under the target;
- selected artifact OS/architecture matches the actual Python process;
- event lines validate as `hubicg.station.event/1` and the manifest declares
  `hubicg.station.answers/1` unchanged.

Repeat one mutating command from an elevated shell. It must fail before any
target or HKCU mutation unless the explicit laboratory override is supplied.
This is a negative diagnostic, not the normal installation path.

## Install and configure

Run from a non-elevated shell:

```powershell
.\Invoke-HubICGStationPackage.ps1 -Operation install
.\Invoke-HubICGStationPackage.ps1 -Operation configure
```

Verify:

- the artifact SHA-256 is checked before ZIP extraction;
- program files are installed under `<target>\app`;
- default configuration is created only when absent;
- the HKCU uninstall entry exists and references the installed uninstaller;
- no HKLM entry, UAC prompt or Program Files write occurred;
- a second install is idempotent;
- JSONL application logs and the hash-chained journal validate.

Modify the synthetic configuration and save its SHA-256 before continuing.

## Upgrade, rollback and removal

Use the v2 bundle from a separate extracted directory:

```powershell
.\Invoke-HubICGStationPackage.ps1 -Operation plan-upgrade
.\Invoke-HubICGStationPackage.ps1 -Operation upgrade
.\Invoke-HubICGStationPackage.ps1 -Operation rollback -BackupId <upgrade-backup-id>
.\Invoke-HubICGStationPackage.ps1 -Operation remove
```

After each operation, validate state, journal and log events. Required final
conditions:

- upgrade activates v2 and preserves the edited configuration byte for byte;
- rollback restores v1, creates a reverse backup and preserves configuration;
- removal deletes managed program files and the HKCU uninstall registration;
- removal preserves configuration and auditable lifecycle metadata;
- reinstall after removal can reuse the preserved configuration without
  replacing it.

## Tamper and architecture negatives

1. Change one byte in the payload ZIP without updating the public manifest.
   `diagnose` must report integrity failure before extraction, create no target
   and execute no payload file.
2. Attempt the ARM64 artifact on AMD64 and the AMD64 artifact on native ARM64.
   The engine must return unsupported before extraction.
3. Add an extra ZIP entry or alter one inner file while recomputing only the
   outer hash in a laboratory copy. The internal manifest/exact-entry gate must
   reject it before staging.
4. Alter either public contract identifier. Compatibility must fail; do not
   revise `/1` contracts inside I03W.

## Evidence to retain

For each architecture retain:

- immutable bundle, payload and `SHA256SUMS` hashes;
- build evidence and exact base commit;
- elevation diagnostic;
- Authenticode signer, timestamp and trust-chain output;
- logs for diagnose, plan, install, configure, upgrade, rollback, remove and
  tamper cases;
- before/after configuration hashes;
- target/registry snapshots and OS/tool versions;
- explicit classification of native, simulated and pending evidence.

Do not call a package signed or an architecture homologated when the
corresponding native evidence was not executed.
