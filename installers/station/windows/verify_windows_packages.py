#!/usr/bin/env python3
"""Exercise Windows AMD64/ARM64 bundles with the common engine in disposable targets.

This is simulated platform evidence: it patches only the engine's platform
probe so both Windows selectors can be exercised on a non-Windows host.  It
does not execute PowerShell, Windows APIs or Authenticode.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from hubicg import station_installer

ARCH_MACHINES = {"amd64": "AMD64", "arm64": "ARM64"}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def run_engine(arguments: list[str], architecture: str) -> tuple[int, str]:
    parsed = station_installer.build_parser().parse_args(arguments)
    output = io.StringIO()
    with (
        mock.patch.object(station_installer.platform, "system", return_value="Windows"),
        mock.patch.object(station_installer.platform, "machine", return_value=ARCH_MACHINES[architecture]),
        contextlib.redirect_stdout(output),
    ):
        code = station_installer.run(parsed)
    return code, output.getvalue()


def event(output: str, event_type: str, step: str | None = None) -> dict[str, object]:
    for line in output.splitlines():
        value = json.loads(line)
        if value.get("type") == event_type and (step is None or value.get("step") == step):
            return value
    raise AssertionError(f"event not found: {event_type}/{step}")


def artifact(release_dir: Path, architecture: str) -> tuple[Path, Path, dict[str, object]]:
    manifest_path = release_dir / "station-package-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    selected = next(
        item for item in manifest["artifacts"]
        if item["os"] == "windows" and item["arch"] == architecture and item["format"] == "zip"
    )
    return manifest_path, release_dir / selected["name"], manifest


def verify_architecture(v1_dir: Path, v2_dir: Path, output: Path, architecture: str) -> dict[str, object]:
    architecture_output = output / architecture
    architecture_output.mkdir(parents=True, exist_ok=True)
    manifest_v1, artifact_v1, release_v1 = artifact(v1_dir, architecture)
    manifest_v2, artifact_v2, release_v2 = artifact(v2_dir, architecture)
    with tempfile.TemporaryDirectory(prefix=f"hubicg-i03w-{architecture}-") as temporary:
        root = Path(temporary)
        target = root / "per-user" / "HubICG" / "Station"

        operations = [
            ("diagnose-v1", ["--target", str(target), "--json", "diagnose", "--manifest", str(manifest_v1), "--artifact", str(artifact_v1)]),
            ("plan-install-v1", ["--target", str(target), "--json", "plan", "install", "--manifest", str(manifest_v1), "--artifact", str(artifact_v1)]),
            ("install-v1", ["--target", str(target), "--json", "install", "--manifest", str(manifest_v1), "--artifact", str(artifact_v1)]),
            ("configure-v1", ["--target", str(target), "--json", "configure", "--manifest", str(manifest_v1), "--artifact", str(artifact_v1)]),
        ]
        results: dict[str, str] = {}
        for name, arguments in operations:
            code, log = run_engine(arguments, architecture)
            (architecture_output / f"{name}.jsonl").write_text(log, encoding="utf-8", newline="\n")
            if code != 0:
                raise AssertionError(f"{architecture} {name} failed with {code}: {log}")
            results[name] = str(event(log, "step_end", "operation")["status"])

        configuration = target / "config" / "settings.json"
        if not configuration.is_file():
            raise AssertionError("configuration fixture was not seeded")
        user_configuration = (
            b'{\n  "owner": "synthetic-lab-user",\n  "preserveAcrossLifecycle": true,\n}\n'
        )
        configuration.write_bytes(user_configuration)
        configuration_hash = hashlib.sha256(user_configuration).hexdigest()

        upgrade_arguments = [
            "--target", str(target), "--json", "upgrade", "--manifest", str(manifest_v2), "--artifact", str(artifact_v2)
        ]
        code, upgrade_log = run_engine(upgrade_arguments, architecture)
        (architecture_output / "upgrade-v2.jsonl").write_text(upgrade_log, encoding="utf-8", newline="\n")
        if code != 0:
            raise AssertionError(f"{architecture} upgrade failed with {code}: {upgrade_log}")
        upgrade_event = event(upgrade_log, "step_end", "operation")
        backup_id = str(upgrade_event["data"]["backupId"])
        results["upgrade-v2"] = str(upgrade_event["status"])

        rollback_arguments = ["--target", str(target), "--json", "rollback", "--backup-id", backup_id]
        code, rollback_log = run_engine(rollback_arguments, architecture)
        (architecture_output / "rollback-v1.jsonl").write_text(rollback_log, encoding="utf-8", newline="\n")
        if code != 0:
            raise AssertionError(f"{architecture} rollback failed with {code}: {rollback_log}")
        results["rollback-v1"] = str(event(rollback_log, "step_end", "operation")["status"])

        remove_arguments = ["--target", str(target), "--json", "remove"]
        code, remove_log = run_engine(remove_arguments, architecture)
        (architecture_output / "remove.jsonl").write_text(remove_log, encoding="utf-8", newline="\n")
        if code != 0:
            raise AssertionError(f"{architecture} remove failed with {code}: {remove_log}")
        results["remove"] = str(event(remove_log, "step_end", "operation")["status"])
        if configuration.read_bytes() != user_configuration:
            raise AssertionError("user configuration changed across upgrade/rollback/remove")
        if (target / "app").exists():
            raise AssertionError("program directory remains after remove")

        tamper_dir = root / "tampered"
        tamper_dir.mkdir()
        tampered = tamper_dir / artifact_v1.name
        shutil.copyfile(artifact_v1, tampered)
        data = bytearray(tampered.read_bytes())
        data[-1] ^= 0x01
        tampered.write_bytes(data)
        tamper_target = root / "tamper-target"
        code, tamper_log = run_engine(
            ["--target", str(tamper_target), "--json", "diagnose", "--manifest", str(manifest_v1), "--artifact", str(tampered)],
            architecture,
        )
        (architecture_output / "tampered-artifact.jsonl").write_text(tamper_log, encoding="utf-8", newline="\n")
        package_event = event(tamper_log, "step_end", "package")
        if code == 0 or "antes da extracao" not in str(package_event["message"]) or tamper_target.exists():
            raise AssertionError("tampered artifact was not rejected before extraction without target writes")

        result = {
            "schema": "hubicg.station.windows-architecture-evidence/1",
            "architecture": architecture,
            "platformProbe": {"system": "Windows", "machine": ARCH_MACHINES[architecture], "simulated": True},
            "contracts": {
                "events": release_v1["compatibility"]["stationEventContract"],
                "answers": release_v1["compatibility"]["stationAnswersContract"],
            },
            "versions": [release_v1["package"]["version"], release_v2["package"]["version"]],
            "artifactHashes": {artifact_v1.name: sha256_file(artifact_v1), artifact_v2.name: sha256_file(artifact_v2)},
            "operations": results,
            "configurationSha256AfterRemove": configuration_hash,
            "tamperedArtifactRejectedBeforeExtraction": True,
            "nativeWindowsExecution": False,
            "authenticodeValidated": False,
        }
        (architecture_output / "evidence.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
        )
        return result


def verify(v1_dir: Path, v2_dir: Path, output: Path) -> dict[str, object]:
    output.mkdir(parents=True, exist_ok=True)
    architectures = [verify_architecture(v1_dir, v2_dir, output, name) for name in ARCH_MACHINES]
    summary = {
        "schema": "hubicg.station.windows-verification-summary/1",
        "classification": "simulated-windows-platform-selection-on-disposable-targets",
        "architectures": architectures,
        "pending": [
            "native clean Windows AMD64 execution",
            "native clean Windows ARM64 execution",
            "PowerShell 5.1 parse and execution",
            "HKCU uninstall registration verification",
            "Authenticode signing and trust-chain validation",
        ],
    }
    (output / "verification-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v1-dir", type=Path, required=True)
    parser.add_argument("--v2-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(verify(args.v1_dir, args.v2_dir, args.output), ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
