"""Uncredentialed preflight and allowlisted export of a disposable baseline."""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from xml.etree import ElementTree

from guard import BASE, USD, reservation_limit, verify_baseline

if TYPE_CHECKING:
    from kotekomi_application.ingestion_inspection import ParagraphInput

MODEL = "gpt-5.4-mini-2026-03-17"
PDF_DIGEST = "510e8700c0afde7206599f9d0ebd8374b1034204f02e36066aec57d8054b43b7"
NIST_DIGEST = "f3dcad66dcba49e3cd17215abe5fa1e350303073ae8480506d9aba95a51ca5cd"
SPEAKER = "Jamie Gade"
STATEMENT = (
    "Many of the goals and strategies in the plan build upon the incredible work "
    "already underway in these priority areas."
)
STEM = "build upon"
HOLDS = frozenset(
    {
        "assertion_inputs_unavailable",
        "inventory_unavailable",
        "selection_gap",
        "unsupported_object_complement",
        "unsupported_predicate_complement",
    }
)


@dataclass(frozen=True)
class Witness:
    start: int
    end: int
    exact_text: str


@dataclass(frozen=True)
class Target:
    paragraph_node_id: str
    text_view_id: str
    statement: Witness
    speaker: Witness
    event_id: str | None
    speaker_confirmed_by_packet: bool
    state: Literal["event_missing", "held", "composed"]
    review_state: Literal["unreviewed"]
    hold: str | None


@dataclass(frozen=True)
class IngestionEvidence:
    ingestion_run_id: str
    started_at: str
    completed_at: str
    required: int
    complete: int
    gaps: int
    stage_slots: int
    assertion_proposals: int
    accepted_assertions: int
    target: Target | None


def witness(text: str, expected: str, base: int, *, anchor: str = "") -> Witness | None:
    needle = anchor + expected
    if text.count(needle) != 1:
        return None
    start = text.index(needle) + len(anchor)
    return Witness(base + start, base + start + len(expected), expected)


def select_target(
    paragraphs: tuple[ParagraphInput, ...],
) -> tuple[ParagraphInput, Witness, Witness] | None:
    targets = []
    for paragraph in paragraphs:
        speaker = witness(paragraph.text, SPEAKER, paragraph.node_start_char, anchor="said ")
        statement = witness(paragraph.text, STATEMENT, paragraph.node_start_char)
        if speaker and statement and speaker.end < statement.start:
            targets.append((paragraph, statement, speaker))
    if len(targets) > 1:
        raise ValueError("The public quoted passage is ambiguous.")
    return targets[0] if targets else None


def describe_target(
    ledger: Path,
    archive: Path,
    run_id: str,
    selected: tuple[ParagraphInput, Witness, Witness] | None,
) -> Target | None:
    from kotekomi_adapters.composition_outcome_store import CompositionOutcomeStore
    from kotekomi_application.ingestion_event_inputs import ingestion_event_inputs
    from kotekomi_pipelines.event_review_workflow import build_event_review_packet

    if selected is None:
        return None
    paragraph, statement, speaker = selected
    if paragraph.bundle is None:
        raise ValueError("Target source bundle is missing.")
    head = statement.start - paragraph.node_start_char + STATEMENT.index(STEM)
    events = ingestion_event_inputs(
        source_text=paragraph.text,
        representation_id=paragraph.representation_id,
        paragraph_node_id=paragraph.paragraph_node_id,
        node_start_char=paragraph.node_start_char,
        stage_outputs=paragraph.stage_outputs,
        bundle=paragraph.bundle,
    )
    matches = [
        event for event in events if event.trigger_head.start == head and event.head_text == "build"
    ]
    if len(matches) > 1:
        raise ValueError("More than one Event matched the target occurrence.")
    event_id = matches[0].event_id if matches else None
    node = next(node for node in paragraph.bundle.nodes if node.id == paragraph.paragraph_node_id)
    state: Literal["event_missing", "held", "composed"] = "event_missing"
    hold = None
    confirmed = False
    if event_id is not None:
        record = CompositionOutcomeStore(ledger.parent / "composition-outcomes").load(event_id)
        if (
            record.event_id != event_id
            or record.source_text_sha256 != sha256(paragraph.text.encode()).hexdigest()
        ):
            raise ValueError("The target outcome is missing or misbound.")
        state = "held" if record.hold_reason else "composed"
        if record.hold_reason is not None:
            hold = record.hold_reason if record.hold_reason in HOLDS else "other_hold"
        packet = build_event_review_packet(
            ledger_path=ledger,
            archive_path=archive,
            ingestion_run_id=run_id,
            event_id=event_id,
        )
        quote = packet.continued_quote
        start = paragraph.node_start_char
        confirmed = (
            packet.text_view_id == node.text_view_id
            and quote is not None
            and Witness(start + quote.speaker.start, start + quote.speaker.end, quote.speaker.text)
            == speaker
            and start + quote.continuation.start
            <= statement.start
            < statement.end
            <= start + quote.continuation.end
        )
    return Target(
        paragraph.paragraph_node_id,
        node.text_view_id,
        statement,
        speaker,
        event_id,
        confirmed,
        state,
        "unreviewed",
        hold,
    )


