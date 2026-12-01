"""Build auditable HubICG Station packages for one native Linux target.

The package transports the I01 lifecycle CLI and a complete
hubicg.station.package/1 bundle.  The native bootstrap validates that bundle
after verifying the outer artifact hash and before invoking the package
manager.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from hubicg.station_installer import StationError, load_package

PACKAGE_NAME = "hubicg-station"
REPOSITORY = "HUBTECH-DEV/hubicg-community"
EVENT_SCHEMA = "hubicg.station.event/1"
ANSWERS_SCHEMA = "hubicg.station.answers/1"
INTERNAL_SCHEMA = "hubicg.station.package/1"
RELEASE_SCHEMA = "hubicg.station.package-manifest/1"
ENGINE_VERSION = "1.1.0"
SUPPORTED = {
    "deb": {"arm64": "arm64", "amd64": "amd64"},
    "rpm": {"arm64": "aarch64", "amd64": "x86_64"},
}


@dataclass(frozen=True)
class PayloadFile:
    path: str
    content: bytes
    mode: int = 0o644
    kind: str = "program"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_file(path: Path, content: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    path.chmod(mode)


def payload_files(version: str) -> list[PayloadFile]:
    return [
        PayloadFile(
            "app/bin/hubicg-station-lifecycle",
            (ROOT / "installers/station/linux/hubicg-station-lifecycle").read_bytes(),
            0o755,
        ),
        PayloadFile("app/lib/hubicg/__init__.py", (ROOT / "src/hubicg/__init__.py").read_bytes()),
        PayloadFile(
            "app/lib/hubicg/station_installer.py",
            (ROOT / "src/hubicg/station_installer.py").read_bytes(),
        ),
        PayloadFile(
            "app/share/contracts/station-event.schema.json",
            (ROOT / "docs/schemas/station-event.schema.json").read_bytes(),
        ),
        PayloadFile(
            "app/share/contracts/station-package-manifest-v1.schema.json",
            (ROOT / "docs/schemas/station-package-manifest-v1.schema.json").read_bytes(),
        ),
        PayloadFile(
            "app/share/contracts/station-package.schema.json",
            (ROOT / "docs/schemas/station-package.schema.json").read_bytes(),
        ),
        PayloadFile(
            "app/share/licenses/AGPL-3.0-only.txt",
            (ROOT / "LICENSES/AGPL-3.0-only.txt").read_bytes(),
        ),
        PayloadFile("app/share/package-version.txt", f"{version}\n".encode()),
        PayloadFile("config/station.json", b'{"channel":"stable"}\n', kind="configuration"),
    ]


def projection_path(relative: str) -> PurePosixPath:
    path = PurePosixPath(relative)
    parts = path.parts
    if parts[:2] == ("app", "bin"):
        return PurePosixPath("usr/bin", *parts[2:])
    if parts[:2] == ("app", "lib"):
        return PurePosixPath("usr/lib/hubicg-station", *parts[2:])
    if parts[:3] == ("app", "share", "contracts"):
        return PurePosixPath("usr/share/hubicg-station/contracts", *parts[3:])
    if parts[:3] == ("app", "share", "licenses"):
        return PurePosixPath("usr/share/licenses/hubicg-station", *parts[3:])
    if parts[:2] == ("app", "share"):
        return PurePosixPath("usr/share/hubicg-station", *parts[2:])
    if parts[:1] == ("config",):
        return PurePosixPath("usr/share/hubicg-station/defaults", *parts[1:])
    raise ValueError(f"unmapped package path: {relative}")


def internal_manifest(version: str, files: list[PayloadFile]) -> dict[str, object]:
    return {
        "schema": INTERNAL_SCHEMA,
        "packageVersion": version,
        "minimumEngineVersion": ENGINE_VERSION,
        "contracts": {"events": EVENT_SCHEMA, "answers": ANSWERS_SCHEMA},
        "files": [
            {
                "path": item.path,
                "kind": item.kind,
                "sha256": hashlib.sha256(item.content).hexdigest(),
                "size": len(item.content),
                "mode": f"{item.mode:04o}",
            }
            for item in files
        ],
    }


def build_data_tree(destination: Path, version: str) -> dict[str, object]:
    files = payload_files(version)
    bundle = destination / "usr/share/hubicg-station/package"
    manifest = internal_manifest(version, files)
    write_file(
        bundle / "station-package.json",
        (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode(),
    )
    for item in files:
        write_file(bundle / "payload" / item.path, item.content, item.mode)
        write_file(destination / projection_path(item.path), item.content, item.mode)
    return manifest


def _regular_files(root: Path) -> set[str]:
    result: set[str] = set()
    for path in root.rglob("*"):
        if path.is_symlink() or (path.exists() and not path.is_file() and not path.is_dir()):
            raise ValueError(f"unsupported native package entry: {path}")
        if path.is_file():
            result.add(path.relative_to(root).as_posix())
    return result


def verify_data_tree(root: Path) -> dict[str, object]:
    bundle = root / "usr/share/hubicg-station/package"
    manifest_path = bundle / "station-package.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid internal package manifest: {error}") from error
    try:
        package = load_package(bundle)
    except StationError as error:
        raise ValueError(f"invalid internal package content: {error}") from error
    if manifest.get("schema") != INTERNAL_SCHEMA:
        raise ValueError("internal package schema is not hubicg.station.package/1")
    if package.version != manifest.get("packageVersion"):
        raise ValueError("internal package version differs after I01 validation")
    if manifest.get("minimumEngineVersion") != ENGINE_VERSION:
        raise ValueError("internal package engine version differs from the packaged engine")
    contracts = manifest.get("contracts")
    if contracts != {"events": EVENT_SCHEMA, "answers": ANSWERS_SCHEMA}:
        raise ValueError("public Station contracts changed")
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        raise ValueError("internal package has no files")
    expected = {"usr/share/hubicg-station/package/station-package.json"}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise TypeError("invalid internal package file entry")
        relative = entry["path"]
        bundle_path = bundle / "payload" / relative
        projected_path = root / projection_path(relative)
        expected.add(bundle_path.relative_to(root).as_posix())
        expected.add(projected_path.relative_to(root).as_posix())
        for candidate, label in ((bundle_path, "bundle"), (projected_path, "projection")):
            if candidate.is_symlink() or not candidate.is_file():
                raise ValueError(f"missing regular {label} file: {relative}")
            content = candidate.read_bytes()
            if len(content) != entry.get("size") or hashlib.sha256(content).hexdigest() != entry.get("sha256"):
                raise ValueError(f"{label} content differs from internal manifest: {relative}")
            requested_mode = int(str(entry.get("mode", "0644")), 8)
            if stat.S_IMODE(candidate.stat().st_mode) != requested_mode:
                raise ValueError(f"{label} mode differs from internal manifest: {relative}")
    actual = _regular_files(root)
    if actual != expected:
        raise ValueError(f"native package file set differs: extra={sorted(actual - expected)}, missing={sorted(expected - actual)}")
    return manifest


def normalized_architecture(value: str | None = None) -> str:
    machine = (value or platform.machine()).casefold()
    if machine in {"arm64", "aarch64"}:
        return "arm64"
    if machine in {"amd64", "x86_64"}:
        return "amd64"
    raise ValueError(f"unsupported architecture: {machine}")


def build_deb(tree: Path, version: str, architecture: str, output: Path) -> Path:
    if shutil.which("dpkg-deb") is None:
        raise RuntimeError("dpkg-deb is required to build Debian packages")
    package_root = tree.parent / "deb-root"
    shutil.copytree(tree, package_root)
    control = (
        f"Package: {PACKAGE_NAME}\nVersion: {version}\nArchitecture: {SUPPORTED['deb'][architecture]}\n"
        "Maintainer: HubTech <opensource@hubtech.dev>\n"
        "Depends: python3 (>= 3.11)\nSection: utils\nPriority: optional\n"
        "Description: HubICG Station auditable lifecycle CLI\n"
        " Headless lifecycle engine with stable Station event and answer contracts.\n"
    )
    write_file(package_root / "DEBIAN/control", control.encode())
    artifact = output / f"{PACKAGE_NAME}_{version}_{SUPPORTED['deb'][architecture]}.deb"
    subprocess.run(["dpkg-deb", "--root-owner-group", "--build", str(package_root), str(artifact)], check=True)
    return artifact


def _deterministic_tar(source: Path, destination: Path, epoch: int) -> None:
    with tarfile.open(destination, "w:gz", format=tarfile.PAX_FORMAT) as archive:
        for path in sorted(source.rglob("*")):
            relative = path.relative_to(source).as_posix()
            info = archive.gettarinfo(str(path), arcname=relative)
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            info.mtime = epoch
            if path.is_file():
                with path.open("rb") as stream:
                    archive.addfile(info, stream)
            else:
                archive.addfile(info)


def build_rpm(tree: Path, version: str, architecture: str, output: Path, epoch: int) -> Path:
    if shutil.which("rpmbuild") is None:
        raise RuntimeError("rpmbuild is required to build RPM packages")
    top = tree.parent / "rpmbuild"
    for directory in ("BUILD", "BUILDROOT", "RPMS", "SOURCES", "SPECS", "SRPMS"):
        (top / directory).mkdir(parents=True, exist_ok=True)
    source = top / "SOURCES/hubicg-station-root.tar.gz"
    _deterministic_tar(tree, source, epoch)
    rpm_arch = SUPPORTED["rpm"][architecture]
    spec = f"""Name: {PACKAGE_NAME}
