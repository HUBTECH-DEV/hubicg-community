"""Platform-neutral Station package lifecycle tests.

All operations use local fixtures and disposable directories.  No network,
system package manager, account or real user configuration is touched.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

from hubicg.station_installer import ENGINE_VERSION
from tests.station_fakes.validate_events import validate_event

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_V1 = ROOT / "tests" / "fixtures" / "station" / "package-v1"
PACKAGE_V2 = ROOT / "tests" / "fixtures" / "station" / "package-v2"


class Result:
    def __init__(self, process: subprocess.CompletedProcess[str]):
        self.code = process.returncode
        self.stdout = process.stdout
        self.stderr = process.stderr
        self.events = [json.loads(line) for line in process.stdout.splitlines() if line.strip()]
        for event in self.events:
            validate_event(event)

    def status(self, step: str) -> str:
        return next(event["status"] for event in self.events if event["type"] == "step_end" and event["step"] == step)

    def end(self, step: str) -> dict:
        return next(event for event in self.events if event["type"] == "step_end" and event["step"] == step)

    def __repr__(self) -> str:
        return f"code={self.code}\nstdout={self.stdout}\nstderr={self.stderr}"


class StationLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="hubicg-station-lifecycle-")
        self.base = Path(self.temporary.name)
        self.target = self.base / "station"
        self.process_temp = self.base / "process-temp"
        self.process_temp.mkdir()
        self.release_v1 = self.build_release(PACKAGE_V1, "1.0.0", "hubicg-station-v1.zip")
        self.release_v2 = self.build_release(PACKAGE_V2, "2.0.0", "hubicg-station-v2.zip")

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def run_engine(
        self,
        command: str,
        *arguments: str,
        target: Path | None = None,
        extra_environment: dict[str, str] | None = None,
    ) -> Result:
        selected_target = target or self.target
        environment = {
            **os.environ,
            "PYTHONPATH": str(ROOT / "src"),
            "TMPDIR": str(self.process_temp),
        }
        if extra_environment:
            environment.update(extra_environment)
        process = subprocess.run(
            [
                sys.executable,
                "-m",
                "hubicg.station_installer",
                "--target",
                str(selected_target),
                "--json",
                command,
                *arguments,
            ],
            check=False,
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        return Result(process)

    def install_v1(self) -> Result:
        result = self.run_engine("install", *self.release_args(self.release_v1))
        self.assertEqual(result.code, 0, result)
        self.assertEqual(result.status("operation"), "installed", result)
        return result

    def build_release(
        self, package: Path, version: str, artifact_name: str, artifact_format: str = "zip"
    ) -> tuple[Path, Path]:
        release_dir = self.base / f"release-{artifact_name}"
        release_dir.mkdir()
        artifact = release_dir / artifact_name
        sources = sorted(path for path in package.rglob("*") if path.is_file())
        if artifact_format == "zip":
            with zipfile.ZipFile(artifact, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for source in sources:
                    archive.write(source, source.relative_to(package).as_posix())
        elif artifact_format == "tar.gz":
            with tarfile.open(artifact, "w:gz") as archive:
                for source in sources:
                    archive.add(source, arcname=source.relative_to(package).as_posix(), recursive=False)
        else:
            raise AssertionError(f"unsupported test artifact format: {artifact_format}")
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        os_name = {"Windows": "windows", "Darwin": "macos", "Linux": "linux"}[platform.system()]
        machine = platform.machine().casefold()
        architecture = "amd64" if machine in ("amd64", "x86_64") else "arm64"
        manifest = {
            "schema": "hubicg.station.package-manifest/1",
            "package": {
                "name": "hubicg-station",
                "version": version,
                "engineVersion": ENGINE_VERSION,
                "createdAt": "2026-11-30T12:00:00Z",
            },
            "community": {
                "repository": "HUBTECH-DEV/hubicg-community",
                "commit": "d81f18d86b30c23f10f832f945ba36bc9b66ee29",
                "release": f"fixture-{version}",
            },
            "compatibility": {
                "stationEventContract": "hubicg.station.event/1",
                "stationAnswersContract": "hubicg.station.answers/1",
                "policyApiVersions": ["none"],
            },
            "artifacts": [{
                "name": artifact.name,
                "os": os_name,
                "arch": architecture,
                "format": artifact_format,
                "size": artifact.stat().st_size,
                "sha256": digest,
            }],
        }
        manifest_path = release_dir / "station-package-manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        return manifest_path, artifact

    @staticmethod
    def release_args(release: tuple[Path, Path]) -> tuple[str, str, str, str]:
        manifest, artifact = release
        return "--manifest", str(manifest), "--artifact", str(artifact)

    def state(self) -> dict:
        return json.loads((self.target / ".hubicg-station" / "state.json").read_text(encoding="utf-8"))

    def backups(self) -> list[Path]:
        directory = self.target / ".hubicg-station" / "backups"
        return sorted(path for path in directory.iterdir() if path.is_dir()) if directory.exists() else []

    def test_public_contract_versions_are_stable(self) -> None:
        for option, expected in (
            ("--contract-version", "hubicg.station.event/1"),
            ("--answers-contract-version", "hubicg.station.answers/1"),
        ):
            process = subprocess.run(
                [sys.executable, "-m", "hubicg.station_installer", option],
                cwd=ROOT,
                env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertEqual(process.stdout.strip(), expected)

    def test_diagnose_and_plan_do_not_write(self) -> None:
        diagnostic = self.run_engine("diagnose", "--package", str(PACKAGE_V1))
        self.assertEqual(diagnostic.code, 0, diagnostic)
        self.assertEqual(diagnostic.status("operation"), "checked")
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.process_temp.iterdir()), [], "diagnostico materializou o artefato")

        plan = self.run_engine("plan", "install", *self.release_args(self.release_v1))
        self.assertEqual(plan.code, 0, plan)
        self.assertEqual(plan.status("operation"), "would_install")
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.process_temp.iterdir()), [], "plano materializou o artefato")
        self.assertEqual(plan.events[0]["data"]["mode"], "plan")
        self.assertEqual(plan.events[0]["data"]["logFile"], "")
        _release_manifest, release_artifact = self.release_v1
        expected_hash = hashlib.sha256(release_artifact.read_bytes()).hexdigest()
        self.assertEqual(plan.events[0]["data"]["manifestSchema"], "hubicg.station.package-manifest/1")
        self.assertEqual(plan.events[0]["data"]["packageVersion"], "1.0.0")
        self.assertEqual(plan.events[0]["data"]["packageHash"], expected_hash)
        package_event = plan.end("package")["data"]
        self.assertEqual(package_event["schema"], "hubicg.station.package-manifest/1")
        self.assertEqual(package_event["artifactSha256"], expected_hash)
        self.assertEqual(package_event["internalManifestSchema"], "hubicg.station.package/1")
        self.assertIsNotNone(package_event["internalManifestSha256"])

    def test_tar_gz_release_uses_the_same_read_only_integrity_chain(self) -> None:
        release = self.build_release(PACKAGE_V1, "1.0.0", "hubicg-station-v1.tar.gz", "tar.gz")
        diagnostic = self.run_engine("diagnose", *self.release_args(release))
        self.assertEqual(diagnostic.code, 0, diagnostic)
        self.assertEqual(diagnostic.end("package")["data"]["schema"], "hubicg.station.package-manifest/1")
        self.assertEqual(diagnostic.end("package")["data"]["internalManifestSchema"], "hubicg.station.package/1")
        self.assertFalse(self.target.exists())

    def test_install_is_repeatable_and_configuration_becomes_user_state(self) -> None:
        self.install_v1()
        first_state = self.state()
        first_backups = [path.name for path in self.backups()]
        executable = self.target / "app" / "bin" / "hubicg-station.txt"
        self.assertEqual(executable.read_text(encoding="utf-8"), "station-v1\n")

        repeated = self.run_engine("install", *self.release_args(self.release_v1))
        self.assertEqual(repeated.code, 0, repeated)
        self.assertEqual(repeated.status("operation"), "already")
        self.assertEqual(self.state(), first_state)
        self.assertEqual([path.name for path in self.backups()], first_backups)

        configured = self.run_engine("configure", *self.release_args(self.release_v1))
        self.assertEqual(configured.code, 0, configured)
        self.assertEqual(configured.status("operation"), "configured")
        configuration = self.target / "config" / "station.json"
        configuration.write_text('{"channel":"laboratory","userChoice":true}\n', encoding="utf-8")

        configured_again = self.run_engine("configure", *self.release_args(self.release_v1))
        self.assertEqual(configured_again.code, 0, configured_again)
        self.assertEqual(configured_again.status("operation"), "already")
        self.assertEqual(configuration.read_text(encoding="utf-8"), '{"channel":"laboratory","userChoice":true}\n')
        self.assertEqual(self.state()["configuration"]["config/station.json"]["ownership"], "user")

    def test_upgrade_rollback_remove_and_restore_preserve_configuration(self) -> None:
        self.install_v1()
        self.run_engine("configure", *self.release_args(self.release_v1))
        configuration = self.target / "config" / "station.json"
        configuration.write_text("user-owned\n", encoding="utf-8")

        upgraded = self.run_engine("upgrade", *self.release_args(self.release_v2))
        self.assertEqual(upgraded.code, 0, upgraded)
        self.assertEqual(upgraded.status("operation"), "updated")
        self.assertEqual(self.state()["active"]["packageVersion"], "2.0.0")
        self.assertEqual((self.target / "app/bin/hubicg-station.txt").read_text(), "station-v2\n")
        self.assertEqual(configuration.read_text(), "user-owned\n")

        rolled_back = self.run_engine("rollback")
        self.assertEqual(rolled_back.code, 0, rolled_back)
        self.assertEqual(rolled_back.status("operation"), "updated")
        self.assertEqual(self.state()["active"]["packageVersion"], "1.0.0")
        self.assertEqual((self.target / "app/bin/hubicg-station.txt").read_text(), "station-v1\n")
        self.assertEqual(configuration.read_text(), "user-owned\n")

        removed = self.run_engine("remove")
        self.assertEqual(removed.code, 0, removed)
        self.assertEqual(removed.status("operation"), "updated")
        self.assertIsNone(self.state()["active"])
        self.assertFalse((self.target / "app").exists())
        self.assertEqual(configuration.read_text(), "user-owned\n")

        restored = self.run_engine("rollback")
        self.assertEqual(restored.code, 0, restored)
        self.assertEqual(self.state()["active"]["packageVersion"], "1.0.0")
        self.assertEqual((self.target / "app/bin/hubicg-station.txt").read_text(), "station-v1\n")
        self.assertEqual(configuration.read_text(), "user-owned\n")

    def test_interrupted_upgrade_is_reported_then_recovered(self) -> None:
        self.install_v1()
        interrupted = self.run_engine(
            "upgrade",
            *self.release_args(self.release_v2),
            extra_environment={
                "HUBICG_STATION_ENGINE_TESTS": "1",
                "HUBICG_STATION_TEST_INTERRUPT_AFTER_FILES": "1",
            },
        )
        self.assertEqual(interrupted.code, 130, interrupted)
        transaction = self.target / ".hubicg-station" / "transaction.json"
        self.assertTrue(transaction.is_file())

        transaction_before = transaction.read_bytes()
        diagnostic = self.run_engine("diagnose")
        self.assertEqual(diagnostic.code, 0, diagnostic)
        state_event = diagnostic.end("state")
        self.assertTrue(state_event["data"]["recoveryNeeded"])
        self.assertEqual(transaction.read_bytes(), transaction_before, "diagnostico tentou recuperar ou escrever")

        resumed = self.run_engine("upgrade", *self.release_args(self.release_v2))
        self.assertEqual(resumed.code, 0, resumed)
        self.assertFalse(transaction.exists())
        self.assertEqual(self.state()["active"]["packageVersion"], "2.0.0")
        self.assertTrue(resumed.end("operation")["data"]["recovered"])
        journal = (self.target / ".hubicg-station" / "journal.jsonl").read_text(encoding="utf-8")
        self.assertIn('"phase":"recovered"', journal)
        self.assertIn('"phase":"completed"', journal)

    def test_incompatible_and_corrupt_packages_fail_before_managed_state_changes(self) -> None:
        self.install_v1()
        state_before = self.state()
        program_before = (self.target / "app/bin/hubicg-station.txt").read_bytes()

        manifest_path, artifact = self.release_v2
        incompatible_manifest = self.base / "incompatible-release.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["package"]["engineVersion"] = "99.0.0"
        incompatible_manifest.write_text(json.dumps(manifest), encoding="utf-8")
        result = self.run_engine("upgrade", "--manifest", str(incompatible_manifest), "--artifact", str(artifact))
        self.assertEqual(result.code, 4, result)
        self.assertEqual(result.status("package"), "failed")
        self.assertEqual(self.state(), state_before)
        self.assertEqual((self.target / "app/bin/hubicg-station.txt").read_bytes(), program_before)

        corrupt_artifact = self.base / "corrupt-artifact.zip"
        corrupt_artifact.write_bytes(artifact.read_bytes() + b"tampered")
        outer_manifest = self.base / "corrupt-artifact-release.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["artifacts"][0]["name"] = corrupt_artifact.name
        outer_manifest.write_text(json.dumps(manifest), encoding="utf-8")
        result = self.run_engine(
            "upgrade", "--manifest", str(outer_manifest), "--artifact", str(corrupt_artifact)
        )
        self.assertEqual(result.code, 1, result)
        self.assertIn("antes da extracao", result.end("package")["message"])
        self.assertEqual(self.state(), state_before)

        corrupt_internal = self.base / "corrupt-internal"
        shutil.copytree(PACKAGE_V2, corrupt_internal)
        (corrupt_internal / "payload/app/bin/hubicg-station.txt").write_text("tampered\n", encoding="utf-8")
        corrupt_release = self.build_release(corrupt_internal, "2.0.0", "hubicg-station-v2-corrupt-inner.zip")
        result = self.run_engine("upgrade", *self.release_args(corrupt_release))
        self.assertEqual(result.code, 1, result)
        self.assertIn("integridade invalida", result.end("package")["message"])
        self.assertEqual(self.state(), state_before)

    def test_preexisting_and_modified_files_are_never_overwritten(self) -> None:
        preexisting = self.target / "app/bin/hubicg-station.txt"
        preexisting.parent.mkdir(parents=True)
        preexisting.write_text("user file\n", encoding="utf-8")
        refused = self.run_engine("install", *self.release_args(self.release_v1))
        self.assertEqual(refused.code, 3, refused)
        self.assertEqual(preexisting.read_text(), "user file\n")

        shutil.rmtree(self.target)
        self.install_v1()
        installed = self.target / "app/bin/hubicg-station.txt"
        installed.write_text("user modified managed file\n", encoding="utf-8")
        refused = self.run_engine("remove")
        self.assertEqual(refused.code, 3, refused)
        self.assertEqual(installed.read_text(), "user modified managed file\n")

    def test_backup_integrity_is_checked_before_rollback(self) -> None:
        self.install_v1()
        upgraded = self.run_engine("upgrade", *self.release_args(self.release_v2))
        backup_id = upgraded.end("operation")["data"]["backupId"]
        backup_file = self.target / ".hubicg-station/backups" / backup_id / "payload/app/bin/hubicg-station.txt"
        backup_file.write_text("corrupt backup\n", encoding="utf-8")

        refused = self.run_engine("rollback", "--backup-id", backup_id)
        self.assertEqual(refused.code, 1, refused)
        self.assertIn("integridade do backup", refused.end("operation")["message"])
        self.assertEqual(self.state()["active"]["packageVersion"], "2.0.0")
        self.assertEqual((self.target / "app/bin/hubicg-station.txt").read_text(), "station-v2\n")

    def test_events_logs_and_journal_redact_secret_shaped_values(self) -> None:
        secret = "ghp_" + "A" * 36
        target = self.base / secret / "station"
        result = self.run_engine("install", *self.release_args(self.release_v1), target=target)
        self.assertEqual(result.code, 0, result)
        self.assertNotIn(secret, result.stdout)
        logs = list((target / ".hubicg-station/logs").glob("*.jsonl"))
        self.assertEqual(len(logs), 1)
        self.assertNotIn(secret, logs[0].read_text(encoding="utf-8"))
        self.assertNotIn(secret, (target / ".hubicg-station/journal.jsonl").read_text(encoding="utf-8"))
        self.assertIn("[redacted]", result.stdout)


if __name__ == "__main__":
    unittest.main()