def summarize(ledger: Path, archive: Path, run_id: str) -> IngestionEvidence:
    from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction
    from kotekomi_application.hybrid_document_orchestration import (
        HYBRID_STAGE_ORDER,
        hybrid_document_coverage_report_from_bytes,
        hybrid_paragraph_receipt_from_bytes,
    )
    from kotekomi_pipelines.replay_reader.transport import load_paragraph_inputs

    paragraphs = load_paragraph_inputs(ledger, archive, ingestion_run_id=run_id)
    coverage_ids = {p.context.coverage_report_id if p.context else None for p in paragraphs}
    if len(coverage_ids) != 1:
        raise ValueError("The selected Run has no single coverage report.")
    (coverage_id,) = coverage_ids
    if coverage_id is None:
        raise ValueError("Coverage identity is missing.")
    store = LocalArchiveStore(archive)
    coverage_bytes = store.read_hybrid_document_coverage_report(coverage_id)
    coverage = hybrid_document_coverage_report_from_bytes(coverage_bytes)
    stage_slots = 0
    for row in coverage.records:
        receipt_bytes = store.read_hybrid_paragraph_receipt(row.receipt_id)
        receipt = hybrid_paragraph_receipt_from_bytes(receipt_bytes)
        if (
            sha256(receipt_bytes).hexdigest() != row.receipt_sha256
            or tuple(stage.stage_id for stage in receipt.stages) != HYBRID_STAGE_ORDER
        ):
            raise ValueError("A receipt changed or its stage accounting disagrees.")
        stage_slots += len(receipt.stages)
    if len(paragraphs) != coverage.required_paragraph_count:
        raise ValueError("Paragraph accounting differs from the selected coverage.")

    with sqlite_ledger_transaction(ledger, create=False) as repo:
        run = repo.get_ingestion_run(run_id)
        change = (
            None
            if run is None or run.ingestion_change_set_id is None
            else repo.get_ingestion_change_set(run.ingestion_change_set_id)
        )
        if (
            run is None or run.completed_at is None or change is None
            or change.coverage_report_digest != sha256(coverage_bytes).hexdigest()
        ):
            raise ValueError("Coverage differs from the committed ChangeSet.")
        proposals = sum(
            item.proposed_json.get("record_type") == "Assertion"
            for item in repo.list_proposed_changes()
        )
        accepted = len(repo.list_assertions())
        if repo.list_event_construction_reviews() or proposals or accepted:
            raise ValueError("The baseline unexpectedly wrote a review or Assertion.")
    return IngestionEvidence(
        run_id,
        run.started_at.isoformat(),
        run.completed_at.isoformat(),
        coverage.required_paragraph_count,
        coverage.complete_paragraph_count,
        coverage.gap_paragraph_count,
        stage_slots,
        proposals,
        accepted,
        describe_target(ledger, archive, run_id, select_target(paragraphs)),
    )


