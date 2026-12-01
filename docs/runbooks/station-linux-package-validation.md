# Station Linux native package validation

## Scope

Validate `.deb` and `.rpm` packages on clean, disposable Linux machines. Use
only Community source, laboratory artifacts and a disposable lifecycle
target. Do not reuse production hosts, accounts or configuration.

## Required matrix

| Family | Reference environment | Community architecture | Native architecture |
|---|---|---|---|
| Debian | Ubuntu 24.04 LTS | `arm64` | `aarch64` |
| Debian | Ubuntu 24.04 LTS | `amd64` | `x86_64` |
| RPM | AlmaLinux 9 | `arm64` | `aarch64` |
| RPM | AlmaLinux 9 | `amd64` | `x86_64` |

RHEL and Rocky Linux are in the documented RPM family, but a successful
AlmaLinux run is not evidence that those distributions were executed.

## Per-machine procedure

1. Record `/etc/os-release`, `uname -m`, Python and package-manager versions.
2. Confirm that `DISPLAY` is unset.
3. Run `tests.test_station_linux_packages` with the supported Python.
4. Build versions `0.1.0` and `0.1.1` natively for the machine architecture.
5. Generate their public release manifests.
6. Run `hubicg_station_native.py verify`.
7. Corrupt a copied artifact and prove rejection with `before extraction`.
8. Install `0.1.0` through the bootstrap.
9. Check the event, answers and engine versions through the installed CLI.
10. Diagnose the embedded package in JSON mode without a GUI.
11. Create a sentinel configuration below a disposable `--target`.
12. Upgrade to `0.1.1`; verify that the sentinel is unchanged.
13. Roll back to `0.1.0`; verify that the sentinel is unchanged.
14. Remove the native package; verify that the CLI is gone and the sentinel
    remains.
15. Copy artifacts and logs out, then delete the disposable machine.

## Acceptance boundary

A passing matrix proves the recorded package operations for the exact distro
versions and architectures executed. It does not prove RHEL, Rocky, Debian,
other releases, graphical behavior, repository publication, cryptographic
authorship or production readiness. Signature verification and maintainer
release authorization remain separate gates.
