# Station native release-candidate pipeline

## Purpose and authorization boundary

`station-release-candidate.yml` builds and exercises the six OS/architecture
targets before it assembles an **unsigned laboratory candidate**. It never
publishes a release, tag, package feed or repository asset, and it requests
only `contents: read`. Starting the workflow is not authorization to sign,
notarize, attest or publish its output.

The pipeline keeps two evidence classes separate:

- `prior-native-unsigned-laboratory`: the independent I03 acceptance recorded
  in `docs/release/station-native-prior-evidence-20261130.json`;
- `pipeline-native-unsigned-laboratory`: a new execution emitted by this
  workflow for its exact checked-out commit.

The aggregate gate rejects prior evidence. All six new receipts must come from
one full Git revision and report every lifecycle check as passed.
The 30 November I03 evidence intentionally does not satisfy that condition:
its accepted runs came from the common `d81f18d` base plus separate temporary
laboratory revisions, which are recorded per target rather than flattened into
one false source revision.

## Six-target matrix

| Target | Runner | Candidate output | Native lifecycle |
|---|---|---|---|
| macOS ARM64 | `macos-15` | `.pkg` | install, update, rollback, remove |
| macOS AMD64 | `macos-15-intel` | `.pkg` | install, update, rollback, remove |
| Windows ARM64 | `windows-11-arm` | test delivery ZIP | standard-user HKCU lifecycle |
| Windows AMD64 | `windows-2025` | test delivery ZIP | standard-user HKCU lifecycle |
| Linux ARM64 | `ubuntu-24.04-arm` | `.deb` and `.rpm` | Ubuntu host and AlmaLinux 9 container |
| Linux AMD64 | `ubuntu-24.04` | `.deb` and `.rpm` | Ubuntu host and AlmaLinux 9 container |

The `windows-amd64` pipeline row is a Windows Server 2025 hosted runner. It is
complementary to, and does not replace, the earlier Windows 11 AMD64 client
acceptance. The prior-evidence registry records both logs separately. Z01 must
retain that distinction when deciding whether a new Windows 11 client run is
required for release authorization.

Every target also checks the exact `hubicg.station.event/1` and
`hubicg.station.answers/1` identifiers, the outer
`hubicg.station.package-manifest/1`, the inner
`hubicg.station.package/1`, tamper rejection before extraction and byte-for-
byte configuration preservation.

## Reproduce the metadata gate locally

The host-specific lifecycle cannot be inferred from another architecture. On
any platform, the metadata gate itself can be reproduced with synthetic test
inputs:

```sh
python3 -m unittest tests.test_station_release_pipeline -v
python3 scripts/build_manifest.py --check
```

After a real six-target workflow run, download the six
`station-matrix-*` artifacts under one directory and run:

```sh
python3 scripts/build_station_release.py build \
  --input <matrix-downloads> \
  --output <empty-candidate-directory> \
  --revision <full-community-commit> \
  --created-at <RFC3339-timestamp>
python3 scripts/build_station_release.py verify \
  --directory <candidate-directory>
```

The minimum Z01 bundle contains:

- native candidate artifacts for all six targets (eight files because Linux
  retains both Debian and RPM formats);
- outer package manifests and per-target evidence receipts;
- `STATION-RELEASE.json`;
- `SBOM.spdx.json`;
- `PROVENANCE.intoto.json` with `signing.status=not-performed`;
- `GATE-REPORT.json`;
- `SHA256SUMS` covering every retained file.

`PROVENANCE.intoto.json` is hash-bound build metadata, not a signed
attestation. `SHA256SUMS` proves correspondence with the retained bytes, not
authorship. Z01 must independently decide whether to authorize identities,
timestamps, notarization, attestations, release creation or publication.

## Update and rollback acceptance

Each job builds two versions. It installs the first, changes a synthetic
configuration, updates to the second, rolls back to the first and removes the
program. The configuration hash must remain constant through update, rollback
and removal. macOS receipt behavior, Windows HKCU scope and Linux package-
manager behavior are checked by their platform adapters, not simulated by the
aggregate job.

If one target fails or is not executed, the aggregate job has no complete set
of six receipts and cannot create a passing candidate. Do not replace a
missing receipt with an I03 log or a result from a different OS/architecture.