DOCLING_PINS = (
    ("docling-layout-heron", "main", "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8", 6),
    ("docling-models", "v2.3.0", "fc0f2d45e2218ea24bce5045f58a389aed16dc23", 8),
)
PDF_TESTS = frozenset({
    "test_user_ingest_real_pdf_cli_smoke_saves_complete_checkpoint",
    "test_nist_table_continuation_is_one_logical_table_with_three_page_fragments",
})
SAFE_FAILURE_CLASSES = frozenset({
    "AssertionError", "CachedRepoTreeNotFoundError", "FileNotFoundError",
    "HfHubHTTPError", "IncompleteSnapshotError", "LocalEntryNotFoundError",
    "PdfProcessingError", "RevisionNotFoundError", "ValueError",
})


def preflight_summary(stage: str, status: str, failure: str | None = None) -> None:
    line = f"{stage}: {status}" + (f" ({failure})" if failure else "")
    print(line)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as file:
            file.write(line + "\n")


def docling_snapshots(*, provision: bool) -> None:
    from huggingface_hub import HfApi, get_cached_repo_tree, snapshot_download

    hub = Path(os.environ["HF_HOME"]) / "hub"
    for model, tag, pin, count in DOCLING_PINS:
        repo = f"docling-project/{model}"
        if provision:
            if HfApi(token=False).model_info(repo, revision=tag).sha != pin:
                raise ValueError("Public Docling ref differs from its reviewed pin.")
            # The Hub writes both the ref and the full tree into this cache.
            snapshot_download(repo, revision=tag, cache_dir=hub, token=False)
        tree = get_cached_repo_tree(repo, revision=pin, cache_dir=hub)
        snapshot = Path(snapshot_download(
            repo, revision=tag, cache_dir=hub, local_files_only=True, token=False
        ))
        if snapshot.name != pin or len(tree) != count or any(
            not (snapshot / file.path).is_file() or
            (snapshot / file.path).stat().st_size != file.size for file in tree
        ):
            raise ValueError("Pinned Docling snapshot content is incomplete.")


def report_pytest(junit: Path, status: int) -> bool:
    cases = list(ElementTree.parse(junit).getroot().iter("testcase")) if junit.is_file() else []
    results = [
        node for case in cases for node in case
        if node.tag in {"failure", "error", "skipped"}
    ]
    names = [case.get("name") for case in cases]
    if status == 0 and not results and all(names.count(name) == 1 for name in PDF_TESTS):
        preflight_summary("Offline public PDF and NIST table", "passed")
        return True
    classes = {
        candidate for node in results for candidate in SAFE_FAILURE_CLASSES
        if re.search(rf"\b{candidate}\b", node.get("message", ""))
    }
    preflight_summary(
        "Offline public PDF and NIST table", "failed",
        ", ".join(sorted(classes)) or "UnclassifiedTestFailure",
    )
    return False


def preflight() -> None:
    root = Path.cwd()
    from kotekomi_adapters import GlinerModelResourceAdapter, StanzaEnglishModelResourceAdapter
    from kotekomi_adapters.openai_model_runtime import OPENAI_MODEL

    fixtures = root / "packages/adapters/tests/fixtures/pdf"
    for name, digest in (
        ("2025-community-health-improvement-plan-press-release.pdf", PDF_DIGEST),
        ("tables/nist-srm-2259-certificate.pdf", NIST_DIGEST),
    ):
        if sha256((fixtures / name).read_bytes()).hexdigest() != digest:
            raise ValueError("Public input differs from the reviewed selection.")
    if OPENAI_MODEL != MODEL:
        raise ValueError("Model differs from the reviewed selection.")
    docling_snapshots(provision=False)
    models = Path(os.environ["RELEASE_MODELS"]).resolve()
    if not all(
        adapter.inspect(models).ready
        for adapter in (GlinerModelResourceAdapter(), StanzaEnglishModelResourceAdapter())
    ):
        raise ValueError("Pinned GLiNER or Stanza resources are unavailable.")
    verify_baseline(root)


MEASUREMENT_STATES = frozenset(
    {
        "complete",
        "setup_failed",
        "evaluation_failed",
        "provider_failed",
        "budget_stopped",
    }
)
USAGE_FIELDS = ("completed", "input_tokens", "output_tokens", "in_flight_units")
PROVIDER_REASONS = frozenset(
    {
        "rate_or_quota",
        "service_unavailable",
        "request_timeout",
        "connection_failed",
        "provider_response",
    }
)


