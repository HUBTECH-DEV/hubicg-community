#!/usr/bin/env python3
"""Build deterministic, source-based Windows Station test bundles.

The distributable bundle keeps the lifecycle engine outside the payload so it
can verify the public manifest and the payload SHA-256 before opening the ZIP.
It is intentionally not an MSI/MSIX builder and does not claim native Windows
acceptance.  Production builds must provide Authenticode-signed PowerShell
sources through ``--scripts-dir`` before this builder hashes the payload.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import stat
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_ENGINE = ROOT / "src" / "hubicg" / "station_installer.py"
DEFAULT_SCRIPTS = Path(__file__).resolve().parent
ARCHITECTURES = ("amd64", "arm64")
FIXED_ZIP_TIME = (1980, 1, 1, 0, 0, 0)
SEMVER = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:[-+][0-9A-Za-z.-]+)?$")
COMMIT = re.compile(r"^[0-9a-f]{40}$")
ENGINE_VERSION = re.compile(r'^ENGINE_VERSION = "([^"]+)"$', re.MULTILINE)
RFC3339 = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$")


@dataclass(frozen=True)
class BuiltArtifact:
    architecture: str
    path: Path
    size: int
    sha256: str


def canonical_json(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def validate_relative(relative: str) -> str:
    pure = PurePosixPath(relative)
    if pure.is_absolute() or not pure.parts or any(part in ("", ".", "..") for part in pure.parts):
        raise ValueError(f"unsafe package path: {relative!r}")
    if "\\" in relative or "\x00" in relative:
        raise ValueError(f"unsafe package path: {relative!r}")
    if pure.parts[0] not in ("app", "config"):
        raise ValueError(f"package files must live under app/ or config/: {relative}")
    return pure.as_posix()


def source_files(source: Path) -> dict[str, bytes]:
    if source.is_symlink() or not source.is_dir():
        raise ValueError(f"source must be a regular directory: {source}")
    result: dict[str, bytes] = {}
    for entry in sorted(source.rglob("*")):
        if entry.is_symlink():
            raise ValueError(f"symlinks are not accepted in package sources: {entry}")
        if entry.is_file():
            relative = validate_relative(entry.relative_to(source).as_posix())
            folded = relative.casefold()
            if any(name.casefold() == folded for name in result):
                raise ValueError(f"case-insensitive path collision: {relative}")
            result[relative] = entry.read_bytes()
    if not result:
        raise ValueError("source does not contain package files")
    return result


def zip_bytes(entries: dict[str, bytes], executable: Iterable[str] = ()) -> bytes:
    import io

    stream = io.BytesIO()
    executable_names = set(executable)
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name in sorted(entries):
            info = zipfile.ZipInfo(name, FIXED_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            mode = 0o755 if name in executable_names else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(info, entries[name])
    return stream.getvalue()


def engine_version(engine: Path) -> str:
    match = ENGINE_VERSION.search(engine.read_text(encoding="utf-8"))
    if not match or not SEMVER.fullmatch(match.group(1)):
        raise ValueError(f"could not read a semantic ENGINE_VERSION from {engine}")
    return match.group(1)


def build_payload(
    *, source: Path, scripts_dir: Path, engine: Path, version: str, architecture: str, output: Path
) -> BuiltArtifact:
    entries = source_files(source)
    entries["app/package-architecture.txt"] = (architecture + "\n").encode("ascii")
    entries["app/hubicg/station_installer.py"] = engine.read_bytes()
    for script_name in ("Invoke-HubICGStationPackage.ps1", "Uninstall-HubICGStation.ps1"):
        script = scripts_dir / script_name
        if script.is_symlink() or not script.is_file():
            raise ValueError(f"required PowerShell source is missing: {script}")
        entries[f"app/{script_name}"] = script.read_bytes()

    file_manifest = []
    executable = set()
    for relative, content in sorted(entries.items()):
        kind = "configuration" if relative.startswith("config/") else "program"
        mode = "0755" if relative.lower().endswith((".ps1", ".cmd", ".exe")) else "0644"
        if mode == "0755":
            executable.add(relative)
        file_manifest.append(
            {
                "path": relative,
                "kind": kind,
                "sha256": sha256_bytes(content),
                "size": len(content),
                "mode": mode,
            }
        )
    internal_manifest = {
        "schema": "hubicg.station.package/1",
        "packageVersion": version,
        "minimumEngineVersion": engine_version(engine),
        "contracts": {
            "events": "hubicg.station.event/1",
            "answers": "hubicg.station.answers/1",
        },
        "files": file_manifest,
    }
    archive_entries = {f"payload/{name}": content for name, content in entries.items()}
    archive_entries["station-package.json"] = canonical_json(internal_manifest)
    payload = zip_bytes(archive_entries, {f"payload/{name}" for name in executable})
    output.write_bytes(payload)
    return BuiltArtifact(architecture, output, len(payload), sha256_bytes(payload))


def build(
    *,
    source: Path,
    output: Path,
    version: str,
    community_commit: str,
    created_at: str,
    architectures: tuple[str, ...] = ARCHITECTURES,
    engine: Path = DEFAULT_ENGINE,
    scripts_dir: Path = DEFAULT_SCRIPTS,
    signature_bundle_ref: str | None = None,
) -> dict[str, object]:
    if not SEMVER.fullmatch(version):
        raise ValueError(f"invalid semantic version: {version}")
    if not COMMIT.fullmatch(community_commit):
        raise ValueError("community commit must be a full lower-case SHA-1")
    try:
        if not RFC3339.fullmatch(created_at):
            raise ValueError("timezone is required")
        datetime.fromisoformat(created_at)
    except ValueError as error:
        raise ValueError("created-at must be RFC 3339") from error
    if not architectures or any(item not in ARCHITECTURES for item in architectures):
        raise ValueError("architectures must contain amd64 and/or arm64")
    if output.is_symlink():
        raise ValueError("output must not be a symbolic link")
    if output.exists() and any(output.iterdir()):
        raise ValueError("output must be a new or empty disposable directory")
    output.mkdir(parents=True, exist_ok=True)

    artifacts: list[BuiltArtifact] = []
    for architecture in architectures:
        name = f"hubicg-station-windows-{architecture}-{version}.zip"
        artifacts.append(
            build_payload(
                source=source,
                scripts_dir=scripts_dir,
                engine=engine,
                version=version,
                architecture=architecture,
                output=output / name,
            )
        )

    manifest: dict[str, object] = {
        "schema": "hubicg.station.package-manifest/1",
        "package": {
            "name": "hubicg-station",
            "version": version,
            "engineVersion": engine_version(engine),
            "createdAt": created_at,
        },
        "community": {
            "repository": "HUBTECH-DEV/hubicg-community",
            "commit": community_commit,
            "release": f"windows-test-{version}",
        },
        "compatibility": {
            "stationEventContract": "hubicg.station.event/1",
            "stationAnswersContract": "hubicg.station.answers/1",
            "policyApiVersions": ["none"],
        },
        "artifacts": [
            {
                "name": item.path.name,
                "os": "windows",
                "arch": item.architecture,
                "format": "zip",
                "size": item.size,
                "sha256": item.sha256,
            }
            for item in artifacts
        ],
    }
    if signature_bundle_ref:
        manifest["provenance"] = {"signatureBundleRef": signature_bundle_ref}
    manifest_path = output / "station-package-manifest.json"
    manifest_path.write_bytes(canonical_json(manifest))

    bundles: list[Path] = []
    for item in artifacts:
        bundle_name = f"HubICG-Station-Windows-{item.architecture}-{version}-test.zip"
        readme = (
            "HubICG Station Windows source bundle (TEST ONLY)\r\n"
            f"Architecture: {item.architecture}\r\n"
            "Requires Windows 10/11 and Python 3.11+ in the current user context.\r\n"
            "Unsigned bundles require -AllowUnsignedTestPackage and are not release artifacts.\r\n"
            "Run Invoke-HubICGStationPackage.ps1 -Operation diagnose first.\r\n"
        ).encode()
        bundle_entries = {
            "Invoke-HubICGStationPackage.ps1": (scripts_dir / "Invoke-HubICGStationPackage.ps1").read_bytes(),
            "Uninstall-HubICGStation.ps1": (scripts_dir / "Uninstall-HubICGStation.ps1").read_bytes(),
            "station_installer.py": engine.read_bytes(),
            "station-package-manifest.json": manifest_path.read_bytes(),
            item.path.name: item.path.read_bytes(),
            "README.txt": readme,
        }
        bundle = output / bundle_name
        bundle.write_bytes(zip_bytes(bundle_entries, {"Invoke-HubICGStationPackage.ps1", "Uninstall-HubICGStation.ps1"}))
        bundles.append(bundle)

    checksummed = [manifest_path, *(item.path for item in artifacts), *bundles]
    checksums = "".join(f"{sha256_file(path)}  {path.name}\n" for path in sorted(checksummed, key=lambda p: p.name))
    (output / "SHA256SUMS").write_text(checksums, encoding="ascii", newline="\n")
    summary = {
        "schema": "hubicg.station.windows-build-evidence/1",
        "classification": "cross-built-source-test-bundle",
        "nativeWindowsExecution": False,
        "authenticodeValidated": False,
        "version": version,
        "communityCommit": community_commit,
        "communityCommitRole": "workspace-base-not-artifact-content-commit",
        "architectures": list(architectures),
        "manifest": manifest_path.name,
        "artifacts": [item.path.name for item in artifacts],
        "bundles": [item.name for item in bundles],
    }
    (output / "build-evidence.json").write_bytes(canonical_json(summary))
    return summary


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--source", type=Path, required=True, help="tree containing app/ and config/")
    result.add_argument("--output", type=Path, required=True)
    result.add_argument("--version", required=True)
    result.add_argument("--community-commit", required=True)
    result.add_argument("--created-at", required=True, help="explicit RFC 3339 timestamp for reproducibility")
    result.add_argument("--engine", type=Path, default=DEFAULT_ENGINE)
    result.add_argument("--scripts-dir", type=Path, default=DEFAULT_SCRIPTS)
    result.add_argument("--architecture", action="append", choices=ARCHITECTURES, dest="architectures")
    result.add_argument("--signature-bundle-ref")
    return result


def main() -> None:
    args = parser().parse_args()
    summary = build(
        source=args.source,
        output=args.output,
        version=args.version,
        community_commit=args.community_commit,
        created_at=args.created_at,
        architectures=tuple(args.architectures or ARCHITECTURES),
        engine=args.engine,
        scripts_dir=args.scripts_dir,
        signature_bundle_ref=args.signature_bundle_ref,
    )
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
