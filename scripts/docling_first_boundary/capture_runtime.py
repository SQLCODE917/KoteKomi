"""Snapshot the offline profile, verify public fixture bytes, and list pytest nodes."""

import hashlib
import importlib.metadata as metadata
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

from fixtures import PUBLIC


def sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main() -> None:
    import docling_parse.pdf_parsers as native

    out = Path(sys.argv[1])
    rows = []
    sources = {}
    for name, (filename, expected, node) in PUBLIC.items():
        actual = sha(Path(filename))
        if actual != expected:
            raise SystemExit(f"Public {name} fixture SHA-256 did not match the allowlist")
        sources[name] = {"sha256": actual, "file": filename}
        rows.append(f"{name}\t{node}\n")
    (out / "nodes.tsv").write_text("".join(rows), encoding="utf-8")
    native_path = Path(native.__file__)
    names = ("docling", "docling-parse", "docling-core", "docling-ibm-models", "torch", "numpy",
             "opencv-python", "pypdfium2", "rapidocr", "onnxruntime", "transformers")
    packages = {name: {"version": metadata.version(name), "wheel": metadata.distribution(name).read_text("WHEEL")}
                for name in names}
    identity = {
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "python": platform.python_version(), "platform": platform.platform(), "libc": platform.libc_ver(),
        "packages": packages, "source": sources, "native_decoder_sha256": sha(native_path),
        "docling_manifest_sha256": sha(Path("scripts/ci_docling_snapshots.json")),
        "qpdf": os.environ.get("KOTEKOMI_QPDF_EXECUTABLE"),
        "cpu": subprocess.check_output(["lscpu", "--json"], text=True),
        "system_tools": subprocess.run(
            ["dpkg-query", "-W", "qpdf", "poppler-utils", "libc6"], check=True,
            capture_output=True, text=True,
        ).stdout,
    }
    (out / "profile.json").write_text(json.dumps(identity, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
