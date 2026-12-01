#!/usr/bin/env python3
"""Emit one hash-bound Station native-matrix evidence record.

The record is deliberately unsigned.  It describes a laboratory execution and
does not turn checksums into proof of authorship or publication authorization.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

CONTRACTS = {
    "events": "hubicg.station.event/1",
    "answers": "hubicg.station.answers/1",
    "releaseManifest": "hubicg.station.package-manifest/1",
    "packageManifest": "hubicg.station.package/1",
}
REQUIRED_CHECKS = {
    "build",
    "contracts",
    "integrity",
    "tamper",
    "install",
    "update",
    "rollback",
    "remove",
    "configuration-preserved",
}
TARGETS = {
    "macos-arm64": ("macos", "arm64"),
    "macos-amd64": ("macos", "amd64"),
    "windows-arm64": ("windows", "arm64"),
    "windows-amd64": ("windows", "amd64"),
    "linux-arm64": ("linux", "arm64"),
    "linux-amd64": ("linux", "amd64"),
}
SHA1 = re.compile(r"^[0-9a-f]{40}$")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def regular_file(root: Path, value: str) -> tuple[Path, str]:
    candidate = (root / value).resolve()
    try:
        relative = candidate.relative_to(root)
    except ValueError as error:
        raise SystemExit(f"evidence input escapes --root: {value}") from error
    if candidate.is_symlink() or not candidate.is_file():
        raise SystemExit(f"evidence input is not a regular file: {value}")
    return candidate, relative.as_posix()


def file_record(root: Path, value: str) -> dict[str, object]:
    path, relative = regular_file(root, value)
    return {"path": relative, "size": path.stat().st_size, "sha256": sha256(path)}


def parse_checks(values: list[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for value in values:
        name, separator, status = value.partition("=")
        if not separator or status not in {"passed", "failed", "not-executed"}:
            raise SystemExit(f"invalid --check value: {value}")
        if name in result:
            raise SystemExit(f"duplicate check: {name}")
        result[name] = status
    missing = REQUIRED_CHECKS - result.keys()
    if missing:
        raise SystemExit(f"missing required checks: {sorted(missing)}")
    return dict(sorted(result.items()))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--target", choices=sorted(TARGETS), required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument(
        "--classification",
        choices=(
            "pipeline-native-unsigned-laboratory",
            "prior-native-unsigned-laboratory",
        ),
        required=True,
    )
    parser.add_argument("--artifact", action="append", default=[], required=True)
    parser.add_argument("--manifest", action="append", default=[], required=True)
    parser.add_argument("--log", action="append", default=[])
    parser.add_argument("--environment", required=True)
    parser.add_argument("--check", action="append", default=[])
    parser.add_argument(
        "--package-signature",
        choices=("unsigned-development", "not-performed"),
        required=True,
    )
    parser.add_argument(
        "--authenticode", choices=("not-applicable", "not-performed"), required=True
    )
    parser.add_argument(
        "--notarization", choices=("not-applicable", "not-performed"), required=True
    )
    args = parser.parse_args()

    root = args.root.resolve()
    if root.is_symlink() or not root.is_dir():
        raise SystemExit("--root must be a regular directory")
    if not SHA1.fullmatch(args.revision):
        raise SystemExit("--revision must be a full lower-case Git SHA-1")
    expected_os, expected_arch = TARGETS[args.target]
    checks = parse_checks(args.check)
    status = (
        "passed" if all(value == "passed" for value in checks.values()) else "failed"
    )
    environment_path, environment_relative = regular_file(root, args.environment)
    try:
        environment = json.loads(environment_path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise SystemExit(f"invalid environment JSON: {error}") from error
    if not isinstance(environment, dict) or not environment:
        raise SystemExit("environment JSON must be a non-empty object")

    document = {
        "schemaVersion": "1.0",
        "target": {"id": args.target, "os": expected_os, "arch": expected_arch},
        "sourceRevision": args.revision,
        "classification": args.classification,
        "status": status,
        "contracts": CONTRACTS,
        "checks": checks,
        "artifacts": [file_record(root, value) for value in args.artifact],
        "manifests": [file_record(root, value) for value in args.manifest],
        "logs": [file_record(root, value) for value in args.log],
        "environment": {
            "path": environment_relative,
            "sha256": sha256(environment_path),
            "observed": environment,
        },
        "signing": {
            "packageSignature": args.package_signature,
            "authenticode": args.authenticode,
            "notarization": args.notarization,
            "provenanceAttestation": "not-performed",
        },
        "publication": {"authorized": False, "performed": False},
    }
    output = (root / args.output).resolve()
    try:
        output.relative_to(root)
    except ValueError as error:
        raise SystemExit("--output escapes --root") from error
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"matrix_evidence={output} target={args.target} status={status}")


if __name__ == "__main__":
    main()
