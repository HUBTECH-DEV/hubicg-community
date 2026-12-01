from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EMIT = ROOT / "scripts/build_station_matrix_evidence.py"
BUILD = ROOT / "scripts/build_station_release.py"
REVISION = "d81f18d86b30c23f10f832f945ba36bc9b66ee29"
TARGETS = (
    "linux-amd64",
    "linux-arm64",
    "macos-amd64",
    "macos-arm64",
    "windows-amd64",
    "windows-arm64",
)
CHECKS = (
    "build",
    "contracts",
    "integrity",
    "tamper",
    "install",
    "update",
    "rollback",
    "remove",
    "configuration-preserved",
)


class StationReleasePipelineTests(unittest.TestCase):
    def run_command(
        self, *command: object, success: bool = True
    ) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [sys.executable, *map(str, command)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        if success and result.returncode != 0:
            self.fail(
                f"command failed: {result.args}\nstdout={result.stdout}\nstderr={result.stderr}"
            )
        return result

    def create_inputs(
        self, root: Path, classification: str = "pipeline-native-unsigned-laboratory"
    ) -> None:
        for target in TARGETS:
            os_name, architecture = target.split("-", 1)
            directory = root / target
            directory.mkdir(parents=True, exist_ok=True)
            artifact_names = [f"hubicg-station-{target}.test"]
            if os_name == "linux":
                artifact_names.append(f"hubicg-station-{target}.rpm.test")
            for name in artifact_names:
                (directory / name).write_bytes(f"artifact:{target}:{name}\n".encode())
            (directory / "station-package-manifest.json").write_text(
                json.dumps(
                    {"schema": "hubicg.station.package-manifest/1", "target": target}
                )
                + "\n",
                encoding="utf-8",
            )
            (directory / "lifecycle.log").write_text(
                f"target={target} status=passed\n", encoding="utf-8"
            )
            (directory / "environment.json").write_text(
                json.dumps({"os": os_name, "arch": architecture, "clean": True}) + "\n",
                encoding="utf-8",
            )
            command: list[object] = [
                EMIT,
                "--root",
                directory,
                "--output",
                "matrix-evidence.json",
                "--target",
                target,
                "--revision",
                REVISION,
                "--classification",
                classification,
                "--manifest",
                "station-package-manifest.json",
                "--log",
                "lifecycle.log",
                "--environment",
                "environment.json",
                "--package-signature",
                "not-performed" if os_name == "linux" else "unsigned-development",
                "--authenticode",
                "not-performed" if os_name == "windows" else "not-applicable",
                "--notarization",
                "not-performed" if os_name == "macos" else "not-applicable",
            ]
            for name in artifact_names:
                command.extend(("--artifact", name))
            for check in CHECKS:
                command.extend(("--check", f"{check}=passed"))
            self.run_command(*command)

    def test_builds_and_verifies_exact_six_target_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            inputs = root / "inputs"
            output = root / "candidate"
            self.create_inputs(inputs)
            self.run_command(
                BUILD,
                "build",
                "--input",
                inputs,
                "--output",
                output,
                "--revision",
                REVISION,
                "--created-at",
                "2026-11-30T18:00:00Z",
            )
            verified = self.run_command(BUILD, "verify", "--directory", output)
            self.assertIn("targets=6 artifacts=8", verified.stdout)
            gate = json.loads((output / "GATE-REPORT.json").read_text(encoding="utf-8"))
            self.assertEqual(
                gate["evidenceClass"], "pipeline-native-unsigned-laboratory"
            )
            self.assertEqual(gate["signing"], "not-performed")
            provenance = json.loads(
                (output / "PROVENANCE.intoto.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                provenance["signing"], {"attestation": False, "status": "not-performed"}
            )
            self.assertEqual(len(provenance["subject"]), 8)
            sbom = json.loads((output / "SBOM.spdx.json").read_text(encoding="utf-8"))
            component_names = {package["name"] for package in sbom["packages"]}
            self.assertIn("hubicg-station-lifecycle-engine", component_names)
            self.assertIn("Python runtime", component_names)
            self.assertIn("hubicg-station-windows-arm64-adapter", component_names)

    def test_rejects_prior_evidence_as_new_pipeline_execution(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            inputs = root / "inputs"
            self.create_inputs(
                inputs, classification="prior-native-unsigned-laboratory"
            )
            result = self.run_command(
                BUILD,
                "build",
                "--input",
                inputs,
                "--output",
                root / "candidate",
                "--revision",
                REVISION,
                success=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("prior evidence", result.stderr)

    def test_rejects_missing_target_and_tampered_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            inputs = root / "inputs"
            self.create_inputs(inputs)
            missing = inputs / "windows-arm64" / "matrix-evidence.json"
            missing.unlink()
            result = self.run_command(
                BUILD,
                "build",
                "--input",
                inputs,
                "--output",
                root / "missing-output",
                "--revision",
                REVISION,
                success=False,
            )
            self.assertIn("exactly six targets", result.stderr)

            self.create_inputs(inputs)
            tampered = inputs / "macos-arm64" / "hubicg-station-macos-arm64.test"
            tampered.write_bytes(tampered.read_bytes() + b"tamper")
            result = self.run_command(
                BUILD,
                "build",
                "--input",
                inputs,
                "--output",
                root / "tampered-output",
                "--revision",
                REVISION,
                success=False,
            )
            self.assertIn("differs from its receipt", result.stderr)

    def test_checksum_gate_detects_post_build_change(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            inputs = root / "inputs"
            output = root / "candidate"
            self.create_inputs(inputs)
            self.run_command(
                BUILD,
                "build",
                "--input",
                inputs,
                "--output",
                output,
                "--revision",
                REVISION,
                "--created-at",
                "2026-11-30T18:00:00Z",
            )
            artifact = next((output / "artifacts").rglob("*.test"))
            artifact.write_bytes(artifact.read_bytes() + b"changed")
            result = self.run_command(
                BUILD, "verify", "--directory", output, success=False
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("differs from index", result.stderr)

    def test_source_scripts_are_fixed_by_repository_manifest(self) -> None:
        manifest = (ROOT / "MANIFEST.sha256").read_text(encoding="utf-8")
        for relative in (
            "scripts/build_station_matrix_evidence.py",
            "scripts/build_station_release.py",
            "tests/test_station_release_pipeline.py",
        ):
            if not (ROOT / relative).exists():
                self.fail(f"missing source: {relative}")
            # MANIFEST.sha256 is regenerated at the integration boundary.
            self.assertIn(relative, manifest)
            expected = hashlib.sha256((ROOT / relative).read_bytes()).hexdigest()
            self.assertIn(f"{expected}  {relative}", manifest)

    def test_prior_evidence_registry_cannot_claim_new_pipeline_or_signing(self) -> None:
        record = json.loads(
            (
                ROOT / "docs/release/station-native-prior-evidence-20261130.json"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(record["classification"], "prior-native-unsigned-laboratory")
        self.assertEqual(record["pipelineExecution"]["status"], "not-executed")
        self.assertFalse(record["executionRevisionUniform"])
        self.assertEqual(
            tuple(sorted(item["id"] for item in record["targets"])), TARGETS
        )
        self.assertTrue(
            all(
                item["status"] == "passed-functional-unsigned"
                for item in record["targets"]
            )
        )
        self.assertFalse(record["publication"]["authorized"])
        self.assertFalse(record["publication"]["performed"])
        for item in record["targets"]:
            self.assertNotIn("valid", item["signing"].values())
        by_id = {item["id"]: item for item in record["targets"]}
        self.assertEqual(
            by_id["macos-amd64"]["lifecycleArtifacts"][0]["sha256"],
            "846e6b44f00ec20d70aa7a3c0fc4f5e03646392c52ee49a19a9ff05c8c5ccf78",
        )
        self.assertNotEqual(
            by_id["macos-amd64"]["lifecycleArtifacts"][0]["sha256"],
            by_id["macos-amd64"]["distinctLocalReferenceArtifacts"][0]["sha256"],
        )
        self.assertEqual(
            by_id["windows-arm64"]["lifecycleArtifacts"][0]["sha256"],
            "18192a54d23f8476af58f0d5ed25449b5c49774642583f2b335d5378e9a22ab3",
        )
        self.assertNotEqual(
            by_id["windows-arm64"]["lifecycleArtifacts"][0]["sha256"],
            by_id["windows-arm64"]["distinctLocalReferenceArtifacts"][0]["sha256"],
        )
        self.assertIn("Windows 11", by_id["windows-amd64"]["environment"])
        self.assertIn(
            "Windows Server 2025",
            by_id["windows-amd64"]["complementaryRunnerEvidence"]["environment"],
        )


if __name__ == "__main__":
    unittest.main()
