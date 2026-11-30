#!/usr/bin/env python3
"""Build unsigned development macOS packages for the Station lifecycle engine."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
ENGINE = ROOT / "src" / "hubicg" / "station_installer.py"
POSTINSTALL = Path(__file__).with_name("scripts") / "postinstall"
UNINSTALL = Path(__file__).with_name("uninstall.sh")
BASE = Path("Library/Application Support/HubICG/Station")
EVENT_CONTRACT = "hubicg.station.event/1"
ANSWERS_CONTRACT = "hubicg.station.answers/1"
RELEASE_SCHEMA = "hubicg.station.package-manifest/1"
PACKAGE_SCHEMA = "hubicg.station.package/1"
ENGINE_VERSION = "1.1.0"
REPOSITORY = "HUBTECH-DEV/hubicg-community"


def canonical(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode()


def pretty(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def checked(command: list[str]) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["COPYFILE_DISABLE"] = "1"
    environment["COPY_EXTENDED_ATTRIBUTES_DISABLE"] = "1"
    return subprocess.run(
        command, check=True, text=True, capture_output=True, env=environment
    )


def validate_source(
    package_root: Path,
) -> tuple[dict[str, Any], list[tuple[Path, str]]]:
    manifest_path = package_root / "station-package.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise SystemExit(f"manifesto interno invalido: {error}") from error
    if manifest.get("schema") != PACKAGE_SCHEMA:
        raise SystemExit("manifesto interno deve usar hubicg.station.package/1")
    contracts = manifest.get("contracts")
    if contracts != {"events": EVENT_CONTRACT, "answers": ANSWERS_CONTRACT}:
        raise SystemExit("contratos event/1 e answers/1 devem permanecer exatos")
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise SystemExit("manifesto interno sem arquivos")
    expected = {"station-package.json"}
    validated: list[tuple[Path, str]] = []
    for item in files:
        relative = item.get("path")
        if (
            not isinstance(relative, str)
            or relative.startswith(("/", "../"))
            or "/../" in relative
        ):
            raise SystemExit(f"caminho interno inseguro: {relative!r}")
        source = package_root / "payload" / relative
        if source.is_symlink() or not source.is_file():
            raise SystemExit(f"arquivo interno ausente ou nao regular: {relative}")
        if source.stat().st_size != item.get("size") or sha256(source) != item.get(
            "sha256"
        ):
            raise SystemExit(f"hash/tamanho interno divergente: {relative}")
        archive_name = f"payload/{relative}"
        expected.add(archive_name)
        validated.append((source, archive_name))
    actual = {
        path.relative_to(package_root).as_posix()
        for path in package_root.rglob("*")
        if path.is_file()
    }
    if actual != expected:
        raise SystemExit(
            f"arvore do pacote diverge: extras={sorted(actual - expected)}, ausentes={sorted(expected - actual)}"
        )
    return manifest, validated


def zip_info(name: str, mode: int) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | mode) << 16
    return info


def build_inner_artifact(package_root: Path, destination: Path) -> dict[str, Any]:
    manifest, files = validate_source(package_root)
    with zipfile.ZipFile(
        destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        archive.writestr(zip_info("station-package.json", 0o644), canonical(manifest))
        by_path = {item["path"]: item for item in manifest["files"]}
        for source, archive_name in sorted(files, key=lambda item: item[1]):
            mode = int(by_path[archive_name.removeprefix("payload/")]["mode"], 8)
            archive.writestr(zip_info(archive_name, mode), source.read_bytes())
    return manifest


def release_manifest(
    *,
    version: str,
    created_at: str,
    commit: str,
    name: str,
    arch: str,
    artifact_format: str,
    artifact: Path,
) -> dict[str, Any]:
    return {
        "schema": RELEASE_SCHEMA,
        "package": {
            "name": "hubicg-station",
            "version": version,
            "engineVersion": ENGINE_VERSION,
            "createdAt": created_at,
        },
        "community": {
            "repository": REPOSITORY,
            "commit": commit,
            "release": f"i03m-development-{version}",
        },
        "compatibility": {
            "stationEventContract": EVENT_CONTRACT,
            "stationAnswersContract": ANSWERS_CONTRACT,
            "policyApiVersions": ["none"],
        },
        "artifacts": [
            {
                "name": name,
                "os": "macos",
                "arch": arch,
                "format": artifact_format,
                "size": artifact.stat().st_size,
                "sha256": sha256(artifact),
            }
        ],
    }


def distribution(identifier: str, version: str, arch: str) -> str:
    native_arch = "x86_64" if arch == "amd64" else "arm64"
    return f'''<?xml version="1.0" encoding="utf-8"?>
<installer-gui-script minSpecVersion="2">
  <title>HubICG Station {version} ({arch})</title>
  <options customize="never" require-scripts="false" hostArchitectures="{native_arch}"/>
  <choices-outline><line choice="default"/></choices-outline>
  <choice id="default" visible="false"><pkg-ref id="{identifier}"/></choice>
  <pkg-ref id="{identifier}" version="{version}" onConclusion="none">HubICG-Station-component.pkg</pkg-ref>
</installer-gui-script>
'''


def materialize_payload(
    root: Path,
    *,
    artifact: Path,
    manifest_path: Path,
    arch: str,
    version: str,
    identifier: str,
    commit: str,
) -> None:
    base = root / BASE
    for path in (base / "engine", base / "artifacts", base / "manifests", base / "bin"):
        path.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ENGINE, base / "engine" / "station_installer.py")
    shutil.copyfile(artifact, base / "artifacts" / artifact.name)
    shutil.copyfile(manifest_path, base / "manifests" / "station-package-manifest.json")
    shutil.copyfile(UNINSTALL, base / "bin" / "hubicg-station-remove")
    os.chmod(base / "bin" / "hubicg-station-remove", 0o755)
    metadata = {
        "schema": "hubicg.station.macos-package/1",
        "identifier": identifier,
        "version": version,
        "arch": arch,
        "communityCommit": commit,
        "contracts": {"events": EVENT_CONTRACT, "answers": ANSWERS_CONTRACT},
        "artifact": artifact.name,
    }
    (base / "package-info.json").write_bytes(pretty(metadata))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--arch", required=True, choices=("arm64", "amd64"))
    parser.add_argument("--package-root", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--community-commit", required=True)
    parser.add_argument(
        "--created-at", default=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    parser.add_argument("--emit-payload-root", type=Path)
    args = parser.parse_args()
    if len(args.community_commit) != 40 or any(
        ch not in "0123456789abcdef" for ch in args.community_commit
    ):
        parser.error("--community-commit deve ser SHA-1 hexadecimal completo")
    package_root = args.package_root.resolve()
    internal, _ = validate_source(package_root)
    version = internal.get("packageVersion")
    if not isinstance(version, str):
        parser.error("packageVersion ausente")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    identifier = f"dev.hubtech.hubicg.station.{args.arch}"
    pkg_name = f"HubICG-Station-{version}-macOS-{args.arch}.pkg"
    pkg_path = output / pkg_name
    with tempfile.TemporaryDirectory(prefix="hubicg-station-macos-") as temporary_name:
        temporary = Path(temporary_name)
        inner_name = f"hubicg-station-{version}-macos-{args.arch}.zip"
        inner = temporary / inner_name
        build_inner_artifact(package_root, inner)
        inner_manifest = release_manifest(
            version=version,
            created_at=args.created_at,
            commit=args.community_commit,
            name=inner.name,
            arch=args.arch,
            artifact_format="zip",
            artifact=inner,
        )
        inner_manifest_path = temporary / "station-package-manifest.json"
        inner_manifest_path.write_bytes(pretty(inner_manifest))
        payload = temporary / "payload"
        materialize_payload(
            payload,
            artifact=inner,
            manifest_path=inner_manifest_path,
            arch=args.arch,
            version=version,
            identifier=identifier,
            commit=args.community_commit,
        )
        if args.emit_payload_root:
            emitted = args.emit_payload_root.resolve()
            if emitted.exists():
                raise SystemExit(f"--emit-payload-root ja existe: {emitted}")
            shutil.copytree(payload, emitted)
        scripts = temporary / "scripts"
        scripts.mkdir()
        shutil.copyfile(POSTINSTALL, scripts / "postinstall")
        os.chmod(scripts / "postinstall", 0o755)
        checked(["/usr/bin/xattr", "-cr", str(payload), str(scripts)])
        component = temporary / "HubICG-Station-component.pkg"
        checked(
            [
                "/usr/bin/pkgbuild",
                "--root",
                str(payload),
                "--scripts",
                str(scripts),
                "--identifier",
                identifier,
                "--version",
                version,
                "--install-location",
                "/",
                "--filter",
                r"(^|/)\._",
                "--filter",
                r"(^|/)\.DS_Store$",
                str(component),
            ]
        )
        dist = temporary / "Distribution.xml"
        dist.write_text(distribution(identifier, version, args.arch), encoding="utf-8")
        checked(
            [
                "/usr/bin/productbuild",
                "--distribution",
                str(dist),
                "--package-path",
                str(temporary),
                str(pkg_path),
            ]
        )
        inner_summary = {
            "name": inner.name,
            "size": inner.stat().st_size,
            "sha256": sha256(inner),
            "manifestSha256": hashlib.sha256(canonical(inner_manifest)).hexdigest(),
        }
    outer_manifest = release_manifest(
        version=version,
        created_at=args.created_at,
        commit=args.community_commit,
        name=pkg_path.name,
        arch=args.arch,
        artifact_format="pkg",
        artifact=pkg_path,
    )
    manifest_path = output / f"{pkg_name}.manifest.json"
    manifest_path.write_bytes(pretty(outer_manifest))
    signature = subprocess.run(
        ["/usr/sbin/pkgutil", "--check-signature", str(pkg_path)],
        check=False,
        text=True,
        capture_output=True,
    )
    payload_files = checked(
        ["/usr/sbin/pkgutil", "--payload-files", str(pkg_path)]
    ).stdout.splitlines()
    receipt = {
        "schema": "hubicg.station.macos-build-receipt/1",
        "mode": "development-unsigned",
        "architecture": args.arch,
        "identifier": identifier,
        "version": version,
        "communityCommit": args.community_commit,
        "package": {
            "name": pkg_path.name,
            "size": pkg_path.stat().st_size,
            "sha256": sha256(pkg_path),
        },
        "outerManifest": {"name": manifest_path.name, "sha256": sha256(manifest_path)},
        "innerArtifact": inner_summary,
        "contracts": {"events": EVENT_CONTRACT, "answers": ANSWERS_CONTRACT},
        "signatureInspection": {
            "exitCode": signature.returncode,
            "output": (signature.stdout + signature.stderr).strip(),
        },
        "payloadFiles": payload_files,
        "notarization": "not-attempted-no-authorized-certificate",
    }
    receipt_path = output / f"{pkg_name}.build-receipt.json"
    receipt_path.write_bytes(pretty(receipt))
    print(
        json.dumps(
            {
                "package": str(pkg_path),
                "manifest": str(manifest_path),
                "receipt": str(receipt_path),
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
