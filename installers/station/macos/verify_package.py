#!/usr/bin/env python3
"""Verify a macOS package against its public manifest before native inspection."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from hubicg.station_installer import StationError, validate_release_manifest


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--package", required=True, type=Path)
    parser.add_argument("--allow-unsigned-development", action="store_true")
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--target", default="/")
    parser.add_argument("--receipt-output", type=Path)
    args = parser.parse_args()
    package = args.package.resolve()
    if package.is_symlink() or not package.is_file():
        print("pacote deve ser arquivo regular", file=sys.stderr)
        return 2
    try:
        _, artifact, manifest_hash = validate_release_manifest(args.manifest, package)
    except StationError as error:
        print(str(error), file=sys.stderr)
        return error.code
    if artifact["format"] != "pkg":
        print("manifesto externo deve declarar format=pkg", file=sys.stderr)
        return 2
    actual_size = package.stat().st_size
    actual_hash = sha256(package)
    if actual_size != artifact["size"] or actual_hash != artifact["sha256"]:
        print(
            "integridade do pkg falhou antes da inspecao nativa: "
            f"esperado {artifact['sha256']}/{artifact['size']}, obtido {actual_hash}/{actual_size}",
            file=sys.stderr,
        )
        return 1
    signature = subprocess.run(
        ["/usr/sbin/pkgutil", "--check-signature", str(package)],
        check=False,
        text=True,
        capture_output=True,
    )
    signature_output = (signature.stdout + signature.stderr).strip()
    unsigned = (
        "no signature" in signature_output.casefold() or signature.returncode != 0
    )
    if unsigned and not args.allow_unsigned_development:
        print(
            "pkg sem assinatura autorizada; use apenas modo de desenvolvimento explicito",
            file=sys.stderr,
        )
        return 3
    installed = False
    if args.install:
        result = subprocess.run(
            ["/usr/sbin/installer", "-pkg", str(package), "-target", args.target],
            check=False,
        )
        if result.returncode:
            return result.returncode
        installed = True
    receipt = {
        "schema": "hubicg.station.macos-verification-receipt/1",
        "package": str(package),
        "architecture": artifact["arch"],
        "sha256": actual_hash,
        "size": actual_size,
        "manifestSha256": manifest_hash,
        "hashVerifiedBeforeNativeInspection": True,
        "signature": "unsigned-development" if unsigned else "signed",
        "signatureInspection": signature_output,
        "installationAttempted": args.install,
        "installed": installed,
    }
    if args.receipt_output:
        args.receipt_output.parent.mkdir(parents=True, exist_ok=True)
        args.receipt_output.write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
