# HubICG Station packages for Linux

This directory builds and applies the Linux-native distribution of the I01
Station lifecycle engine. It does not contain Enterprise configuration,
private role libraries, accounts or histories.

## Supported package families

- Debian family (`.deb`): Debian/Ubuntu on `arm64` and `amd64`.
- RPM family (`.rpm`): RHEL/AlmaLinux/Rocky Linux on `aarch64` and `x86_64`.
- Runtime: Python 3.11 or newer. The RPM package declares `python3.11`; the
  Debian package declares `python3 (>= 3.11)`.
- Native verification: `dpkg-deb` for `.deb`; `rpm2cpio` and `cpio` for
  `.rpm`.
- Application: `dpkg` or `rpm` and root privileges.

No graphical environment is required. The installed command is
`hubicg-station-lifecycle`.

## Integrity sequence

`hubicg_station_native.py` enforces this order before it calls the package
manager:

1. validate `hubicg.station.package-manifest/1` and the selected OS and
   architecture;
2. stream the complete native artifact and compare its size and SHA-256
   before the first extraction;
3. extract into a temporary directory without executing maintainer scripts;
4. validate the embedded `hubicg.station.package/1`, every file hash and the
   exact native filesystem projection;
5. preserve `hubicg.station.event/1` and `hubicg.station.answers/1`;
6. only then run `dpkg` or `rpm`.

A SHA-256 match proves integrity against the supplied manifest, not release
authorship. Cryptographic signature verification is not implemented. A
manifest that declares `signatureBundleRef` is refused rather than treated as
verified.

## Build on the target architecture

The builder refuses cross-architecture execution. Build each artifact in a
clean machine of the target architecture:

```sh
python3 installers/station/linux/build_packages.py package \
  --format deb --arch arm64 --version 0.1.0 --output-dir dist/linux

python3.11 installers/station/linux/build_packages.py package \
  --format rpm --arch arm64 --version 0.1.0 --output-dir dist/linux
```

Use `amd64` for an x86-64 machine. After all four artifacts have been brought
together, generate the release manifest:

```sh
python3 installers/station/linux/build_packages.py manifest \
  --version 0.1.0 \
  --commit <40-character-community-commit> \
  --output-dir dist/linux
```

Build dependencies are `dpkg-deb` for Debian packages and `rpmbuild` plus
`tar` for RPM packages. `SOURCE_DATE_EPOCH` may be set for the RPM source
archive; native package metadata may still depend on the distro toolchain.

## Verify, install and operate

Run verification without root:

```sh
python3 installers/station/linux/hubicg_station_native.py verify \
  --manifest dist/linux/station-package-manifest.json \
  --artifact dist/linux/hubicg-station_0.1.0_arm64.deb
```

Install through the checked bootstrap:

```sh
sudo python3 installers/station/linux/hubicg_station_native.py install \
  --format deb \
  --manifest dist/linux/station-package-manifest.json \
  --artifact dist/linux/hubicg-station_0.1.0_arm64.deb
```

Use `python3.11` and `--format rpm` on the RPM family. The headless CLI can
then be checked with:

```sh
hubicg-station-lifecycle --contract-version
hubicg-station-lifecycle --answers-contract-version
hubicg-station-lifecycle --engine-version
hubicg-station-lifecycle --target /var/lib/hubicg-station --json diagnose \
  --package /usr/share/hubicg-station/package
```

## Upgrade, rollback and removal

Replace `install` with `upgrade` and supply the new version's manifest and
artifact. For a tested package downgrade, use `rollback` with the prior
manifest and artifact. Remove only the native program files with:

```sh
sudo python3 installers/station/linux/hubicg_station_native.py remove --format deb
sudo python3.11 installers/station/linux/hubicg_station_native.py remove --format rpm
```

The package owns no active configuration path. The seed under
`/usr/share/hubicg-station/defaults/` is immutable package data; configuration
created under the explicit lifecycle `--target` remains user state. Upgrade,
rollback and native package removal therefore leave that target untouched.
Purging a target is a separate, explicit operator action and is not performed
by these packages.
