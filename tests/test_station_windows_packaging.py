"""I03W Windows packaging: deterministic bundles and simulated lifecycle evidence."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = ROOT / "installers" / "station" / "windows"
FIXTURES = ROOT / "tests" / "fixtures" / "station" / "windows"
BASE_COMMIT = "d81f18d86b30c23f10f832f945ba36bc9b66ee29"
CREATED_AT = "2026-11-30T12:00:00-03:00"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise AssertionError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


builder = load_module("hubicg_windows_builder", WINDOWS / "build_windows_packages.py")
verifier = load_module("hubicg_windows_verifier", WINDOWS / "verify_windows_packages.py")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class WindowsPackageBuildTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="hubicg-i03w-tests-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def build(self, output: Path, version: str = "1.0.0", fixture: str = "v1") -> dict[str, object]:
        return builder.build(
            source=FIXTURES / fixture,
            output=output,
            version=version,
            community_commit=BASE_COMMIT,
            created_at=CREATED_AT,
        )

    def test_build_is_deterministic_for_both_architectures(self) -> None:
        first = self.root / "first"
        second = self.root / "second"
        self.build(first)
        self.build(second)
        first_files = {path.name: digest(path) for path in first.iterdir() if path.is_file()}
        second_files = {path.name: digest(path) for path in second.iterdir() if path.is_file()}
        self.assertEqual(first_files, second_files)
        evidence = json.loads((first / "build-evidence.json").read_text(encoding="utf-8"))
        self.assertEqual(evidence["architectures"], ["amd64", "arm64"])
        self.assertFalse(evidence["nativeWindowsExecution"])
        self.assertFalse(evidence["authenticodeValidated"])

    def test_two_manifest_chain_and_public_contracts(self) -> None:
        output = self.root / "release"
        self.build(output)
        release = json.loads((output / "station-package-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(release["schema"], "hubicg.station.package-manifest/1")
        self.assertEqual(release["compatibility"]["stationEventContract"], "hubicg.station.event/1")
        self.assertEqual(release["compatibility"]["stationAnswersContract"], "hubicg.station.answers/1")
        self.assertNotIn("provenance", release, "unsigned lab build must not imply signature provenance")
        self.assertEqual({item["arch"] for item in release["artifacts"]}, {"amd64", "arm64"})

        for artifact in release["artifacts"]:
            payload = output / artifact["name"]
            self.assertEqual(payload.stat().st_size, artifact["size"])
            self.assertEqual(digest(payload), artifact["sha256"])
            with zipfile.ZipFile(payload) as archive:
                internal = json.loads(archive.read("station-package.json"))
                self.assertEqual(internal["schema"], "hubicg.station.package/1")
                self.assertEqual(internal["contracts"]["events"], "hubicg.station.event/1")
                self.assertEqual(internal["contracts"]["answers"], "hubicg.station.answers/1")
                self.assertEqual(archive.read("payload/app/package-architecture.txt").decode().strip(), artifact["arch"])
                expected_names = {f"payload/{entry['path']}" for entry in internal["files"]} | {"station-package.json"}
                self.assertEqual(set(archive.namelist()), expected_names)
                for entry in internal["files"]:
                    content = archive.read(f"payload/{entry['path']}")
                    self.assertEqual(len(content), entry["size"])
                    self.assertEqual(hashlib.sha256(content).hexdigest(), entry["sha256"])

    def test_bundle_contains_bootstrap_manifest_engine_and_one_payload(self) -> None:
        output = self.root / "release"
        self.build(output)
        for architecture in ("amd64", "arm64"):
            bundle = output / f"HubICG-Station-Windows-{architecture}-1.0.0-test.zip"
            with zipfile.ZipFile(bundle) as archive:
                names = set(archive.namelist())
                self.assertIn("Invoke-HubICGStationPackage.ps1", names)
                self.assertIn("Uninstall-HubICGStation.ps1", names)
                self.assertIn("station_installer.py", names)
                self.assertIn("station-package-manifest.json", names)
                self.assertIn(f"hubicg-station-windows-{architecture}-1.0.0.zip", names)
                self.assertNotIn(f"hubicg-station-windows-{'arm64' if architecture == 'amd64' else 'amd64'}-1.0.0.zip", names)

    def test_fixture_lifecycle_for_both_architectures_is_explicitly_simulated(self) -> None:
        v1 = self.root / "v1"
        v2 = self.root / "v2"
        evidence = self.root / "evidence"
        self.build(v1, "1.0.0", "v1")
        self.build(v2, "2.0.0", "v2")
        summary = verifier.verify(v1, v2, evidence)
        self.assertEqual(len(summary["architectures"]), 2)
        for result in summary["architectures"]:
            self.assertTrue(result["platformProbe"]["simulated"])
            self.assertFalse(result["nativeWindowsExecution"])
            self.assertFalse(result["authenticodeValidated"])
            self.assertTrue(result["tamperedArtifactRejectedBeforeExtraction"])
            self.assertEqual(result["contracts"], {"events": "hubicg.station.event/1", "answers": "hubicg.station.answers/1"})
            self.assertEqual(result["operations"]["install-v1"], "installed")
            self.assertEqual(result["operations"]["upgrade-v2"], "updated")
            self.assertEqual(result["operations"]["rollback-v1"], "updated")
            self.assertEqual(result["operations"]["remove"], "updated")
            architecture_dir = evidence / result["architecture"]
            self.assertTrue((architecture_dir / "tampered-artifact.jsonl").is_file())
            self.assertTrue((architecture_dir / "evidence.json").is_file())


class WindowsPowerShellStaticTests(unittest.TestCase):
    def test_scripts_are_utf8_bom_and_keep_platform_adapter_boundary(self) -> None:
        for path in sorted(WINDOWS.glob("*.ps1")):
            with self.subTest(path=path.name):
                content = path.read_bytes()
                self.assertTrue(content.startswith(b"\xef\xbb\xbf"))
                self.assertFalse(content[3:].startswith(b"\xef\xbb\xbf"))
                content.decode("utf-8-sig")
        adapter = (WINDOWS / "Invoke-HubICGStationPackage.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("Get-AuthenticodeSignature", adapter)
        self.assertIn("hubicg.station.package-manifest/1", adapter)
        self.assertIn("hubicg.station.event/1", adapter)
        self.assertIn("hubicg.station.answers/1", adapter)
        self.assertIn("HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall", adapter)
        self.assertIn("AllowElevatedPerUser", adapter)
        self.assertNotIn("Expand-Archive", adapter, "the common engine owns verified extraction")
        self.assertNotIn("Remove-Item -LiteralPath $Target", adapter, "configuration must not be recursively deleted")

    def test_authenticode_helper_signs_only_staged_scripts_with_sha256(self) -> None:
        signing = (WINDOWS / "Sign-HubICGStation.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("Cert:\\CurrentUser\\My", signing)
        self.assertIn("-HashAlgorithm SHA256", signing)
        self.assertIn("-TimestampServer", signing)
        self.assertIn("Get-AuthenticodeSignature", signing)


if __name__ == "__main__":
    unittest.main()
