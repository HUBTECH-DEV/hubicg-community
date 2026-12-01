from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MACOS = ROOT / "installers" / "station" / "macos"
BUILD = MACOS / "build_package.py"
VERIFY = MACOS / "verify_package.py"
POSTINSTALL = MACOS / "scripts" / "postinstall"
COMMIT = "d81f18d86b30c23f10f832f945ba36bc9b66ee29"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def host_architecture() -> str:
    machine = platform.machine().casefold()
    if machine in ("arm64", "aarch64"):
        return "arm64"
    if machine in ("amd64", "x86_64"):
        return "amd64"
    raise unittest.SkipTest(f"arquitetura macOS sem fixture: {machine}")


class MacosPackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if platform.system() != "Darwin":
            raise unittest.SkipTest("pkgbuild/productbuild exigem macOS")
        cls.temporary = tempfile.TemporaryDirectory(prefix="hubicg-i03m-test-")
        cls.work = Path(cls.temporary.name)
        cls.outputs: dict[tuple[str, str], dict[str, Path]] = {}
        for version, fixture in (("1.0.0", "package-v1"), ("2.0.0", "package-v2")):
            for arch in ("arm64", "amd64"):
                output = cls.work / "artifacts" / version / arch
                payload = cls.work / "payloads" / version / arch
                result = subprocess.run(
                    [
                        sys.executable,
                        str(BUILD),
                        "--arch",
                        arch,
                        "--package-root",
                        str(ROOT / "tests" / "fixtures" / "station" / fixture),
                        "--output-dir",
                        str(output),
                        "--emit-payload-root",
                        str(payload),
                        "--community-commit",
                        COMMIT,
                        "--created-at",
                        "2026-11-30T12:00:00Z",
                    ],
                    text=True,
                    capture_output=True,
                    check=True,
                )
                built = json.loads(result.stdout)
                cls.outputs[(version, arch)] = {
                    "package": Path(built["package"]),
                    "manifest": Path(built["manifest"]),
                    "receipt": Path(built["receipt"]),
                    "payload": payload,
                }

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temporary.cleanup()

    def test_separate_architecture_packages_and_receipts(self) -> None:
        hashes = set()
        for arch in ("arm64", "amd64"):
            built = self.outputs[("1.0.0", arch)]
            manifest = json.loads(built["manifest"].read_text(encoding="utf-8"))
            receipt = json.loads(built["receipt"].read_text(encoding="utf-8"))
            artifact = manifest["artifacts"][0]
            self.assertEqual("hubicg.station.package-manifest/1", manifest["schema"])
            self.assertEqual(
                "hubicg.station.event/1",
                manifest["compatibility"]["stationEventContract"],
            )
            self.assertEqual(
                "hubicg.station.answers/1",
                manifest["compatibility"]["stationAnswersContract"],
            )
            self.assertEqual(arch, artifact["arch"])
            self.assertEqual("pkg", artifact["format"])
            self.assertEqual(built["package"].stat().st_size, artifact["size"])
            self.assertEqual(digest(built["package"]), artifact["sha256"])
            self.assertEqual("development-unsigned", receipt["mode"])
            normalized = [item.removeprefix("./") for item in receipt["payloadFiles"]]
            self.assertIn(
                "Library/Application Support/HubICG/Station/engine/station_installer.py",
                normalized,
            )
            expanded = self.work / "expanded" / arch
            expanded.parent.mkdir(exist_ok=True)
            subprocess.run(
                ["/usr/sbin/pkgutil", "--expand", str(built["package"]), str(expanded)],
                check=True,
                capture_output=True,
            )
            distribution = ET.parse(expanded / "Distribution").getroot()
            expected_native = "x86_64" if arch == "amd64" else "arm64"
            self.assertEqual(
                expected_native,
                distribution.find("options").attrib["hostArchitectures"],
            )
            package_info = ET.parse(
                expanded / "HubICG-Station-component.pkg" / "PackageInfo"
            ).getroot()
            self.assertEqual(
                f"dev.hubtech.hubicg.station.{arch}", package_info.attrib["identifier"]
            )
            self.assertEqual("1.0.0", package_info.attrib["version"])
            hashes.add(artifact["sha256"])
        self.assertEqual(2, len(hashes))

    def test_host_verifier_hashes_before_native_signature_inspection(self) -> None:
        built = self.outputs[("1.0.0", host_architecture())]
        result = subprocess.run(
            [
                sys.executable,
                str(VERIFY),
                "--manifest",
                str(built["manifest"]),
                "--package",
                str(built["package"]),
                "--allow-unsigned-development",
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        receipt = json.loads(result.stdout)
        self.assertTrue(receipt["hashVerifiedBeforeNativeInspection"])
        self.assertFalse(receipt["installationAttempted"])
        self.assertEqual("unsigned-development", receipt["signature"])

    def test_tampered_pkg_is_rejected_before_native_inspection(self) -> None:
        built = self.outputs[("1.0.0", "arm64")]
        tampered_dir = self.work / "tampered"
        tampered_dir.mkdir(exist_ok=True)
        tampered = tampered_dir / built["package"].name
        tampered.write_bytes(built["package"].read_bytes() + b"tamper")
        result = subprocess.run(
            [
                sys.executable,
                str(VERIFY),
                "--manifest",
                str(built["manifest"]),
                "--package",
                str(tampered),
                "--allow-unsigned-development",
            ],
            check=False,
            text=True,
            capture_output=True,
        )
        self.assertEqual(1, result.returncode)
        self.assertIn("antes da inspecao nativa", result.stderr)

    def test_other_arch_is_built_but_not_claimed_native_on_host(self) -> None:
        other_arch = "amd64" if host_architecture() == "arm64" else "arm64"
        built = self.outputs[("1.0.0", other_arch)]
        result = subprocess.run(
            [
                sys.executable,
                str(VERIFY),
                "--manifest",
                str(built["manifest"]),
                "--package",
                str(built["package"]),
                "--allow-unsigned-development",
            ],
            check=False,
            text=True,
            capture_output=True,
        )
        self.assertEqual(4, result.returncode)
        self.assertIn(f"destina-se a macos/{other_arch}", result.stderr)

    def test_development_payload_upgrade_rollback_remove_preserves_configuration(
        self,
    ) -> None:
        root = self.work / "disposable-root"
        target = root / "Library/Application Support/HubICG/Station/runtime"
        environment = os.environ.copy()
        environment.update(
            {
                "HUBICG_STATION_DEVELOPMENT": "1",
                "HUBICG_STATION_PYTHON": sys.executable,
            }
        )
        native_arch = host_architecture()
        v1 = self.outputs[("1.0.0", native_arch)]["payload"]
        shutil.copytree(v1, root, dirs_exist_ok=True)
        subprocess.run(
            [str(POSTINSTALL), "package", "/", str(root)],
            env=environment,
            check=True,
            capture_output=True,
        )
        config = target / "config" / "station.json"
        config.write_text('{"setting":"user-preserved"}\n', encoding="utf-8")
        v2 = self.outputs[("2.0.0", native_arch)]["payload"]
        shutil.copytree(v2, root, dirs_exist_ok=True)
        subprocess.run(
            [str(POSTINSTALL), "package", "/", str(root)],
            env=environment,
            check=True,
            capture_output=True,
        )
        state = json.loads(
            (target / ".hubicg-station" / "state.json").read_text(encoding="utf-8")
        )
        self.assertEqual("2.0.0", state["active"]["packageVersion"])
        self.assertEqual(
            '{"setting":"user-preserved"}\n', config.read_text(encoding="utf-8")
        )
        engine = (
            root
            / "Library/Application Support/HubICG/Station/engine/station_installer.py"
        )
        subprocess.run(
            [
                sys.executable,
                str(engine),
                "--target",
                str(target),
                "--json",
                "rollback",
            ],
            check=True,
            capture_output=True,
        )
        rolled_back = json.loads(
            (target / ".hubicg-station" / "state.json").read_text(encoding="utf-8")
        )
        self.assertEqual("1.0.0", rolled_back["active"]["packageVersion"])
        self.assertEqual(
            '{"setting":"user-preserved"}\n', config.read_text(encoding="utf-8")
        )
        remover = (
            root
            / "Library/Application Support/HubICG/Station/bin/hubicg-station-remove"
        )
        subprocess.run(
            [str(remover), "--root", str(root), "--development"],
            env=environment,
            check=True,
            capture_output=True,
        )
        final_state = json.loads(
            (target / ".hubicg-station" / "state.json").read_text(encoding="utf-8")
        )
        self.assertIsNone(final_state["active"])
        self.assertTrue(config.is_file())
        self.assertEqual(
            '{"setting":"user-preserved"}\n', config.read_text(encoding="utf-8")
        )
        receipt = json.loads(
            (target / ".hubicg-station" / "native-package-receipt.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual("hubicg.station.macos-install-receipt/1", receipt["schema"])
        self.assertFalse((target / "app").exists())
        self.assertFalse(
            (root / "Library/Application Support/HubICG/Station/engine").exists()
        )


if __name__ == "__main__":
    unittest.main()
