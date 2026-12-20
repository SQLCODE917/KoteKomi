"""Exercise the CI command boundary without downloading Docling weights."""

import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from typing import Literal

import pytest

SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "ci_docling_assets.py"


@pytest.mark.parametrize("fault", (None, "missing", "corrupt", "extra", "alias"))
def test_ci_pdf_command_requires_the_exact_snapshot(
    tmp_path: Path, fault: Literal["missing", "corrupt", "extra", "alias"] | None
) -> None:
    script = tmp_path / SCRIPT.name
    script.write_bytes(SCRIPT.read_bytes())
    home = tmp_path / "models"
    repo = "docling-project/test-model"
    revision = "a" * 40
    model = home / "hub" / "models--docling-project--test-model"
    snapshot = model / "snapshots" / revision
    snapshot.mkdir(parents=True)
    alias = model / "refs" / "main"
    alias.parent.mkdir()
    alias.write_text(revision, encoding="ascii")
    weights = snapshot / "model.safetensors"
    weights.write_bytes(b"weights")
    script.with_name("ci_docling_snapshots.json").write_text(
        json.dumps(
            [
                {
                    "repo": repo,
                    "alias": "main",
                    "revision": revision,
                    "files": {weights.name: sha256(b"weights").hexdigest()},
                }
            ]
        ),
        encoding="utf-8",
    )

    match fault:
        case "missing":
            weights.unlink()
        case "corrupt":
            weights.write_bytes(b"corrupt")
        case "extra":
            (snapshot / "unverified.bin").touch()
        case "alias":
            alias.write_text("b" * 40, encoding="ascii")
        case None:
            pass

    sentinel = tmp_path / "parser-invoked"
    completed = subprocess.run(
        [
            sys.executable,
            str(script),
            str(home),
            "run",
            sys.executable,
            "-c",
            "import os, sys; from pathlib import Path;"
            "assert os.environ['HF_HUB_OFFLINE'] == '1';"
            "assert os.environ['HF_HUB_CACHE'] == sys.argv[2];"
            "Path(sys.argv[1]).touch();"
            "print('PDF parser classification: failure_type=ValueError', file=sys.stderr);"
            "raise SystemExit(7)",
            str(sentinel),
            str(home / "hub"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    if fault is None:
        assert sentinel.exists()
        assert completed.returncode == 7
        assert completed.stderr == "PDF parser classification: failure_type=ValueError\n"
    else:
        assert not sentinel.exists()
        assert completed.returncode == 1
        diagnosis = {
            "missing": "snapshot file inventory differs",
            "corrupt": "SHA-256 mismatch",
            "extra": "snapshot file inventory differs",
            "alias": "missing or incorrect offline revision alias",
        }
        assert diagnosis[fault] in completed.stderr