Version: {version}
Release: 1
Summary: HubICG Station auditable lifecycle CLI
License: AGPL-3.0-only
BuildArch: {rpm_arch}
Requires: python3.11
Source0: hubicg-station-root.tar.gz

%description
Headless lifecycle engine with stable Station event and answer contracts.

%prep

%build

%install
mkdir -p %{{buildroot}}
tar -xzf %{{SOURCE0}} -C %{{buildroot}}

%files
/usr/bin/hubicg-station-lifecycle
/usr/lib/hubicg-station
/usr/share/hubicg-station
/usr/share/licenses/hubicg-station
"""
    spec_path = top / "SPECS/hubicg-station.spec"
    spec_path.write_text(spec, encoding="utf-8")
    subprocess.run(
        [
            "rpmbuild", "-bb", str(spec_path), "--target", rpm_arch,
            "--define", f"_topdir {top}", "--define", "_build_id_links none",
            "--define", f"source_date_epoch {epoch}",
        ],
        check=True,
    )
    candidates = list((top / "RPMS").rglob("*.rpm"))
    if len(candidates) != 1:
        raise RuntimeError(f"expected one RPM artifact, found {len(candidates)}")
    artifact = output / f"{PACKAGE_NAME}-{version}-1.{rpm_arch}.rpm"
    shutil.copy2(candidates[0], artifact)
    return artifact


def build_package(args: argparse.Namespace) -> None:
    architecture = normalized_architecture()
    if args.arch and args.arch != architecture:
        raise SystemExit(f"requested {args.arch}, but builder is running on {architecture}; cross-build refused")
    output = Path(args.output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hubicg-station-linux-build-") as temporary:
        tree = Path(temporary) / "data"
        tree.mkdir()
        build_data_tree(tree, args.version)
        verify_data_tree(tree)
        if args.format == "deb":
            artifact = build_deb(tree, args.version, architecture, output)
        else:
            artifact = build_rpm(tree, args.version, architecture, output, args.source_date_epoch)
    print(json.dumps({"artifact": str(artifact), "sha256": sha256_file(artifact), "size": artifact.stat().st_size}))


def infer_artifact(path: Path) -> tuple[str, str]:
    name = path.name
    if name.endswith("_arm64.deb"):
        return "deb", "arm64"
    if name.endswith("_amd64.deb"):
        return "deb", "amd64"
    if name.endswith(".aarch64.rpm"):
        return "rpm", "arm64"
    if name.endswith(".x86_64.rpm"):
        return "rpm", "amd64"
    raise ValueError(f"cannot infer format and architecture from {name}")


def build_release_manifest(args: argparse.Namespace) -> None:
    output = Path(args.output_dir).resolve()
    artifacts = []
    for path in sorted([*output.glob("*.deb"), *output.glob("*.rpm")]):
        package_format, architecture = infer_artifact(path)
        if args.version not in path.name:
            continue
        artifacts.append(
            {
                "name": path.name,
                "os": "linux",
                "arch": architecture,
                "format": package_format,
                "size": path.stat().st_size,
                "sha256": sha256_file(path),
            }
        )
    if not artifacts:
        raise SystemExit("no matching Linux artifacts found")
    created_at = args.created_at or datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    document = {
        "schema": RELEASE_SCHEMA,
        "package": {
            "name": PACKAGE_NAME,
            "version": args.version,
            "engineVersion": ENGINE_VERSION,
            "createdAt": created_at,
        },
        "community": {"repository": REPOSITORY, "commit": args.commit, "release": f"linux-lab-{args.version}"},
        "compatibility": {
            "stationEventContract": EVENT_SCHEMA,
            "stationAnswersContract": ANSWERS_SCHEMA,
            "policyApiVersions": ["none"],
        },
        "artifacts": artifacts,
    }
    destination = output / args.manifest_name
    destination.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"manifest": str(destination), "sha256": sha256_file(destination), "artifacts": len(artifacts)}))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser()
    commands = root.add_subparsers(dest="command", required=True)
    package = commands.add_parser("package")
    package.add_argument("--format", choices=sorted(SUPPORTED), required=True)
    package.add_argument("--arch", choices=("arm64", "amd64"))
    package.add_argument("--version", required=True)
    package.add_argument("--output-dir", required=True)
    package.add_argument("--source-date-epoch", type=int, default=int(os.environ.get("SOURCE_DATE_EPOCH", "1795996800")))
    package.set_defaults(handler=build_package)
    manifest = commands.add_parser("manifest")
    manifest.add_argument("--version", required=True)
    manifest.add_argument("--commit", required=True)
    manifest.add_argument("--output-dir", required=True)
    manifest.add_argument("--created-at")
    manifest.add_argument("--manifest-name", default="station-package-manifest.json")
    manifest.set_defaults(handler=build_release_manifest)
    return root


def main() -> None:
    args = parser().parse_args()
    args.handler(args)


if __name__ == "__main__":
    main()
