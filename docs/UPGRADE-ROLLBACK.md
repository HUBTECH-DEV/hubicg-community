# Upgrade and rollback

## Before an upgrade

1. Verify the downloaded artifacts against `SHA256SUMS`.
2. Back up the local role database:

   ```sh
   hubicg --root . roles db backup
   ```

3. Record the printed 16-character backup ID.
4. Back up `.hubicg/config.json` using the deployment owner's protected backup
   process.
5. Export portable role definitions:

   ```sh
   hubicg --root . roles db export
   ```

## Upgrade

Install the approved wheel, then run:

```sh
hubicg --root . validate
hubicg --root . roles verify
hubicg --root . roles db status
hubicg --root . evidence changes verify
```

## Roll back local role data

Restoration is destructive to the active local role database and therefore
requires the exact backup ID:

```sh
hubicg --root . roles db restore --approval <backup-id>
```

The CLI verifies the backup SHA-256 prefix, SQLite integrity and schema version
before replacing the active database. It does not restore configuration or
chat history.

## Roll back the CLI

Reinstall the previously approved wheel, restore only a schema-compatible role
backup, and rerun all validation commands. Never downgrade persistent data
across an incompatible schema without a documented reverse migration.

## Station package lifecycle

The Station release package is separate from the Python CLI upgrade above.
The outer `hubicg.station.package-manifest/1` pins the artifact; the inner
`hubicg.station.package/1` pins the extracted files. Diagnose and preview are
read-only and validate both layers:

```sh
PYTHONPATH=src python -m hubicg.station_installer \
  --target <station-root> --json diagnose \
  --manifest <release-manifest> --artifact <artifact>
PYTHONPATH=src python -m hubicg.station_installer \
  --target <station-root> --json plan upgrade \
  --manifest <release-manifest> --artifact <artifact>
```

Apply an upgrade and retain the `backupId` emitted by the `operation` step:

```sh
PYTHONPATH=src python -m hubicg.station_installer \
  --target <station-root> --json upgrade \
  --manifest <release-manifest> --artifact <artifact>
```

Rollback verifies the selected backup before changing active files and creates
a reverse backup of the current version:

```sh
PYTHONPATH=src python -m hubicg.station_installer \
  --target <station-root> --json rollback --backup-id <backup-id>
```

If `transaction.json` remains after interruption, run `diagnose` to observe it.
The next mutating operation restores the pre-operation backup before applying
its requested action. Do not delete `.hubicg-station/transaction.json` or edit
backup manifests manually. Configuration under `<station-root>/config/` is
user state and is preserved across upgrade, rollback and removal.

The native release-candidate workflow repeats install, update, rollback and
removal independently for macOS, Windows and Linux on ARM64 and AMD64. Its
gate and minimum handoff bundle are described in
[`runbooks/station-release-candidate.md`](runbooks/station-release-candidate.md).
Those laboratory results do not authorize a production upgrade or release.
