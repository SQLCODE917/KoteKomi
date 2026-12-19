"""Provision and use the pinned public PDF cache in keyless controls."""

import json
import os
import shutil
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

BASE = "82b8d63c0dc30e975ba42a09149285dfdce8b301"

PINS = (
    ("docling-layout-heron", "main", "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8", 6),
    ("docling-models", "v2.3.0", "fc0f2d45e2218ea24bce5045f58a389aed16dc23", 8),
)
OMIT = (
    (".gitattributes", "README.md", "docling_heron_400.png"),
    (
        ".gitattributes",
        ".gitignore",
        "README.md",
        "config.json",
        "model_artifacts/tableformer/fast/tableformer_fast.safetensors",
        "model_artifacts/tableformer/fast/tm_config.json",
    ),
)
RELEASE = (
    "packages/adapters/tests/fixtures/pdf/2025-community-health-improvement-plan-press-release.pdf"
)
TABLE = (
    "packages/adapters/tests/test_docling_pdf_tables.py::"
    "test_nist_table_continuation_is_one_logical_table_with_three_page_fragments"
)


def snapshots(hub, *, provision=False):
    from huggingface_hub import HfApi, get_cached_repo_tree, snapshot_download

    for model, ref, pin, files in PINS:
        repo = f"docling-project/{model}"
        if provision:
            if HfApi(token=False).model_info(repo, revision=ref).sha != pin:
                raise ValueError("A public ref changed from the reviewed revision.")
            snapshot_download(repo, revision=ref, cache_dir=hub, token=False)
        tree = get_cached_repo_tree(repo, revision=pin, cache_dir=hub)
        path = Path(
            snapshot_download(repo, revision=ref, cache_dir=hub, local_files_only=True, token=False)
        )
        if (
            path.name != pin
            or len(tree) != files
            or any(
                not (path / entry.path).is_file()
                or (path / entry.path).stat().st_size != entry.size
                for entry in tree
            )
        ):
            raise ValueError("A pinned public snapshot is incomplete.")


PDF_SHA = "510e8700c0afde7206599f9d0ebd8374b1034204f02e36066aec57d8054b43b7"
IDS = {
    "source_id": "src_ff36633b67d9dada43df8b2a",
    "document_id": "doc_533df93ba3fd3c5053cb7ce7",
    "representation_id": "rep_99a452fa6cbc0e8cb774bd8e",
}


def recorded(root, label, result):
    payload = (json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n").encode()
    (root / f"{label}.json").write_bytes(payload)
    return sha256(payload).hexdigest()


def controls(root, hub):
    snapshots(hub)
    pdf = Path(RELEASE)
    if sha256(pdf.read_bytes()).hexdigest() != PDF_SHA:
        raise ValueError("Unexpected public fixture.")
    partial = root / "partial-hub"
    shutil.copytree(hub, partial, copy_function=os.link, symlinks=True)
    for (model, _ref, pin, _count), omitted in zip(PINS, OMIT, strict=True):
        folder = partial / f"models--docling-project--{model}" / "snapshots" / pin
        for name in omitted:
            (folder / name).unlink()
    command_url = "https://example.test/public-release"
    for role in ("pair", "capture"):
        scratch = root / role
        scratch.mkdir()
        (scratch / "run.toml").write_text(
            'ledger_path = "ledger.db"\narchive_path = "archive"\nruntime_profile = "fixture"\n'
            '[processing]\nrepresentation_policy_version = "deposited-source-v1"\n',
            encoding="utf-8",
        )

    first = root / "pair"
    command = (".venv/bin/kotekomi", "--config", str(first / "run.toml"))
    result = subprocess.run(
        (*command, "ingest", RELEASE, "--url", command_url),
        env={**os.environ, "HF_HUB_CACHE": str(partial)},
        capture_output=True,
        text=True,
        check=False,
    )
    diagnostic = next(
        (
            line
            for line in result.stderr.splitlines()
            if line.startswith("PDF parser classification: ")
        ),
        "",
    )
    absent = not any((first / "archive" / "extraction" / "paragraph-receipts").rglob("*.json"))
    if (
        result.returncode != 1
        or not absent
        or f"code=pdf_parser_failure failure_type=IncompleteSnapshotError retryable=true sha={BASE}"
        not in diagnostic
    ):
        raise ValueError("Partial-cache refusal differs.")
    for (model, ref, pin, count), omitted in zip(PINS, OMIT, strict=True):
        if f"{model}@{ref}={pin} cached_files={count - len(omitted)}" not in diagnostic:
            raise ValueError("Partial-cache observations differ.")
    report = {
        "partial_sha256": recorded(
            root,
            "partial-control",
            {
                "code": "pdf_parser_failure",
                "class": "IncompleteSnapshotError",
                "retryable": True,
                "paragraph_receipt": False,
                "cache_files": [3, 2],
                "pdf_sha256": PDF_SHA,
                "tested_sha": BASE,
                "exit_code": result.returncode,
            },
        )
    }

    # Same installed entry point, argument vector and fresh state. Only the
    # cache's completeness changes between the two fixture-profile controls.
    shutil.rmtree(first / "archive")
    for name in ("ledger.db", "ledger.db-wal", "ledger.db-shm"):
        (first / name).unlink(missing_ok=True)
    complete = subprocess.run(
        (*command, "ingest", RELEASE, "--url", command_url),
        capture_output=True,
        check=False,
    )
    if complete.returncode:
        raise ValueError("Matched complete-cache fixture command failed.")
    shutil.rmtree(first)
    config = root / "capture" / "run.toml"
    command = (".venv/bin/kotekomi", "--config", str(config))
    subprocess.run((*command, "init"), capture_output=True, check=True)
    result = subprocess.run(
        (*command, "source", "add-file", RELEASE, "--source-url", command_url, "--format", "json"),
        capture_output=True,
        check=True,
    )
    captured = json.loads(result.stdout)
    if captured["status"] != "created" or {key: captured.get(key) for key in IDS} != IDS:
        raise ValueError("Fresh complete-cache capture disagrees with the reviewed source.")
    report["complete_sha256"] = recorded(
        root,
        "complete-control",
        {
            **IDS,
            "cache_files": [6, 8],
            "exit_code": result.returncode,
            "pdf_sha256": PDF_SHA,
            "tested_sha": BASE,
            "status": "representation_created",
            "matched_fixture_exit_code": complete.returncode,
        },
    )
    table = subprocess.run(
        (sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", TABLE),
        capture_output=True,
        text=True,
        check=False,
    )
    if table.returncode:
        raise ValueError("Complete-cache NIST table check failed.")
    report["nist_table"] = "passed"
    (root / "pdf-controls.json").write_text(json.dumps(report) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if "OPENAI_API_KEY" in os.environ:
        raise SystemExit("Unexpected credential in keyless control.")
    try:
        hub = Path(os.environ["HF_HUB_CACHE"])
        if sys.argv[1] == "provision":
            snapshots(hub, provision=True)
        else:
            controls(Path(sys.argv[1]), hub)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        safe = type(error).__name__
        if safe not in {
            "IncompleteSnapshotError",
            "ValueError",
            "FileNotFoundError",
            "CalledProcessError",
        }:
            safe = "setup_error"
        raise SystemExit(f"Keyless PDF preflight failed ({safe}).") from None
