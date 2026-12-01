"""I02 local interface tests; all lifecycle writes use disposable fixtures."""

from __future__ import annotations

import hashlib
import json
import platform
import tempfile
import unittest
import zipfile
from pathlib import Path

from hubicg.station_installer import ENGINE_VERSION
from hubicg.station_interface import (
    ANSWERS_SCHEMA,
    CONFIRMATION_KEY,
    EngineAdapter,
    InterfaceError,
    PlanCoordinator,
    ProbeResult,
    StationInterfaceApplication,
    capability_state,
)

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "tests" / "fixtures" / "station" / "package-v1"


class LocalInterfaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="hubicg-station-interface-")
        self.base = Path(self.temporary.name)
        self.target = self.base / "target"
        self.manifest, self.artifact = self.build_release()
        self.engine = EngineAdapter(cwd=ROOT)
        self.coordinator = PlanCoordinator(self.engine)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def build_release(self) -> tuple[Path, Path]:
        artifact = self.base / "hubicg-station-v1.zip"
        with zipfile.ZipFile(artifact, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for source in sorted(path for path in PACKAGE.rglob("*") if path.is_file()):
                archive.write(source, source.relative_to(PACKAGE).as_posix())
        os_name = {"Windows": "windows", "Darwin": "macos", "Linux": "linux"}[platform.system()]
        architecture = "amd64" if platform.machine().casefold() in {"amd64", "x86_64"} else "arm64"
        manifest = {
            "schema": "hubicg.station.package-manifest/1",
            "package": {
                "name": "hubicg-station",
                "version": "1.0.0",
                "engineVersion": ENGINE_VERSION,
                "createdAt": "2026-11-30T12:00:00Z",
            },
            "community": {
                "repository": "HUBTECH-DEV/hubicg-community",
                "commit": "d81f18d86b30c23f10f832f945ba36bc9b66ee29",
                "release": "fixture-i02",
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
                "format": "zip",
                "size": artifact.stat().st_size,
                "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
            }],
        }
        manifest_path = self.base / "station-package-manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        return manifest_path, artifact

    def request(self, operation: str = "install") -> dict[str, str]:
        return {
            "operation": operation,
            "target": str(self.target),
            "manifest": str(self.manifest) if operation not in {"remove", "rollback"} else "",
            "artifact": str(self.artifact) if operation not in {"remove", "rollback"} else "",
            "backupId": "",
        }

    @staticmethod
    def confirmation() -> dict:
        return {"schema": ANSWERS_SCHEMA, "answers": {CONFIRMATION_KEY: True}}

    def test_diagnose_plan_confirmation_and_apply_use_common_engine(self) -> None:
        diagnostic = self.engine.run({**self.request(), "operation": "diagnose"}, mode="diagnose")
        self.assertEqual(diagnostic.exit_code, 0)
        self.assertFalse(self.target.exists(), "diagnóstico escreveu no alvo")
        self.assertTrue(all(event["schema"] == "hubicg.station.event/1" for event in diagnostic.events))

        planned = self.coordinator.plan(self.request())
        self.assertIsNotNone(planned["planId"])
        self.assertFalse(self.target.exists(), "plano escreveu no alvo")
        with self.assertRaises(InterfaceError):
            self.coordinator.confirm(planned["planId"], {"schema": "outro/1", "answers": {}})
        confirmation = self.coordinator.confirm(planned["planId"], self.confirmation())
        applied = self.coordinator.apply(confirmation["confirmationId"])
        self.assertEqual(applied["result"]["exitCode"], 0)
        self.assertEqual(
            next(event["status"] for event in applied["result"]["events"] if event["type"] == "step_end" and event["step"] == "operation"),
            "installed",
        )
        self.assertTrue((self.target / ".hubicg-station" / "state.json").is_file())
        with self.assertRaises(InterfaceError):
            self.coordinator.apply(confirmation["confirmationId"])

    def test_changed_artifact_invalidates_confirmed_plan_before_apply(self) -> None:
        planned = self.coordinator.plan(self.request())
        confirmation = self.coordinator.confirm(planned["planId"], self.confirmation())
        with self.artifact.open("ab") as stream:
            stream.write(b"changed-after-confirmation")
        with self.assertRaisesRegex(InterfaceError, "mudou"):
            self.coordinator.apply(confirmation["confirmationId"])
        self.assertFalse(self.target.exists())

    def test_capabilities_discard_raw_provider_output_and_keep_dimensions_independent(self) -> None:
        def fake_runner(command: tuple[str, ...]) -> ProbeResult:
            if command[:3] == ("codex", "mcp", "list"):
                return ProbeResult(True, 0, json.dumps([
                    {"name": "public-server", "transport": {"env": {"TOKEN": "DO-NOT-EXPOSE"}}},
                    {"name": "unsafe server name", "transport": {"command": "secret-command"}},
                ]))
            return ProbeResult(True, 0, "identity@example.invalid token=DO-NOT-EXPOSE")

        payload = capability_state(ROOT, fake_runner)
        encoded = json.dumps(payload)
        self.assertNotIn("DO-NOT-EXPOSE", encoded)
        self.assertNotIn("identity@example.invalid", encoded)
        self.assertNotIn("secret-command", encoded)
        self.assertIn("public-server", encoded)
        self.assertIn("server-", encoded)
        for surface in payload["surfaces"]:
            self.assertEqual(
                set(surface["states"]),
                {"installed", "instructionApplied", "loadingObserved", "policyApplied"},
            )
        codex = next(surface for surface in payload["surfaces"] if surface["id"] == "codex-cli")
        self.assertEqual(codex["states"]["installed"]["status"], "observed")
        self.assertEqual(codex["states"]["instructionApplied"]["status"], "unknown")

    def test_http_application_exposes_read_only_diagnosis_and_packaged_accessible_ui(self) -> None:
        capability_calls = []
        application = StationInterfaceApplication(
            repo_root=ROOT,
            engine=self.engine,
            capability_provider=lambda: capability_calls.append("laboratory") or {"schema": "lab/1"},
        )
        html = application.html().decode("utf-8")
        self.assertNotIn("__HUBICG_CSRF_TOKEN__", html)
        self.assertNotIn('type="password"', html)
        self.assertNotIn("Conectar (simulação)", html)
        self.assertIn("[hidden] { display: none !important; }", html)
        self.assertNotIn("section[hidden]", html)
        for text in ("Diagnóstico", "Plano e confirmação", "Contas e integrações", "Manutenção", "aria-live"):
            self.assertIn(text, html)
        status, result = application.dispatch(
            "GET",
            "/api/diagnose",
            query={"target": [str(self.target)], "manifest": [str(self.manifest)], "artifact": [str(self.artifact)]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["exitCode"], 0)
        self.assertFalse(self.target.exists())
        status, capabilities = application.dispatch("GET", "/api/capabilities")
        self.assertEqual((status, capabilities["schema"], capability_calls), (200, "lab/1", ["laboratory"]))


if __name__ == "__main__":
    unittest.main()
