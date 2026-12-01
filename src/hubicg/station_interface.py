"""Loopback-only local interface for the HubICG Station lifecycle engine.

The interface is an adapter.  It invokes :mod:`hubicg.station_installer` as a
subprocess, consumes ``hubicg.station.event/1`` and never reimplements package
validation or lifecycle mutations.  Account probes intentionally retain only
coarse state; provider output, identities and credentials are discarded.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from hubicg.station_installer import (
    ANSWERS_SCHEMA,
    ENGINE_VERSION,
    EVENT_SCHEMA,
    sanitize,
)

INTERFACE_SCHEMA = "hubicg.station.interface-state/1"
CONFIRMATION_KEY = "station.planConfirmed"
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
OPERATIONS = {"install", "configure", "upgrade", "rollback", "remove"}
MAX_REQUEST_BYTES = 64 * 1024
PLAN_TTL_SECONDS = 10 * 60
_SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fingerprint(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


class InterfaceError(RuntimeError):
    """Expected request failure with an HTTP status."""

    def __init__(self, message: str, status: int = HTTPStatus.BAD_REQUEST):
        super().__init__(message)
        self.status = int(status)


@dataclass(frozen=True)
class EngineResult:
    exit_code: int
    events: tuple[dict[str, Any], ...]
    stderr: str

    def step(self, name: str) -> dict[str, Any] | None:
        return next(
            (event for event in reversed(self.events) if event.get("type") == "step_end" and event.get("step") == name),
            None,
        )


class EngineAdapter:
    """Strict subprocess adapter for the common lifecycle CLI."""

    def __init__(self, *, timeout: int = 60, cwd: Path | None = None):
        self.timeout = timeout
        self.cwd = cwd or Path.cwd()

    @staticmethod
    def normalized_request(value: dict[str, Any]) -> dict[str, str]:
        operation = str(value.get("operation", ""))
        if operation not in OPERATIONS and operation != "diagnose":
            raise InterfaceError("Operação não suportada.")
        target_value = str(value.get("target", "")).strip()
        if not target_value or "\x00" in target_value:
            raise InterfaceError("Informe o diretório local da estação.")
        target = str(Path(target_value).expanduser().absolute())
        manifest = str(value.get("manifest", "")).strip()
        artifact = str(value.get("artifact", "")).strip()
        backup_id = str(value.get("backupId", "")).strip()
        if any("\x00" in item for item in (manifest, artifact, backup_id)):
            raise InterfaceError("Entrada local inválida.")
        if operation in {"install", "configure", "upgrade"} and (not manifest or not artifact):
            raise InterfaceError("Manifesto e artefato são obrigatórios para esta operação.")
        if bool(manifest) != bool(artifact):
            raise InterfaceError("Manifesto e artefato devem ser informados juntos.")
        return {
            "operation": operation,
            "target": target,
            "manifest": str(Path(manifest).expanduser().absolute()) if manifest else "",
            "artifact": str(Path(artifact).expanduser().absolute()) if artifact else "",
            "backupId": backup_id,
        }

    def run(self, request: dict[str, Any], *, mode: str) -> EngineResult:
        normalized = self.normalized_request(request)
        operation = normalized["operation"]
        if mode not in {"diagnose", "plan", "apply"}:
            raise InterfaceError("Modo do adaptador inválido.")
        if mode == "diagnose":
            command = "diagnose"
        elif mode == "plan":
            if operation == "diagnose":
                raise InterfaceError("Diagnóstico não gera plano mutável.")
            command = "plan"
        else:
            if operation == "diagnose":
                raise InterfaceError("Diagnóstico não pode ser aplicado.")
            command = operation

        arguments = [
            sys.executable,
            "-m",
            "hubicg.station_installer",
            "--target",
            normalized["target"],
            "--json",
            command,
        ]
        if mode == "plan":
            arguments.append(operation)
        if normalized["manifest"]:
            arguments.extend(("--manifest", normalized["manifest"], "--artifact", normalized["artifact"]))
        if normalized["backupId"] and operation == "rollback":
            arguments.extend(("--backup-id", normalized["backupId"]))

        try:
            process = subprocess.run(
                arguments,
                cwd=self.cwd,
                env=os.environ.copy(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired as error:
            raise InterfaceError("O motor excedeu o tempo limite local.", HTTPStatus.GATEWAY_TIMEOUT) from error
        events: list[dict[str, Any]] = []
        for line in process.stdout.splitlines():
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError as error:
                raise InterfaceError("O motor retornou uma linha fora do contrato event/1.", HTTPStatus.BAD_GATEWAY) from error
            if not isinstance(event, dict) or event.get("schema") != EVENT_SCHEMA:
                raise InterfaceError("O motor retornou um evento incompatível.", HTTPStatus.BAD_GATEWAY)
            if event.get("seq") != len(events) + 1:
                raise InterfaceError("A sequência de eventos do motor está incompleta.", HTTPStatus.BAD_GATEWAY)
            events.append(sanitize(event))
        if not events or events[-1].get("type") != "run_end":
            raise InterfaceError("O motor não encerrou com run_end.", HTTPStatus.BAD_GATEWAY)
        declared = events[-1].get("data", {}).get("exitCode")
        if declared != process.returncode:
            raise InterfaceError("O código do processo divergiu do contrato event/1.", HTTPStatus.BAD_GATEWAY)
        return EngineResult(process.returncode, tuple(events), sanitize(process.stderr)[-1024:])


def plan_evidence(request: dict[str, Any], result: EngineResult) -> dict[str, Any]:
    """Keep only deterministic evidence that binds a confirmation to a plan."""

    normalized = EngineAdapter.normalized_request(request)
    relevant: list[dict[str, Any]] = []
    for event in result.events:
        if event.get("type") == "run_start":
            data = event.get("data", {})
            relevant.append({
                "type": "run_start",
                "data": {key: data.get(key) for key in (
                    "engine", "contract", "mode", "os", "operation", "manifestSchema",
                    "packageVersion", "packageHash", "stateRevision",
                )},
            })
        elif event.get("type") == "step_end":
            relevant.append({
                "type": "step_end",
                "step": event.get("step"),
                "status": event.get("status"),
                "data": event.get("data", {}),
            })
        elif event.get("type") == "run_end":
            relevant.append({"type": "run_end", "status": event.get("status"), "data": event.get("data", {})})
    return {"request": normalized, "events": relevant, "exitCode": result.exit_code}


class PlanCoordinator:
    """In-memory, one-use human confirmation tied to deterministic plan evidence."""

    def __init__(self, engine: EngineAdapter, *, ttl: int = PLAN_TTL_SECONDS):
        self.engine = engine
        self.ttl = ttl
        self._lock = threading.Lock()
        self._plans: dict[str, dict[str, Any]] = {}
        self._confirmations: dict[str, dict[str, Any]] = {}

    def plan(self, request: dict[str, Any]) -> dict[str, Any]:
        normalized = self.engine.normalized_request(request)
        result = self.engine.run(normalized, mode="plan")
        evidence = plan_evidence(normalized, result)
        if result.exit_code != 0:
            return {"result": result_payload(result), "planId": None}
        plan_id = fingerprint(evidence)
        with self._lock:
            self._plans[plan_id] = {"request": normalized, "evidence": evidence, "created": time.monotonic()}
            self._prune()
        return {"result": result_payload(result), "planId": plan_id, "expiresInSeconds": self.ttl}

    def confirm(self, plan_id: str, envelope: Any) -> dict[str, Any]:
        if not isinstance(envelope, dict) or envelope.get("schema") != ANSWERS_SCHEMA:
            raise InterfaceError("A confirmação deve usar o envelope answers/1.")
        answers = envelope.get("answers")
        if not isinstance(answers, dict) or answers.get(CONFIRMATION_KEY) is not True:
            raise InterfaceError("A confirmação humana explícita é obrigatória.")
        with self._lock:
            self._prune()
            plan = self._plans.get(plan_id)
            if plan is None:
                raise InterfaceError("O plano não existe ou expirou.", HTTPStatus.CONFLICT)
            confirmation_id = secrets.token_urlsafe(24)
            self._confirmations[confirmation_id] = {**plan, "created": time.monotonic()}
        return {"confirmationId": confirmation_id, "expiresInSeconds": self.ttl}

    def apply(self, confirmation_id: str) -> dict[str, Any]:
        with self._lock:
            self._prune()
            confirmed = self._confirmations.pop(confirmation_id, None)
        if confirmed is None:
            raise InterfaceError("A confirmação não existe, expirou ou já foi usada.", HTTPStatus.CONFLICT)
        refreshed = self.engine.run(confirmed["request"], mode="plan")
        current = plan_evidence(confirmed["request"], refreshed)
        if refreshed.exit_code != 0 or fingerprint(current) != fingerprint(confirmed["evidence"]):
            raise InterfaceError("O pacote, o estado ou o plano mudou; gere e confirme um novo plano.", HTTPStatus.CONFLICT)
        applied = self.engine.run(confirmed["request"], mode="apply")
        return {"result": result_payload(applied), "confirmationConsumed": True}

    def _prune(self) -> None:
        threshold = time.monotonic() - self.ttl
        self._plans = {key: value for key, value in self._plans.items() if value["created"] >= threshold}
        self._confirmations = {
            key: value for key, value in self._confirmations.items() if value["created"] >= threshold
        }


def result_payload(result: EngineResult) -> dict[str, Any]:
    return {"exitCode": result.exit_code, "events": list(result.events), "stderr": result.stderr}


@dataclass(frozen=True)
class ProbeResult:
    installed: bool
    exit_code: int | None
    stdout: str = ""


ProbeRunner = Callable[[tuple[str, ...]], ProbeResult]


def run_probe(command: tuple[str, ...]) -> ProbeResult:
    executable = shutil.which(command[0])
    if executable is None:
        return ProbeResult(False, None)
    try:
        process = subprocess.run(
            (executable, *command[1:]), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=8, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ProbeResult(True, None)
    return ProbeResult(True, process.returncode, process.stdout)


def dimension(status: str, evidence: str) -> dict[str, str]:
    return {"status": status, "evidence": evidence}


def dimensions(
    *, installed: bool | None, instruction: str = "unknown", loading: str = "unknown", policy: str = "unknown"
) -> dict[str, Any]:
    installed_status = "not_applicable" if installed is None else "observed" if installed else "not_observed"
    return {
        "installed": dimension(installed_status, "probe local somente leitura"),
        "instructionApplied": dimension(instruction, "não inferido a partir da instalação"),
        "loadingObserved": dimension(loading, "exige evidência do runtime oficial"),
        "policyApplied": dimension(policy, "nenhuma política ativa é aplicada por esta interface"),
    }


def desktop_installed(application: str) -> bool:
    system = platform.system()
    if system == "Darwin":
        return (Path("/Applications") / f"{application}.app").exists() or (Path.home() / "Applications" / f"{application}.app").exists()
    if system == "Windows":
        local = Path(os.environ.get("LOCALAPPDATA", ""))
        return any(path.exists() for path in (local / application, local / "Programs" / application))
    return False


def safe_server_names(stdout: str) -> list[str]:
    try:
        value = json.loads(stdout)
    except json.JSONDecodeError:
        return []
    if not isinstance(value, list):
        return []
    names = []
    for item in value:
        name = item.get("name") if isinstance(item, dict) else None
        if isinstance(name, str):
            names.append(name if _SAFE_NAME.fullmatch(name) else f"server-{fingerprint(name)[:8]}")
    return sorted(set(names))


def claude_logged_in(probe: ProbeResult) -> bool:
    if probe.exit_code != 0:
        return False
    try:
        value = json.loads(probe.stdout)
    except json.JSONDecodeError:
        return False
    return isinstance(value, dict) and value.get("loggedIn") is True


def capability_state(repo_root: Path, runner: ProbeRunner = run_probe) -> dict[str, Any]:
    """Return secret-free, independently evidenced local capability state."""

    observed_at = utc_now()
    codex_auth = runner(("codex", "login", "status"))
    claude_auth = runner(("claude", "auth", "status", "--json"))
    gh_auth = runner(("gh", "auth", "status", "--active"))
    codex_mcp = runner(("codex", "mcp", "list", "--json"))
    mcp_names = safe_server_names(codex_mcp.stdout) if codex_mcp.exit_code == 0 else []
    claude_authenticated = claude_logged_in(claude_auth)
    codex_skills = len(list((Path.home() / ".codex" / "skills").glob("*/SKILL.md")))
    claude_skills_dir = Path.home() / ".claude" / "skills"
    claude_skills = len(list(claude_skills_dir.glob("*/SKILL.md"))) if claude_skills_dir.is_dir() else 0
    role_files = sorted((repo_root / ".hubicg" / "roles").glob("*.json"))

    surfaces = [
        {
            "id": "codex-cli", "category": "account", "label": "Codex CLI",
            "summary": "Sessão oficial ativa" if codex_auth.exit_code == 0 else "Sessão oficial não observada",
            "accountState": "authenticated" if codex_auth.exit_code == 0 else "not_observed",
            "officialAction": "codex login", "states": dimensions(installed=codex_auth.installed),
        },
        {
            "id": "chatgpt-desktop", "category": "account", "label": "ChatGPT Desktop",
            "summary": "Aplicativo registrado; login não é verificável por esta interface" if desktop_installed("ChatGPT") else "Aplicativo não observado",
            "accountState": "manual_confirmation", "officialAction": "Abra o ChatGPT Desktop e use o login oficial",
            "states": dimensions(installed=desktop_installed("ChatGPT")),
        },
        {
            "id": "claude-code", "category": "account", "label": "Claude Code CLI",
            "summary": "Sessão oficial ativa" if claude_authenticated else "Sessão oficial não observada",
            "accountState": "authenticated" if claude_authenticated else "not_observed",
            "officialAction": "claude auth login", "states": dimensions(installed=claude_auth.installed),
        },
        {
            "id": "claude-desktop", "category": "account", "label": "Claude Desktop",
            "summary": "Aplicativo registrado; login não é verificável por esta interface" if desktop_installed("Claude") else "Aplicativo não observado",
            "accountState": "manual_confirmation", "officialAction": "Abra o Claude Desktop e use o login oficial",
            "states": dimensions(installed=desktop_installed("Claude")),
        },
        {
            "id": "sessions", "category": "sessions", "label": "Sessões",
            "summary": "Gerenciadas pelos runtimes oficiais; o novo runtime de sessões está fora do escopo",
            "accountState": "external", "officialAction": "Use a superfície oficial correspondente",
            "states": dimensions(installed=None, instruction="not_applicable", loading="not_applicable", policy="not_applicable"),
        },
        {
            "id": "skills", "category": "skills", "label": "Skills locais",
            "summary": f"Inventário observado: Codex {codex_skills}; Claude {claude_skills}",
            "accountState": "not_applicable", "officialAction": "Revise os diretórios oficiais de skills",
            "states": dimensions(installed=(codex_skills + claude_skills) > 0),
        },
        {
            "id": "agents", "category": "agents", "label": "Agentes HubICG",
            "summary": f"{len(role_files)} papéis públicos versionados no checkout",
            "accountState": "not_applicable", "officialAction": "Valide o manifesto público antes de carregar",
            "states": dimensions(installed=bool(role_files)),
        },
        {
            "id": "github", "category": "github", "label": "GitHub CLI",
            "summary": "Conta ativa observada pelo cliente oficial" if gh_auth.exit_code == 0 else "Conta ativa não observada",
            "accountState": "authenticated" if gh_auth.exit_code == 0 else "not_observed",
            "officialAction": "gh auth login", "states": dimensions(installed=gh_auth.installed),
        },
        {
            "id": "mcp", "category": "mcp", "label": "MCP no Codex",
            "summary": f"{len(mcp_names)} servidores configurados: {', '.join(mcp_names) if mcp_names else 'nenhum nome exposto'}",
            "accountState": "configured" if mcp_names else "not_observed", "officialAction": "codex mcp list",
            "states": dimensions(installed=codex_mcp.installed, instruction="not_applicable", loading="unknown", policy="unknown"),
        },
    ]
    return {
        "schema": INTERFACE_SCHEMA,
        "observedAt": observed_at,
        "engine": {"version": ENGINE_VERSION, "events": EVENT_SCHEMA, "answers": ANSWERS_SCHEMA},
        "privacy": "Saídas brutas, identidades, endpoints, variáveis e credenciais dos provedores são descartados.",
        "surfaces": surfaces,
    }


class StationInterfaceApplication:
    def __init__(
        self,
        *,
        repo_root: Path,
        engine: EngineAdapter | None = None,
        capability_provider: Callable[[], dict[str, Any]] | None = None,
    ):
        self.repo_root = repo_root
        self.engine = engine or EngineAdapter(cwd=repo_root)
        self.coordinator = PlanCoordinator(self.engine)
        self.capability_provider = capability_provider or (lambda: capability_state(self.repo_root))
        self.csrf_token = secrets.token_urlsafe(32)
        self.asset = Path(__file__).with_name("station_ui") / "index.html"

    def html(self) -> bytes:
        source = self.asset.read_text(encoding="utf-8")
        return source.replace("__HUBICG_CSRF_TOKEN__", self.csrf_token).encode("utf-8")

    def dispatch(self, method: str, path: str, body: Any = None, query: dict[str, list[str]] | None = None) -> tuple[int, Any]:
        if method == "GET" and path == "/":
            return HTTPStatus.OK, self.html()
        if method == "GET" and path == "/api/capabilities":
            return HTTPStatus.OK, self.capability_provider()
        if method == "GET" and path == "/api/diagnose":
            values = query or {}
            request = {key: values.get(key, [""])[0] for key in ("target", "manifest", "artifact")}
            request["operation"] = "diagnose"
            return HTTPStatus.OK, result_payload(self.engine.run(request, mode="diagnose"))
        if method == "POST" and path == "/api/plan":
            return HTTPStatus.OK, self.coordinator.plan(require_object(body))
        if method == "POST" and path == "/api/confirm":
            value = require_object(body)
            return HTTPStatus.OK, self.coordinator.confirm(str(value.get("planId", "")), value.get("confirmation"))
        if method == "POST" and path == "/api/apply":
            value = require_object(body)
            return HTTPStatus.OK, self.coordinator.apply(str(value.get("confirmationId", "")))
        raise InterfaceError("Recurso local não encontrado.", HTTPStatus.NOT_FOUND)


def require_object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise InterfaceError("O corpo JSON deve ser um objeto.")
    return value


def handler_factory(application: StationInterfaceApplication) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "HubICGStationInterface/1"

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_POST(self) -> None:
            if not secrets.compare_digest(self.headers.get("X-HubICG-CSRF", ""), application.csrf_token):
                self._write_error(HTTPStatus.FORBIDDEN, "Token CSRF local inválido.")
                return
            self._dispatch("POST")

        def _dispatch(self, method: str) -> None:
            parsed = urlparse(self.path)
            try:
                body = self._json_body() if method == "POST" else None
                status, payload = application.dispatch(method, parsed.path, body, parse_qs(parsed.query))
                self._write(status, payload)
            except InterfaceError as error:
                self._write_error(error.status, str(error))
            except (OSError, ValueError) as error:
                self._write_error(HTTPStatus.INTERNAL_SERVER_ERROR, f"Falha local: {sanitize(str(error))}")

        def _json_body(self) -> Any:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as error:
                raise InterfaceError("Content-Length inválido.") from error
            if length <= 0 or length > MAX_REQUEST_BYTES:
                raise InterfaceError("Corpo JSON ausente ou grande demais.")
            try:
                return json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeError, json.JSONDecodeError) as error:
                raise InterfaceError("JSON inválido.") from error

        def _write_error(self, status: int, message: str) -> None:
            self._write(status, {"error": message})

        def _write(self, status: int, payload: Any) -> None:
            if isinstance(payload, bytes):
                content = payload
                content_type = "text/html; charset=utf-8"
            else:
                content = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                content_type = "application/json; charset=utf-8"
            self.send_response(int(status))
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format: str, *args: Any) -> None:
            sys.stderr.write("station-interface: " + (format % args) + "\n")

    return Handler


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hubicg-station-interface")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", dest="open_browser")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.host not in LOOPBACK_HOSTS:
        raise SystemExit("a interface local aceita somente host de loopback")
    repo_root = Path(__file__).resolve().parents[2]
    application = StationInterfaceApplication(repo_root=repo_root)
    server = ThreadingHTTPServer((args.host, args.port), handler_factory(application))
    address = server.server_address
    host = "127.0.0.1" if address[0] in {"0.0.0.0", "::"} else address[0]
    url = f"http://{host}:{address[1]}/"
    print(f"HubICG Station Interface: {url}", flush=True)
    if args.open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
