"""Transactional, platform-neutral lifecycle engine for HubICG Station packages.

The existing PowerShell and POSIX engines bootstrap developer tools.  This
module owns the common package lifecycle that a later platform adapter or GUI
can call.  It deliberately uses only the Python standard library and the
public ``hubicg.station.*`` contracts.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from types import TracebackType
from typing import Any, BinaryIO, Self

ENGINE_VERSION = "1.1.0"
EVENT_SCHEMA = "hubicg.station.event/1"
ANSWERS_SCHEMA = "hubicg.station.answers/1"
PACKAGE_SCHEMA = "hubicg.station.package/1"
RELEASE_MANIFEST_SCHEMA = "hubicg.station.package-manifest/1"
STATE_SCHEMA = "hubicg.station.state/1"
BACKUP_SCHEMA = "hubicg.station.backup/1"
TRANSACTION_SCHEMA = "hubicg.station.transaction/1"
JOURNAL_SCHEMA = "hubicg.station.journal/1"
MANIFEST_NAME = "station-package.json"
METADATA_DIR = ".hubicg-station"

EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_ACTION_REQUIRED = 3
EXIT_UNSUPPORTED = 4
EXIT_PENDING = 5

_SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:[-+][0-9A-Za-z.-]+)?$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_TOKEN = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"sk-(?:ant-)?[A-Za-z0-9_-]{10,})\b"
)
_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+")
_ASSIGNMENT_SECRET = re.compile(
    r"(?i)\b(password|passwd|token|secret|cookie|authorization)\s*([:=])\s*([^\s,;]+)"
)
_URL_CREDENTIAL = re.compile(r"(://)[^@/\s]+@")


class StationError(RuntimeError):
    """Expected, user-visible engine failure."""

    def __init__(self, message: str, *, code: int = EXIT_FAILED):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class PackageFile:
    path: str
    kind: str
    sha256: str
    size: int
    mode: str
    source: Path | None


@dataclass(frozen=True)
class StationPackage:
    root: Path
    version: str
    minimum_engine_version: str
    manifest_sha256: str
    files: tuple[PackageFile, ...]
    release_manifest_sha256: str | None = None
    artifact_sha256: str | None = None
    community_commit: str | None = None
    temporary_directory: Any = None

    @property
    def identity_sha256(self) -> str:
        return self.release_manifest_sha256 or self.manifest_sha256

    @property
    def program_files(self) -> tuple[PackageFile, ...]:
        return tuple(item for item in self.files if item.kind == "program")

    @property
    def configuration_files(self) -> tuple[PackageFile, ...]:
        return tuple(item for item in self.files if item.kind == "configuration")


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def canonical_bytes(value: Any) -> bytes:
    return (compact_json(value) + "\n").encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sanitize_text(value: str) -> str:
    value = _URL_CREDENTIAL.sub(r"\1***@", value)
    value = _TOKEN.sub("[redacted]", value)
    value = _BEARER.sub(r"\1[redacted]", value)
    value = _ASSIGNMENT_SECRET.sub(r"\1\2[redacted]", value)
    return value if len(value) <= 4096 else value[-4096:]


def sanitize(value: Any) -> Any:
    if isinstance(value, str):
        return sanitize_text(value)
    if isinstance(value, list):
        return [sanitize(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize(item) for item in value]
    if isinstance(value, dict):
        return {str(key): sanitize(item) for key, item in value.items()}
    return value


def atomic_bytes(path: Path, content: bytes, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def atomic_json(path: Path, value: Any, *, mode: int = 0o600) -> None:
    atomic_bytes(path, json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8") + b"\n", mode=mode)


def parse_semver(value: Any, field: str) -> tuple[int, int, int]:
    if not isinstance(value, str):
        raise StationError(f"{field} deve ser uma versao semantica")
    match = _SEMVER.fullmatch(value)
    if not match:
        raise StationError(f"{field} invalida: {value}")
    return tuple(int(match.group(index)) for index in (1, 2, 3))


def read_json_file(path: Path, label: str) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise StationError(f"{label} deve ser um arquivo regular: {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise StationError(f"{label} invalido: {error}") from error
    if not isinstance(value, dict):
        raise StationError(f"{label} deve conter um objeto JSON")
    return value


def safe_relative(value: Any, *, kind: str | None = None) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise StationError("caminho de pacote invalido")
    pure = PurePosixPath(value)
    if pure.is_absolute() or any(part in ("", ".", "..") for part in pure.parts):
        raise StationError(f"caminho de pacote inseguro: {value}")
    normalized = pure.as_posix()
    if normalized.casefold() == METADATA_DIR.casefold() or normalized.casefold().startswith(METADATA_DIR.casefold() + "/"):
        raise StationError(f"caminho reservado no pacote: {value}")
    if kind == "program" and not normalized.startswith("app/"):
        raise StationError(f"arquivo de programa deve ficar sob app/: {value}")
    if kind == "configuration" and not normalized.startswith("config/"):
        raise StationError(f"arquivo de configuracao deve ficar sob config/: {value}")
    return normalized


def path_without_symlinks(root: Path, relative: str, *, include_leaf: bool = True) -> Path:
    current = root
    parts = PurePosixPath(relative).parts
    limit = len(parts) if include_leaf else max(0, len(parts) - 1)
    for part in parts[:limit]:
        current = current / part
        if current.is_symlink():
            raise StationError(f"link simbolico recusado: {current}")
    return root.joinpath(*parts)


def _validate_internal_manifest(
    manifest: dict[str, Any],
    file_info: Callable[[str], tuple[int, str, Path | None]],
    *,
    root: Path,
) -> StationPackage:
    if manifest.get("schema") != PACKAGE_SCHEMA:
        raise StationError(f"schema de pacote incompativel: {manifest.get('schema')!r}")
    version = manifest.get("packageVersion")
    minimum = manifest.get("minimumEngineVersion")
    parse_semver(version, "packageVersion")
    if parse_semver(minimum, "minimumEngineVersion") > parse_semver(ENGINE_VERSION, "engineVersion"):
        raise StationError(
            f"pacote {version} exige motor >= {minimum}; motor atual {ENGINE_VERSION}",
            code=EXIT_UNSUPPORTED,
        )
    contracts = manifest.get("contracts")
    if not isinstance(contracts, dict):
        raise StationError("manifesto sem contratos publicos")
    if contracts.get("events") != EVENT_SCHEMA or contracts.get("answers") != ANSWERS_SCHEMA:
        raise StationError(
            f"contrato incompativel: events={contracts.get('events')!r}, answers={contracts.get('answers')!r}",
            code=EXIT_UNSUPPORTED,
        )
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        raise StationError("manifesto deve listar ao menos um arquivo")
    files: list[PackageFile] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise StationError(f"files[{index}] deve ser um objeto")
        kind = entry.get("kind")
        if kind not in ("program", "configuration"):
            raise StationError(f"files[{index}].kind invalido")
        relative = safe_relative(entry.get("path"), kind=kind)
        folded = relative.casefold()
        if folded in seen:
            raise StationError(f"caminho duplicado ou ambiguo no pacote: {relative}")
        seen.add(folded)
        digest = entry.get("sha256")
        size = entry.get("size")
        mode = entry.get("mode", "0644")
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise StationError(f"SHA-256 invalido para {relative}")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise StationError(f"tamanho invalido para {relative}")
        if mode not in ("0644", "0755"):
            raise StationError(f"modo invalido para {relative}: {mode!r}")
        actual_size, actual_digest, source = file_info(relative)
        if actual_size != size or actual_digest != digest:
            raise StationError(
                f"integridade invalida para {relative}: esperado {digest}/{size}, obtido {actual_digest}/{actual_size}"
            )
        files.append(PackageFile(relative, kind, digest, size, mode, source))
    manifest_digest = sha256_bytes(canonical_bytes(manifest))
    return StationPackage(root, version, minimum, manifest_digest, tuple(files))


def load_package(package_root: Path) -> StationPackage:
    """Validate an already extracted internal package.

    This interface is intended for local diagnosis and for the second layer of
    release validation. Mutating CLI operations require a release manifest and
    an artifact, so they cannot bypass the outer artifact hash.
    """

    raw_root = package_root.expanduser().absolute()
    if raw_root.is_symlink():
        raise StationError(f"diretorio do pacote nao pode ser link simbolico: {raw_root}")
    root = raw_root.resolve()
    if not root.is_dir():
        raise StationError(f"diretorio do pacote nao encontrado: {root}", code=EXIT_USAGE)
    manifest_path = root / MANIFEST_NAME
    manifest = read_json_file(manifest_path, "manifesto interno do pacote")
    payload_root = root / "payload"
    if payload_root.is_symlink() or not payload_root.is_dir():
        raise StationError("payload do pacote deve ser um diretorio regular")

    def info(relative: str) -> tuple[int, str, Path]:
        source = path_without_symlinks(payload_root, relative)
        if source.is_symlink() or not source.is_file() or not stat.S_ISREG(source.stat().st_mode):
            raise StationError(f"arquivo do pacote ausente ou inseguro: {relative}")
        return source.stat().st_size, sha256_file(source), source

    package = _validate_internal_manifest(manifest, info, root=root)
    expected = {MANIFEST_NAME, *(f"payload/{item.path}" for item in package.files)}
    actual: set[str] = set()
    for path in root.rglob("*"):
        if path.is_symlink():
            raise StationError(f"link simbolico recusado no pacote: {path.relative_to(root).as_posix()}")
        if path.is_file():
            actual.add(path.relative_to(root).as_posix())
    unexpected = sorted(actual - expected)
    missing = sorted(expected - actual)
    if unexpected or missing:
        raise StationError(f"conteudo interno do pacote diverge do manifesto: extras={unexpected}, ausentes={missing}")
    return package


def _object_fields(value: Any, *, label: str, required: set[str], allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise StationError(f"{label} deve ser um objeto")
    missing = sorted(required - set(value))
    extra = sorted(set(value) - allowed)
    if missing or extra:
        raise StationError(f"{label} incompativel: ausentes={missing}, adicionais={extra}")
    return value


def _runtime_os_arch() -> tuple[str, str]:
    os_name = {"Windows": "windows", "Darwin": "macos", "Linux": "linux"}.get(platform.system())
    machine = platform.machine().casefold()
    architecture = "amd64" if machine in ("amd64", "x86_64") else "arm64" if machine in ("arm64", "aarch64") else None
    if os_name is None or architecture is None:
        raise StationError(f"plataforma sem suporte: {platform.system()} {platform.machine()}", code=EXIT_UNSUPPORTED)
    return os_name, architecture


def validate_release_manifest(path: Path, artifact: Path) -> tuple[dict[str, Any], dict[str, Any], str]:
    manifest = read_json_file(path.expanduser().absolute(), "manifesto publico de release")
    _object_fields(
        manifest,
        label="manifesto publico de release",
        required={"schema", "package", "community", "compatibility", "artifacts"},
        allowed={"schema", "package", "community", "compatibility", "artifacts", "provenance"},
    )
    if manifest.get("schema") != RELEASE_MANIFEST_SCHEMA:
        raise StationError(f"schema de release incompativel: {manifest.get('schema')!r}", code=EXIT_UNSUPPORTED)
    package = _object_fields(
        manifest["package"], label="package", required={"name", "version", "engineVersion", "createdAt"},
        allowed={"name", "version", "engineVersion", "createdAt"},
    )
    if package.get("name") != "hubicg-station":
        raise StationError("nome de pacote de release incompativel")
    parse_semver(package.get("version"), "package.version")
    parse_semver(package.get("engineVersion"), "package.engineVersion")
    if package.get("engineVersion") != ENGINE_VERSION:
        raise StationError(
            f"release exige motor {package.get('engineVersion')}; motor atual {ENGINE_VERSION}", code=EXIT_UNSUPPORTED
        )
    created_at = package.get("createdAt")
    if not isinstance(created_at, str):
        raise StationError("package.createdAt invalido")
    try:
        datetime.fromisoformat(created_at)
    except ValueError as error:
        raise StationError("package.createdAt deve ser date-time RFC 3339") from error
    community = _object_fields(
        manifest["community"], label="community", required={"repository", "commit"},
        allowed={"repository", "commit", "release"},
    )
    if community.get("repository") != "HUBTECH-DEV/hubicg-community":
        raise StationError("repositorio Community de origem incompativel")
    if not isinstance(community.get("commit"), str) or not re.fullmatch(r"[a-f0-9]{40}", community["commit"]):
        raise StationError("community.commit invalido")
    release = community.get("release")
    if release is not None and (not isinstance(release, str) or not 1 <= len(release) <= 64):
        raise StationError("community.release invalido")
    compatibility = _object_fields(
        manifest["compatibility"], label="compatibility",
        required={"stationEventContract", "stationAnswersContract", "policyApiVersions"},
        allowed={"stationEventContract", "stationAnswersContract", "policyApiVersions"},
    )
    if compatibility.get("stationEventContract") != EVENT_SCHEMA or compatibility.get("stationAnswersContract") != ANSWERS_SCHEMA:
        raise StationError("contratos Station do release sao incompativeis", code=EXIT_UNSUPPORTED)
    policy_versions = compatibility.get("policyApiVersions")
    allowed_policies = {"none", "hubicg.enterprise.active-policy/v1"}
    if (
        not isinstance(policy_versions, list)
        or any(not isinstance(item, str) or item not in allowed_policies for item in policy_versions)
        or len(policy_versions) != len(set(policy_versions))
    ):
        raise StationError("compatibility.policyApiVersions invalido")
    provenance = manifest.get("provenance")
    if provenance is not None:
        provenance = _object_fields(
            provenance, label="provenance", required=set(), allowed={"sbomRef", "signatureBundleRef"}
        )
        for key, value in provenance.items():
            if not isinstance(value, str) or not 1 <= len(value) <= 512:
                raise StationError(f"provenance.{key} invalido")
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        raise StationError("manifesto de release sem artifacts")
    names: set[str] = set()
    selected: dict[str, Any] | None = None
    os_name, architecture = _runtime_os_arch()
    for index, item in enumerate(artifacts):
        item = _object_fields(
            item, label=f"artifacts[{index}]", required={"name", "os", "arch", "format", "size", "sha256"},
            allowed={"name", "os", "arch", "format", "size", "sha256"},
        )
        name = item.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name) or name in names:
            raise StationError(f"artifacts[{index}].name invalido ou duplicado")
        names.add(name)
        if item.get("os") not in ("windows", "linux", "macos") or item.get("arch") not in ("amd64", "arm64"):
            raise StationError(f"artifacts[{index}] plataforma invalida")
        if item.get("format") not in ("zip", "tar.gz", "pkg", "msi", "deb", "rpm"):
            raise StationError(f"artifacts[{index}].format invalido")
        if not isinstance(item.get("size"), int) or isinstance(item.get("size"), bool) or item["size"] < 1:
            raise StationError(f"artifacts[{index}].size invalido")
        if not isinstance(item.get("sha256"), str) or not _SHA256.fullmatch(item["sha256"]):
            raise StationError(f"artifacts[{index}].sha256 invalido")
        if name == artifact.name:
            selected = item
    if selected is None:
        raise StationError(f"artefato {artifact.name!r} nao consta no manifesto", code=EXIT_USAGE)
    if selected["os"] != os_name or selected["arch"] != architecture:
        raise StationError(
            f"artefato {artifact.name} destina-se a {selected['os']}/{selected['arch']}, nao {os_name}/{architecture}",
            code=EXIT_UNSUPPORTED,
        )
    return manifest, selected, sha256_bytes(canonical_bytes(manifest))


def _stream_size_hash(stream: BinaryIO) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        size += len(chunk)
        digest.update(chunk)
    return size, digest.hexdigest()


def _safe_archive_name(value: str) -> str:
    return safe_relative(value)


def _archive_accessors(
    artifact: Path, artifact_format: str
) -> tuple[dict[str, Any], Callable[[str], BinaryIO], Callable[[], None]]:
    if artifact_format == "zip":
        archive = zipfile.ZipFile(artifact, "r")
        entries: dict[str, zipfile.ZipInfo] = {}
        try:
            for info in archive.infolist():
                name = info.filename.rstrip("/")
                if not name:
                    continue
                normalized = _safe_archive_name(name)
                if info.flag_bits & 0x1:
                    raise StationError(f"arquivo criptografado recusado no artefato: {normalized}")
                unix_mode = (info.external_attr >> 16) & 0xFFFF
                if unix_mode and stat.S_IFMT(unix_mode) == stat.S_IFLNK:
                    raise StationError(f"link simbolico recusado no artefato: {normalized}")
                if info.is_dir():
                    continue
                if unix_mode and stat.S_IFMT(unix_mode) not in (0, stat.S_IFREG):
                    raise StationError(f"entrada nao regular recusada no artefato: {normalized}")
                if normalized.casefold() in (name.casefold() for name in entries):
                    raise StationError(f"caminho duplicado no artefato: {normalized}")
                entries[normalized] = info
        except Exception:
            archive.close()
            raise
        return entries, lambda name: archive.open(entries[name], "r"), archive.close
    if artifact_format == "tar.gz":
        archive = tarfile.open(artifact, "r:gz")  # noqa: SIM115 - closed by the returned lifecycle callback
        entries: dict[str, tarfile.TarInfo] = {}
        try:
            for info in archive.getmembers():
                name = info.name.rstrip("/")
                if not name:
                    continue
                normalized = _safe_archive_name(name)
                if info.isdir():
                    continue
                if not info.isfile():
                    raise StationError(f"entrada nao regular recusada no artefato: {normalized}")
                if normalized.casefold() in (name.casefold() for name in entries):
                    raise StationError(f"caminho duplicado no artefato: {normalized}")
                entries[normalized] = info
        except Exception:
            archive.close()
            raise

        def open_tar(name: str) -> BinaryIO:
            stream = archive.extractfile(entries[name])
            if stream is None:
                raise StationError(f"nao foi possivel ler {name} no artefato")
            return stream

        return entries, open_tar, archive.close
    raise StationError(
        f"formato {artifact_format} exige adaptador de plataforma posterior; o nucleo comum aceita zip e tar.gz",
        code=EXIT_UNSUPPORTED,
    )


def load_release_package(manifest_path: Path, artifact_path: Path, *, materialize: bool) -> StationPackage:
    artifact = artifact_path.expanduser().absolute()
    if artifact.is_symlink() or not artifact.is_file():
        raise StationError(f"artefato de release deve ser arquivo regular: {artifact}", code=EXIT_USAGE)
    manifest, selected, release_digest = validate_release_manifest(manifest_path, artifact)
    actual_size = artifact.stat().st_size
    actual_digest = sha256_file(artifact)
    if actual_size != selected["size"] or actual_digest != selected["sha256"]:
        raise StationError(
            f"integridade do artefato falhou antes da extracao: esperado {selected['sha256']}/{selected['size']}, "
            f"obtido {actual_digest}/{actual_size}"
        )
    entries, open_entry, close_archive = _archive_accessors(artifact, selected["format"])
    try:
        if MANIFEST_NAME not in entries:
            raise StationError(f"artefato nao contem {MANIFEST_NAME}")
        with open_entry(MANIFEST_NAME) as stream:
            raw_manifest = stream.read(1024 * 1024 + 1)
        if len(raw_manifest) > 1024 * 1024:
            raise StationError("manifesto interno excede 1 MiB")
        try:
            internal_manifest = json.loads(raw_manifest.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as error:
            raise StationError(f"manifesto interno invalido: {error}") from error
        if not isinstance(internal_manifest, dict):
            raise StationError("manifesto interno deve conter objeto JSON")

        def info(relative: str) -> tuple[int, str, None]:
            name = f"payload/{relative}"
            if name not in entries:
                raise StationError(f"arquivo interno ausente: {relative}")
            with open_entry(name) as stream:
                size, digest = _stream_size_hash(stream)
            return size, digest, None

        package = _validate_internal_manifest(internal_manifest, info, root=artifact.parent)
        expected = {MANIFEST_NAME, *(f"payload/{item.path}" for item in package.files)}
        unexpected = sorted(set(entries) - expected)
        missing = sorted(expected - set(entries))
        if unexpected or missing:
            raise StationError(f"conteudo do artefato diverge do manifesto interno: extras={unexpected}, ausentes={missing}")
        if package.version != manifest["package"]["version"]:
            raise StationError(
                f"versao interna {package.version} diverge do manifesto publico {manifest['package']['version']}"
            )
        if not materialize:
            return StationPackage(
                package.root, package.version, package.minimum_engine_version, package.manifest_sha256, package.files,
                release_digest, actual_digest, manifest["community"]["commit"], None,
            )
        temporary = tempfile.TemporaryDirectory(prefix="hubicg-station-artifact-")
        extracted_root = Path(temporary.name)
        for name in sorted(expected):
            destination = extracted_root.joinpath(*PurePosixPath(name).parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            with open_entry(name) as source, destination.open("wb") as output:
                shutil.copyfileobj(source, output)
        extracted = load_package(extracted_root)
        return StationPackage(
            extracted.root, extracted.version, extracted.minimum_engine_version, extracted.manifest_sha256, extracted.files,
            release_digest, actual_digest, manifest["community"]["commit"], temporary,
        )
    finally:
        close_archive()


def empty_state() -> dict[str, Any]:
    return {
        "schema": STATE_SCHEMA,
        "stateVersion": 1,
        "revision": 0,
        "active": None,
        "configuration": {},
    }


class EventEmitter:
    def __init__(self, *, run_id: str, json_output: bool, log_file: Path | None):
        self.run_id = run_id
        self.json_output = json_output
        self.log_file = log_file
        self.seq = 0
        self._buffer: list[str] = []
        self._logging = False

    def activate_log(self) -> None:
        if self._logging or self.log_file is None:
            return
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        atomic_bytes(self.log_file, ("\n".join(self._buffer) + ("\n" if self._buffer else "")).encode("utf-8"))
        self._logging = True

    def emit(self, event_type: str, *, step: str = "", status: str = "", message: str = "", data: Any = None) -> None:
        self.seq += 1
        event = sanitize(
            {
                "schema": EVENT_SCHEMA,
                "runId": self.run_id,
                "seq": self.seq,
                "ts": utc_now(),
                "type": event_type,
                "step": step,
                "status": status,
                "message": message,
                "data": {} if data is None else data,
            }
        )
        line = compact_json(event)
        self._buffer.append(line)
        if self._logging and self.log_file is not None:
            with self.log_file.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(line + "\n")
                stream.flush()
                os.fsync(stream.fileno())
        if self.json_output:
            print(line, flush=True)
        elif event_type in ("step_end", "run_end"):
            prefix = f"[{step}] " if step else ""
            print(f"{prefix}{status}: {event['message']}", flush=True)
        elif event_type == "log":
            print(f"[{step}] {status}: {event['message']}", flush=True)


class OperationLock:
    def __init__(self, path: Path, run_id: str):
        self.path = path
        self.run_id = run_id
        self.acquired = False

    @staticmethod
    def _alive(pid: int) -> bool:
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True

    def __enter__(self) -> Self:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _attempt in range(2):
            try:
                descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                try:
                    owner = read_json_file(self.path, "lock do instalador")
                    pid = int(owner.get("pid", 0))
                except (StationError, TypeError, ValueError):
                    pid = 0
                if self._alive(pid):
                    raise StationError(f"outra operacao do instalador esta ativa (pid {pid})", code=EXIT_ACTION_REQUIRED)
                self.path.unlink(missing_ok=True)
                continue
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(compact_json({"runId": self.run_id, "pid": os.getpid(), "startedAt": utc_now()}) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            self.acquired = True
            return self
        raise StationError("nao foi possivel adquirir o lock do instalador", code=EXIT_ACTION_REQUIRED)

    def __exit__(
        self,
        _type: type[BaseException] | None,
        _value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        if self.acquired:
            self.path.unlink(missing_ok=True)


class LifecycleEngine:
    def __init__(self, target: Path, emitter: EventEmitter, run_id: str):
        raw_target = target.expanduser().absolute()
        if raw_target.is_symlink():
            raise StationError(f"destino nao pode ser link simbolico: {raw_target}")
        self.target = raw_target.resolve()
        self.metadata = self.target / METADATA_DIR
        self.state_file = self.metadata / "state.json"
        self.transaction_file = self.metadata / "transaction.json"
        self.journal_file = self.metadata / "journal.jsonl"
        self.backups_dir = self.metadata / "backups"
        self.staging_dir = self.metadata / "staging"
        self.lock_file = self.metadata / "operation.lock"
        self.emitter = emitter
        self.run_id = run_id
        for path in (
            self.metadata,
            self.state_file,
            self.transaction_file,
            self.journal_file,
            self.backups_dir,
            self.staging_dir,
            self.metadata / "logs",
        ):
            if path.is_symlink():
                raise StationError(f"link simbolico recusado na area gerenciada: {path}")

    def read_state(self) -> dict[str, Any]:
        if not self.state_file.exists():
            return empty_state()
        value = read_json_file(self.state_file, "estado do instalador")
        if value.get("schema") != STATE_SCHEMA or value.get("stateVersion") != 1:
            raise StationError("estado do instalador usa versao incompativel", code=EXIT_UNSUPPORTED)
        if not isinstance(value.get("revision"), int) or not isinstance(value.get("configuration"), dict):
            raise StationError("estado do instalador esta corrompido")
        active = value.get("active")
        if active is not None and not isinstance(active, dict):
            raise StationError("estado ativo do instalador esta corrompido")
        return value

    def transaction(self) -> dict[str, Any] | None:
        if not self.transaction_file.exists():
            return None
        value = read_json_file(self.transaction_file, "transacao pendente")
        if value.get("schema") != TRANSACTION_SCHEMA:
            raise StationError("transacao pendente usa schema incompativel")
        return value

    def active_files(self, state: dict[str, Any]) -> list[dict[str, Any]]:
        active = state.get("active")
        if not isinstance(active, dict):
            return []
        files = active.get("files")
        if not isinstance(files, list):
            raise StationError("lista de arquivos ativos esta corrompida")
        result: list[dict[str, Any]] = []
        for item in files:
            if not isinstance(item, dict):
                raise StationError("entrada de arquivo ativo esta corrompida")
            relative = safe_relative(item.get("path"), kind="program")
            digest = item.get("sha256")
            if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
                raise StationError(f"hash de estado invalido: {relative}")
            result.append({"path": relative, "sha256": digest, "size": item.get("size"), "mode": item.get("mode", "0644")})
        return result

    def drift(self, state: dict[str, Any]) -> list[str]:
        changed: list[str] = []
        for item in self.active_files(state):
            target = path_without_symlinks(self.target, item["path"])
            if not target.is_file() or target.is_symlink() or sha256_file(target) != item["sha256"]:
                changed.append(item["path"])
        return changed

    def backup_ids(self) -> list[str]:
        if not self.backups_dir.is_dir() or self.backups_dir.is_symlink():
            return []
        backups = [path for path in self.backups_dir.iterdir() if path.is_dir() and not path.is_symlink()]
        backups.sort(key=lambda path: (path.stat().st_mtime_ns, path.name), reverse=True)
        return [path.name for path in backups]

    def inspect(self, state: dict[str, Any]) -> dict[str, Any]:
        active = state.get("active")
        transaction = self.transaction()
        journal_entries, journal_hash = self.verify_journal()
        return {
            "target": str(self.target),
            "installed": isinstance(active, dict),
            "activeVersion": active.get("packageVersion") if isinstance(active, dict) else None,
            "manifestSha256": active.get("manifestSha256") if isinstance(active, dict) else None,
            "packageHash": active.get("packageHash") if isinstance(active, dict) else None,
            "drift": self.drift(state),
            "recoveryNeeded": transaction is not None,
            "pendingOperation": transaction.get("operation") if transaction else None,
            "backups": self.backup_ids(),
            "configurationFiles": sorted(state.get("configuration", {}).keys()),
            "journalEntries": journal_entries,
            "journalHash": journal_hash,
        }

    def verify_journal(self) -> tuple[int, str]:
        if not self.journal_file.exists():
            return 0, "0" * 64
        if self.journal_file.is_symlink() or not self.journal_file.is_file():
            raise StationError("journal do instalador nao e um arquivo regular")
        previous = "0" * 64
        count = 0
        try:
            lines = self.journal_file.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError) as error:
            raise StationError(f"nao foi possivel ler o journal: {error}") from error
        for line_number, line in enumerate(lines, 1):
            try:
                entry = json.loads(line)
            except json.JSONDecodeError as error:
                raise StationError(f"journal invalido na linha {line_number}: {error}") from error
            if not isinstance(entry, dict) or entry.get("schema") != JOURNAL_SCHEMA:
                raise StationError(f"journal incompativel na linha {line_number}")
            recorded_hash = entry.pop("entryHash", None)
            if entry.get("previousHash") != previous or recorded_hash != sha256_bytes(canonical_bytes(entry)):
                raise StationError(f"cadeia de integridade do journal falhou na linha {line_number}")
            previous = str(recorded_hash)
            count += 1
        return count, previous

    def append_journal(self, operation: str, phase: str, **data: Any) -> None:
        self.metadata.mkdir(parents=True, exist_ok=True)
        _count, previous_hash = self.verify_journal()
        entry = sanitize(
            {
                "schema": JOURNAL_SCHEMA,
                "ts": utc_now(),
                "runId": self.run_id,
                "operation": operation,
                "phase": phase,
                "data": data,
                "previousHash": previous_hash,
            }
        )
        entry["entryHash"] = sha256_bytes(canonical_bytes(entry))
        with self.journal_file.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(compact_json(entry) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def verify_clean_active(self, state: dict[str, Any]) -> None:
        changed = self.drift(state)
        if changed:
            raise StationError(
                "arquivos gerenciados foram alterados; operacao recusada para preservar estado: " + ", ".join(changed),
                code=EXIT_ACTION_REQUIRED,
            )

    def _backup_id(self) -> str:
        timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        suffix = hashlib.sha256(self.run_id.encode("utf-8")).hexdigest()[:8]
        base = f"{timestamp}-{suffix}"
        candidate = base
        index = 1
        while (self.backups_dir / candidate).exists():
            index += 1
            candidate = f"{base}-{index}"
        return candidate

    def create_backup(self, state: dict[str, Any], operation: str) -> str:
        self.verify_clean_active(state)
        backup_id = self._backup_id()
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=f".{backup_id}.", dir=self.backups_dir))
        try:
            files: list[dict[str, Any]] = []
            for item in self.active_files(state):
                source = path_without_symlinks(self.target, item["path"])
                destination = temporary / "payload" / item["path"]
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, destination)
                os.chmod(destination, int(item.get("mode", "0644"), 8))
                if sha256_file(destination) != item["sha256"]:
                    raise StationError(f"falha ao verificar backup de {item['path']}")
                files.append(dict(item))
            document = {
                "schema": BACKUP_SCHEMA,
                "backupId": backup_id,
                "createdAt": utc_now(),
                "sourceOperation": operation,
                "state": state,
                "stateSha256": sha256_bytes(canonical_bytes(state)),
                "files": files,
            }
            atomic_json(temporary / "backup.json", document)
            os.replace(temporary, self.backups_dir / backup_id)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary, ignore_errors=True)
        return backup_id

    def load_backup(self, backup_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"[0-9A-Za-z._-]+", backup_id) or backup_id in (".", ".."):
            raise StationError("identificador de backup invalido", code=EXIT_USAGE)
        directory = self.backups_dir / backup_id
        document = read_json_file(directory / "backup.json", "manifesto do backup")
        if document.get("schema") != BACKUP_SCHEMA or document.get("backupId") != backup_id:
            raise StationError(f"backup incompativel: {backup_id}")
        state = document.get("state")
        if not isinstance(state, dict) or sha256_bytes(canonical_bytes(state)) != document.get("stateSha256"):
            raise StationError(f"integridade do estado do backup falhou: {backup_id}")
        files = document.get("files")
        if not isinstance(files, list):
            raise StationError(f"lista de arquivos do backup invalida: {backup_id}")
        payload_root = directory / "payload"
        if payload_root.exists() and (payload_root.is_symlink() or not payload_root.is_dir()):
            raise StationError(f"payload de backup inseguro: {backup_id}")
        for item in files:
            if not isinstance(item, dict):
                raise StationError(f"entrada de backup invalida: {backup_id}")
            relative = safe_relative(item.get("path"), kind="program")
            digest = item.get("sha256")
            source = path_without_symlinks(payload_root, relative)
            if not isinstance(digest, str) or not _SHA256.fullmatch(digest) or not source.is_file() or source.is_symlink():
                raise StationError(f"arquivo de backup invalido: {relative}")
            if sha256_file(source) != digest:
                raise StationError(f"integridade do backup falhou: {relative}")
        return document

    def _write_transaction(
        self,
        operation: str,
        before_backup_id: str,
        *,
        candidate_files: Iterable[dict[str, Any]] = (),
        created_configuration: Iterable[dict[str, Any]] = (),
        restore_source: str | None = None,
    ) -> None:
        transaction = {
            "schema": TRANSACTION_SCHEMA,
            "operation": operation,
            "runId": self.run_id,
            "startedAt": utc_now(),
            "beforeBackupId": before_backup_id,
            "candidateFiles": list(candidate_files),
            "createdConfiguration": list(created_configuration),
            "restoreSource": restore_source,
        }
        atomic_json(self.transaction_file, transaction)
        self.append_journal(operation, "started", backupId=before_backup_id, restoreSource=restore_source)

    def _remove_empty_parents(self, path: Path) -> None:
        current = path.parent
        while current != self.target and current != self.metadata:
            try:
                current.rmdir()
            except OSError:
                return
            current = current.parent

    def _copy_atomic(self, source: Path, destination: Path, mode: str) -> None:
        path_without_symlinks(self.target, destination.relative_to(self.target).as_posix(), include_leaf=False)
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{destination.name}.", dir=destination.parent)
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            shutil.copyfile(source, temporary)
            os.chmod(temporary, int(mode, 8))
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)

    def _interrupt_if_requested(self, changed: int) -> None:
        if os.environ.get("HUBICG_STATION_ENGINE_TESTS") != "1":
            return
        raw = os.environ.get("HUBICG_STATION_TEST_INTERRUPT_AFTER_FILES")
        if raw and raw.isdigit() and changed >= int(raw):
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(130)

    def restore_before_transaction(self, transaction: dict[str, Any]) -> None:
        before_id = transaction.get("beforeBackupId")
        if not isinstance(before_id, str):
            raise StationError("transacao sem backup de recuperacao")
        backup = self.load_backup(before_id)
        before_paths = {item["path"]: item for item in backup["files"]}
        touched: dict[str, dict[str, Any]] = {}
        for field in ("candidateFiles",):
            values = transaction.get(field, [])
            if not isinstance(values, list):
                raise StationError("transacao pendente corrompida")
            for item in values:
                if isinstance(item, dict) and isinstance(item.get("path"), str):
                    touched[safe_relative(item["path"], kind="program")] = item
        current_state = self.read_state()
        for item in self.active_files(current_state):
            touched[item["path"]] = item
        for relative, item in touched.items():
            destination = path_without_symlinks(self.target, relative)
            if relative in before_paths:
                source = self.backups_dir / before_id / "payload" / relative
                self._copy_atomic(source, destination, before_paths[relative].get("mode", "0644"))
            elif destination.exists():
                expected = item.get("sha256")
                if destination.is_symlink() or not destination.is_file() or not isinstance(expected, str) or sha256_file(destination) != expected:
                    raise StationError(f"recuperacao recusada para preservar arquivo alterado: {relative}")
                destination.unlink()
                self._remove_empty_parents(destination)
        for item in before_paths.values():
            relative = item["path"]
            if relative not in touched:
                source = self.backups_dir / before_id / "payload" / relative
                self._copy_atomic(source, path_without_symlinks(self.target, relative), item.get("mode", "0644"))
        for item in transaction.get("createdConfiguration", []):
            if not isinstance(item, dict):
                raise StationError("transacao de configuracao corrompida")
            relative = safe_relative(item.get("path"), kind="configuration")
            destination = path_without_symlinks(self.target, relative)
            if not destination.exists():
                continue
            if destination.is_symlink() or not destination.is_file() or sha256_file(destination) != item.get("sha256"):
                raise StationError(f"configuracao alterada durante interrupcao; preservada: {relative}")
            destination.unlink()
            self._remove_empty_parents(destination)
        restored_state = dict(backup["state"])
        restored_state["revision"] = int(current_state.get("revision", 0)) + 1
        configuration = dict(restored_state.get("configuration", {}))
        configuration.update(current_state.get("configuration", {}))
        for item in transaction.get("createdConfiguration", []):
            if isinstance(item, dict):
                configuration.pop(item.get("path"), None)
        restored_state["configuration"] = configuration
        atomic_json(self.state_file, restored_state)
        self.transaction_file.unlink(missing_ok=True)
        self.append_journal(str(transaction.get("operation", "unknown")), "recovered", backupId=before_id)

    def recover_if_needed(self) -> bool:
        transaction = self.transaction()
        if transaction is None:
            return False
        self.emitter.emit(
            "log",
            step="state",
            status="warn",
            message="Transacao interrompida encontrada; restaurando o backup anterior antes de continuar.",
            data={"operation": transaction.get("operation")},
        )
        self.restore_before_transaction(transaction)
        return True

    def _program_entry(self, item: PackageFile) -> dict[str, Any]:
        return {"path": item.path, "sha256": item.sha256, "size": item.size, "mode": item.mode}

    def _ensure_destinations_available(self, state: dict[str, Any], package: StationPackage) -> None:
        managed = {item["path"] for item in self.active_files(state)}
        for item in package.program_files:
            destination = path_without_symlinks(self.target, item.path)
            if item.path not in managed and destination.exists():
                raise StationError(
                    f"arquivo preexistente fora do controle do instalador foi preservado: {item.path}",
                    code=EXIT_ACTION_REQUIRED,
                )

    def preflight(self, operation: str, state: dict[str, Any], package: StationPackage | None, backup_id: str | None) -> dict[str, Any]:
        active = state.get("active")
        if operation in ("install", "upgrade", "configure") and package is None:
            raise StationError(f"{operation} exige --package", code=EXIT_USAGE)
        if operation == "install":
            if isinstance(active, dict):
                if active.get("packageVersion") == package.version and active.get("manifestSha256") == package.identity_sha256:
                    self.verify_clean_active(state)
                    return {"noop": True, "reason": "pacote ja esta instalado"}
                raise StationError("ja existe um pacote ativo; use upgrade", code=EXIT_ACTION_REQUIRED)
            self._ensure_destinations_available(state, package)
            return {"noop": False, "toVersion": package.version}
        if operation == "upgrade":
            if not isinstance(active, dict):
                raise StationError("nao existe pacote ativo; use install", code=EXIT_ACTION_REQUIRED)
            self.verify_clean_active(state)
            current = str(active.get("packageVersion"))
            current_version = parse_semver(current, "versao ativa")
            candidate_version = parse_semver(package.version, "packageVersion")
            if candidate_version < current_version:
                raise StationError("downgrade direto recusado; use rollback", code=EXIT_ACTION_REQUIRED)
            if candidate_version == current_version:
                if active.get("manifestSha256") == package.identity_sha256:
                    return {"noop": True, "reason": "pacote ja esta na versao e integridade solicitadas"}
                raise StationError("mesma versao possui manifesto diferente; publique outra versao")
            self._ensure_destinations_available(state, package)
            return {"noop": False, "fromVersion": current, "toVersion": package.version}
        if operation == "configure":
            if not isinstance(active, dict):
                raise StationError("configure exige um pacote instalado", code=EXIT_ACTION_REQUIRED)
            if active.get("packageVersion") != package.version or active.get("manifestSha256") != package.identity_sha256:
                raise StationError("configure exige o mesmo pacote que esta ativo", code=EXIT_ACTION_REQUIRED)
            missing = []
            preserved = []
            for item in package.configuration_files:
                destination = path_without_symlinks(self.target, item.path)
                (preserved if destination.exists() else missing).append(item.path)
            return {"noop": not missing, "missing": missing, "preserved": preserved, "toVersion": package.version}
        if operation == "remove":
            if not isinstance(active, dict):
                return {"noop": True, "reason": "nenhum pacote ativo"}
            self.verify_clean_active(state)
            return {"noop": False, "fromVersion": active.get("packageVersion")}
        if operation == "rollback":
            self.verify_clean_active(state)
            selected = backup_id
            if selected is None:
                active_hash = active.get("manifestSha256") if isinstance(active, dict) else None
                for candidate in self.backup_ids():
                    backup = self.load_backup(candidate)
                    backup_active = backup["state"].get("active")
                    backup_hash = backup_active.get("manifestSha256") if isinstance(backup_active, dict) else None
                    if backup_hash != active_hash:
                        selected = candidate
                        break
            if selected is None:
                raise StationError("nenhum backup anterior disponivel para rollback", code=EXIT_ACTION_REQUIRED)
            backup = self.load_backup(selected)
            target_active = backup["state"].get("active")
            return {
                "noop": False,
                "backupId": selected,
                "fromVersion": active.get("packageVersion") if isinstance(active, dict) else None,
                "toVersion": target_active.get("packageVersion") if isinstance(target_active, dict) else None,
            }
        raise StationError(f"operacao desconhecida: {operation}", code=EXIT_USAGE)

    def _stage_program(self, package: StationPackage) -> Path:
        staging = self.staging_dir / self.run_id
        if staging.exists():
            shutil.rmtree(staging)
        for item in package.program_files:
            destination = staging / "payload" / item.path
            destination.parent.mkdir(parents=True, exist_ok=True)
            if item.source is None:
                raise StationError("pacote validado sem materializacao nao pode ser aplicado")
            shutil.copyfile(item.source, destination)
            os.chmod(destination, int(item.mode, 8))
            if sha256_file(destination) != item.sha256:
                raise StationError(f"integridade do staging falhou: {item.path}")
        return staging

    def apply_program(self, operation: str, state: dict[str, Any], package: StationPackage) -> dict[str, Any]:
        before_id = self.create_backup(state, operation)
        staging = self._stage_program(package)
        candidate = [self._program_entry(item) for item in package.program_files]
        self._write_transaction(operation, before_id, candidate_files=candidate)
        old_paths = {item["path"]: item for item in self.active_files(state)}
        new_paths = {item.path: item for item in package.program_files}
        changed = 0
        try:
            for relative, item in sorted(new_paths.items()):
                source = staging / "payload" / relative
                destination = path_without_symlinks(self.target, relative)
                self._copy_atomic(source, destination, item.mode)
                changed += 1
                self._interrupt_if_requested(changed)
            for relative in sorted(set(old_paths) - set(new_paths)):
                destination = path_without_symlinks(self.target, relative)
                destination.unlink()
                self._remove_empty_parents(destination)
                changed += 1
                self._interrupt_if_requested(changed)
            new_state = dict(state)
            new_state["revision"] = int(state.get("revision", 0)) + 1
            new_state["active"] = {
                "packageVersion": package.version,
                "manifestSchema": RELEASE_MANIFEST_SCHEMA,
                "manifestSha256": package.identity_sha256,
                "internalManifestSha256": package.manifest_sha256,
                "packageHash": package.artifact_sha256,
                "communityCommit": package.community_commit,
                "installedAt": utc_now(),
                "files": candidate,
            }
            atomic_json(self.state_file, new_state)
            self.transaction_file.unlink(missing_ok=True)
            self.append_journal(operation, "completed", backupId=before_id, packageVersion=package.version)
            return {"backupId": before_id, "packageVersion": package.version, "files": len(candidate)}
        except Exception:
            transaction = self.transaction()
            if transaction is not None:
                self.restore_before_transaction(transaction)
                self.append_journal(operation, "rolled_back", backupId=before_id)
            raise
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def apply_configuration(self, state: dict[str, Any], package: StationPackage) -> dict[str, Any]:
        missing = [item for item in package.configuration_files if not path_without_symlinks(self.target, item.path).exists()]
        preserved = [item.path for item in package.configuration_files if path_without_symlinks(self.target, item.path).exists()]
        if not missing:
            return {"created": [], "preserved": preserved}
        before_id = self.create_backup(state, "configure")
        created_entries = [self._program_entry(item) for item in missing]
        self._write_transaction("configure", before_id, created_configuration=created_entries)
        changed = 0
        try:
            for item in missing:
                destination = path_without_symlinks(self.target, item.path)
                if item.source is None:
                    raise StationError("pacote validado sem materializacao nao pode ser aplicado")
                self._copy_atomic(item.source, destination, item.mode)
                changed += 1
                self._interrupt_if_requested(changed)
            new_state = dict(state)
            new_state["revision"] = int(state.get("revision", 0)) + 1
            configuration = dict(state.get("configuration", {}))
            for item in missing:
                configuration[item.path] = {
                    "seedSha256": item.sha256,
                    "packageVersion": package.version,
                    "createdAt": utc_now(),
                    "ownership": "user",
                }
            new_state["configuration"] = configuration
            atomic_json(self.state_file, new_state)
            self.transaction_file.unlink(missing_ok=True)
            self.append_journal("configure", "completed", backupId=before_id, created=len(missing), preserved=len(preserved))
            return {"backupId": before_id, "created": [item.path for item in missing], "preserved": preserved}
        except Exception:
            transaction = self.transaction()
            if transaction is not None:
                self.restore_before_transaction(transaction)
                self.append_journal("configure", "rolled_back", backupId=before_id)
            raise

    def apply_remove(self, state: dict[str, Any]) -> dict[str, Any]:
        before_id = self.create_backup(state, "remove")
        old_files = self.active_files(state)
        self._write_transaction("remove", before_id)
        changed = 0
        try:
            for item in old_files:
                destination = path_without_symlinks(self.target, item["path"])
                destination.unlink()
                self._remove_empty_parents(destination)
                changed += 1
                self._interrupt_if_requested(changed)
            new_state = dict(state)
            new_state["revision"] = int(state.get("revision", 0)) + 1
            new_state["active"] = None
            atomic_json(self.state_file, new_state)
            self.transaction_file.unlink(missing_ok=True)
            self.append_journal("remove", "completed", backupId=before_id, removed=len(old_files))
            return {"backupId": before_id, "removed": len(old_files), "configurationPreserved": sorted(state.get("configuration", {}).keys())}
        except Exception:
            transaction = self.transaction()
            if transaction is not None:
                self.restore_before_transaction(transaction)
                self.append_journal("remove", "rolled_back", backupId=before_id)
            raise

    def apply_rollback(self, state: dict[str, Any], selected_backup_id: str) -> dict[str, Any]:
        selected = self.load_backup(selected_backup_id)
        reverse_id = self.create_backup(state, "rollback")
        target_state = selected["state"]
        candidate = list(selected["files"])
        self._write_transaction("rollback", reverse_id, candidate_files=candidate, restore_source=selected_backup_id)
        current_paths = {item["path"]: item for item in self.active_files(state)}
        target_paths = {item["path"]: item for item in selected["files"]}
        changed = 0
        try:
            for relative, item in sorted(target_paths.items()):
                source = self.backups_dir / selected_backup_id / "payload" / relative
                self._copy_atomic(source, path_without_symlinks(self.target, relative), item.get("mode", "0644"))
                changed += 1
                self._interrupt_if_requested(changed)
            for relative in sorted(set(current_paths) - set(target_paths)):
                destination = path_without_symlinks(self.target, relative)
                destination.unlink()
                self._remove_empty_parents(destination)
                changed += 1
                self._interrupt_if_requested(changed)
            restored = dict(target_state)
            restored["revision"] = int(state.get("revision", 0)) + 1
            configuration = dict(target_state.get("configuration", {}))
            configuration.update(state.get("configuration", {}))
            restored["configuration"] = configuration
            atomic_json(self.state_file, restored)
            self.transaction_file.unlink(missing_ok=True)
            target_active = restored.get("active")
            version = target_active.get("packageVersion") if isinstance(target_active, dict) else None
            self.append_journal("rollback", "completed", backupId=reverse_id, restoredBackupId=selected_backup_id, packageVersion=version)
            return {
                "backupId": reverse_id,
                "restoredBackupId": selected_backup_id,
                "packageVersion": version,
                "files": len(candidate),
            }
        except Exception:
            transaction = self.transaction()
            if transaction is not None:
                self.restore_before_transaction(transaction)
                self.append_journal("rollback", "rolled_back", backupId=reverse_id)
            raise


def default_log_path(target: Path, run_id: str) -> Path:
    return target / METADATA_DIR / "logs" / f"station-{run_id}.jsonl"


def operation_status(operation: str, *, plan: bool = False) -> str:
    if plan:
        return {"install": "would_install", "configure": "would_configure", "upgrade": "would_update", "rollback": "would_update", "remove": "would_update"}[operation]
    return {"install": "installed", "configure": "configured", "upgrade": "updated", "rollback": "updated", "remove": "updated"}[operation]


def input_header(args: argparse.Namespace, target: Path) -> dict[str, Any]:
    """Return untrusted identifiers for run_start; verification follows in package."""

    schema = None
    version = None
    package_hash = None
    source = getattr(args, "manifest", None) or (getattr(args, "package", None) if args.command == "diagnose" else None)
    if source:
        try:
            source_path = Path(source).expanduser()
            if source_path.is_dir():
                source_path = source_path / MANIFEST_NAME
            value = json.loads(source_path.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                schema = value.get("schema")
                if schema == RELEASE_MANIFEST_SCHEMA:
                    package_data = value.get("package")
                    version = package_data.get("version") if isinstance(package_data, dict) else None
                    artifact_name = Path(getattr(args, "artifact", "")).name
                    artifacts = value.get("artifacts")
                    if isinstance(artifacts, list):
                        selected = next((item for item in artifacts if isinstance(item, dict) and item.get("name") == artifact_name), None)
                        package_hash = selected.get("sha256") if selected else None
                elif schema == PACKAGE_SCHEMA:
                    version = value.get("packageVersion")
        except (OSError, UnicodeError, json.JSONDecodeError):
            pass
    revision = None
    state_path = target.expanduser().absolute() / METADATA_DIR / "state.json"
    if state_path.is_file() and not state_path.is_symlink():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
            revision = state.get("revision") if isinstance(state, dict) else None
        except (OSError, UnicodeError, json.JSONDecodeError):
            pass
    return {
        "manifestSchema": schema,
        "packageVersion": version,
        "packageHash": package_hash,
        "stateRevision": revision,
    }


def run(args: argparse.Namespace) -> int:
    operation = args.command
    target = Path(args.target)
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + hashlib.sha256(os.urandom(16)).hexdigest()[:8]
    read_only = operation in ("diagnose", "plan")
    requested_log = None if read_only else Path(args.log_file).expanduser().absolute() if args.log_file else default_log_path(target.expanduser().absolute(), run_id)
    emitter = EventEmitter(run_id=run_id, json_output=args.json, log_file=requested_log)
    mode = "check" if operation == "diagnose" else "plan" if operation == "plan" else "apply"
    intended = args.operation if operation == "plan" else operation
    steps = ["environment", "package", "state", "operation"]
    header = input_header(args, target)
    emitter.emit(
        "run_start",
        message=f"HubICG station lifecycle {ENGINE_VERSION}",
        data={
            "engine": ENGINE_VERSION,
            "contract": 1,
            "mode": mode,
            "os": {"Windows": "windows", "Darwin": "macos"}.get(platform.system(), "linux"),
            "interactive": False,
            "steps": steps,
            "repoDir": "",
            "configDir": str(target),
            "logFile": str(requested_log) if requested_log else "",
            "operation": intended,
            **header,
        },
    )
    statuses: dict[str, str] = {}
    exit_code = 0
    engine: LifecycleEngine | None = None
    package: StationPackage | None = None
    state: dict[str, Any] | None = None
    plan: dict[str, Any] | None = None

    def step(index: int, name: str, action: Any) -> None:
        nonlocal exit_code
        emitter.emit("step_start", step=name, data={"index": index, "total": len(steps)})
        if exit_code:
            blocked_by = next((step_name for step_name, status in reversed(list(statuses.items())) if status == "failed"), "package")
            statuses[name] = "blocked"
            emitter.emit("step_end", step=name, status="blocked", message="etapa anterior falhou", data={"blockedBy": [blocked_by]})
            return
        try:
            status, message, data = action()
        except StationError as error:
            status, message, data = "failed", str(error), {"exitCode": error.code}
            exit_code = error.code
        except (OSError, ValueError) as error:
            status, message, data = "failed", f"falha local: {error}", {"exitCode": EXIT_FAILED}
            exit_code = EXIT_FAILED
        statuses[name] = status
        emitter.emit("step_end", step=name, status=status, message=message, data=data)

    def environment_step() -> tuple[str, str, dict[str, Any]]:
        return "checked", "Ambiente identificado sem alteracoes.", {
            "os": platform.system().lower(), "osVersion": platform.release(), "arch": platform.machine(), "python": platform.python_version()
        }

    def package_step() -> tuple[str, str, dict[str, Any]]:
        nonlocal package
        package_argument = args.package if hasattr(args, "package") else None
        release_manifest = args.manifest if hasattr(args, "manifest") else None
        artifact = args.artifact if hasattr(args, "artifact") else None
        if operation == "diagnose" and not package_argument and not release_manifest and not artifact:
            return "skipped", "Nenhum pacote foi informado para diagnostico.", {}
        if intended in ("rollback", "remove"):
            return "skipped", "A operacao nao exige pacote.", {}
        if release_manifest or artifact:
            if not release_manifest or not artifact:
                raise StationError("--manifest e --artifact devem ser informados juntos", code=EXIT_USAGE)
            package = load_release_package(Path(release_manifest), Path(artifact), materialize=not read_only)
            message = f"Release {package.version}: artefato e conteudo interno verificados por SHA-256."
        elif operation == "diagnose" and package_argument:
            package = load_package(Path(package_argument))
            message = f"Pacote interno {package.version} verificado por SHA-256."
        else:
            raise StationError(f"{intended} exige --manifest e --artifact", code=EXIT_USAGE)
        return "checked", message, {
            "schema": RELEASE_MANIFEST_SCHEMA if package.release_manifest_sha256 else PACKAGE_SCHEMA,
            "packageVersion": package.version,
            "releaseManifestSha256": package.release_manifest_sha256,
            "artifactSha256": package.artifact_sha256,
            "internalManifestSchema": PACKAGE_SCHEMA,
            "internalManifestSha256": package.manifest_sha256,
            "communityCommit": package.community_commit,
            "files": len(package.files),
        }

    def state_step() -> tuple[str, str, dict[str, Any]]:
        nonlocal engine, state, plan
        engine = LifecycleEngine(target, emitter, run_id)
        state = engine.read_state()
        inspection = engine.inspect(state)
        if operation == "diagnose":
            return "checked", "Estado diagnosticado sem escrita.", inspection
        if operation == "plan":
            plan = engine.preflight(intended, state, package, args.backup_id)
            return "checked", "Estado e pre-condicoes verificados sem escrita.", {**inspection, "plan": plan}
        if inspection["recoveryNeeded"]:
            return "checked", "Transacao interrompida sera recuperada antes da aplicacao.", inspection
        return "checked", "Estado e pre-condicoes carregados.", inspection

    def operation_step() -> tuple[str, str, dict[str, Any]]:
        nonlocal state, plan
        assert engine is not None and state is not None
        if operation == "diagnose":
            return "checked", "Diagnostico concluido sem escrita.", {"operation": "diagnose"}
        if operation == "plan":
            assert plan is not None
            if plan.get("noop"):
                return "already", str(plan.get("reason", "nenhuma mudanca necessaria")), {"operation": intended, **plan}
            return operation_status(intended, plan=True), "Plano calculado; nenhuma escrita foi realizada.", {"operation": intended, **plan}
        emitter.activate_log()
        with OperationLock(engine.lock_file, run_id):
            recovered = engine.recover_if_needed()
            if recovered:
                state = engine.read_state()
            plan = engine.preflight(operation, state, package, args.backup_id)
            if plan.get("noop"):
                return "already", str(plan.get("reason", "nenhuma mudanca necessaria")), {"operation": operation, "recovered": recovered, **plan}
            if operation in ("install", "upgrade"):
                result = engine.apply_program(operation, state, package)
            elif operation == "configure":
                result = engine.apply_configuration(state, package)
            elif operation == "remove":
                result = engine.apply_remove(state)
            elif operation == "rollback":
                result = engine.apply_rollback(state, str(plan["backupId"]))
            else:
                raise StationError(f"operacao desconhecida: {operation}", code=EXIT_USAGE)
            return operation_status(operation), f"Operacao {operation} concluida.", {"operation": operation, "recovered": recovered, **result}

    step(1, "environment", environment_step)
    step(2, "package", package_step)
    step(3, "state", state_step)
    step(4, "operation", operation_step)
    final = "Concluido: nada pendente." if exit_code == 0 else "Operacao recusada ou interrompida; nenhuma conclusao parcial foi declarada."
    emitter.emit(
        "run_end",
        status="ok" if exit_code == 0 else f"exit_{exit_code}",
        message=final,
        data={"exitCode": exit_code, "steps": statuses, "operation": intended},
    )
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hubicg-station-lifecycle")
    parser.add_argument("--contract-version", action="store_true", help="print the public event contract and exit")
    parser.add_argument("--answers-contract-version", action="store_true", help="print the public answers contract and exit")
    parser.add_argument("--engine-version", action="store_true", help="print the lifecycle engine version and exit")
    parser.add_argument("--target", help="station installation root")
    parser.add_argument("--json", action="store_true", help="emit one hubicg.station.event/1 object per line")
    parser.add_argument("--log-file", default="", help="application event log override; diagnose and plan never log")
    commands = parser.add_subparsers(dest="command")
    diagnose = commands.add_parser("diagnose", help="read-only state and package diagnosis")
    diagnose.add_argument("--package")
    diagnose.add_argument("--manifest")
    diagnose.add_argument("--artifact")
    plan = commands.add_parser("plan", help="read-only operation plan")
    plan.add_argument("operation", choices=("install", "configure", "upgrade", "rollback", "remove"))
    plan.add_argument("--manifest")
    plan.add_argument("--artifact")
    plan.set_defaults(package=None)
    plan.add_argument("--backup-id")
    for name in ("install", "configure", "upgrade"):
        command = commands.add_parser(name)
        command.add_argument("--manifest", required=True)
        command.add_argument("--artifact", required=True)
        command.set_defaults(package=None, backup_id=None)
    rollback = commands.add_parser("rollback")
    rollback.add_argument("--backup-id")
    rollback.set_defaults(package=None, manifest=None, artifact=None)
    remove = commands.add_parser("remove")
    remove.set_defaults(package=None, manifest=None, artifact=None, backup_id=None)
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.contract_version:
        print(EVENT_SCHEMA)
        return
    if args.answers_contract_version:
        print(ANSWERS_SCHEMA)
        return
    if args.engine_version:
        print(ENGINE_VERSION)
        return
    if not args.target or not args.command:
        parser.error("--target e uma operacao sao obrigatorios")
    raise SystemExit(run(args))


if __name__ == "__main__":
    main()
