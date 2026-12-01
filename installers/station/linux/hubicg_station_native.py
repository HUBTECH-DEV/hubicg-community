"""Verify and apply HubICG Station native Linux packages.

The release manifest and full artifact hash are verified before the first
native extraction.  The embedded hubicg.station.package/1 bundle and its exact
filesystem projection are then verified before dpkg or rpm is allowed to run.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_packages import PACKAGE_NAME, sha256_file, verify_data_tree

from hubicg.station_installer import StationError, validate_release_manifest


class NativePackageError(RuntimeError):
    pass


def verify_outer(manifest_path: Path, artifact: Path) -> tuple[dict[str, object], dict[str, object], str]:
    if artifact.is_symlink() or not artifact.is_file():
        raise NativePackageError(f"artifact must be a regular file: {artifact}")
    try:
        manifest, selected, manifest_hash = validate_release_manifest(manifest_path, artifact)
    except StationError as error:
        raise NativePackageError(str(error)) from error
    actual_size = artifact.stat().st_size
    actual_hash = sha256_file(artifact)
    if actual_size != selected["size"] or actual_hash != selected["sha256"]:
        raise NativePackageError(
            f"artifact size or SHA-256 differs before extraction: expected={selected['sha256']} actual={actual_hash}"
        )
    if selected["format"] not in {"deb", "rpm"}:
        raise NativePackageError(f"unsupported native Linux format: {selected['format']}")
    provenance = manifest.get("provenance")
    if isinstance(provenance, dict) and provenance.get("signatureBundleRef"):
        raise NativePackageError("signature bundle was declared, but cryptographic verification is not implemented")
    return manifest, selected, manifest_hash


def extract_native(artifact: Path, package_format: str, destination: Path) -> None:
    if package_format == "deb":
        if shutil.which("dpkg-deb") is None:
            raise NativePackageError("dpkg-deb is required to inspect a Debian package")
        command = ["dpkg-deb", "--extract", str(artifact), str(destination)]
        process = subprocess.run(command, check=False, capture_output=True, text=True)
        if process.returncode:
            raise NativePackageError(f"dpkg-deb could not extract the verified artifact: {process.stderr.strip()}")
        return
    if shutil.which("rpm2cpio") is None or shutil.which("cpio") is None:
        raise NativePackageError("rpm2cpio and cpio are required to inspect an RPM package")
    first = subprocess.Popen(["rpm2cpio", str(artifact)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert first.stdout is not None
    second = subprocess.run(
        ["cpio", "-idm", "--quiet", "--no-absolute-filenames"],
        cwd=destination,
        stdin=first.stdout,
        capture_output=True,
        text=False,
        check=False,
    )
    first.stdout.close()
    first_error = first.stderr.read().decode(errors="replace") if first.stderr else ""
    first_code = first.wait()
    if first_code or second.returncode:
        second_error = second.stderr.decode(errors="replace")
        raise NativePackageError(f"RPM inspection failed: {first_error.strip()} {second_error.strip()}".strip())


def verify_native(manifest_path: Path, artifact: Path) -> dict[str, object]:
    manifest, selected, manifest_hash = verify_outer(manifest_path, artifact)
    with tempfile.TemporaryDirectory(prefix="hubicg-station-native-inspect-") as temporary:
        extracted = Path(temporary)
        extract_native(artifact, str(selected["format"]), extracted)
        internal = verify_data_tree(extracted)
    package = manifest["package"]
    if not isinstance(package, dict) or internal.get("packageVersion") != package.get("version"):
        raise NativePackageError("internal and release package versions differ")
    return {
        "artifact": artifact.name,
        "format": selected["format"],
        "architecture": selected["arch"],
        "version": package["version"],
        "manifestSchema": manifest["schema"],
        "manifestSha256": manifest_hash,
        "artifactSha256": selected["sha256"],
        "internalManifestSchema": internal["schema"],
        "eventContract": internal["contracts"]["events"],
        "answersContract": internal["contracts"]["answers"],
        "signature": "not_declared",
    }


def package_manager_command(operation: str, package_format: str, artifact: Path | None) -> list[str]:
    if package_format == "deb":
        if operation == "remove":
            return ["dpkg", "--remove", PACKAGE_NAME]
        assert artifact is not None
        command = ["dpkg", "--install"]
        if operation == "rollback":
            command.append("--force-downgrade")
        return [*command, str(artifact)]
    if operation == "remove":
        return ["rpm", "--erase", PACKAGE_NAME]
    assert artifact is not None
    command = ["rpm", "--upgrade", "--verbose", "--hash", "--replacepkgs"]
    if operation == "rollback":
        command.append("--oldpackage")
    return [*command, str(artifact)]


def apply(args: argparse.Namespace) -> None:
    if platform.system() != "Linux":
        raise NativePackageError("native package application is supported only on Linux")
    if os.geteuid() != 0:
        raise NativePackageError("package application requires root; rerun this command through sudo")
    if args.operation == "remove":
        command = package_manager_command("remove", args.format, None)
        subprocess.run(command, check=True)
        print(json.dumps({"operation": "remove", "package": PACKAGE_NAME, "configuration": "preserved"}))
        return
    manifest = Path(args.manifest).expanduser().resolve()
    artifact = Path(args.artifact).expanduser().resolve()
    evidence = verify_native(manifest, artifact)
    if evidence["format"] != args.format:
        raise NativePackageError(f"artifact format is {evidence['format']}, not {args.format}")
    subprocess.run(package_manager_command(args.operation, args.format, artifact), check=True)
    print(json.dumps({"operation": args.operation, "configuration": "preserved", **evidence}, sort_keys=True))


def verify(args: argparse.Namespace) -> None:
    evidence = verify_native(Path(args.manifest).expanduser().resolve(), Path(args.artifact).expanduser().resolve())
    print(json.dumps(evidence, sort_keys=True))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser()
    commands = root.add_subparsers(dest="command", required=True)
    verification = commands.add_parser("verify")
    verification.add_argument("--manifest", required=True)
    verification.add_argument("--artifact", required=True)
    verification.set_defaults(handler=verify)
    for operation in ("install", "upgrade", "rollback"):
        command = commands.add_parser(operation)
        command.add_argument("--format", choices=("deb", "rpm"), required=True)
        command.add_argument("--manifest", required=True)
        command.add_argument("--artifact", required=True)
        command.set_defaults(handler=apply, operation=operation)
    remove = commands.add_parser("remove")
    remove.add_argument("--format", choices=("deb", "rpm"), required=True)
    remove.set_defaults(handler=apply, operation="remove")
    return root


def main() -> None:
    try:
        args = parser().parse_args()
        args.handler(args)
    except (NativePackageError, OSError, subprocess.CalledProcessError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(3) from error


if __name__ == "__main__":
    main()
