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


@pytest.mark.parametrize(
    ("mode", "diagnostic"),
    [
        ("connection", "LocalEntryNotFoundError <- ConnectError"),
        (
            "metadata_http",
            "LocalEntryNotFoundError <- HfHubHTTPError <- HTTPStatusError [HTTP 403]",
        ),
        ("corrupt_bytes", "SHA-256 mismatch for model.bin"),
        ("verified", None),
    ],
)
def test_ci_provision_preserves_safe_download_cause(
    tmp_path: Path, mode: str, diagnostic: str | None
) -> None:
    script = tmp_path / SCRIPT.name
    script.write_bytes(SCRIPT.read_bytes())
    revision = "a" * 40
    repo = "docling-project/test-model"
    manifest = [
        {
            "repo": repo,
            "alias": "main",
            "revision": revision,
            "files": {"model.bin": sha256(b"weights").hexdigest()},
        }
    ]
    script.with_name("ci_docling_snapshots.json").write_text(json.dumps(manifest), encoding="utf-8")
    home = tmp_path / "models"
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
import runpy
import sys

import httpx

os.environ.pop("HF_HUB_OFFLINE", None)
from huggingface_hub import set_client_factory

script, home, mode, repo, revision = sys.argv[1:]


def hub(request):
    if request.url.path == f"/api/models/{repo}/revision/{revision}":
        if mode == "connection":
            raise httpx.ConnectError("private-transport-message", request=request)
        if mode == "metadata_http":
            return httpx.Response(403, text="private-transport-message")
        return httpx.Response(
            200, json={"id": repo, "sha": revision, "siblings": [{"rfilename": "model.bin"}]}
        )
    if request.url.path == f"/api/models/{repo}/tree/{revision}":
        return httpx.Response(
            200, json=[{"type": "file", "path": "model.bin", "oid": "b" * 40, "size": 7}]
        )
    assert request.url.path == f"/{repo}/resolve/{revision}/model.bin", request.url.path
    headers = {"x-repo-commit": revision, "etag": "pinned-content", "content-length": "7"}
    if request.method == "HEAD":
        return httpx.Response(200, headers=headers)
    assert request.method == "GET"
    payload = b"invalid" if mode == "corrupt_bytes" else b"weights"
    return httpx.Response(200, headers=headers, content=payload)


set_client_factory(lambda: httpx.Client(transport=httpx.MockTransport(hub)))
sys.argv = [script, home, "provision"]
runpy.run_path(script, run_name="__main__")
""",
            str(script),
            str(home),
            mode,
            repo,
            revision,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if diagnostic is None:
        assert completed.returncode == 0, completed.stderr
        assert "Docling snapshots verified" in completed.stdout
        assert (home / "hub/models--docling-project--test-model/refs/main").read_text() == revision
    else:
        assert completed.returncode == 1
        assert diagnostic in completed.stderr
        assert "private-transport-message" not in completed.stderr
        assert "https://" not in completed.stderr
        assert completed.stdout == ""
        assert not home.exists()
    assert not list(tmp_path.glob(".docling-*"))
