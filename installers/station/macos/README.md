# Station package for macOS

This directory builds separate native installer packages for Apple Silicon
(`arm64`) and Intel (`amd64`). It is a macOS-only adapter over the common I01
lifecycle engine; it does not change `hubicg.station.event/1`,
`hubicg.station.answers/1`, or the shared engine.

The build is intentionally local and unsigned unless an authorized release
operator performs the signing and notarization sequence below. Test packages
must not be published as releases.

## Integrity chain

Installation has three ordered gates:

1. The external `hubicg.station.package-manifest/1` pins the `.pkg`. Run
   `verify_package.py` to stream and compare its size and SHA-256 **before**
   `pkgutil`, `installer`, or Installer.app opens the package.
2. The inactive package payload contains a second public manifest that pins a
   ZIP for exactly one macOS architecture. The native `postinstall` passes that
   manifest and ZIP to the I01 engine.
3. The engine verifies the ZIP before extraction, then verifies the embedded
   `hubicg.station.package/1` and every content file before staging or
   activation.

The outer manifest protects the native transport. The inner public manifest
and `package/1` preserve the I01 release/content boundary. A SHA-256 proves
integrity, not authorship.

## Build development packages

Requirements: macOS with `/usr/bin/pkgbuild`, `/usr/bin/productbuild`, and
Python 3.11 or newer. Use only a public Community fixture or an approved public
package root. The builder reads no Enterprise configuration.

```sh
commit=$(git rev-parse HEAD)
python3 installers/station/macos/build_package.py \
  --arch arm64 \
  --package-root tests/fixtures/station/package-v1 \
  --output-dir .context/i03m-macos/1.0.0/arm64 \
  --community-commit "$commit"
python3 installers/station/macos/build_package.py \
  --arch amd64 \
  --package-root tests/fixtures/station/package-v1 \
  --output-dir .context/i03m-macos/1.0.0/amd64 \
  --community-commit "$commit"
```

Each architecture receives a `.pkg`, its external manifest, and a build
receipt with hashes, payload listing, signature inspection, contracts, and
notarization status. Binary artifacts remain in `.context/` and are not source
changes.

## Verify, install, inspect the native receipt

Unsigned packages require an explicit development flag. Verification is
read-only unless `--install` is supplied:

```sh
python3 installers/station/macos/verify_package.py \
  --manifest HubICG-Station-1.0.0-macOS-arm64.pkg.manifest.json \
  --package HubICG-Station-1.0.0-macOS-arm64.pkg \
  --allow-unsigned-development
```

After that succeeds, an authorized disposable Mac or VM may run the native
install. This changes the selected macOS volume and normally requires
administrator approval:

```sh
sudo python3 installers/station/macos/verify_package.py \
  --manifest HubICG-Station-1.0.0-macOS-arm64.pkg.manifest.json \
  --package HubICG-Station-1.0.0-macOS-arm64.pkg \
  --allow-unsigned-development --install --target /
pkgutil --pkg-info dev.hubtech.hubicg.station.arm64
pkgutil --files dev.hubtech.hubicg.station.arm64
```

The postinstall script requires Python 3.11+ already present. It performs no
download. It records a logical receipt at
`/Library/Application Support/HubICG/Station/runtime/.hubicg-station/native-package-receipt.json`;
that receipt complements but does not replace the native `pkgutil` receipt.

## Upgrade, rollback, and removal

Installing a newer package of the same architecture calls the common engine's
`upgrade`. The engine preserves files classified as configuration. Rollback is
explicit and uses its verified backup:

```sh
python3 "/Library/Application Support/HubICG/Station/engine/station_installer.py" \
  --target "/Library/Application Support/HubICG/Station/runtime" --json rollback
```

macOS packages have no native uninstall transaction. Use the packaged removal
adapter; it calls the engine's `remove`, preserves configuration/audit data,
then removes package-owned tools. Forgetting the native receipt is explicit:

```sh
sudo "/Library/Application Support/HubICG/Station/bin/hubicg-station-remove" \
  --forget-receipt
```

## Signing and notarization

Development output is unsigned because no certificate use is implicit. A
release operator with an authorized **Developer ID Installer** identity must:

1. sign the final package with `productsign`;
2. validate it with `pkgutil --check-signature` and `spctl -a -vv -t install`;
3. submit it with `xcrun notarytool submit --keychain-profile <profile> --wait`;
4. staple and validate with `xcrun stapler staple` and `xcrun stapler validate`;
5. generate the external release manifest only after signing and stapling,
   because both operations change the package bytes;
6. repeat the pre-extraction verifier and native installation/receipt tests on
   clean arm64 and Intel macOS environments.

The keychain profile, certificate identity, Apple account, and credentials are
release inputs and must never be committed. An unsigned build, a successful
cross-build, or a structural package inspection is not notarization or native
acceptance.

## Evidence classification

- Native on the current architecture: `pkgbuild`, `productbuild`, `pkgutil`
  payload/Distribution inspection, SHA-256 verifier, and unsigned status.
- Simulated in a disposable root: postinstall, install/configure, upgrade,
  rollback, removal, logical receipt, and configuration preservation.
- Native acceptance required separately: Installer execution and `pkgutil`
  receipt on clean arm64 and Intel machines; signed/notarized Gatekeeper flow.
