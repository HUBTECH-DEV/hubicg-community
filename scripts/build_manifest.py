#!/usr/bin/env python3
"""Build deterministic checksums for release-governance inputs."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATHS = [
    "LICENSE", "LICENSES/AGPL-3.0-only.txt", "LICENSING.md", "NOTICE",
    "THIRD_PARTY_NOTICES.md", "pyproject.toml", "src/hubicg/__init__.py",
    "src/hubicg/cli.py", "src/hubicg/filenames.py", "src/hubicg/role_store.py",
    "src/hubicg/role_schema.py", "src/hubicg/role_selection.py",
    "src/hubicg/change_evidence.py", "src/hubicg/library.py",
    "schemas/role-v1.schema.json", "schemas/role-v2.schema.json",
    "schemas/foundation.schema.json", "scripts/import_role_library.py",
    ".hubicg/filename-policy.json", "scripts/build_sbom.py",
    "scripts/build_checksums.py", "scripts/build_provenance.py",
    "scripts/normalize_sdist.py", "scripts/verify_release.py",
    "scripts/verify_reproducible_build.py",
    "scripts/check_p0_gates.py", "scripts/build_provenance_manifest.py",
    ".hubicg/gates/p0-marks.json", ".hubicg/gates/p0-provenance.json",
    ".hubicg/gates/p0-maintainers.json",
    ".hubicg/roles/git-devops.json", ".hubicg/roles/software-development.json",
    ".hubicg/roles/solution-architecture.json",
    ".hubicg/roles/principal-devops-engineer.json",
    ".hubicg/roles/principal-git-engineer.json", ".github/workflows/ci.yml",
    ".github/workflows/release.yml", ".github/workflows/promotion-gate.yml",
    "Makefile", "src/hubicg/station_interface.py", "src/hubicg/station_ui/index.html",
]

PATHS += sorted(
    path.relative_to(ROOT).as_posix()
    for path in (ROOT / ".hubicg" / "roles").glob("*.json")
    if path.relative_to(ROOT).as_posix() not in PATHS
)
# The packaged official library: its own manifest pins each file, and this one
# pins the library manifest together with every file it lists.
PATHS += sorted(
    path.relative_to(ROOT).as_posix()
    for path in (ROOT / "src" / "hubicg" / "library").rglob("*.json")
)

# Pin the source-distributed station and its single public event contract.
PATHS += sorted(
    path.relative_to(ROOT).as_posix()
    for path in (ROOT / "installers" / "station").rglob("*")
    if path.is_file() and "__pycache__" not in path.parts
)
PATHS += [
    "scripts/build_station_agents.py", ".github/workflows/station-installer.yml",
    "src/hubicg/station_installer.py",
    "docs/architecture/station-installer-engine.md", "docs/schemas/station-event.schema.json",
    "docs/schemas/station-package-manifest-v1.schema.json", "docs/schemas/station-package.schema.json",
    "docs/architecture/station-local-interface.md", "docs/runbooks/station-local-interface-validation.md",
    "docs/station-surface-capability-matrix.md",
    "docs/runbooks/station-openai-capabilities.md",
    ".github/workflows/station-macos.yml", "docs/runbooks/station-ui-macos-validation.md",
    ".github/workflows/station-release-candidate.yml",
    "scripts/build_station_matrix_evidence.py", "scripts/build_station_release.py",
    "scripts/ci/run_station_windows.ps1", "scripts/ci/validate_station_linux.bash",
    "scripts/ci/validate_station_macos.bash", "scripts/ci/validate_station_windows.ps1",
    "tests/test_station_release_pipeline.py",
    "docs/release/station-native-prior-evidence-20261130.json",
    "docs/runbooks/station-release-candidate.md",
]


def content() -> str:
    lines = []
    for relative in PATHS:
        path = ROOT / relative
        lines.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {relative}")
    return "\n".join(lines) + "\n"


parser = argparse.ArgumentParser()
parser.add_argument("--check", action="store_true")
args = parser.parse_args()
manifest = ROOT / "MANIFEST.sha256"
generated = content()
if args.check:
    if not manifest.is_file() or manifest.read_text(encoding="utf-8") != generated:
        raise SystemExit("MANIFEST.sha256 is missing or stale")
    print("manifest=valid")
else:
    manifest.write_text(generated, encoding="utf-8")
    print(f"manifest={manifest}")
