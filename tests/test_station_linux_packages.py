"""Linux-native packaging tests with only fixtures and disposable roots."""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
LINUX = ROOT / "installers" / "station" / "linux"
sys.path.insert(0, str(LINUX))

import build_packages
import hubicg_station_native as native


class LinuxPackageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="hubicg-station-linux-test-")
        self.base = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def release(self, artifact: Path, *, version: str = "0.1.0", package_format: str = "deb") -> Path:
        manifest = {
            "schema": "hubicg.station.package-manifest/1",
            "package": {
                "name": "hubicg-station",
                "version": version,
                "engineVersion": "1.1.0",
                "createdAt": "2026-11-30T12:00:00Z",
            },
            "community": {
                "repository": "HUBTECH-DEV/hubicg-community",
                "commit": "d81f18d86b30c23f10f832f945ba36bc9b66ee29",
                "release": "linux-fixture",
            },
            "compatibility": {
                "stationEventContract": "hubicg.station.event/1",
                "stationAnswersContract": "hubicg.station.answers/1",
                "policyApiVersions": ["none"],
            },
            "artifacts": [
                {
                    "name": artifact.name,
                    "os": "linux",
                    "arch": "arm64",
                    "format": package_format,
                    "size": artifact.stat().st_size,
                    "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
                }
            ],
        }
        path = self.base / "station-package-manifest.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        return path

    def platform_patches(self) -> tuple[mock._patch, mock._patch]:
        return (
            mock.patch("hubicg.station_installer.platform.system", return_value="Linux"),
            mock.patch("hubicg.station_installer.platform.machine", return_value="aarch64"),
        )

    def test_data_tree_preserves_contracts_and_has_an_exact_projection(self) -> None:
        tree = self.base / "tree"
        tree.mkdir()
        generated = build_packages.build_data_tree(tree, "0.1.0")
        verified = build_packages.verify_data_tree(tree)
        self.assertEqual(verified, generated)
        self.assertEqual(verified["schema"], "hubicg.station.package/1")
        self.assertEqual(
            verified["contracts"],
            {"events": "hubicg.station.event/1", "answers": "hubicg.station.answers/1"},
        )
        self.assertTrue((tree / "usr/bin/hubicg-station-lifecycle").is_file())
        self.assertFalse((tree / "etc").exists(), "native package must not own active configuration")

    def test_data_tree_rejects_an_unmanifested_native_file(self) -> None:
        tree = self.base / "tree"
        tree.mkdir()
        build_packages.build_data_tree(tree, "0.1.0")
        unexpected = tree / "usr/bin/unexpected"
        unexpected.write_text("unexpected\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "native package file set differs"):
            build_packages.verify_data_tree(tree)

    def test_data_tree_uses_i01_path_safety_for_the_internal_manifest(self) -> None:
        tree = self.base / "tree"
        tree.mkdir()
        build_packages.build_data_tree(tree, "0.1.0")
        manifest_path = tree / "usr/share/hubicg-station/package/station-package.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["files"][0]["path"] = "app/../../escape"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "invalid internal package content"):
            build_packages.verify_data_tree(tree)

    def test_tampered_artifact_is_rejected_before_native_extraction(self) -> None:
        artifact = self.base / "hubicg-station_0.1.0_arm64.deb"
        artifact.write_bytes(b"verified-before-tampering")
        manifest = self.release(artifact)
        artifact.write_bytes(artifact.read_bytes() + b"-tampered")
        system_patch, machine_patch = self.platform_patches()
        with (
            system_patch,
            machine_patch,
            mock.patch.object(native, "extract_native") as extraction,
            self.assertRaisesRegex(native.NativePackageError, "before extraction"),
        ):
            native.verify_native(manifest, artifact)
        extraction.assert_not_called()

    def test_release_then_internal_manifest_chain_is_verified(self) -> None:
        artifact = self.base / "hubicg-station_0.1.0_arm64.deb"
        artifact.write_bytes(b"native-package-fixture")
        manifest = self.release(artifact)
        source_tree = self.base / "source-tree"
        source_tree.mkdir()
        build_packages.build_data_tree(source_tree, "0.1.0")

        def extract_fixture(_artifact: Path, _format: str, destination: Path) -> None:
            shutil.copytree(source_tree, destination, dirs_exist_ok=True)

        system_patch, machine_patch = self.platform_patches()
        with system_patch, machine_patch, mock.patch.object(native, "extract_native", side_effect=extract_fixture):
            evidence = native.verify_native(manifest, artifact)
        self.assertEqual(evidence["manifestSchema"], "hubicg.station.package-manifest/1")
        self.assertEqual(evidence["internalManifestSchema"], "hubicg.station.package/1")
        self.assertEqual(evidence["eventContract"], "hubicg.station.event/1")
        self.assertEqual(evidence["answersContract"], "hubicg.station.answers/1")
        self.assertEqual(evidence["signature"], "not_declared")

    def test_package_manager_commands_cover_upgrade_rollback_and_remove(self) -> None:
        artifact = Path("/tmp/hubicg-station.rpm")
        self.assertIn("--oldpackage", native.package_manager_command("rollback", "rpm", artifact))
        self.assertIn("--force-downgrade", native.package_manager_command("rollback", "deb", artifact))
        self.assertEqual(native.package_manager_command("remove", "deb", None), ["dpkg", "--remove", "hubicg-station"])
        self.assertEqual(native.package_manager_command("remove", "rpm", None), ["rpm", "--erase", "hubicg-station"])


if __name__ == "__main__":
    unittest.main()