def export(root: Path, output: Path, step_outcome: str) -> None:
    prior = int(os.environ["PRIOR_BOUND_UNITS"])
    reservation = reservation_limit(prior)
    evidence = None
    tested_sha = None
    status = "measurement_unreported"
    used = 0
    worst = reservation
    usage = None
    provider_reason = None
    try:
        if step_outcome == "skipped":
            status = "setup_failed"
        else:
            receipt = json.loads((root / "measurement.json").read_bytes())
            status = receipt["status"]
            usage = {field: receipt[field] for field in USAGE_FIELDS}
            if status not in MEASUREMENT_STATES or any(
                type(value) is not int or value < 0 for value in usage.values()
            ):
                raise ValueError("Measurement receipt is invalid.")
            reason = receipt.get("provider_reason")
            if (
                status == "provider_failed"
                and isinstance(reason, str)
                and reason in PROVIDER_REASONS
            ):
                provider_reason = reason
            used = usage["input_tokens"] * 75 + usage["output_tokens"] * 450
            worst = max(reservation, used + usage["in_flight_units"])
            if status != "setup_failed":
                tested_sha = BASE
            if status == "complete":
                if (
                    step_outcome != "success"
                    or not usage["completed"]
                    or usage["in_flight_units"]
                    or used > reservation
                    or not re.fullmatch(r"igr_[A-Za-z0-9_-]+", receipt["ingestion_run_id"])
                ):
                    raise ValueError("Measurement receipt disagrees with its completion.")
                status = "evidence_unavailable"
                evidence = summarize(
                    root / "ledger.db", root / "archive", receipt["ingestion_run_id"]
                )
                status = "complete"
                worst = used
    except Exception:
        if status != "evidence_unavailable":
            status = "measurement_unreported"
            usage = None
    document = {
        "schema": 1,
        "baseline_sha": BASE,
        "tested_sha": tested_sha,
        "model": MODEL,
        "pdf_sha256": PDF_DIGEST,
        "mention_prompt": "normal",
        "specialist_controls": {
            "linker": "no_links",
            "coreference": "fixture",
            "nli": "fixture",
            "nominalization": "fixture",
        },
        "status": status,
        "provider_reason": provider_reason,
        "result": None if evidence is None else asdict(evidence),
        "usage": usage,
        "units_per_usd": USD,
        "settled_units": used,
        "worst_case_units": worst,
        "attempt_cap_units": reservation,
        "prior_bound_units": prior,
        "cumulative_probe_bound_units": prior + worst,
    }
    partial = output.with_suffix(".tmp")
    partial.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    partial.replace(output)


if __name__ == "__main__":
    if "OPENAI_API_KEY" in os.environ:
        raise SystemExit("Exporter must be uncredentialed.")
    if sys.argv[1:] in (["--provision-docling"], ["--preflight"]) or (
        len(sys.argv) == 4 and sys.argv[1] == "--report-pytest"
    ):
        stage = {
            "--provision-docling": "Complete pinned Docling snapshots",
            "--preflight": "Pinned checkout and resources",
            "--report-pytest": "Offline public PDF and NIST table",
        }[sys.argv[1]]
        try:
            if sys.argv[1] == "--provision-docling":
                docling_snapshots(provision=True)
            elif sys.argv[1] == "--preflight":
                preflight()
            else:
                raise SystemExit(0 if report_pytest(Path(sys.argv[2]), int(sys.argv[3])) else 1)
        except Exception as error:
            failure = type(error).__name__
            preflight_summary(stage, "failed", failure if failure in SAFE_FAILURE_CLASSES
                              else "UnclassifiedPreflightFailure")
            raise SystemExit(1) from None
        preflight_summary(stage, "passed")
    elif len(sys.argv) == 3:
        export(Path(sys.argv[1]), Path(sys.argv[2]), os.environ["MEASUREMENT_OUTCOME"])
    else:
        raise SystemExit(2)
