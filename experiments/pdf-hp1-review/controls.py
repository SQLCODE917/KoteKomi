"""Provision and use the pinned public PDF cache in keyless controls."""

import json
import os
import shutil
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

from binding import BASE, PDF_SHA, BindingError, source_witness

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
                raise ControlFailure("asset_revision")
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
            raise ControlFailure("asset_incomplete")


STAGES = ("assets", "partial", "complete", "capture", "nist")
CODES = frozenset(
    {
        "asset_revision",
        "asset_incomplete",
        "fixture_digest",
        "partial_diagnostic",
        "partial_cache_observation",
        "complete_ingest",
        "capture_status",
        "capture_identity",
        "nist_table",
        "source_identity",
        "archive_pdf_digest",
        "representation_count",
        "representation_identity",
        "paragraph_identity",
        "text_view_identity",
        "paragraph_bytes",
        *(f"{stage}_runtime" for stage in STAGES),
        "not_run",
    }
)


class ControlFailure(ValueError):
    """Carry one closed diagnostic code without propagating subprocess output."""


def failure_code(error, stage):
    if isinstance(error, (ControlFailure, BindingError)) and str(error) in CODES:
        return str(error)
    return f"{stage}_runtime"


def recorded(root, label, result):
    payload = (json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n").encode()
    (root / f"{label}.json").write_bytes(payload)
    return sha256(payload).hexdigest()


def paired_controls(root, hub, report, active):
    active[0] = "partial"
    pdf = Path(RELEASE)
    if sha256(pdf.read_bytes()).hexdigest() != PDF_SHA:
        raise ControlFailure("fixture_digest")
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
        raise ControlFailure("partial_diagnostic")
    for (model, ref, pin, count), omitted in zip(PINS, OMIT, strict=True):
        if f"{model}@{ref}={pin} cached_files={count - len(omitted)}" not in diagnostic:
            raise ControlFailure("partial_cache_observation")
    report["partial"] = {
        "status": "passed",
        "sha256": recorded(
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
        ),
    }

    active[0] = "complete"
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
        raise ControlFailure("complete_ingest")
    report["complete"] = {
        "status": "passed",
        "sha256": recorded(
            root,
            "complete-control",
            {
                "cache_files": [6, 8],
                "matched_fixture_exit_code": complete.returncode,
                "pdf_sha256": PDF_SHA,
                "tested_sha": BASE,
            },
        ),
    }
    shutil.rmtree(first)
    active[0] = "capture"
    config = root / "capture" / "run.toml"
    command = (".venv/bin/kotekomi", "--config", str(config))
    subprocess.run((*command, "init"), capture_output=True, check=True)
    result = subprocess.run(
        (*command, "source", "add-file", RELEASE, "--source-url", command_url, "--format", "json"),
        capture_output=True,
        check=True,
    )
    captured = json.loads(result.stdout)
    if captured["status"] != "created":
        raise ControlFailure("capture_status")
    from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction

    capture = root / "capture"
    with sqlite_ledger_transaction(capture / "ledger.db", create=False) as ledger:
        witness, _ = source_witness(ledger, LocalArchiveStore(capture / "archive"))
    if {key: captured.get(key) for key in ("source_id", "document_id", "representation_id")} != {
        key: witness[key] for key in ("source_id", "document_id", "representation_id")
    }:
        raise ControlFailure("capture_identity")
    report["capture"] = {
        "status": "passed",
        "sha256": recorded(root, "capture-control", witness),
    }


def controls(root, hub):
    report = {stage: {"status": "not_run", "code": "not_run"} for stage in STAGES}
    active = ["assets"]
    try:
        snapshots(hub)
        report["assets"] = {"status": "passed"}
        paired_controls(root, hub, report, active)
    except Exception as error:
        report[active[0]] = {"status": "failed", "code": failure_code(error, active[0])}
    if report["assets"]["status"] == "passed":
        try:
            table = subprocess.run(
                (sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", TABLE),
                capture_output=True,
                text=True,
                check=False,
            )
            if table.returncode:
                raise ControlFailure("nist_table")
            report["nist"] = {"status": "passed"}
        except Exception as error:
            report["nist"] = {"status": "failed", "code": failure_code(error, "nist")}
    encoded = json.dumps(report, sort_keys=True) + "\n"
    (root / "pdf-controls.json").write_text(encoded, encoding="utf-8")
    sys.stdout.write(encoded)
    return int(any(item["status"] != "passed" for item in report.values()))


if __name__ == "__main__":
    if "OPENAI_API_KEY" in os.environ:
        raise SystemExit("Unexpected credential in keyless control.")
    try:
        hub = Path(os.environ["HF_HUB_CACHE"])
        if sys.argv[1] == "provision":
            snapshots(hub, provision=True)
        else:
            raise SystemExit(controls(Path(sys.argv[1]), hub))
    except Exception as error:
        raise SystemExit(failure_code(error, "assets")) from None
