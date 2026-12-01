#!/usr/bin/env python3
"""Build or verify the six-target Station release-candidate evidence bundle."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

TARGETS = (
    "linux-amd64",
    "linux-arm64",
    "macos-amd64",
    "macos-arm64",
    "windows-amd64",
    "windows-arm64",
)
TARGET_DETAILS = {
    "linux-amd64": ("linux", "amd64"),
    "linux-arm64": ("linux", "arm64"),
    "macos-amd64": ("macos", "amd64"),
    "macos-arm64": ("macos", "arm64"),
    "windows-amd64": ("windows", "amd64"),
    "windows-arm64": ("windows", "arm64"),
}
REQUIRED_CHECKS = {
    "build",
    "configuration-preserved",
    "contracts",
    "install",
    "integrity",
    "remove",
    "rollback",
    "tamper",
    "update",
}
CONTRACTS = {
    "events": "hubicg.station.event/1",
    "answers": "hubicg.station.answers/1",
    "releaseManifest": "hubicg.station.package-manifest/1",
    "packageManifest": "hubicg.station.package/1",
}
SHA1 = re.compile(r"^[0-9a-f]{40}$")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def load_json(path: Path) -> dict[str, object]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid JSON {path}: {error}") from error
    if not isinstance(value, dict):
        raise TypeError(f"JSON document must be an object: {path}")
    return value


def checked_source(root: Path, relative: object, expected: dict[str, object]) -> Path:
    if not isinstance(relative, str):
        raise TypeError("evidence file path must be a string")
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as error:
        raise ValueError(
            f"evidence file escapes its target root: {relative}"
        ) from error
    if candidate.is_symlink() or not candidate.is_file():
        raise ValueError(f"evidence file is missing or not regular: {relative}")
    if candidate.stat().st_size != expected.get("size") or sha256(
        candidate
    ) != expected.get("sha256"):
        raise ValueError(f"evidence file differs from its receipt: {relative}")
    return candidate


def copy_record(source: Path, destination: Path) -> dict[str, object]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    return {
        "path": destination.as_posix(),
        "size": destination.stat().st_size,
        "sha256": sha256(destination),
    }


def discover(input_root: Path) -> dict[str, tuple[Path, dict[str, object]]]:
    records: dict[str, tuple[Path, dict[str, object]]] = {}
    for path in sorted(input_root.rglob("matrix-evidence.json")):
        document = load_json(path)
        target = document.get("target")
        target_id = target.get("id") if isinstance(target, dict) else None
        if target_id not in TARGETS:
            raise ValueError(f"unexpected matrix target in {path}: {target_id}")
        if target_id in records:
            raise ValueError(f"duplicate matrix target: {target_id}")
        records[target_id] = (path, document)
    if tuple(sorted(records)) != TARGETS:
        raise ValueError(
            f"matrix must contain exactly six targets: found={sorted(records)}"
        )
    return records


def build(input_root: Path, output: Path, revision: str, created_at: str) -> None:
    if not SHA1.fullmatch(revision):
        raise ValueError("revision must be a full lower-case Git SHA-1")
    records = discover(input_root)
    if output.exists() and any(output.iterdir()):
        raise ValueError("output directory must be new or empty")
    output.mkdir(parents=True, exist_ok=True)
    targets: list[dict[str, object]] = []
    artifacts: list[dict[str, object]] = []
    for target_id in TARGETS:
        evidence_path, evidence = records[target_id]
        if evidence.get("sourceRevision") != revision:
            raise ValueError(f"target {target_id} was not built from {revision}")
        if evidence.get("classification") != "pipeline-native-unsigned-laboratory":
            raise ValueError(
                f"target {target_id} is prior evidence, not a new pipeline execution"
            )
        if evidence.get("status") != "passed" or evidence.get("contracts") != CONTRACTS:
            raise ValueError(
                f"target {target_id} did not pass with the stable contracts"
            )
        target = evidence.get("target")
        expected_os, expected_arch = TARGET_DETAILS[target_id]
        if target != {"id": target_id, "os": expected_os, "arch": expected_arch}:
            raise ValueError(f"target identity differs for {target_id}")
        checks = evidence.get("checks")
        if (
            not isinstance(checks, dict)
            or set(checks) != REQUIRED_CHECKS
            or set(checks.values()) != {"passed"}
        ):
            raise ValueError(
                f"target {target_id} does not have the exact passing lifecycle gate"
            )
        expected_signing = {
            "packageSignature": "unsigned-development"
            if expected_os in {"macos", "windows"}
            else "not-performed",
            "authenticode": "not-performed"
            if expected_os == "windows"
            else "not-applicable",
            "notarization": "not-performed"
            if expected_os == "macos"
            else "not-applicable",
            "provenanceAttestation": "not-performed",
        }
        if evidence.get("signing") != expected_signing:
            raise ValueError(f"target {target_id} has unsupported signing claims")
        publication = evidence.get("publication")
        if publication != {"authorized": False, "performed": False}:
            raise ValueError(f"target {target_id} has an invalid publication boundary")
        root = evidence_path.parent.resolve()
        target_artifacts: list[dict[str, object]] = []
        for record in evidence.get("artifacts", []):
            if not isinstance(record, dict):
                raise TypeError(f"invalid artifact receipt for {target_id}")
            source = checked_source(root, record.get("path"), record)
            source_relative = Path(str(record["path"]))
            relative = Path("artifacts") / target_id / source_relative
            copied = copy_record(source, output / relative)
            copied["path"] = relative.as_posix()
            copied["target"] = target_id
            target_artifacts.append(copied)
            artifacts.append(copied)
        if not target_artifacts:
            raise ValueError(f"target {target_id} has no candidate artifact")
        target_manifests: list[dict[str, object]] = []
        for record in evidence.get("manifests", []):
            if not isinstance(record, dict):
                raise TypeError(f"invalid manifest receipt for {target_id}")
            source = checked_source(root, record.get("path"), record)
            source_relative = Path(str(record["path"]))
            relative = Path("manifests") / target_id / source_relative
            copied = copy_record(source, output / relative)
            copied["path"] = relative.as_posix()
            target_manifests.append(copied)
        if not target_manifests:
            raise ValueError(f"target {target_id} has no release manifest")
        evidence_relative = Path("evidence") / target_id / "matrix-evidence.json"
        evidence_copy = copy_record(evidence_path, output / evidence_relative)
        evidence_copy["path"] = evidence_relative.as_posix()
        for record in evidence.get("logs", []):
            if not isinstance(record, dict):
                raise TypeError(f"invalid log receipt for {target_id}")
            source = checked_source(root, record.get("path"), record)
            destination = output / "evidence" / target_id / Path(str(record["path"]))
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
        targets.append(
            {
                "id": target_id,
                "status": "passed",
                "classification": evidence["classification"],
                "artifacts": target_artifacts,
                "manifests": target_manifests,
                "evidence": evidence_copy,
                "signing": evidence.get("signing"),
            }
        )

    index = {
        "schemaVersion": "1.0",
        "status": "release-candidate-unsigned",
        "source": {"repository": "HUBTECH-DEV/hubicg-community", "revision": revision},
        "createdAt": created_at,
        "contracts": CONTRACTS,
        "matrix": targets,
        "publication": {"authorized": False, "performed": False},
        "authorizationRequiredFor": [
            "signing",
            "notarization",
            "attestation",
            "publication",
            "release",
        ],
    }
    write_json(output / "STATION-RELEASE.json", index)

    packages = []
    relationships = []
    for number, artifact in enumerate(artifacts, start=1):
        artifact_id = f"SPDXRef-Package-{number}"
        adapter_id = f"SPDXRef-Adapter-{artifact['target']}"
        packages.append(
            {
                "SPDXID": artifact_id,
                "name": Path(str(artifact["path"])).name,
                "versionInfo": "candidate",
                "downloadLocation": "NOASSERTION",
                "filesAnalyzed": False,
                "licenseConcluded": "AGPL-3.0-only",
                "licenseDeclared": "AGPL-3.0-only",
                "checksums": [
                    {"algorithm": "SHA256", "checksumValue": artifact["sha256"]}
                ],
                "externalRefs": [],
            }
        )
        relationships.extend(
            (
                {
                    "spdxElementId": "SPDXRef-DOCUMENT",
                    "relationshipType": "DESCRIBES",
                    "relatedSpdxElement": artifact_id,
                },
                {
                    "spdxElementId": artifact_id,
                    "relationshipType": "CONTAINS",
                    "relatedSpdxElement": "SPDXRef-Component-Engine",
                },
                {
                    "spdxElementId": artifact_id,
                    "relationshipType": "CONTAINS",
                    "relatedSpdxElement": adapter_id,
                },
                {
                    "spdxElementId": artifact_id,
                    "relationshipType": "DEPENDS_ON",
                    "relatedSpdxElement": "SPDXRef-Dependency-Python",
                },
            )
        )
    packages.extend(
        [
            {
                "SPDXID": "SPDXRef-Component-Engine",
                "name": "hubicg-station-lifecycle-engine",
                "versionInfo": "1.1.0",
                "downloadLocation": "NOASSERTION",
                "filesAnalyzed": False,
                "licenseConcluded": "AGPL-3.0-only",
                "licenseDeclared": "AGPL-3.0-only",
                "externalRefs": [],
            },
            {
                "SPDXID": "SPDXRef-Dependency-Python",
                "name": "Python runtime",
                "versionInfo": ">=3.11 (not bundled)",
                "downloadLocation": "NOASSERTION",
                "filesAnalyzed": False,
                "licenseConcluded": "NOASSERTION",
                "licenseDeclared": "NOASSERTION",
                "externalRefs": [],
            },
        ]
    )
    for target_id in TARGETS:
        packages.append(
            {
                "SPDXID": f"SPDXRef-Adapter-{target_id}",
                "name": f"hubicg-station-{target_id}-adapter",
                "versionInfo": "candidate",
                "downloadLocation": "NOASSERTION",
                "filesAnalyzed": False,
                "licenseConcluded": "AGPL-3.0-only",
                "licenseDeclared": "AGPL-3.0-only",
                "externalRefs": [],
            }
        )
    sbom = {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": f"hubicg-station-{revision[:12]}",
        "documentNamespace": f"https://github.com/HUBTECH-DEV/hubicg-community/sbom/station/{revision}",
        "creationInfo": {
            "created": created_at,
            "creators": [
                "Organization: HUBTECH CONSULTORIA E DESENVOLVIMENTO LTDA",
                "Tool: build_station_release.py",
            ],
        },
        "packages": packages,
        "relationships": relationships,
    }
    write_json(output / "SBOM.spdx.json", sbom)

    statement = {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [
            {"name": artifact["path"], "digest": {"sha256": artifact["sha256"]}}
            for artifact in artifacts
        ],
        "predicateType": "https://slsa.dev/provenance/v1",
        "predicate": {
            "buildDefinition": {
                "buildType": f"https://github.com/HUBTECH-DEV/hubicg-community/blob/{revision}/.github/workflows/station-release-candidate.yml",
                "externalParameters": {"targets": list(TARGETS), "publication": False},
                "internalParameters": {"contracts": CONTRACTS},
                "resolvedDependencies": [
                    {
                        "uri": "git+https://github.com/HUBTECH-DEV/hubicg-community",
                        "digest": {"gitCommit": revision},
                    }
                ],
            },
            "runDetails": {
                "builder": {
                    "id": "https://github.com/HUBTECH-DEV/hubicg-community/actions"
                },
                "metadata": {
                    "invocationId": (
                        "https://github.com/HUBTECH-DEV/hubicg-community/actions/runs/"
                        + os.environ["GITHUB_RUN_ID"]
                        if os.environ.get("GITHUB_RUN_ID")
                        else "local-not-recorded"
                    )
                },
            },
        },
        "signing": {"status": "not-performed", "attestation": False},
    }
    write_json(output / "PROVENANCE.intoto.json", statement)

    gate = {
        "schemaVersion": "1.0",
        "status": "passed",
        "sourceRevision": revision,
        "targetsExpected": len(TARGETS),
        "targetsPassed": len(targets),
        "artifacts": len(artifacts),
        "evidenceClass": "pipeline-native-unsigned-laboratory",
        "signing": "not-performed",
        "publication": "not-authorized-not-performed",
    }
    write_json(output / "GATE-REPORT.json", gate)
    checksum_files = sorted(
        path
        for path in output.rglob("*")
        if path.is_file() and path.name != "SHA256SUMS"
    )
    (output / "SHA256SUMS").write_text(
        "".join(
            f"{sha256(path)}  {path.relative_to(output).as_posix()}\n"
            for path in checksum_files
        ),
        encoding="utf-8",
    )
    verify(output)


def verify(root: Path) -> None:
    index = load_json(root / "STATION-RELEASE.json")
    gate = load_json(root / "GATE-REPORT.json")
    sbom = load_json(root / "SBOM.spdx.json")
    provenance = load_json(root / "PROVENANCE.intoto.json")
    matrix = index.get("matrix")
    if (
        not isinstance(matrix, list)
        or tuple(sorted(item.get("id") for item in matrix if isinstance(item, dict)))
        != TARGETS
    ):
        raise ValueError("release index does not contain the exact six-target matrix")
    artifacts: dict[str, str] = {}
    for target in matrix:
        if not isinstance(target, dict) or target.get("status") != "passed":
            raise ValueError("release matrix contains a non-passing target")
        for record in target.get("artifacts", []):
            path = root / str(record.get("path"))
            if (
                path.is_symlink()
                or not path.is_file()
                or path.stat().st_size != record.get("size")
                or sha256(path) != record.get("sha256")
            ):
                raise ValueError(f"release artifact differs from index: {path}")
            artifacts[str(record["path"])] = str(record["sha256"])
        for kind in ("manifests",):
            for record in target.get(kind, []):
                path = root / str(record.get("path"))
                if (
                    path.is_symlink()
                    or not path.is_file()
                    or path.stat().st_size != record.get("size")
                    or sha256(path) != record.get("sha256")
                ):
                    raise ValueError(f"release {kind[:-1]} differs from index: {path}")
        evidence = target.get("evidence")
        if not isinstance(evidence, dict):
            raise TypeError("release target has no evidence receipt")
        evidence_path = root / str(evidence.get("path"))
        if (
            evidence_path.is_symlink()
            or not evidence_path.is_file()
            or evidence_path.stat().st_size != evidence.get("size")
            or sha256(evidence_path) != evidence.get("sha256")
        ):
            raise ValueError(f"release evidence differs from index: {evidence_path}")
    if (
        gate.get("status") != "passed"
        or gate.get("targetsPassed") != 6
        or gate.get("evidenceClass") != "pipeline-native-unsigned-laboratory"
    ):
        raise ValueError("gate report is not a passing new-pipeline result")
    sbom_hashes = {
        item["checksums"][0]["checksumValue"]
        for item in sbom.get("packages", [])
        if isinstance(item, dict) and item.get("checksums")
    }
    if sbom_hashes != set(artifacts.values()):
        raise ValueError("SBOM subjects differ from candidate artifacts")
    subjects = provenance.get("subject")
    provenance_subjects = (
        {
            str(item.get("name")): str(item.get("digest", {}).get("sha256"))
            for item in subjects
            if isinstance(item, dict)
        }
        if isinstance(subjects, list)
        else {}
    )
    if provenance_subjects != artifacts or provenance.get("signing") != {
        "status": "not-performed",
        "attestation": False,
    }:
        raise ValueError("unsigned provenance subjects or signing boundary differ")
    expected = "".join(
        f"{sha256(path)}  {path.relative_to(root).as_posix()}\n"
        for path in sorted(
            path
            for path in root.rglob("*")
            if path.is_file() and path.name != "SHA256SUMS"
        )
    )
    checksum_path = root / "SHA256SUMS"
    if (
        not checksum_path.is_file()
        or checksum_path.read_text(encoding="utf-8") != expected
    ):
        raise ValueError("SHA256SUMS is missing or stale")
    print(
        f"station_release=valid targets=6 artifacts={len(artifacts)} signing=not-performed"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    builder = commands.add_parser("build")
    builder.add_argument("--input", type=Path, required=True)
    builder.add_argument("--output", type=Path, required=True)
    builder.add_argument("--revision", required=True)
    builder.add_argument(
        "--created-at",
        default=datetime.now(UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
    )
    verifier = commands.add_parser("verify")
    verifier.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "build":
            build(
                args.input.resolve(),
                args.output.resolve(),
                args.revision,
                args.created_at,
            )
        else:
            verify(args.directory.resolve())
    except (TypeError, ValueError) as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    main()
