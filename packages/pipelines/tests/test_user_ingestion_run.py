import base64
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tomllib
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, tzinfo
from io import StringIO
from pathlib import Path
from typing import BinaryIO, cast

import pytest
from kotekomi_adapters import (
    DoclingPdfParser,
    LocalArchiveStore,
    SQLiteLedgerInitializer,
    SQLiteLedgerRepository,
    fcoref_expected_resource_identity,
    nli_expected_resource_identity,
    qanom_expected_resource_identity,
    sqlite_ledger_transaction,
    stanza_expected_resource_identity,
)
from kotekomi_application import (
    HYBRID_STAGE_ORDER,
    BundleCommitDisposition,
    HybridEventSemanticsPreview,
    HybridParagraphReceipt,
    HybridParagraphStatus,
    LinguisticAnalysis,
    LinguisticAnalysisInput,
    ModelTaskRequest,
    ModelTaskResponse,
    PdfParseInput,
    PdfParseResult,
    PdfProcessingError,
    UniversalPartOfSpeech,
    canonical_hybrid_paragraph_receipt_bytes,
    hybrid_document_coverage_report_from_bytes,
    hybrid_event_semantics_preview_from_bytes,
    hybrid_paragraph_receipt_from_bytes,
    hybrid_pipeline_policy_manifest_from_bytes,
    ingestion_runs,
    processing,
)
from kotekomi_application.context_planning import load_context_manifest
from kotekomi_application.extraction_stage_trace import (
    ExtractionStageTrace,
    _payload_sha256,  # pyright: ignore[reportPrivateUsage]
    _trace_id,  # pyright: ignore[reportPrivateUsage]
    extraction_stage_trace_from_json,
)
from kotekomi_application.hybrid_mention_interpretation import HybridExtractionPreview
from kotekomi_application.hybrid_proposed_changes import replay_hybrid_proposal_plan
from kotekomi_application.hybrid_standing_facts import (
    StandingFactDisposition,
    StandingFactHoldReason,
    StandingFactPlan,
    _content_id,  # pyright: ignore[reportPrivateUsage]
    canonical_standing_fact_plan_bytes,
    load_standing_fact_plan,
    standing_fact_plan_from_bytes,
)
from kotekomi_application.ingestion_inspection import (
    HybridParagraphStageProgress,
    ParagraphInput,
    ParagraphSnapshot,
)
from kotekomi_application.model_run_timing import UtcModelRunClock
from kotekomi_domain import (
    AnalysisRunState,
    DocumentRepresentationBundle,
    DocumentRevisionRelation,
    DocumentRevisionType,
    ExtractionTask,
    IngestionChangeSet,
    IngestionChangeSetOrigin,
    IngestionFailureCode,
    IngestionRunStatus,
    ModelRun,
    ModelRunStatus,
    PdfPageAccountingBundle,
    ProcessingAttemptStatus,
)
from kotekomi_domain.models import JsonValue
from kotekomi_pipelines.cli import main
from kotekomi_pipelines.hybrid_document_ingestion import (
    _FixtureLinguisticAnalyzer,  # pyright: ignore[reportPrivateUsage]
)
from kotekomi_pipelines.ingestion_workflow import ingest_user_file
from kotekomi_pipelines.model_runtime import FixtureModelTaskRuntime
from kotekomi_pipelines.replay_reader.live import create_inspection_session
from kotekomi_pipelines.replay_reader.transport import load_paragraph_inputs

from packages.pipelines.tests.support.operator_journey_fixtures import (
    PDF_FIXTURE as PDF_FIXTURE_PATH,
)
from packages.pipelines.tests.support.operator_journey_fixtures import (
    write_fixture_ingestion_config,
)

FIXTURE_PATH = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "source_files"
    / "anthropic_model_release_review.md"
)
SOURCE_URL = "https://example.test/articles/anthropic-review"
PDF_SOURCE_URL = "https://example.test/articles/hybrid-replay"


@dataclass(frozen=True)
class SavedPdfCheckpoint:
    root: Path
    result: int
    stdout: str
    stderr: str


def _capture_saved_pdf_checkpoint(root: Path, *, legacy: bool = False) -> SavedPdfCheckpoint:
    config_path = write_fixture_ingestion_config(root)
    stdout = StringIO()
    stderr = StringIO()
    from kotekomi_application.ingestion_runs import (
        IngestionRunClock,
        IngestionRunIdFactory,
        IngestionRunRepository,
        StartIngestionRunInput,
        start_ingestion_run,
    )
    from kotekomi_domain import IngestionRun
    from kotekomi_pipelines import ingestion_workflow

    def old_start(
        input: StartIngestionRunInput,
        repository: IngestionRunRepository,
        id_factory: IngestionRunIdFactory,
        clock: IngestionRunClock,
    ) -> IngestionRun:
        return start_ingestion_run(
            replace(input, document_reconciliation_policy_id=None), repository, id_factory, clock
        )

    with pytest.MonkeyPatch.context() as patch, redirect_stdout(stdout), redirect_stderr(stderr):
        if legacy:
            patch.setattr(ingestion_workflow, "start_ingestion_run", old_start)
        result = main(
            [
                "--config",
                str(config_path),
                "ingest",
                str(PDF_FIXTURE_PATH),
                "--url",
                PDF_SOURCE_URL,
            ]
        )
    if result:
        diagnostics = [
            line
            for line in stderr.getvalue().splitlines()
            if line.startswith("PDF parser classification: ")
        ]
        pytest.fail("\n".join(diagnostics) or "Public PDF capture failed.", pytrace=False)
    return SavedPdfCheckpoint(root, result, stdout.getvalue(), stderr.getvalue())


@pytest.fixture(scope="module")
def saved_pdf_checkpoint(tmp_path_factory: pytest.TempPathFactory) -> SavedPdfCheckpoint:
    return _capture_saved_pdf_checkpoint(tmp_path_factory.mktemp("saved-pdf-checkpoint"))


@pytest.fixture(scope="module")
def legacy_saved_pdf_checkpoint(tmp_path_factory: pytest.TempPathFactory) -> SavedPdfCheckpoint:
    return _capture_saved_pdf_checkpoint(
        tmp_path_factory.mktemp("legacy-saved-pdf-checkpoint"), legacy=True
    )


@pytest.fixture(scope="module")
def saved_pdf_paragraphs(saved_pdf_checkpoint: SavedPdfCheckpoint) -> tuple[ParagraphInput, ...]:
    state = saved_pdf_checkpoint.root / "state"
    return load_paragraph_inputs(state / "kotekomi.db", state / "archive")


def _copy_saved_pdf_checkpoint(saved: SavedPdfCheckpoint, tmp_path: Path) -> Path:
    shutil.copytree(saved.root / "state", tmp_path / "state")
    return write_fixture_ingestion_config(tmp_path)


@pytest.mark.parametrize(
    ("code", "failure_type", "classification"),
    (
        (
            "pdf_parser_failure",
            "IncompleteSnapshotError",
            "code=pdf_parser_failure failure_type=IncompleteSnapshotError",
        ),
        ("pdf_parser_failure", "ValueError", "code=pdf_parser_failure failure_type=ValueError"),
        ("/private/code", "Injected\n/private/body", "code=unrecognized failure_type=unrecognized"),
    ),
)
def test_ingest_reports_the_first_safe_pdf_parser_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    code: str,
    failure_type: str,
    classification: str,
) -> None:
    def fail(_parser: DoclingPdfParser, _input: PdfParseInput) -> None:
        raise PdfProcessingError(
            code=code, failure_type=failure_type, retryable=True, safe_message="/private/message"
        )

    monkeypatch.setattr(DoclingPdfParser, "parse", fail)
    monkeypatch.setenv("RUNNER_OS", "Linux")
    config = write_fixture_ingestion_config(tmp_path)
    assert (
        main(["--config", str(config), "ingest", str(PDF_FIXTURE_PATH), "--url", PDF_SOURCE_URL])
        == 1
    )
    captured = capsys.readouterr()
    diagnostic, summary = captured.err.splitlines()
    assert diagnostic.startswith(f"PDF parser classification: {classification} retryable=true sha=")
    assert " runner_os=Linux " in diagnostic
    assert summary == "The deposited PDF representation failed."
    assert "/private/" not in captured.err
    assert "Extraction:" not in captured.out
    with sqlite_ledger_transaction(tmp_path / "state" / "kotekomi.db", create=False) as repository:
        (run,) = repository.list_ingestion_runs()
    assert run.failure_code is IngestionFailureCode.DOCUMENT_REPRESENTATION_FAILED
    assert run.ingestion_change_set_id is None


@pytest.mark.skipif(os.name != "posix", reason="Requires a native POSIX child process.")
@pytest.mark.parametrize(
    ("capture_failure", "cleanup_failure"),
    [
        (None, False),
        ("parser", False),
        (None, True),
        ("parser", True),
        ("after_capture", False),
        ("after_capture", True),
    ],
)
def test_pdf_ingestion_releases_owned_parser_before_semantic_work(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capture_failure: str | None,
    cleanup_failure: bool,
) -> None:
    from kotekomi_adapters.docling_pdf_parser import (
        _DOCLING_WORKER_CLIENTS,  # pyright: ignore[reportPrivateUsage]
        close_docling_workers,
    )
    from kotekomi_application import (
        AuthoritativePdfCaptureOutcome,
        AuthoritativePdfCaptureRequest,
        commit_authoritative_pdf_capture,
    )
    from kotekomi_application.pdf_ingest import PdfDocumentParser
    from kotekomi_application.processing import ProcessingAttemptIdFactory, ProcessingClock
    from kotekomi_application.source_file_ingest import PdfSourceFileArchive, PdfSourceFileLedger
    from kotekomi_domain import IngestionRun
    from kotekomi_pipelines import ingestion_workflow

    from packages.adapters.tests.test_pdf_production_path import FixturePdfParser

    # Use the actual idle native worker/client, but only a malformed envelope:
    # no PDF conversion, model load or inference is needed for lifetime proof.
    close_docling_workers()
    client = _DOCLING_WORKER_CLIENTS["embedded"]
    child: subprocess.Popen[bytes] | None = None
    semantic_started = False

    class RegisteredParser(FixturePdfParser):
        def __init__(self, _config: object) -> None:
            super().__init__()

        def parse(self, parse_input: PdfParseInput) -> PdfParseResult:
            nonlocal child
            response = json.loads(client.request(b"{}", 10))
            assert response["error"]["failure_type"] == "KeyError"
            child = client._process  # pyright: ignore[reportPrivateUsage]
            assert child is not None and child.poll() is None
            if cleanup_failure:

                def fail_terminate() -> None:
                    raise OSError("controlled parser termination failure")

                cleanup_patch.setattr(child, "terminate", fail_terminate)
            if capture_failure == "parser":
                raise PdfProcessingError(
                    code="pdf_parser_failure",
                    failure_type="ValueError",
                    retryable=True,
                    safe_message="controlled parser failure",
                )
            return super().parse(parse_input)

    def inspect_stage(_progress: HybridParagraphStageProgress) -> None:
        nonlocal semantic_started
        semantic_started = True
        assert child is not None and child.poll() is not None, (
            "PDF process is still resident during semantic ingestion"
        )

    monkeypatch.setattr(ingestion_workflow, "DoclingPdfParser", RegisteredParser)
    if capture_failure == "after_capture":
        commit_capture = commit_authoritative_pdf_capture

        def fail_after_parse(
            ingest_input: AuthoritativePdfCaptureRequest,
            archive_store: PdfSourceFileArchive,
            ledger_repository: PdfSourceFileLedger,
            parser: PdfDocumentParser,
            attempt_id_factory: ProcessingAttemptIdFactory | None = None,
            clock: ProcessingClock | None = None,
            *,
            ingestion_run: IngestionRun | None = None,
        ) -> AuthoritativePdfCaptureOutcome:
            commit_capture(
                ingest_input,
                archive_store,
                ledger_repository,
                parser,
                attempt_id_factory,
                clock,
                ingestion_run=ingestion_run,
            )
            raise RuntimeError("controlled failure after durable capture")

        monkeypatch.setattr(
            ingestion_workflow, "commit_authoritative_pdf_capture", fail_after_parse
        )
    config = write_fixture_ingestion_config(tmp_path)
    stderr = StringIO()
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    # Fault at the real teardown owner. The subprocess is intentionally still
    # alive then; the final cleanup must retain its original responsibility.
    try:
        with monkeypatch.context() as cleanup_patch:
            result = ingest_user_file(
                config_path=config,
                source_file_path=PDF_FIXTURE_PATH,
                source_url=PDF_SOURCE_URL,
                stage_progress=inspect_stage,
                stdout=StringIO(),
                stderr=stderr,
            )
            failed = capture_failure is not None or cleanup_failure
            assert result == int(failed), stderr.getvalue()
            assert child is not None and (child.poll() is None) == cleanup_failure
            assert semantic_started is not failed
            assert other.poll() is None, "Unowned process must not be stopped"
            with sqlite_ledger_transaction(tmp_path / "state" / "kotekomi.db") as ledger:
                (run,) = ledger.list_ingestion_runs()
                assert run.status is (
                    IngestionRunStatus.ERROR if failed else IngestionRunStatus.CAPTURED
                )
                if capture_failure == "parser":
                    assert run.failure_code is IngestionFailureCode.DOCUMENT_REPRESENTATION_FAILED
                    assert run.ingestion_change_set_id is None
                    assert "failure_type=ValueError" in stderr.getvalue().splitlines()[0]
                elif capture_failure == "after_capture":
                    assert run.failure_code is IngestionFailureCode.SOURCE_CAPTURE_FAILED
                    assert run.ingestion_change_set_id is None
                    # The capture use case commits durable source work before
                    # reporting the result. Preserve it; no semantic closure.
                    (representation,) = ledger.list_document_representations()
                    assert ledger.get_document_representation_bundle(representation.id) is not None
                    assert not ledger.list_ingestion_paragraph_checkpoints(run.id)
                    assert (
                        stderr.getvalue().splitlines()[0]
                        == "The deposited source could not be captured."
                    )
                else:
                    assert run.representation_id is not None
                    bundle = ledger.get_document_representation_bundle(run.representation_id)
                    assert bundle is not None
                    assert any(
                        "PDF production-path text" in view.text for view in bundle.text_views
                    )
                    if cleanup_failure:
                        assert run.failure_code is IngestionFailureCode.AUTOMATIC_EXTRACTION_FAILED
                        assert run.ingestion_change_set_id is None
                        assert not ledger.list_ingestion_paragraph_checkpoints(run.id)
                    else:
                        assert run.ingestion_change_set_id is not None
                        assert ledger.list_ingestion_paragraph_checkpoints(run.id)
                        assert child.stdout is None or child.stdout.closed
                if cleanup_failure:
                    assert (
                        stderr.getvalue().splitlines()[-1]
                        == "PDF parser resource cleanup failed (OSError)."
                    )
    finally:
        other.terminate()
        other.wait(timeout=5)
        close_docling_workers()
        if child is not None and child.poll() is None:
            # Test teardown must never leak the process even on a RED result.
            child.terminate()
            child.wait(timeout=5)
            pytest.fail("Fallback cleanup lost the exact still-owned parser child.")
    assert child is not None and child.poll() is not None


def test_pdf_ingest_closes_valid_processing_attempt_after_wall_clock_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    started_at = datetime.now(UTC)
    stepped_back = False

    class WallClock:
        @staticmethod
        def now(_zone: tzinfo) -> datetime:
            return started_at - timedelta(milliseconds=60) if stepped_back else started_at

    commit_accounting = SQLiteLedgerRepository.commit_pdf_page_accounting

    def commit_then_roll_back_clock(
        repository: SQLiteLedgerRepository, page_accounting: PdfPageAccountingBundle
    ) -> tuple[BundleCommitDisposition, PdfPageAccountingBundle]:
        nonlocal stepped_back
        committed = commit_accounting(repository, page_accounting)
        stepped_back = True
        return committed

    monkeypatch.setattr(processing, "datetime", WallClock)
    monkeypatch.setattr(
        SQLiteLedgerRepository, "commit_pdf_page_accounting", commit_then_roll_back_clock
    )
    config_path = write_fixture_ingestion_config(tmp_path)
    source = FIXTURE_PATH.with_name("led-the-way.pdf")
    assert main(["--config", str(config_path), "ingest", str(source), "--url", PDF_SOURCE_URL]) == 0
    assert stepped_back
    assert "[CAPTURED]" in capsys.readouterr().out
    assert "Processing wall clock moved backwards." in caplog.text

    with sqlite_ledger_transaction(tmp_path / "state" / "kotekomi.db", create=False) as repository:
        (run,) = repository.list_ingestion_runs()
        assert run.status is IngestionRunStatus.CAPTURED
        assert run.representation_id is not None
        representation = repository.get_document_representation(run.representation_id)
        assert representation is not None
        (attempt,) = repository.list_processing_attempts(
            representation.processing_task_fingerprint_id
        )
        outcome = repository.get_processing_attempt_outcome(attempt.id)
        assert outcome is not None
        assert outcome.status is ProcessingAttemptStatus.SUCCEEDED
        assert attempt.started_at == started_at
        assert outcome.finished_at > attempt.started_at


def test_user_ingest_auto_initializes_storage_and_records_history(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_fixture_ingestion_config(tmp_path)

    assert (
        main(["--config", str(config_path), "ingest", str(FIXTURE_PATH), "--url", SOURCE_URL]) == 0
    )
    captured = capsys.readouterr()

    assert captured.err == ""
    assert captured.out.startswith("Ingestion run: igr_")
    assert "src_" not in captured.out
    run_line, *progress, captured_row, summary = captured.out.splitlines()
    assert progress == [
        f"Extraction paragraph {ordinal}/15: complete (executed)" for ordinal in range(1, 16)
    ]
    assert summary.startswith(
        "Extraction: 0 proposed changes; 15/15 paragraphs complete; 0 gaps; 0 reused; "
        "0 candidate identities; reconciliation erp_"
    )
    run_id = run_line.removeprefix("Ingestion run: ")
    with sqlite_ledger_transaction(tmp_path / "state/kotekomi.db", create=False) as ledger:
        checkpoints = ledger.list_ingestion_paragraph_checkpoints(run_id)
        assert tuple(c.ordinal for c in checkpoints) == tuple(range(15))
        assert all(c.graph_delta_sha256 for c in checkpoints)
    assert "; proposal plan rdp_" in summary
    assert main(["--config", str(config_path), "ingestions", "list"]) == 0
    history = capsys.readouterr()
    assert history.err == ""
    assert history.out.startswith(
        f"{run_line.removeprefix('Ingestion run: ')}\t"
        f"{captured_row.split(chr(9), maxsplit=1)[0]}\t[CAPTURED]\t"
    )
    assert history.out.count("\t") == 3


def test_cli_routes_held_quote_to_existing_event_beside_an_independent_standing_fact(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_file = FIXTURE_PATH.with_name("event-standing-routing.pdf")
    config = ["--config", str(write_fixture_ingestion_config(tmp_path))]
    default_analyze = _FixtureLinguisticAnalyzer.analyze
    default_run = FixtureModelTaskRuntime.run_model_task
    qualification_inputs: dict[str, bytes] = {}

    def analyze(
        self: _FixtureLinguisticAnalyzer, request: LinguisticAnalysisInput
    ) -> LinguisticAnalysis:
        analysis = default_analyze(self, request)
        called = next((token for token in analysis.tokens if token.text == "called"), None)
        if called is None:
            return analysis
        return replace(
            analysis,
            tokens=tuple(
                replace(
                    token,
                    part_of_speech=UniversalPartOfSpeech.VERB,
                    lemma="call",
                    dependency_relation="root",
                    head_token_id=None,
                )
                if token == called
                else replace(
                    token,
                    dependency_relation={"officials": "nsubj", "project": "obj"}.get(
                        token.text, "dep"
                    ),
                    head_token_id=called.token_id,
                )
                for token in analysis.tokens
            ),
        )

    def run(self: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = default_run(self, task)
        if task.execution_spec.schema_id == "event_verb_role_text_v1":
            return replace(reply, raw_output=b"E")
        if task.task_type == "hybrid_standing_fact_proposal":
            return replace(
                reply,
                raw_output=(
                    b"fact: o1-o2 | o3-o5 | literal | o6-o7\n"
                    b"fact: o1-o2 | o3-o5 | literal | o6\n"
                    b"fact: o9 | o10-o13 | literal | o13-o15\n"
                    b"fact: o17 | o18 | literal | o19-o20"
                ),
            )
        if task.task_type == "hybrid_standing_fact_qualification":
            qualification_inputs[task.rendered_input_digest] = task.rendered_input
            if (
                b'complete_proposition_json: "The plan is available at River."'
                in task.rendered_input
            ):
                return replace(reply, raw_output=b"malformed qualification")
            if (
                b'complete_proposition_json: "supporters applauded the decision."'
                in task.rendered_input
            ):
                return replace(reply, raw_output=b"outcome: event_not_standing\nreason: An action.")
            assert (
                b'complete_proposition_json: "The plan is available at River Hall."'
                in task.rendered_input
            )
            return replace(
                reply,
                raw_output=b"outcome: supported_standing_fact\nreason: A stated availability.",
            )
        return reply

    monkeypatch.setattr(_FixtureLinguisticAnalyzer, "analyze", analyze)
    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", run)
    assert main([*config, "ingest", str(source_file), "--url", "https://example.test/routing"]) == 0
    assert capsys.readouterr().err == ""

    state = tmp_path / "state"
    extraction = state / "archive" / "extraction"
    (receipt_file,) = (extraction / "paragraph-receipts").glob("*.json")
    receipt = hybrid_paragraph_receipt_from_bytes(receipt_file.read_bytes())
    stage = receipt.stages[-1]
    assert stage.stage_id.value == "hp10_standing_facts"
    archive = LocalArchiveStore(state / "archive")
    semantics_stage = next(
        item for item in receipt.stages if item.stage_id.value == "hp6_event_semantics"
    )
    assert semantics_stage.output_id is not None
    _, semantics = archive.read_hybrid_event_semantics_preview(semantics_stage.output_id)
    (source_event,) = semantics.source_grounded_events
    assert semantics.semantic_events == ()
    output_id, output_sha256 = stage.output_id, stage.output_sha256
    assert output_id is not None and output_sha256 is not None
    encoded = archive.read_standing_fact_plan(output_id)
    plan = standing_fact_plan_from_bytes(encoded)
    assert plan.schema_version == "standing_fact_plan_v7"
    drafts = {draft.id: draft for draft in plan.drafts}
    decisions = {
        drafts[decision.draft_id].relation_label: decision
        for decision in plan.decisions
        if drafts[decision.draft_id].object_text != "River"
    }
    held = decisions['called the project "a']
    assert held.disposition is StandingFactDisposition.HELD
    assert set(held.reason_codes) == {
        StandingFactHoldReason.EVENT_ROUTE_REQUIRED,
        StandingFactHoldReason.PARTIAL_QUOTATION_BOUNDARY,
        StandingFactHoldReason.PROPOSITION_NOT_SOURCE_ORDERED,
    }
    assert held.qualification_id is None and held.proposed_change_ids == ()
    assert drafts[held.draft_id].object_text == "a fresh start"
    (alternative,) = held.event_alternatives
    assert alternative.trigger_id == source_event.trigger_id
    independent = decisions["is available at"]
    assert independent.disposition is StandingFactDisposition.PROPOSED
    assert independent.event_alternatives == ()
    unknown_event = decisions["applauded"]
    assert unknown_event.reason_codes == (StandingFactHoldReason.EVENT_ROUTE_REQUIRED,)
    assert unknown_event.qualification_id is not None and unknown_event.event_alternatives == ()
    assert {draft.source_segment_id for draft in plan.drafts} == {
        drafts[held.draft_id].source_segment_id
    }

    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        (ingestion,) = ledger.list_ingestion_runs()
        from kotekomi_application.committed_graph_delta import read_committed_graph_prefix
        from kotekomi_application.hybrid_standing_facts import qualified_standing_fact_members

        (member,) = qualified_standing_fact_members(plan)
        assert member.draft.id == independent.draft_id
        assert member.draft.rebound_relation_selector is None
        assert member.draft.implicit_source_fact is None
        assertion_lineage = member.assertion.proposed_json["hybrid_lineage"]
        assert isinstance(assertion_lineage, dict)
        assert "standing_fact_complete_proposition_id" not in assertion_lineage
        (neighborhood,) = read_committed_graph_prefix(
            ingestion.id, ledger, archive
        ).qualified_standing_fact_neighborhoods
        assert neighborhood.complete_proposition_id == member.proposition.id
        assert neighborhood.subject.span.text == "The plan"
        assert neighborhood.object.span.text == "River Hall"
        assert (
            neighborhood.subject.binding_status == neighborhood.object.binding_status == "literal"
        )
        assert neighborhood.relation_expression is not None
        assert neighborhood.relation_expression.text == "is available at"
        # An explicit non-rebound record must not gain an execution marker
        # that its historical writer never used, even if it names the right proposition.
        forged_body = json.loads(json.dumps(member.assertion.proposed_json))
        forged_body["hybrid_lineage"]["standing_fact_complete_proposition_id"] = (
            member.proposition.id
        )
        forged = member.assertion.model_copy(update={"proposed_json": forged_body})
        forged_plan = plan.model_copy(
            update={
                "proposed_changes": tuple(
                    forged if item.id == member.assertion.id else item
                    for item in plan.proposed_changes
                )
            }
        )
        with pytest.raises(ValueError, match="Standing Fact member differs"):
            qualified_standing_fact_members(forged_plan)
        preview_reads: list[tuple[str, str]] = []

        class ObservedPreviewArchive(LocalArchiveStore):
            def read_hybrid_extraction_preview(self, preview_id: str) -> bytes:
                preview_reads.append(("hp1", preview_id))
                return super().read_hybrid_extraction_preview(preview_id)

            def read_hybrid_reference_preview(self, preview_id: str) -> bytes:
                preview_reads.append(("hp2", preview_id))
                return super().read_hybrid_reference_preview(preview_id)

        observed_archive = ObservedPreviewArchive(state / "archive")
        replay_hybrid_proposal_plan(plan.parent_plan_id, ledger, observed_archive)
        parent_reads = tuple(preview_reads)
        assert {stage for stage, _ in parent_reads} == {"hp1", "hp2"}
        preview_reads.clear()
        assert load_standing_fact_plan(plan.id, ledger, observed_archive) == plan
        assert tuple(preview_reads) == parent_reads

        from kotekomi_domain import ProposedChange
        from kotekomi_pipelines.event_review_workflow import validate_event_proposal_acceptance

        (planned_assertion,) = (
            item
            for item in plan.proposed_changes
            if item.id in independent.proposed_change_ids
            and item.proposed_json["record_type"] == "Assertion"
        )
        pending = ProposedChange.model_validate(planned_assertion.model_dump())
        validate = validate_event_proposal_acceptance(
            state / "kotekomi.db",
            state / "archive",
            ledger,
        )
        validate(pending)
        lineage = pending.proposed_json["hybrid_lineage"]
        assert isinstance(lineage, dict)
        rebound = {
            **pending.proposed_json,
            "hybrid_lineage": {**lineage, "hp10_standing_fact_draft_id": held.draft_id},
        }
        with pytest.raises(ValueError, match="existing Event"):
            validate(pending.model_copy(update={"proposed_json": rebound}))
        record = pending.proposed_json["record"]
        assert isinstance(record, dict)
        modified = {**pending.proposed_json, "record": {**record, "object_value": "River"}}
        with pytest.raises(ValueError, match="exact retained binding"):
            validate(pending.model_copy(update={"proposed_json": modified}))

        (failed,) = tuple(
            decision
            for decision in plan.decisions
            if drafts[decision.draft_id].object_text == "River"
        )
        assert failed.reason_codes == (StandingFactHoldReason.QUALIFICATION_MISSING,)
        assert failed.qualification_id is None and failed.proposed_change_ids == ()
        (failed_trace,) = tuple(
            item
            for item in plan.traces
            if item.stage_id == "hybrid_standing_fact_qualification"
            and failed.draft_id in item.input_record_ids
        )
        assert failed_trace.stage_version == "2"
        assert failed_trace.output["qualification"] is None
        failed_run = ledger.get_model_run(failed_trace.execution_record_ids[1])
        assert failed_run is not None and failed_run.status is ModelRunStatus.INVALID_OUTPUT
        (trace,) = tuple(
            item
            for item in plan.traces
            if item.stage_id == "hybrid_standing_fact_qualification"
            and independent.draft_id in item.input_record_ids
        )
        candidate = trace.input["candidate_proposition"]
        assert isinstance(candidate, dict)
        assert candidate["draft_id"] == independent.draft_id
        assert candidate["source_segment_id"] == trace.source_segment_id
        assert candidate["coordinate_system"] == "source_segment"
        assert candidate["proposed_scope"] is None and candidate["verified_scope"] is None
        for role, expected in (
            ("subject", "The plan"),
            ("relation", "is available at"),
            ("object", "River Hall"),
        ):
            span = candidate[role]
            assert isinstance(span, dict) and span["text"] == expected
            start, end = span["start"], span["end"]
            source = trace.input["source_text"]
            assert isinstance(start, int) and isinstance(end, int) and isinstance(source, str)
            assert source[start:end] == expected
        task_id, run_id = trace.execution_record_ids
        task, saved_run = ledger.get_extraction_task(task_id), ledger.get_model_run(run_id)
        assert (
            task is not None and saved_run is not None and saved_run.execution_receipt is not None
        )
        assert task.input_candidate_ids == (independent.draft_id,)
        assert trace.stage_version == "2"
        assert candidate["schema_version"] == "standing_fact_candidate_proposition_v1"
        assert (
            task.context_manifest_payload["candidate_binding_sha256"]
            == trace.input["candidate_proposition_sha256"]
        )
        task_local = task.context_manifest_payload["task_local_input_base64"]
        rendered_digest = saved_run.execution_receipt["rendered_input_digest"]
        assert isinstance(task_local, str) and isinstance(rendered_digest, str)
        rendered_task = base64.b64decode(task_local, validate=True)
        assert rendered_task.decode() == trace.input["rendered_task"]
        assert qualification_inputs[rendered_digest].endswith(b"\n\n[task]\n" + rendered_task)
        assert hashlib.sha256(qualification_inputs[rendered_digest]).hexdigest() == rendered_digest
        _assert_bound_qualification_rejects_rehashed_receipts(plan, failed_trace, ledger, archive)
        assert ingestion.ingestion_change_set_id is not None
        changes = ledger.list_proposed_changes()
        (event,) = [x for x in changes if x.proposed_json["record_type"] == "Event"]
        (assertion,) = [x for x in changes if x.proposed_json["record_type"] == "Assertion"]
        assert event.proposed_json["stable_label"] == alternative.event_id
        lineage = event.proposed_json["hybrid_lineage"]
        assert isinstance(lineage, dict)
        assert lineage["event_trigger_id"] == alternative.trigger_id
        assert {change.review_status.value for change in (event, assertion)} == {"pending"}
        reconciliation = assertion.proposed_json["identity_reconciliation"]
        assert isinstance(reconciliation, dict)
        assert reconciliation["parent_proposed_change_id"] in independent.proposed_change_ids
        record = assertion.proposed_json["record"]
        assert isinstance(record, dict)
        assert (record["subject_value"], record["relation_label"], record["object_value"]) == (
            "The plan",
            "is available at",
            "River Hall",
        )
        links = assertion.proposed_json["evidence_links"]
        assert isinstance(links, list)
        (link,) = links
        assert isinstance(link, dict)
        target_id, attempt_id = link["evidence_target_id"], link["validation_attempt_id"]
        assert isinstance(target_id, str) and isinstance(attempt_id, str)
        support = ledger.get_evidence_target(target_id)
        assert support is not None
        assert support.exact_text.startswith("The plan is available at River Hall,")
        validation = ledger.get_evidence_validation_attempt(attempt_id)
        assert validation is not None and validation.evidence_target_id == support.id
        expression = ledger.get_evidence_target(alternative.expression_evidence_target_id)
        assert expression is not None and expression.exact_text == "called"
        bundle = ledger.get_document_representation_bundle(expression.representation_id)
        assert bundle is not None
        view = next(view for view in bundle.text_views if view.id == expression.text_view_id)
        assert (expression.start_char, expression.end_char) == (
            view.text.index("called"),
            view.text.index("called") + 6,
        )
        assert ledger.list_assertions() == ()
        assert ledger.get_event(alternative.event_id) is None

    assert (
        main(
            [
                *config,
                "ingestions",
                "paragraph",
                ingestion.id,
                "--node",
                receipt.paragraph_node_id,
                "--phase",
                stage.stage_id.value,
                "--artifact-id",
                plan.id,
                "--sha256",
                output_sha256,
            ]
        )
        == 0
    )
    evidence = json.loads(capsys.readouterr().out)
    assert evidence["binding"] == "receipt"
    assert next(item for item in evidence["evidence"]["decisions"] if item["id"] == held.id)[
        "event_alternatives"
    ] == [alternative.model_dump(mode="json")]
    assert archive.read_standing_fact_plan(plan.id) == encoded

    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        get_task = ledger.get_extraction_task
        missing_id = failed_trace.execution_record_ids[0]
        assert get_task(missing_id) is not None

        def get_sparse_task(record_id: str) -> ExtractionTask | None:
            return None if record_id == missing_id else get_task(record_id)

        monkeypatch.setattr(ledger, "get_extraction_task", get_sparse_task)
        with pytest.raises(
            ValueError, match="Bound Standing Fact Plan references a missing ExtractionTask"
        ):
            load_standing_fact_plan(plan.id, ledger, archive)

    assert main([*config, "ingestions", "composition", ingestion.id, "--format", "json"]) == 0
    (outcome,) = json.loads(capsys.readouterr().out)["events"]
    assert outcome["status"] == "held"
    assert outcome["hold_reason"] == "assertion_inputs_unavailable"


def _assert_bound_qualification_rejects_rehashed_receipts(
    plan: StandingFactPlan,
    trace: ExtractionStageTrace,
    ledger: SQLiteLedgerRepository,
    archive: LocalArchiveStore,
) -> None:
    def reseal(original: ExtractionStageTrace, edits: dict[str, JsonValue]) -> ExtractionStageTrace:
        payload = cast(dict[str, JsonValue], original.model_dump(mode="json", exclude={"id"}))
        payload.update(edits)
        return extraction_stage_trace_from_json({"id": _trace_id(payload), **payload})

    def refuse(payload: dict[str, JsonValue], expected: str) -> None:
        altered = StandingFactPlan.model_validate_json(
            json.dumps({"id": _content_id("sfp", payload), **payload})
        )
        encoded = canonical_standing_fact_plan_bytes(altered)
        archive.put_standing_fact_plan(altered, encoded, hashlib.sha256(encoded).hexdigest())
        with pytest.raises(ValueError, match=expected):
            load_standing_fact_plan(altered.id, ledger, archive)

    (challenger,) = tuple(t for t in plan.traces if trace.id in t.parent_trace_ids)
    retained = tuple(t for t in plan.traces if t.id not in {trace.id, challenger.id})
    response_without_binding = {
        key: value
        for key, value in trace.input.items()
        if key not in {"candidate_proposition", "candidate_proposition_sha256"}
    }
    candidate = trace.input["candidate_proposition"]
    assert isinstance(candidate, dict)
    subject = candidate["subject"]
    assert isinstance(subject, dict) and subject["start"] == 0
    # JSON booleans must not pass as integer coordinates even though False == 0 in Python.
    malformed = cast(
        dict[str, JsonValue],
        {
            **trace.input,
            "candidate_proposition": {**candidate, "subject": {**subject, "start": False}},
        },
    )
    for edits, input_payload, expected in (
        (
            {"stage_version": "1"},
            response_without_binding,
            "version differs from its ExtractionTask",
        ),
        (
            {"stage_id": "hybrid_standing_fact_proposal"},
            response_without_binding,
            "must cover the recorded attempts",
        ),
        ({}, malformed, "differs from its Source or draft"),
    ):
        edits = cast(dict[str, JsonValue], edits)
        edited = reseal(
            trace,
            {
                **edits,
                "input": input_payload,
                "input_sha256": _payload_sha256(input_payload),
            },
        )
        child = reseal(challenger, {"parent_trace_ids": [edited.id]})
        retagged = tuple(sorted((*retained, edited, child), key=lambda item: item.id))
        payload = plan.model_dump(mode="json", exclude={"id"})
        payload["traces"] = [item.model_dump(mode="json") for item in retagged]
        refuse(payload, expected)
        if edits.get("stage_version") == "1":
            payload["schema_version"] = "standing_fact_plan_v6"
            refuse(payload, expected)

    task_id, run_id = trace.execution_record_ids
    payload = plan.model_dump(mode="json", exclude={"id"})
    payload["traces"] = [item.model_dump(mode="json") for item in retained]
    payload["extraction_task_ids"] = [item for item in plan.extraction_task_ids if item != task_id]
    payload["model_run_ids"] = [item for item in plan.model_run_ids if item != run_id]
    payload["propositions"] = [
        item.model_dump(mode="json")
        for item in plan.propositions
        if item.subject_record_id != candidate["draft_id"]
    ]
    refuse(payload, "must cover the recorded attempts")


@pytest.mark.parametrize("relocated", [False, True], ids=["same-path", "relocated"])
def test_user_ingest_retry_creates_two_runs_and_reuses_capture(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], relocated: bool
) -> None:
    config_path = write_fixture_ingestion_config(tmp_path)
    command = ["--config", str(config_path), "ingest"]

    assert main([*command, str(FIXTURE_PATH), "--url", SOURCE_URL]) == 0
    capsys.readouterr()
    retry_path = FIXTURE_PATH
    if relocated:
        retry_path = tmp_path / "moved.md"
        shutil.copyfile(FIXTURE_PATH, retry_path)
    assert main([*command, str(retry_path), "--url", SOURCE_URL]) == 0
    capsys.readouterr()
    ledger_path = tmp_path / "state" / "kotekomi.db"
    with sqlite_ledger_transaction(ledger_path) as repository:
        runs = repository.list_ingestion_runs()
        sources = repository.list_sources()
        documents = repository.list_documents()
        (capture,) = repository.list_source_captures()
        (capture_provenance,) = (
            activity
            for activity in repository.list_provenance_activities()
            if activity.activity_type == "deposited_source_capture"
        )
        change_set_ids = tuple(run.ingestion_change_set_id for run in runs)
        assert all(change_set_id is not None for change_set_id in change_set_ids)
        change_sets = tuple(
            repository.get_ingestion_change_set(change_set_id)
            for change_set_id in change_set_ids
            if change_set_id is not None
        )

    assert len(runs) == 2
    assert all(run.status is IngestionRunStatus.CAPTURED for run in runs)
    assert {run.requested_path for run in runs} == {str(FIXTURE_PATH), str(retry_path)}
    assert capture.request_metadata == {
        "local_file_path": str(FIXTURE_PATH),
        "filename": FIXTURE_PATH.name,
    }
    assert capture_provenance.input_ids == (SOURCE_URL, str(FIXTURE_PATH))
    assert runs[0].source_id == runs[1].source_id
    assert runs[0].document_id == runs[1].document_id
    assert runs[0].representation_id == runs[1].representation_id
    assert runs[0].provenance_activity_id == runs[1].provenance_activity_id
    assert runs[0].analysis_run_id == runs[1].analysis_run_id
    assert len(change_sets) == len(runs)
    assert all(change_set is not None for change_set in change_sets)
    assert {change_set.analysis_origin for change_set in change_sets if change_set is not None} == {
        IngestionChangeSetOrigin.EXECUTED,
        IngestionChangeSetOrigin.REUSED,
    }
    assert len(sources) == 1
    assert len(documents) == 1


def test_user_ingest_reuses_the_committed_markdown_revision_parent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_fixture_ingestion_config(tmp_path)
    path = tmp_path / "versions.md"
    command = ["--config", str(config), "ingest", str(path), "--url", SOURCE_URL]
    ledger_path = tmp_path / "state" / "kotekomi.db"
    run_ids: list[str] = []
    for version in (1, 2, 2, 3, 2):
        path.write_text(f"# Versions\n\nVersion {version}.\n")
        assert main(command) == 0
        first_line = capsys.readouterr().out.splitlines()[0]
        run_ids.append(first_line.removeprefix("Ingestion run: "))

    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        initial, update, retry, latest, historical_retry = (
            ledger.get_ingestion_run(run_id) for run_id in run_ids
        )
        assert initial is not None and update is not None and latest is not None
        assert initial.document_id is not None and update.document_id is not None
        assert latest.document_id is not None
        assert len(set(run_ids)) == 5
        assert (
            len(ledger.list_source_captures()) == len(ledger.list_document_representations()) == 3
        )
        assert initial.source_id == update.source_id == latest.source_id
        for repeated in (retry, historical_retry):
            assert repeated is not None and repeated.status is IngestionRunStatus.CAPTURED
            assert repeated.document_id == update.document_id
            assert repeated.representation_id == update.representation_id
            assert repeated.provenance_activity_id == update.provenance_activity_id
        relations = ledger.list_document_revision_relations()
        assert {(edge.earlier_document_id, edge.later_document_id) for edge in relations} == {
            (initial.document_id, update.document_id),
            (update.document_id, latest.document_id),
        }
        wrong_parent = DocumentRevisionRelation(
            id="drv_fixture_wrong_parent",
            earlier_document_id=latest.document_id,
            later_document_id=update.document_id,
            relation_type=DocumentRevisionType.UPDATES,
            basis="capture_request",
        )
        ledger.save_document_revision_relation(wrong_parent)

    assert main(command) == 1
    assert "The deposited source could not be captured." in capsys.readouterr().err
    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        failed = ledger.list_ingestion_runs()[0]
        assert failed.failure_code is IngestionFailureCode.SOURCE_CAPTURE_FAILED
        assert failed.document_id is None
        assert {edge.id: edge for edge in ledger.list_document_revision_relations()} == {
            edge.id: edge for edge in (*relations, wrong_parent)
        }


@pytest.mark.parametrize(
    ("closure_failure", "terminal_failure", "clock_reversal"),
    [(True, True, False), (True, False, False), (True, False, True), (False, False, True)],
    ids=["double-fault", "closure-fault", "closure-fault-with-skew", "closure-with-skew"],
)
def test_user_ingest_preserves_revision_and_truthful_terminal_state(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    closure_failure: bool,
    terminal_failure: bool,
    clock_reversal: bool,
) -> None:
    config = write_fixture_ingestion_config(tmp_path)
    source = tmp_path / "versions.md"
    ledger_path = tmp_path / "state" / "kotekomi.db"
    command = ["--config", str(config), "ingest", str(source), "--url", SOURCE_URL]
    source.write_text("# Versions\n\nVersion 1.\n")
    assert main(command) == 0
    first_output = capsys.readouterr()
    previous_id = first_output.out.splitlines()[0].removeprefix("Ingestion run: ")

    with sqlite3.connect(ledger_path) as connection:
        if closure_failure:
            connection.execute(
                """
                CREATE TRIGGER force_analysis_failure BEFORE INSERT ON analysis_runs
                BEGIN SELECT RAISE(ABORT, '/private/analysis-detail'); END
                """
            )
        if terminal_failure:
            connection.execute(
                """
                CREATE TRIGGER force_terminal_failure BEFORE UPDATE ON ingestion_runs
                WHEN NEW.status = 'error'
                BEGIN SELECT RAISE(ABORT, '/private/terminal-detail'); END
                """
            )
    if clock_reversal:
        started_at = datetime.now(UTC)
        rolled_back_at = started_at - timedelta(milliseconds=60)
        observed_times = iter((started_at,))

        class StepWallClock:
            @staticmethod
            def now(_zone: tzinfo) -> datetime:
                return next(observed_times, rolled_back_at)

        monkeypatch.setattr(ingestion_runs, "datetime", StepWallClock)

    source.write_text("# Versions\n\nVersion 2.\n")
    assert main(command) == int(closure_failure)
    output = capsys.readouterr()
    assert "/private/" not in output.err
    assert ("IngestionRun wall clock moved backwards." in caplog.text) == clock_reversal
    second_id = output.out.splitlines()[0].removeprefix("Ingestion run: ")

    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        previous = ledger.get_ingestion_run(previous_id)
        second = ledger.get_ingestion_run(second_id)
        assert previous is not None and second is not None
        assert len(ledger.list_ingestion_runs()) == 2
        (relation,) = ledger.list_document_revision_relations()
        assert len(ledger.list_document_representations()) == 2
        assert relation.earlier_document_id == previous.document_id
        assert ledger.get_document(relation.later_document_id) is not None
        assert previous.status is IngestionRunStatus.CAPTURED
        assert previous.analysis_run_id is not None
        if not closure_failure:
            assert second.analysis_run_id is not None
            assert second.ingestion_change_set_id is not None
            analysis = ledger.get_analysis_run(second.analysis_run_id)
            change_set = ledger.get_ingestion_change_set(second.ingestion_change_set_id)
            assert analysis is not None and change_set is not None
            assert second.completed_at == analysis.completed_at == change_set.closed_at
            assert second.status is IngestionRunStatus.CAPTURED
            assert "[CAPTURED]" in output.out
            assert output.err == ""

    if closure_failure:
        assert "Extraction:" not in output.out
        assert "[CAPTURED]" not in output.out
        assert second.analysis_run_id is None
        assert second.ingestion_change_set_id is None
        diagnostics = ["Automatic extraction could not complete (IntegrityError)."]
        if terminal_failure:
            diagnostics.append(
                "Unable to persist the ingestion failure (IntegrityError). "
                "The run may still be recorded as running."
            )
            assert second.status is IngestionRunStatus.RUNNING
            assert second.failure_code is None
            assert second.completed_at is None
        else:
            assert second.status is IngestionRunStatus.ERROR
            assert second.failure_code is IngestionFailureCode.AUTOMATIC_EXTRACTION_FAILED
        assert output.err.splitlines() == diagnostics
    if not terminal_failure:
        assert second.document_id == relation.later_document_id
        assert second.completed_at is not None
        assert second.completed_at >= second.started_at
        if clock_reversal:
            assert second.completed_at > second.started_at


def test_user_ingest_accepts_project_pdf_and_text_files(
    saved_pdf_checkpoint: SavedPdfCheckpoint,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert saved_pdf_checkpoint.result == 0, saved_pdf_checkpoint.stderr
    assert "[CAPTURED]" in saved_pdf_checkpoint.stdout
    config_path = _copy_saved_pdf_checkpoint(saved_pdf_checkpoint, tmp_path)
    text_path = tmp_path / "deposited.txt"
    text_path.write_text("A deposited text fixture.\n", encoding="utf-8")
    text_source_url = "https://example.test/articles/deposited-text"
    ledger_path = tmp_path / "state" / "kotekomi.db"

    with sqlite_ledger_transaction(ledger_path) as repository:
        (pdf_run,) = repository.list_ingestion_runs()
        assert pdf_run.representation_id is not None
        extraction_tasks = repository.list_extraction_tasks()
        context_manifests = repository.list_context_manifest_artifacts_for_representation(
            pdf_run.representation_id
        )
    assert extraction_tasks
    assert "paragraph_hypothesis_segment_v3" not in {task.prompt_id for task in extraction_tasks}
    assert {task.prompt_id for task in extraction_tasks} >= {
        "hybrid_gliner_labels_v1",
        "hybrid_mention_occurrence_selection_v2",
    }
    assert context_manifests
    context_prompt_ids = {
        str(cast(dict[str, object], manifest.payload["integrity"])["prompt_id"])
        for manifest in context_manifests
    }
    assert "paragraph_hypothesis_segment_v3" not in context_prompt_ids
    assert context_prompt_ids >= {
        "hybrid_mention_occurrence_selection_v2",
        "hybrid_mention_interpretation_task_v3",
    }
    assert (
        main(
            [
                "--config",
                str(config_path),
                "ingest",
                str(text_path),
                "--url",
                text_source_url,
            ]
        )
        == 0
    )
    assert "[CAPTURED]" in capsys.readouterr().out
    with sqlite_ledger_transaction(ledger_path) as repository:
        runs = repository.list_ingestion_runs()
    (text_run,) = tuple(run for run in runs if run.id != pdf_run.id)
    assert pdf_run in runs
    assert text_run.status is IngestionRunStatus.CAPTURED
    assert text_run.normalized_source_url == text_source_url


def _check_release_coverage(paragraphs: tuple[ParagraphInput, ...]) -> None:
    """Reconcile replay with the page in #47 before comparing intelligence.

    These anchors identify regions, not successful extraction. Reassess the
    comparison when routing changes, even if the paragraph count stays at 15.
    """
    assert hashlib.sha256(PDF_FIXTURE_PATH.read_bytes()).hexdigest() == (
        "510e8700c0afde7206599f9d0ebd8374b1034204f02e36066aec57d8054b43b7"
    )
    bundle = paragraphs[0].bundle
    assert bundle is not None
    views = {view.id: view.text for view in bundle.text_views}
    replay = {p.paragraph_node_id: p.text for p in paragraphs}
    assert len(replay) == len(paragraphs)
    nodes = {node.id: node for node in bundle.nodes if node.node_type != "document"}
    remaining = {
        key: views[node.text_view_id][node.start_char : node.end_char]
        for key, node in nodes.items()
    }
    release_heading, date = "For Immediate Release", "March 18, 2025"
    split = release_heading in remaining.values()
    date_paragraph = date if split else f"{release_heading} {date}"
    # Check the required date independently of any erroneous heading route.
    date_keys = [key for key, text in remaining.items() if text == date_paragraph]
    assert len(date_keys) == 1, date_paragraph
    (date_key,) = date_keys
    assert date_key in replay and nodes[date_key].node_type == "paragraph", date_paragraph
    release = (
        ("PRESS RELEASE", release_heading, date_paragraph)
        if split
        else (
            "PRESS RELEASE",
            date_paragraph,
        )
    )
    contact = (
        ("Contact: Jamie Gade", "Social Determinants of Health Coordinator", "Phone: 319-688-5865")
        if split
        else (
            "Contact",
            ": Jamie Gade",
            "Social Determinants of Health",
            "Coordinator",
            "Phone",
            ":  319-688-5865",
        )
    )
    quote = '"' if split else "'"
    # Each row identifies one exact source surface or anchor and its original units.
    # The image in 02 has no text node. The heading and date in 04 route separately.
    regions = (
        ((1,), "A community where all"),
        ((3,), "Danielle Pettit-Majewski, Director"),
        *(((4,), surface) for surface in release),
        *(((5,), surface) for surface in contact),
        ((6,), "Johnson County Public Health's HealthyJoCo Releases"),
        ((7,), "IOWA CITY, Iowa"),
        ((8,), "The CHIP highlights"),
        ((9,), f"{quote}Our community is full"),
        ((10,), "HealthyJoCo invites"),
        ((11,), "HealthyJoCo is a collaborative effort"),
        ((12,), "###"),
        ((13, 14), "Learn more about Johnson County Public Health Follow us on"),
        ((15,), "855 S. DUBUQUE STREET"),
    )
    touched: set[int] = set()
    skipped: set[int] = set()
    previous_release = None
    for units, anchor in regions:
        matches = [
            key
            for key, text in remaining.items()
            if (text == anchor if units in {(4,), (5,)} else text.startswith(anchor))
        ]
        assert len(matches) == 1, anchor
        key = matches[0]
        text = remaining.pop(key)
        if units == (4,):
            node = nodes[key]
            if key != date_key:
                assert key not in replay and node.node_type == "heading", anchor
            assert node.source_page_numbers == (1,) and node.source_region_ids, anchor
            if previous_release is not None:
                assert node.order_index == previous_release.order_index + 1, anchor
                assert node.text_view_id == previous_release.text_view_id, anchor
                assert (
                    views[node.text_view_id][previous_release.end_char : node.start_char] == "\n"
                ), anchor
            previous_release = node
        if key in replay:
            assert replay.pop(key) == text
            touched.update(units)
        else:
            skipped.update(units)
    assert not remaining and not replay
    assert touched == {3, 4, 5, 7, 8, 9, 10, 11, 12, 13, 14}
    assert skipped & touched == {4}
    assert set(range(1, 16)) - touched - skipped == {2}


def test_user_ingest_real_pdf_cli_smoke_saves_complete_checkpoint(
    saved_pdf_checkpoint: SavedPdfCheckpoint,
) -> None:
    assert saved_pdf_checkpoint.result == 0
    assert saved_pdf_checkpoint.stderr == ""
    assert "paragraphs complete; 0 gaps; 0 reused" in saved_pdf_checkpoint.stdout

    archive_root = saved_pdf_checkpoint.root / "state" / "archive"
    coverage_paths = tuple((archive_root / "extraction" / "document-coverage").glob("*.json"))
    receipt_paths = tuple((archive_root / "extraction" / "paragraph-receipts").glob("*.json"))
    assert len(coverage_paths) == 1
    report = hybrid_document_coverage_report_from_bytes(coverage_paths[0].read_bytes())
    receipts = tuple(
        hybrid_paragraph_receipt_from_bytes(path.read_bytes()) for path in receipt_paths
    )
    assert report.required_paragraph_count == len(receipts) > 1
    assert report.complete_paragraph_count == report.required_paragraph_count
    assert report.gap_paragraph_count == 0
    assert all(
        tuple(stage.stage_id for stage in receipt.stages) == HYBRID_STAGE_ORDER
        for receipt in receipts
    )
    semantic_previews = tuple(
        hybrid_event_semantics_preview_from_bytes(path.read_bytes())
        for path in (archive_root / "extraction" / "event-semantic-previews").glob("*.json")
    )
    assert semantic_previews
    assert all(not item.governed_enrichment_requested for item in semantic_previews)
    assert all(not item.event_type_assignments for item in semantic_previews)
    manifest_path = next((archive_root / "extraction" / "document-policies").glob("*.json"))
    manifest = hybrid_pipeline_policy_manifest_from_bytes(manifest_path.read_bytes())
    resource_pins = {
        item.identity: item.sha256 for item in manifest.pins if item.kind == "model_resource"
    }
    assert resource_pins == {
        "fcoref_v1": fcoref_expected_resource_identity(),
        "nli_deberta_v3_base_v1": nli_expected_resource_identity(),
        "qanom_nominalization_v1": qanom_expected_resource_identity(),
        "stanza_english_v1": stanza_expected_resource_identity(),
    }

    ledger_path = saved_pdf_checkpoint.root / "state" / "kotekomi.db"
    with sqlite_ledger_transaction(ledger_path) as repository:
        model_run_ids = tuple(item.id for item in repository.list_model_runs())
        ingestion = repository.list_ingestion_runs()[0]
        assert ingestion.analysis_run_id is not None
        analysis = repository.get_analysis_run(ingestion.analysis_run_id)
        planned_items = repository.list_planned_items_for_analysis_run(ingestion.analysis_run_id)
        item_attempts = repository.list_analysis_item_attempts_for_items(
            tuple(item.id for item in planned_items)
        )
    assert analysis is not None
    assert analysis.state is AnalysisRunState.COMPLETE
    assert {item.model_run_id for item in item_attempts if item.model_run_id is not None} == set(
        model_run_ids
    )
    archive = LocalArchiveStore(archive_root)
    receipt_by_unit = {receipt.analysis_unit_id: receipt for receipt in receipts}
    expected_attempts: set[tuple[str, str, str]] = set()
    for item in planned_items:
        for stage in receipt_by_unit[item.analysis_unit_id].stages:
            assert stage.output_id is not None
            output_path = archive_root / archive.ingestion_evidence_path(
                stage.stage_id.value, stage.output_id
            )
            ids = cast(list[str], json.loads(output_path.read_bytes()).get("model_run_ids", []))
            expected_attempts.update((item.id, stage.stage_id.value, run_id) for run_id in ids)
    assert {
        (item.planned_item_id, item.execution_role, item.model_run_id) for item in item_attempts
    } == expected_attempts


def test_saved_pdf_checkpoint_accounts_for_every_release_region(
    saved_pdf_paragraphs: tuple[ParagraphInput, ...],
) -> None:
    _check_release_coverage(saved_pdf_paragraphs)


@pytest.mark.parametrize("change", ["shifted-date", "omitted-date", "unrouted-date"])
def test_release_region_accounting_rejects_changed_date(
    saved_pdf_paragraphs: tuple[ParagraphInput, ...], change: str
) -> None:
    bundle = saved_pdf_paragraphs[0].bundle
    assert bundle is not None
    (date,) = [p for p in saved_pdf_paragraphs if p.text.endswith("March 18, 2025")]
    if change == "unrouted-date":
        damaged = tuple(p for p in saved_pdf_paragraphs if p != date)
    else:
        remaining = tuple(node for node in bundle.nodes if node.id != date.paragraph_node_id)
        if change == "shifted-date":
            (node,) = [node for node in bundle.nodes if node.id == date.paragraph_node_id]
            remaining = (*remaining, node.model_copy(update={"order_index": node.order_index + 1}))
        altered = bundle.model_copy(update={"nodes": remaining})
        damaged = tuple(replace(p, bundle=altered) for p in saved_pdf_paragraphs)
    with pytest.raises(AssertionError, match="March 18, 2025"):
        _check_release_coverage(damaged)


def test_release_date_guard_checks_unrouted_date_even_if_heading_was_routed(
    saved_pdf_paragraphs: tuple[ParagraphInput, ...],
) -> None:
    heading_text = "For Immediate Release"
    bundle = saved_pdf_paragraphs[0].bundle
    assert bundle is not None
    views = {view.id: view.text for view in bundle.text_views}
    (heading,) = (
        node
        for node in bundle.nodes
        if views[node.text_view_id][node.start_char : node.end_char] == heading_text
    )
    (date,) = [p for p in saved_pdf_paragraphs if p.text == "March 18, 2025"]
    wrong_heading = replace(date, paragraph_node_id=heading.id, text=heading_text)
    without_heading = tuple(p for p in saved_pdf_paragraphs if p.paragraph_node_id != heading.id)
    with pytest.raises(AssertionError, match=heading_text):
        _check_release_coverage((*without_heading, wrong_heading))
    with pytest.raises(AssertionError, match="March 18, 2025"):
        _check_release_coverage((*tuple(p for p in without_heading if p != date), wrong_heading))


def test_saved_pdf_checkpoint_supports_bounded_inspection_commands(
    saved_pdf_checkpoint: SavedPdfCheckpoint,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_args = ["--config", str(saved_pdf_checkpoint.root / "kotekomi.toml")]
    archive_root = saved_pdf_checkpoint.root / "state" / "archive"
    coverage_path = next((archive_root / "extraction" / "document-coverage").glob("*.json"))
    report = hybrid_document_coverage_report_from_bytes(coverage_path.read_bytes())
    ledger_path = saved_pdf_checkpoint.root / "state" / "kotekomi.db"
    with sqlite_ledger_transaction(ledger_path) as repository:
        (ingestion,) = repository.list_ingestion_runs()
        model_run_count = len(repository.list_model_runs())
    run_args = ["--ingestion-run", ingestion.id]

    assert main([*config_args, "ingestions", "show", ingestion.id, "--format", "json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["ingestion_run_id"] == ingestion.id
    assert summary["analysis_state"] == "complete"
    assert summary["required_paragraph_count"] == report.required_paragraph_count
    assert summary["model_run_count"] == model_run_count
    assert "source_text" not in summary

    assert main([*config_args, "ingestions", "artifacts", ingestion.id, "--format", "jsonl"]) == 0
    evidence = tuple(json.loads(line) for line in capsys.readouterr().out.splitlines() if line)
    assert any(item["record_type"] == "HybridDocumentCoverageReport" for item in evidence)
    assert any(item["record_type"] == "ModelRunOutput" for item in evidence)

    assert (
        main(
            [
                *config_args,
                "model",
                "runs",
                *run_args,
                "--limit",
                str(model_run_count),
                "--format",
                "json",
            ]
        )
        == 0
    )
    model_history = json.loads(capsys.readouterr().out)
    assert len(model_history["model_runs"]) == model_run_count

    assert main([*config_args, "extraction", "traces", *run_args, "--format", "jsonl"]) == 0
    traces = tuple(json.loads(line) for line in capsys.readouterr().out.splitlines() if line)
    assert traces
    assert all(item["authority"] == "derived_diagnostic" for item in traces)


@pytest.mark.parametrize(
    "fault",
    ("legacy-missing-preview", "missing-preview", "malformed-preview", "missing-parent"),
)
def test_artifact_inspection_distinguishes_legacy_absence_from_invalid_evidence(
    saved_pdf_checkpoint: SavedPdfCheckpoint,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    fault: str,
    request: pytest.FixtureRequest,
) -> None:
    saved = (
        cast(SavedPdfCheckpoint, request.getfixturevalue("legacy_saved_pdf_checkpoint"))
        if fault == "legacy-missing-preview"
        else saved_pdf_checkpoint
    )
    config = _copy_saved_pdf_checkpoint(saved, tmp_path)
    state = tmp_path / "state"
    extraction = state / "archive" / "extraction"
    (preview,) = (extraction / "entity-reconciliation-previews").glob("*.json")
    (report_path,) = (extraction / "document-coverage").glob("*.json")
    report = hybrid_document_coverage_report_from_bytes(report_path.read_bytes())
    with sqlite_ledger_transaction(state / "kotekomi.db") as repository:
        (run,) = repository.list_ingestion_runs()
        assert (run.document_reconciliation_policy_id is None) == (
            fault == "legacy-missing-preview"
        )
        assert run.ingestion_change_set_id is not None
        change_set = repository.get_ingestion_change_set(run.ingestion_change_set_id)
    assert change_set is not None
    assert change_set.proposed_change_ids == report.proposed_change_ids

    expected_error = (
        "Ingestion HP-9 reconciliation evidence is missing.\n"
        if fault == "missing-preview"
        else None
    )
    if fault == "malformed-preview":
        preview.write_bytes(b"invalid Preview")
        expected_error = "HP-9 Preview is not valid JSON.\n"
    else:
        preview.unlink()
    if fault == "missing-parent":
        parent = sorted((extraction / "standing-fact-plans").glob("*.json"))[0]
        parent.unlink()
        expected_error = f"[Errno 2] No such file or directory: '{parent}'\n"

    code = main(["--config", str(config), "ingestions", "artifacts", run.id, "--format", "jsonl"])
    output = capsys.readouterr()
    if expected_error is None:
        assert code == 0
        assert not output.err
        record_types = {json.loads(line)["record_type"] for line in output.out.splitlines()}
        assert "HybridDocumentCoverageReport" in record_types
        assert "DocumentEntityReconciliationPreview" not in record_types
        assert "ReconciledDocumentProposalPlan" not in record_types
    else:
        assert code == 1
        assert not output.out
        assert output.err == expected_error


def test_paragraph_reports_saved_context_exclusions(
    saved_pdf_checkpoint: SavedPdfCheckpoint,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    saved_state = saved_pdf_checkpoint.root / "state"
    archive = saved_state / "archive"
    ledger_path = tmp_path / "kotekomi.db"
    shutil.copyfile(saved_state / "kotekomi.db", ledger_path)
    config = tmp_path / "kotekomi.toml"
    config.write_text(
        f'ledger_path = "{ledger_path.name}"\narchive_path = "{archive.as_posix()}"\n'
        '[processing]\nrepresentation_policy_version = "deposited-source-v1"\n'
    )

    def archive_digests() -> dict[Path, str]:
        return {
            path: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in archive.rglob("*")
            if path.is_file()
        }

    original_archive = archive_digests()
    extraction = archive / "extraction"
    (coverage_path,) = (extraction / "document-coverage").glob("*.json")
    coverage = hybrid_document_coverage_report_from_bytes(coverage_path.read_bytes())
    first, second, *_ = coverage.records
    receipt_dir = extraction / "paragraph-receipts"
    receipt_path = receipt_dir / f"{first.receipt_id}.json"
    manifest_id = hybrid_paragraph_receipt_from_bytes(receipt_path.read_bytes()).context_manifest_id
    sibling_id = hybrid_paragraph_receipt_from_bytes(
        (receipt_dir / f"{second.receipt_id}.json").read_bytes()
    ).context_manifest_id
    with sqlite_ledger_transaction(ledger_path, create=False) as repository:
        (run,) = repository.list_ingestion_runs()
        bundle = repository.get_document_representation_bundle(coverage.representation_id)
        assert bundle is not None
        manifest = load_context_manifest(manifest_id, repository, verified_bundle=bundle)
        sibling = load_context_manifest(sibling_id, repository, verified_bundle=bundle)
    assert first.paragraph_node_id != second.paragraph_node_id
    assert manifest.id != sibling.id
    assert len(manifest.excluded_candidates) == len(sibling.excluded_candidates) == 2
    nodes = {node.id: node for node in bundle.nodes}
    views = {view.id: view for view in bundle.text_views}
    args = [
        "--config",
        str(config),
        "ingestions",
        "paragraph",
        run.id,
        "--node",
        first.paragraph_node_id,
        "--phase",
        "hp1_mentions",
    ]
    before = ledger_path.read_bytes()
    assert main(args) == 0
    plain = capsys.readouterr()
    assert plain.err == ""
    assert main([*args, "--context-exclusions"]) == 0
    shown = capsys.readouterr()
    assert shown.err == ""
    payload = json.loads(shown.out)
    exclusions = payload.pop("context_exclusions")
    assert payload == json.loads(plain.out)
    assert exclusions["manifest_id"] == manifest_id
    assert exclusions["manifest_digest"] == manifest.manifest_digest
    assert [item["node_id"] for item in exclusions["regions"]] == [
        item.candidate.node_id for item in manifest.excluded_candidates
    ]
    for item in exclusions["regions"]:
        node = nodes[item["node_id"]]
        assert node.node_type == "furniture"
        assert item["reason_code"] == "furniture_excluded"
        assert item["text_view_id"] == node.text_view_id
        assert item["source_region_ids"] == list(node.source_region_ids)
        assert item["span"] == {
            "start": node.start_char,
            "end": node.end_char,
            "text": views[node.text_view_id].text[node.start_char : node.end_char],
        }

    assert ledger_path.read_bytes() == before
    with sqlite3.connect(ledger_path) as connection:
        (guard_sql,) = connection.execute(
            "SELECT sql FROM sqlite_master "
            "WHERE name = 'immutable_context_manifest_artifacts_no_update'"
        ).fetchone()
        connection.execute("DROP TRIGGER immutable_context_manifest_artifacts_no_update")
        connection.execute(
            "UPDATE context_manifest_artifacts SET payload_json = "
            "(SELECT payload_json FROM context_manifest_artifacts WHERE id = ?) WHERE id = ?",
            (sibling_id, manifest_id),
        )
        connection.execute(guard_sql)
    misfiled_state = ledger_path.read_bytes()
    assert main([*args, "--context-exclusions"]) == 1
    refused = capsys.readouterr()
    assert not refused.out
    assert "ContextManifest artifact does not match the requested ID" in refused.err
    assert ledger_path.read_bytes() == misfiled_state
    assert archive_digests() == original_archive


@pytest.mark.parametrize("artifact", ("coverage", "receipt"))
def test_artifact_inspection_reports_the_evidence_it_replayed(
    saved_pdf_checkpoint: SavedPdfCheckpoint,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    artifact: str,
) -> None:
    config = _copy_saved_pdf_checkpoint(saved_pdf_checkpoint, tmp_path)
    state = tmp_path / "state"
    extraction = state / "archive" / "extraction"
    (report_path,) = (extraction / "document-coverage").glob("*.json")
    report_bytes = report_path.read_bytes()
    report = hybrid_document_coverage_report_from_bytes(report_bytes)
    with sqlite_ledger_transaction(state / "kotekomi.db") as repository:
        (run,) = repository.list_ingestion_runs()
        assert run.ingestion_change_set_id is not None
        change_set = repository.get_ingestion_change_set(run.ingestion_change_set_id)
    assert change_set is not None
    if artifact == "coverage":
        evidence_path = report_path
        evidence_id = report.id
        expected_sha256 = change_set.coverage_report_digest
        reader = "read_hybrid_document_coverage_report"
        replacement = b"invalid replacement coverage report"
        expected_error = "Ingestion coverage report is missing from the Archive.\n"
    else:
        record = report.records[0]
        evidence_id = record.receipt_id
        expected_sha256 = record.receipt_sha256
        evidence_path = extraction / "paragraph-receipts" / f"{evidence_id}.json"
        reader = "read_hybrid_paragraph_receipt"
        receipt = hybrid_paragraph_receipt_from_bytes(evidence_path.read_bytes())
        first, *rest = receipt.stages
        changed = first.model_copy(update={"diagnostics": ("changed_after_read",)})
        replacement = canonical_hybrid_paragraph_receipt_bytes(
            receipt.model_copy(update={"stages": (changed, *rest)})
        )
        expected_error = "Stored Hybrid coverage no longer matches its Paragraph Receipts.\n"
    assert hashlib.sha256(evidence_path.read_bytes()).hexdigest() == expected_sha256
    assert hashlib.sha256(replacement).hexdigest() != expected_sha256
    command = ["--config", str(config), "ingestions", "artifacts", run.id, "--format", "jsonl"]
    read = getattr(LocalArchiveStore, reader)

    def swap_after_read(archive: LocalArchiveStore, artifact_id: str) -> bytes:
        payload = cast(bytes, read(archive, artifact_id))
        if artifact_id == evidence_id:
            evidence_path.write_bytes(replacement)
        return payload

    with monkeypatch.context() as patch:
        patch.setattr(LocalArchiveStore, reader, swap_after_read)
        assert main(command) == 0
    output = capsys.readouterr()
    assert not output.err
    rows = (json.loads(line) for line in output.out.splitlines())
    (row,) = (item for item in rows if item["record_id"] == evidence_id)
    assert row["sha256"] == expected_sha256
    assert evidence_path.read_bytes() == replacement

    assert main(command) == 1
    output = capsys.readouterr()
    assert not output.out
    assert output.err == expected_error


def test_saved_pdf_checkpoint_replays_every_hybrid_stage(
    saved_pdf_checkpoint: SavedPdfCheckpoint,
    saved_pdf_paragraphs: tuple[ParagraphInput, ...],
) -> None:
    ledger_path = saved_pdf_checkpoint.root / "state" / "kotekomi.db"
    snapshots: list[ParagraphSnapshot] = []
    presenter = create_inspection_session(ledger_path, on_snapshot=snapshots.append)
    presenter.replay_stored(saved_pdf_paragraphs, None)

    assert not presenter.presentation_failed
    final_profiles = {snapshot.ordinal: snapshot.profile for snapshot in snapshots}
    assert len(final_profiles) == len(saved_pdf_paragraphs)
    assert all(
        profile.present_stages == frozenset(stage.value for stage in HYBRID_STAGE_ORDER)
        for profile in final_profiles.values()
    )


def test_standing_fact_replay_uses_the_hp6_checked_by_its_parent_plan(
    saved_pdf_checkpoint: SavedPdfCheckpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kotekomi_application.hybrid_proposed_changes import hybrid_proposal_plan_from_bytes
    from kotekomi_application.hybrid_standing_facts import (
        load_standing_fact_plan,
        standing_fact_plan_from_bytes,
    )

    state = saved_pdf_checkpoint.root / "state"
    archive = LocalArchiveStore(state / "archive")
    plan_path = min((archive.archive_root / "extraction/standing-fact-plans").glob("*.json"))
    plan = standing_fact_plan_from_bytes(plan_path.read_bytes())
    parent = hybrid_proposal_plan_from_bytes(archive.read_hybrid_proposal_plan(plan.parent_plan_id))
    read = archive.read_hybrid_event_semantics_preview
    consumed = False

    def read_then_replace(preview_id: str) -> tuple[bytes, HybridEventSemanticsPreview]:
        nonlocal consumed
        payload, preview = read(preview_id)
        if preview_id == parent.parent_preview_id:
            if consumed:
                payload += b" "
                preview = hybrid_event_semantics_preview_from_bytes(payload)
            consumed = True
        return payload, preview

    monkeypatch.setattr(archive, "read_hybrid_event_semantics_preview", read_then_replace)
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        assert load_standing_fact_plan(plan.id, ledger, archive) == plan
        with pytest.raises(ValueError, match="does not use canonical encoding"):
            load_standing_fact_plan(plan.id, ledger, archive)


def test_standing_fact_replay_uses_the_bundle_checked_by_its_parent_plan(
    saved_pdf_checkpoint: SavedPdfCheckpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kotekomi_application.hybrid_proposed_changes import load_hybrid_proposal_plan
    from kotekomi_application.hybrid_standing_facts import (
        load_standing_fact_plan,
        standing_fact_plan_from_bytes,
    )

    state = saved_pdf_checkpoint.root / "state"
    archive = LocalArchiveStore(state / "archive")
    plan_path = min((archive.archive_root / "extraction/standing-fact-plans").glob("*.json"))
    plan = standing_fact_plan_from_bytes(plan_path.read_bytes())
    bundle_reads = 0

    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        read = ledger.get_document_representation_bundle

        def observe(representation_id: str) -> DocumentRepresentationBundle | None:
            nonlocal bundle_reads
            bundle_reads += 1
            return read(representation_id)

        monkeypatch.setattr(ledger, "get_document_representation_bundle", observe)
        load_hybrid_proposal_plan(plan.parent_plan_id, ledger, archive)
        parent_read_count = bundle_reads
        assert parent_read_count > 0
        bundle_reads = 0

        assert load_standing_fact_plan(plan.id, ledger, archive) == plan
        assert bundle_reads == parent_read_count


def test_user_ingest_persists_a_completed_model_run_after_clock_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    config_path = write_fixture_ingestion_config(tmp_path)
    real_now = UtcModelRunClock.now
    send = FixtureModelTaskRuntime.run_model_task
    calls: list[str] = []
    first_reply: list[tuple[ModelTaskRequest, ModelTaskResponse]] = []
    rewind_next_read = False

    def send_then_rewind(
        self: FixtureModelTaskRuntime, task: ModelTaskRequest
    ) -> ModelTaskResponse:
        nonlocal rewind_next_read
        response = send(self, task)
        calls.append(task.extraction_task_id)
        if not first_reply and task.execution_spec.schema_id in {
            "event_head_judgment_text_v2",
            "event_verb_role_text_v1",
            "event_binary_semantic_text_v1",
        }:
            first_reply.append((task, response))
            rewind_next_read = True
        return response

    def read_clock(self: UtcModelRunClock) -> datetime:
        nonlocal rewind_next_read
        observed = real_now(self)
        if rewind_next_read:
            rewind_next_read = False
            return observed - timedelta(hours=1)
        return observed

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", send_then_rewind)
    monkeypatch.setattr(UtcModelRunClock, "now", read_clock)
    stderr = StringIO()
    assert (
        ingest_user_file(
            config_path=config_path,
            source_file_path=FIXTURE_PATH.with_name("took-charge.pdf"),
            source_url="https://example.test/articles/clock-rollback",
            stdout=StringIO(),
            stderr=stderr,
        )
        == 0
    )
    assert stderr.getvalue() == ""
    assert "ModelRun wall clock moved backwards" in caplog.text
    ((task, response),) = first_reply
    assert calls.count(task.extraction_task_id) == 1
    with sqlite_ledger_transaction(tmp_path / "state" / "kotekomi.db") as ledger:
        (model_run,) = ledger.list_model_runs_for_task(task.extraction_task_id)
        (ingestion,) = ledger.list_ingestion_runs()
        assert ingestion.status is IngestionRunStatus.CAPTURED
        assert ingestion.analysis_run_id is not None
        analysis = ledger.get_analysis_run(ingestion.analysis_run_id)
        assert analysis is not None
        assert analysis.state is AnalysisRunState.COMPLETE
    assert model_run.status is ModelRunStatus.SUCCEEDED
    assert model_run.execution_receipt is not None
    assert model_run.execution_receipt["rendered_input_digest"] == task.rendered_input_digest
    assert model_run.completed_at >= model_run.started_at
    assert model_run.raw_output_artifact_id == model_run.id
    raw_path = tmp_path / "state" / "archive" / "model-runs" / f"{model_run.id}.json"
    assert raw_path.read_bytes() == response.raw_output


def test_cli_named_source_context_qualification_pins_work_and_reuses_retry(
    saved_pdf_checkpoint: SavedPdfCheckpoint,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from kotekomi_application.hybrid_document_orchestration import (
        ValidatedHybridParagraphReceipt,
        load_hybrid_pipeline_policy_manifest,
        named_source_policy,
    )
    from kotekomi_application.ingestion_inspection_reader import load_committed_paragraph_receipts

    config = _copy_saved_pdf_checkpoint(saved_pdf_checkpoint, tmp_path)
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")
    ledger_path = state / "kotekomi.db"
    command = ["--config", str(config), "ingest", str(PDF_FIXTURE_PATH), "--url", PDF_SOURCE_URL]
    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        (initial,) = ledger.list_ingestion_runs()
        original = load_committed_paragraph_receipts(initial.id, ledger, archive)
        baseline_models = len(ledger.list_model_runs())
        original_bytes = tuple(
            archive.read_hybrid_paragraph_receipt(v.receipt.id) for v in original
        )
        assert (
            named_source_policy(
                load_hybrid_pipeline_policy_manifest(
                    original[0].receipt.policy_manifest_id, archive
                )
            )
            is None
        )

    runs: list[tuple[ValidatedHybridParagraphReceipt, ...]] = []
    counts: list[int] = []
    for flags in (["--named-source-context"], ["--named-source-context"], []):
        assert main([*command, *flags]) == 0
        output = capsys.readouterr()
        assert not output.err
        run_id = output.out.splitlines()[0].removeprefix("Ingestion run: ")
        with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
            runs.append(load_committed_paragraph_receipts(run_id, ledger, archive))
            counts.append(len(ledger.list_model_runs()))
    first, retry, off = runs
    assert counts[0] > baseline_models and counts[1] == counts[2] == counts[0]
    assert len(first) == len(retry) == len(off) == len(original)
    assert [v.receipt for v in first] == [v.receipt for v in retry]
    assert [v.receipt for v in original] == [v.receipt for v in off]
    assert all(
        v.receipt.input_fingerprint != old.receipt.input_fingerprint
        for old, v in zip(original, first, strict=True)
    )
    assert (
        named_source_policy(
            load_hybrid_pipeline_policy_manifest(first[0].receipt.policy_manifest_id, archive)
        )
        == "named_source_context_v2"
    )
    assert (
        tuple(archive.read_hybrid_paragraph_receipt(v.receipt.id) for v in original)
        == original_bytes
    )
    with pytest.raises(SystemExit) as help_exit:
        main(["ingest", "--help"])
    assert help_exit.value.code == 0
    assert "--named-source-context" in capsys.readouterr().out


def test_user_ingestion_selects_contextual_receipts_without_changing_static_work(
    saved_pdf_checkpoint: SavedPdfCheckpoint,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kotekomi_application.hybrid_document_orchestration import (
        HybridDocumentClosureInput,
        HybridDocumentCoverageReport,
        HybridParagraphContextPacket,
        HybridParagraphWork,
        close_hybrid_document_ingestion,
        load_hybrid_document_coverage_report,
        load_hybrid_pipeline_policy_manifest,
        read_validated_hybrid_paragraph_receipt,
    )
    from kotekomi_application.ingestion_inspection import HybridParagraphProgress

    config = _copy_saved_pdf_checkpoint(saved_pdf_checkpoint, tmp_path)
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")
    receipt_dir = state / "archive/extraction/paragraph-receipts"
    original_bytes = {file.name: file.read_bytes() for file in receipt_dir.glob("*.json")}
    (coverage_file,) = (state / "archive/extraction/document-coverage").glob("*.json")
    legacy_report = hybrid_document_coverage_report_from_bytes(coverage_file.read_bytes())
    old = legacy_report.records[0]
    baseline_receipt = hybrid_paragraph_receipt_from_bytes(original_bytes[f"{old.receipt_id}.json"])
    with sqlite_ledger_transaction(state / "kotekomi.db") as ledger:
        before_runs = len(ledger.list_model_runs())
    completed: list[tuple[HybridParagraphProgress, HybridDocumentCoverageReport, int]] = []

    for semantic_tag in ("packet-a", "packet-b", "packet-a", None):
        progress: list[HybridParagraphProgress] = []

        def select(
            work: HybridParagraphWork, semantic_tag: str | None = semantic_tag
        ) -> HybridParagraphContextPacket | None:
            if semantic_tag is None or work.ordinal:
                return None
            return HybridParagraphContextPacket(
                work_input_fingerprint=work.input_fingerprint,
                semantic_packet_sha256=hashlib.sha256(semantic_tag.encode()).hexdigest(),
            )

        err = StringIO()
        assert (
            ingest_user_file(
                config_path=config,
                source_file_path=PDF_FIXTURE_PATH,
                source_url=PDF_SOURCE_URL,
                paragraph_context_packet=select,
                paragraph_progress=progress.append,
                stdout=StringIO(),
                stderr=err,
            )
            == 0
        ), err.getvalue()
        first = progress[0]
        assert first.receipt.input_fingerprint == baseline_receipt.input_fingerprint
        assert first.receipt.policy_manifest_id == baseline_receipt.policy_manifest_id
        if semantic_tag is not None:
            assert first.receipt.id != baseline_receipt.id
        with sqlite_ledger_transaction(state / "kotekomi.db") as ledger:
            run = ledger.get_ingestion_run(first.checkpoint.ingestion_run_id)
            assert run is not None and run.ingestion_change_set_id and run.analysis_run_id
            change_set = ledger.get_ingestion_change_set(run.ingestion_change_set_id)
            assert change_set is not None
            records = tuple(ledger.list_ingestion_paragraph_checkpoints(run.id))
            report_file = next(
                path
                for path in (state / "archive/extraction/document-coverage").glob("*.json")
                if hashlib.sha256(path.read_bytes()).hexdigest()
                == change_set.coverage_report_digest
            )
            report = load_hybrid_document_coverage_report(report_file.stem, ledger, archive)
            assert tuple((r.receipt_id, r.receipt_sha256) for r in report.records) == tuple(
                (c.receipt_id, c.receipt_sha256) for c in records
            )
            planned = ledger.list_planned_items_for_analysis_run(run.analysis_run_id)
            assert (
                next(
                    x for x in planned if x.analysis_unit_id == first.receipt.analysis_unit_id
                ).input_fingerprint
                == first.receipt.execution_fingerprint
            )
            completed.append((first, report, len(ledger.list_model_runs())))
    a, b, a_again, legacy = completed
    # Context-only misses must not re-run HP1 or choose new local mention IDs.
    assert all(
        item[0].receipt.stages[0].output_id == baseline_receipt.stages[0].output_id
        and item[0].receipt.stages[0].output_sha256 == baseline_receipt.stages[0].output_sha256
        for item in (a, b, a_again)
    )
    assert all(item[0].receipt.stages[0].disposition.value == "reused" for item in (a, b))
    assert a[0].receipt.id != b[0].receipt.id
    assert a[0].receipt.id == a_again[0].receipt.id
    assert legacy[0].receipt == baseline_receipt
    assert not a[0].receipt_reused and not b[0].receipt_reused
    assert a_again[0].receipt_reused and legacy[0].receipt_reused
    assert a[1] == a_again[1] and a[1] != b[1] and legacy[1] == legacy_report
    assert before_runs < a[2] < b[2] == a_again[2] == legacy[2]
    assert {name: (receipt_dir / name).read_bytes() for name in original_bytes} == original_bytes
    assert "context_packet" not in json.loads(original_bytes[f"{old.receipt_id}.json"])
    assert a[0].receipt.schema_version == "hybrid_paragraph_receipt_v2"
    assert b[0].receipt.schema_version == "hybrid_paragraph_receipt_v2"
    assert baseline_receipt.schema_version == "hybrid_paragraph_receipt_v1"
    assert a[0].receipt.context_packet is not None
    assert b[0].receipt.context_packet is not None
    manifest = load_hybrid_pipeline_policy_manifest(baseline_receipt.policy_manifest_id, archive)
    work = manifest.work_items[0]

    with sqlite_ledger_transaction(state / "kotekomi.db") as ledger:
        wrong_packet = a[0].receipt.context_packet.model_copy(
            update={"work_input_fingerprint": "0" * 64}
        )
        with pytest.raises(ValueError, match="outside its static Work"):
            read_validated_hybrid_paragraph_receipt(
                manifest=manifest,
                work=work,
                ledger=ledger,
                archive=archive,
                context_packet=wrong_packet,
            )
        for malformed in (
            a[0].receipt.context_packet.model_copy(update={"schema_version": "unknown"}),
            a[0].receipt.context_packet.model_copy(update={"semantic_packet_sha256": "bad"}),
        ):
            with pytest.raises(ValueError):
                read_validated_hybrid_paragraph_receipt(
                    manifest=manifest,
                    work=work,
                    ledger=ledger,
                    archive=archive,
                    context_packet=malformed,
                )

        # A selected receipt with a lost stage is corrupt, not a variant miss.
        def missing_stage(_preview_id: str) -> bytes:
            raise FileNotFoundError("missing selected fixture stage")

        with monkeypatch.context() as patch:
            patch.setattr(archive, "read_hybrid_extraction_preview", missing_stage)
            with pytest.raises(FileNotFoundError, match="missing selected fixture stage"):
                read_validated_hybrid_paragraph_receipt(
                    manifest=manifest,
                    work=work,
                    ledger=ledger,
                    archive=archive,
                    context_packet=a[0].receipt.context_packet,
                )

        # A correctly encoded foreign variant at the selected path must not
        # satisfy either a cache hit or the immutable coverage binding.
        read = archive.read_hybrid_paragraph_receipt

        def substitute(receipt_id: str) -> bytes:
            return read(b[0].receipt.id if receipt_id == a[0].receipt.id else receipt_id)

        with monkeypatch.context() as patch:
            patch.setattr(archive, "read_hybrid_paragraph_receipt", substitute)
            with pytest.raises(ValueError, match="selected Archive path"):
                read_validated_hybrid_paragraph_receipt(
                    manifest=manifest,
                    work=work,
                    ledger=ledger,
                    archive=archive,
                    context_packet=a[0].receipt.context_packet,
                )
            with pytest.raises(ValueError, match="no longer matches its Paragraph Receipts"):
                load_hybrid_document_coverage_report(a[1].id, ledger, archive)
        # Even a fully valid existing report from the same static work cannot
        # substitute the actual receipts selected and committed by another Run.
        run_b = ledger.get_ingestion_run(b[0].checkpoint.ingestion_run_id)
        assert run_b is not None and run_b.source_id and run_b.document_id
        assert run_b.representation_id and run_b.provenance_activity_id
        assert run_b.normalized_source_url and run_b.completed_at
        with pytest.raises(ValueError, match="differs from its Run's committed receipts"):
            close_hybrid_document_ingestion(
                HybridDocumentClosureInput(
                    ingestion_run_id=run_b.id,
                    source_id=run_b.source_id,
                    document_id=run_b.document_id,
                    representation_id=run_b.representation_id,
                    capture_provenance_activity_id=run_b.provenance_activity_id,
                    normalized_source_url=run_b.normalized_source_url,
                    report_id=a[1].id,
                    analysis_origin=IngestionChangeSetOrigin.REUSED,
                    closed_at=run_b.completed_at,
                ),
                ledger=ledger,
                archive=archive,
            )
        assert ledger.get_ingestion_run(run_b.id) == run_b
        assert load_hybrid_document_coverage_report(a[1].id, ledger, archive) == a[1]
        assert load_hybrid_document_coverage_report(b[1].id, ledger, archive) == b[1]
        assert not ledger.list_assertions()


def test_fresh_context_variant_pins_first_hp1_and_reuses_even_without_v1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kotekomi_application.hybrid_document_orchestration import (
        HybridParagraphContextPacket,
        HybridParagraphWork,
        load_hybrid_pipeline_policy_manifest,
        read_static_mention_receipt,
        static_mention_receipt_binding_from_bytes,
        static_mention_receipt_binding_id,
    )
    from kotekomi_application.ingestion_inspection import HybridParagraphProgress

    config = write_fixture_ingestion_config(tmp_path)
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")
    fixture = FIXTURE_PATH.with_name("took-charge.pdf")
    completed: list[HybridParagraphProgress] = []
    for tag in ("first-context", "changed-context", None):
        progress: list[HybridParagraphProgress] = []

        def select(
            work: HybridParagraphWork, tag: str | None = tag
        ) -> HybridParagraphContextPacket | None:
            if tag is None or work.ordinal:
                return None
            return HybridParagraphContextPacket(
                work_input_fingerprint=work.input_fingerprint,
                semantic_packet_sha256=hashlib.sha256(tag.encode()).hexdigest(),
            )

        err = StringIO()
        assert (
            ingest_user_file(
                config_path=config,
                source_file_path=fixture,
                source_url="https://example.test/first-context",
                paragraph_context_packet=select,
                paragraph_progress=progress.append,
                stdout=StringIO(),
                stderr=err,
            )
            == 0
        ), err.getvalue()
        completed.append(progress[0])
    a, b, v1 = completed
    assert len({x.receipt.id for x in completed}) == 3
    assert len({x.receipt.stages[0].output_id for x in completed}) == 1
    assert len({x.receipt.stages[0].output_sha256 for x in completed}) == 1
    assert a.receipt.stages[0].disposition.value == "created"
    assert (
        b.receipt.stages[0].disposition.value == v1.receipt.stages[0].disposition.value == "reused"
    )
    assert not any(x.receipt_reused for x in completed)
    manifest = load_hybrid_pipeline_policy_manifest(a.receipt.policy_manifest_id, archive)
    work = manifest.work_items[0]
    binding_id = static_mention_receipt_binding_id(work.input_fingerprint)
    binding_bytes = archive.read_static_mention_receipt_binding(binding_id)
    binding = static_mention_receipt_binding_from_bytes(binding_bytes)
    assert binding.receipt_id == a.receipt.id
    assert binding.receipt_sha256 == a.checkpoint.receipt_sha256
    assert binding.mention_preview_id == a.receipt.stages[0].output_id
    assert binding.mention_preview_sha256 == a.receipt.stages[0].output_sha256
    from typing import Any

    from kotekomi_application import hybrid_document_orchestration as orchestration

    checked: list[str] = []
    verify = orchestration.verify_hp1_raw_execution_custody

    def count_verify(*args: Any, **kwargs: Any) -> Any:
        checked.append(args[1].id)
        return verify(*args, **kwargs)

    with sqlite_ledger_transaction(state / "kotekomi.db") as ledger:
        with monkeypatch.context() as count:
            count.setattr(orchestration, "verify_hp1_raw_execution_custody", count_verify)
            original = read_static_mention_receipt(
                manifest=manifest, work=work, ledger=ledger, archive=archive
            )
        assert checked == [a.receipt.id]
        assert original is not None and original[0].receipt == a.receipt
        hp1 = original[0].stage_outputs[a.receipt.stages[0].stage_id]
        assert isinstance(hp1, HybridExtractionPreview)
        for case, update in (
            (
                "different Work",
                {
                    "id": static_mention_receipt_binding_id("0" * 64),
                    "work_input_fingerprint": "0" * 64,
                },
            ),
            ("no longer matches", {"receipt_sha256": "0" * 64}),
            ("differs from its verified HP1", {"mention_preview_id": "hxp_" + "0" * 24}),
        ):
            forged = binding.model_copy(update=update)
            raw = (
                json.dumps(
                    forged.model_dump(mode="json"),
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                + "\n"
            ).encode()

            def binding_overlay(_id: str, raw: bytes = raw) -> bytes:
                return raw

            with monkeypatch.context() as patch:
                patch.setattr(archive, "read_static_mention_receipt_binding", binding_overlay)
                with pytest.raises(ValueError, match=case):
                    read_static_mention_receipt(
                        manifest=manifest, work=work, ledger=ledger, archive=archive
                    )

        model_id = next(
            model_id
            for model_id in hp1.model_run_ids
            if (run := ledger.get_model_run(model_id)) is not None
            and run.runtime_identity != "in_process:gliner"
        )
        read_run = ledger.get_model_run
        run = read_run(model_id)
        assert run is not None
        changed = run.model_copy(
            update={"model_identity": {**run.model_identity, "name": "foreign-fixture-model"}}
        )

        def foreign_run(record_id: str) -> ModelRun | None:
            return changed if record_id == model_id else read_run(record_id)

        with monkeypatch.context() as patch:
            patch.setattr(ledger, "get_model_run", foreign_run)
            with pytest.raises(ValueError, match="exact source or execution policy"):
                read_static_mention_receipt(
                    manifest=manifest, work=work, ledger=ledger, archive=archive
                )
        # A genuine foreign response with a matching edited row hash is still
        # not the original model response retained in the HP1 trace.
        foreign = next(
            item
            for item in ledger.list_model_runs()
            if item.id != run.id
            and item.runtime_identity == run.runtime_identity
            and item.output_digest is not None
            and item.output_digest != run.output_digest
        )
        foreign_raw = archive.read_model_run_output(foreign.id)
        assert hashlib.sha256(foreign_raw).hexdigest() == foreign.output_digest
        rewritten = run.model_copy(update={"output_digest": foreign.output_digest})
        read_raw = archive.read_model_run_output
        target_id = run.id

        def substituted_run(record_id: str) -> ModelRun | None:
            return rewritten if record_id == target_id else read_run(record_id)

        def substituted_raw(record_id: str) -> bytes:
            return foreign_raw if record_id == target_id else read_raw(record_id)

        with monkeypatch.context() as patch:
            patch.setattr(ledger, "get_model_run", substituted_run)
            patch.setattr(archive, "read_model_run_output", substituted_raw)
            with pytest.raises(ValueError, match="exact retained HP1 execution trace"):
                read_static_mention_receipt(
                    manifest=manifest, work=work, ledger=ledger, archive=archive
                )
        assert not ledger.list_assertions()
    assert archive.read_static_mention_receipt_binding(binding_id) == binding_bytes


@pytest.mark.parametrize("relocated", [False, True], ids=["same-path", "relocated"])
def test_user_ingest_checkpoints_and_reuses_the_complete_hybrid_document(
    saved_pdf_checkpoint: SavedPdfCheckpoint,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    relocated: bool,
) -> None:
    config_path = _copy_saved_pdf_checkpoint(saved_pdf_checkpoint, tmp_path)
    ledger_path = tmp_path / "state" / "kotekomi.db"
    archive_root = tmp_path / "state" / "archive"
    retry_path = PDF_FIXTURE_PATH
    if relocated:
        retry_path = tmp_path / "moved.pdf"
        shutil.copyfile(PDF_FIXTURE_PATH, retry_path)
    coverage_path = next((archive_root / "extraction" / "document-coverage").glob("*.json"))
    coverage_bytes = coverage_path.read_bytes()
    report = hybrid_document_coverage_report_from_bytes(coverage_bytes)
    with sqlite_ledger_transaction(ledger_path) as repository:
        first_task_ids = tuple(item.id for item in repository.list_extraction_tasks())
        first_model_run_ids = tuple(item.id for item in repository.list_model_runs())

    def adapter_must_not_start(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise AssertionError("A fully reused document started an optional extraction Adapter.")

    monkeypatch.setattr(
        "kotekomi_pipelines.hybrid_document_ingestion.GlinerMentionProposer",
        adapter_must_not_start,
    )
    monkeypatch.setattr(
        "kotekomi_pipelines.hybrid_document_ingestion.RefinedEntityLinkingAdapter",
        adapter_must_not_start,
    )
    stage_events: list[HybridParagraphStageProgress] = []
    stdout = StringIO()
    stderr = StringIO()
    assert (
        ingest_user_file(
            config_path=config_path,
            source_file_path=retry_path,
            source_url=PDF_SOURCE_URL,
            stage_progress=stage_events.append,
            stdout=stdout,
            stderr=stderr,
        )
        == 0
    )
    assert stderr.getvalue() == ""
    assert stdout.getvalue().count("(reused)") == report.required_paragraph_count
    assert f"{report.required_paragraph_count} reused" in stdout.getvalue()
    receipt_dir = archive_root / "extraction" / "paragraph-receipts"
    for record in report.records:
        receipt = hybrid_paragraph_receipt_from_bytes(
            (receipt_dir / f"{record.receipt_id}.json").read_bytes()
        )
        phases = tuple(
            (event.stage_id, getattr(event.stage_output, "id", None))
            for event in stage_events
            if event.ordinal == record.ordinal and event.stage_id is not None
        )
        assert phases == tuple((stage.stage_id, stage.output_id) for stage in receipt.stages)
        assert all(output_id is not None for _, output_id in phases)

    with sqlite_ledger_transaction(ledger_path) as repository:
        assert tuple(item.id for item in repository.list_extraction_tasks()) == first_task_ids
        assert tuple(item.id for item in repository.list_model_runs()) == first_model_run_ids
        runs = repository.list_ingestion_runs()
        (capture,) = repository.list_source_captures()
        (capture_provenance,) = (
            activity
            for activity in repository.list_provenance_activities()
            if activity.activity_type == "deposited_source_capture"
        )
        (document,) = repository.list_documents()
        (representation,) = repository.list_document_representations()
        replay_change_sets = tuple(
            repository.get_ingestion_change_set(change_set_id)
            for run in runs
            if (change_set_id := run.ingestion_change_set_id) is not None
        )
    assert all(item is not None for item in replay_change_sets)
    assert {item.analysis_origin for item in replay_change_sets if item is not None} == {
        IngestionChangeSetOrigin.EXECUTED,
        IngestionChangeSetOrigin.REUSED,
    }
    assert {item.coverage_report_digest for item in replay_change_sets if item is not None} == {
        hashlib.sha256(coverage_bytes).hexdigest()
    }
    assert coverage_path.read_bytes() == coverage_bytes
    assert len(runs) == 2
    assert all(run.status is IngestionRunStatus.CAPTURED for run in runs)
    assert {run.requested_path for run in runs} == {str(PDF_FIXTURE_PATH), str(retry_path)}
    assert capture.request_metadata == {
        "local_file_path": str(PDF_FIXTURE_PATH.resolve()),
        "filename": PDF_FIXTURE_PATH.name,
    }
    assert capture_provenance.input_ids == (PDF_SOURCE_URL, str(PDF_FIXTURE_PATH.resolve()))
    assert {run.document_id for run in runs} == {document.id}
    assert {run.representation_id for run in runs} == {representation.id}
    assert runs[0].analysis_run_id == runs[1].analysis_run_id

    paragraph = report.records[0]
    receipt = hybrid_paragraph_receipt_from_bytes(
        (receipt_dir / f"{paragraph.receipt_id}.json").read_bytes()
    )
    stage = receipt.stages[0]
    assert stage.output_id is not None and stage.output_sha256 is not None
    for run in runs:
        evidence_stdout = StringIO()
        with redirect_stdout(evidence_stdout):
            assert (
                main(
                    [
                        "--config",
                        str(config_path),
                        "ingestions",
                        "paragraph",
                        run.id,
                        "--node",
                        paragraph.paragraph_node_id,
                        "--phase",
                        stage.stage_id.value,
                        "--artifact-id",
                        stage.output_id,
                        "--sha256",
                        stage.output_sha256,
                    ]
                )
                == 0
            )
        evidence = json.loads(evidence_stdout.getvalue())
        assert evidence["binding"] == "receipt"
        assert evidence["evidence"]["id"] == stage.output_id


def test_user_ingest_rejects_corrupt_hybrid_checkpoint(
    saved_pdf_checkpoint: SavedPdfCheckpoint,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = _copy_saved_pdf_checkpoint(saved_pdf_checkpoint, tmp_path)
    command = [
        "--config",
        str(config_path),
        "ingest",
        str(PDF_FIXTURE_PATH),
        "--url",
        PDF_SOURCE_URL,
    ]
    receipt_path = next(
        (tmp_path / "state" / "archive" / "extraction" / "paragraph-receipts").glob("*.json")
    )
    receipt = hybrid_paragraph_receipt_from_bytes(receipt_path.read_bytes())
    receipt_path.write_bytes(b"corrupt checkpoint")

    assert main(command) == 1
    output = capsys.readouterr()
    assert "hpr_" not in output.out
    assert "src_" not in output.out
    assert output.err == "Automatic extraction could not complete (ValueError).\n"
    with sqlite_ledger_transaction(tmp_path / "state" / "kotekomi.db") as repository:
        runs = repository.list_ingestion_runs()
        (failed,) = [run for run in runs if run.status is IngestionRunStatus.ERROR]
        assert (
            repository.get_ingestion_paragraph_checkpoint(
                failed.id, ordinal=None, paragraph_node_id=receipt.paragraph_node_id
            )
            is None
        )
    assert len(runs) == 2
    assert {run.status for run in runs} == {
        IngestionRunStatus.CAPTURED,
        IngestionRunStatus.ERROR,
    }


@pytest.mark.parametrize("known_invariant", [True, False])
def test_user_ingest_reports_safe_stage_validation_failure_after_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, known_invariant: bool
) -> None:
    from typing import Any

    from kotekomi_application.hybrid_standing_facts import (
        HybridStandingFactResult,
        StandingFactDecision,
        StandingFactEventAlternative,
        run_hybrid_standing_fact_plan,
    )
    from kotekomi_pipelines import hybrid_document_ingestion, ingestion_workflow

    from packages.pipelines.tests.test_quoted_subject_review import QuotationPdfParser

    paragraphs = ("The library opens today.", "The report is available at the archive.")

    def parser(_: object) -> QuotationPdfParser:
        return QuotationPdfParser("\n\n".join(paragraphs), paragraphs)

    monkeypatch.setattr(ingestion_workflow, "DoclingPdfParser", parser)
    config_path = write_fixture_ingestion_config(tmp_path)
    stderr = StringIO()
    stage_events: list[HybridParagraphStageProgress] = []
    rolled_back_runs: list[str] = []
    failed_ordinal: int | None = None
    original = run_hybrid_standing_fact_plan
    private_input = "private fixture model output must not leak"

    def fail_after_response(*args: Any, **kwargs: Any) -> HybridStandingFactResult:
        nonlocal failed_ordinal
        result = original(*args, **kwargs)
        ordinal = stage_events[-1].ordinal
        if ordinal == 0 or not result.plan.model_run_ids:
            return result
        failed_ordinal = ordinal
        rolled_back_runs.extend(result.plan.model_run_ids)
        if known_invariant:
            StandingFactDecision(
                id="sfdc_" + "a" * 24,
                draft_id="sfd_" + "b" * 24,
                disposition=StandingFactDisposition.HELD,
                reason_codes=(StandingFactHoldReason.AUTHORED_QUOTE_ATTRIBUTION_REQUIRED,),
                event_alternatives=(
                    StandingFactEventAlternative(
                        trigger_id="etd_" + "c" * 24,
                        event_id="evt_" + "d" * 24,
                        expression_evidence_target_id="etg_" + "e" * 24,
                    ),
                ),
            )
        else:
            StandingFactDecision.model_validate({"id": private_input})
        pytest.fail("expected typed failure before HP10 commits")

    monkeypatch.setattr(
        hybrid_document_ingestion, "run_hybrid_standing_fact_plan", fail_after_response
    )
    assert (
        ingest_user_file(
            config_path=config_path,
            source_file_path=PDF_FIXTURE_PATH,
            source_url=PDF_SOURCE_URL,
            stdout=StringIO(),
            stderr=stderr,
            stage_progress=stage_events.append,
        )
        == 1
    )
    assert failed_ordinal is not None and failed_ordinal > 0
    assert rolled_back_runs
    invariant = (
        "standing_fact_event_alternative_hold_required" if known_invariant else "validation_error"
    )
    expected = (
        f"Automatic extraction could not complete at hp10_standing_facts "
        f"(paragraph {failed_ordinal + 1}): {invariant}; stage transaction did not commit."
    )
    assert stderr.getvalue() == expected + "\n"
    assert private_input not in stderr.getvalue()
    archive = LocalArchiveStore(tmp_path / "state" / "archive")
    with sqlite_ledger_transaction(tmp_path / "state" / "kotekomi.db") as ledger:
        (run,) = ledger.list_ingestion_runs()
        assert run.status is IngestionRunStatus.ERROR
        assert run.safe_failure_message == expected
        assert run.ingestion_change_set_id is None
        assert [x.ordinal for x in ledger.list_ingestion_paragraph_checkpoints(run.id)] == list(
            range(failed_ordinal)
        )
        assert all(ledger.get_model_run(run_id) is None for run_id in rolled_back_runs)
        assert all(archive.read_model_run_output(run_id) for run_id in rolled_back_runs)
        assert not ledger.list_assertions()


def test_user_ingest_finishes_a_paragraph_only_after_receipt_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = write_fixture_ingestion_config(tmp_path)
    source = FIXTURE_PATH.with_name("took-charge.pdf")
    receipt_dir = tmp_path / "state" / "archive" / "extraction" / "paragraph-receipts"
    attempted: list[HybridParagraphReceipt] = []
    stage_events: list[HybridParagraphStageProgress] = []
    stderr = StringIO()

    def fail_receipt_write(
        self: LocalArchiveStore,
        receipt: HybridParagraphReceipt,
        payload: bytes,
        expected_sha256: str,
    ) -> None:
        attempted.append(receipt)
        raise OSError("fixture receipt publication fault")

    def ingest() -> int:
        return ingest_user_file(
            config_path=config_path,
            source_file_path=source,
            source_url="https://example.test/articles/receipt-publication",
            stage_progress=stage_events.append,
            stdout=StringIO(),
            stderr=stderr,
        )

    with monkeypatch.context() as failure:
        failure.setattr(LocalArchiveStore, "put_hybrid_paragraph_receipt", fail_receipt_write)
        assert ingest() == 1
    (receipt,) = attempted
    assert receipt.status.value == "complete"
    assert stderr.getvalue() == "Automatic extraction could not complete (OSError).\n"
    assert tuple(item.stage_id for item in stage_events if item.stage_id) == HYBRID_STAGE_ORDER
    assert not any(item.finished for item in stage_events)
    assert not list(receipt_dir.glob("*.json"))

    stage_events.clear()
    assert ingest() == 0
    saved = hybrid_paragraph_receipt_from_bytes((receipt_dir / f"{receipt.id}.json").read_bytes())
    assert saved.paragraph_node_id == receipt.paragraph_node_id
    assert saved.status == receipt.status
    assert [item.finished for item in stage_events] == [False] * (len(HYBRID_STAGE_ORDER) + 1) + [
        True
    ]
    with sqlite_ledger_transaction(tmp_path / "state" / "kotekomi.db") as repository:
        runs = {run.status: run for run in repository.list_ingestion_runs()}
    assert set(runs) == {IngestionRunStatus.CAPTURED, IngestionRunStatus.ERROR}
    assert runs[IngestionRunStatus.ERROR].ingestion_change_set_id is None
    assert runs[IngestionRunStatus.CAPTURED].ingestion_change_set_id is not None


def test_user_ingest_continues_after_one_proposer_fails_and_closes_with_gaps(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "two-paragraphs.pdf"
    fixtures = FIXTURE_PATH.parent
    subprocess.run(
        (
            os.environ.get("KOTEKOMI_QPDF_EXECUTABLE", "qpdf"),
            "--deterministic-id",
            "--empty",
            "--pages",
            str(fixtures / "took-charge.pdf"),
            str(fixtures / "made-progress.pdf"),
            "--",
            str(source),
        ),
        check=True,
        timeout=15,
    )
    original = FixtureModelTaskRuntime.run_model_task

    def invalid_mention_output(
        self: FixtureModelTaskRuntime, task: ModelTaskRequest
    ) -> ModelTaskResponse:
        result = original(self, task)
        if (
            task.task_type == "hybrid_mention_proposal"
            and b"Miss Pross took charge." in task.rendered_input
        ):
            return replace(result, raw_output=b"invalid fixture output\n")
        return result

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", invalid_mention_output)
    config_path = write_fixture_ingestion_config(tmp_path)

    assert (
        main(
            [
                "--config",
                str(config_path),
                "ingest",
                str(source),
                "--url",
                "https://example.test/articles/hybrid-gaps",
            ]
        )
        == 0
    )
    output = capsys.readouterr()
    assert output.err == ""
    assert "1/2 paragraphs complete; 1 gaps" in output.out
    extraction = tmp_path / "state" / "archive" / "extraction"
    (coverage_path,) = (extraction / "document-coverage").glob("*.json")
    report = hybrid_document_coverage_report_from_bytes(coverage_path.read_bytes())
    first, second = report.records
    assert (first.status, second.status) == (
        HybridParagraphStatus.GAP,
        HybridParagraphStatus.COMPLETE,
    )
    receipts = {
        path.stem: hybrid_paragraph_receipt_from_bytes(path.read_bytes())
        for path in (extraction / "paragraph-receipts").glob("*.json")
    }
    assert receipts.keys() == {first.receipt_id, second.receipt_id}
    first_mentions = receipts[first.receipt_id].stages[0]
    assert first_mentions.terminal_status == "partial"
    assert "qwen_proposer_failed:output_contract" in first_mentions.diagnostics
    with sqlite_ledger_transaction(tmp_path / "state" / "kotekomi.db") as repository:
        ingestion = repository.list_ingestion_runs()[0]
        assert ingestion.analysis_run_id is not None
        analysis = repository.get_analysis_run(ingestion.analysis_run_id)
    assert analysis is not None
    assert analysis.state is AnalysisRunState.COMPLETE_WITH_GAPS


def test_user_ingest_rolls_back_the_complete_closure_transaction(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save_change_set = SQLiteLedgerRepository.save_ingestion_change_set
    staged_scope: list[tuple[bool, int, bool]] = []

    def fail_change_set(self: SQLiteLedgerRepository, record: IngestionChangeSet) -> None:
        save_change_set(self, record)
        staged_scope.append(
            (
                self.get_analysis_run(record.analysis_run_id) is not None,
                len(self.list_planned_items_for_analysis_run(record.analysis_run_id)),
                self.get_ingestion_change_set(record.id) == record,
            )
        )
        raise sqlite3.OperationalError("fixture closure fault")

    monkeypatch.setattr(SQLiteLedgerRepository, "save_ingestion_change_set", fail_change_set)
    config_path = write_fixture_ingestion_config(tmp_path)
    ledger_path = tmp_path / "state" / "kotekomi.db"

    assert (
        main(
            [
                "--config",
                str(config_path),
                "ingest",
                str(FIXTURE_PATH.with_name("took-charge.pdf")),
                "--url",
                "https://example.test/articles/hybrid-rollback",
            ]
        )
        == 1
    )
    output = capsys.readouterr()
    assert output.err == "Automatic extraction could not complete (OperationalError).\n"
    assert staged_scope == [(True, 1, True)]
    with sqlite3.connect(ledger_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM analysis_runs").fetchone() == (0,)
        assert connection.execute("SELECT COUNT(*) FROM planned_analysis_items").fetchone() == (0,)
        assert connection.execute("SELECT COUNT(*) FROM proposed_changes").fetchone() == (0,)
        assert connection.execute("SELECT COUNT(*) FROM ingestion_change_sets").fetchone() == (0,)
    with sqlite_ledger_transaction(ledger_path) as repository:
        runs = repository.list_ingestion_runs()
    assert len(runs) == 1
    assert runs[0].status is IngestionRunStatus.ERROR
    assert runs[0].safe_failure_message == (
        "Automatic extraction could not complete (OperationalError)."
    )


@pytest.mark.parametrize(
    ("path", "url", "message"),
    [
        ("missing.md", SOURCE_URL, "not found"),
        ("unsupported.docx", SOURCE_URL, "not supported"),
        (str(FIXTURE_PATH), "http://example.test/not-https", "absolute HTTPS URL"),
    ],
)
def test_user_ingest_persists_expected_failures(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    path: str,
    url: str,
    message: str,
) -> None:
    config_path = write_fixture_ingestion_config(tmp_path)

    assert main(["--config", str(config_path), "ingest", path, "--url", url]) == 1
    output = capsys.readouterr()
    assert output.out.startswith("Ingestion run: igr_")
    assert output.out.count("\n") == 1
    assert message in output.err
    assert "src_" not in output.err
    with sqlite_ledger_transaction(tmp_path / "state" / "kotekomi.db") as repository:
        runs = repository.list_ingestion_runs()
    assert len(runs) == 1
    assert runs[0].status is IngestionRunStatus.ERROR


def test_user_ingest_syntax_failure_creates_no_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = write_fixture_ingestion_config(tmp_path)

    with pytest.raises(SystemExit) as error:
        main(["--config", str(config_path), "ingest", str(FIXTURE_PATH)])

    assert error.value.code == 2
    assert not (tmp_path / "state" / "kotekomi.db").exists()
    assert "--url" in capsys.readouterr().err


@pytest.mark.parametrize("source_exists", [False, True], ids=["missing", "captured"])
def test_user_ingest_uses_the_original_config_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    source_exists: bool,
) -> None:
    original = tmp_path / "original"
    other = tmp_path / "other"
    config_path = write_fixture_ingestion_config(original)
    replacement = write_fixture_ingestion_config(other)
    original_ledger = original / "state" / "kotekomi.db"
    other_ledger = other / "state" / "kotekomi.db"
    source = tmp_path / "synthetic.txt"
    if source_exists:
        source.write_text("Synthetic text for the ingestion configuration test.\n")
    SQLiteLedgerInitializer(original_ledger).initialize()
    SQLiteLedgerInitializer(other_ledger).initialize()
    other_bytes = other_ledger.read_bytes()
    load = tomllib.load
    config_reads = 0

    def replace_after_read(fp: BinaryIO) -> dict[str, object]:
        nonlocal config_reads
        parsed = load(fp)
        if getattr(fp, "name", None) == str(config_path):
            config_reads += 1
            if config_reads == 1:
                replacement.replace(config_path)
        return parsed

    monkeypatch.setattr(tomllib, "load", replace_after_read)
    assert main(
        [
            "--config",
            str(config_path),
            "ingest",
            str(source),
            "--url",
            SOURCE_URL,
        ]
    ) == (0 if source_exists else 1)
    output = capsys.readouterr()
    with sqlite_ledger_transaction(original_ledger) as repository:
        (run,) = repository.list_ingestion_runs()
        checkpoints = repository.list_ingestion_paragraph_checkpoints(run.id)
    assert len(checkpoints) == int(source_exists)
    assert output.out.splitlines()[0] == f"Ingestion run: {run.id}"
    if source_exists:
        assert output.err == ""
        assert run.status is IngestionRunStatus.CAPTURED
        assert run.ingestion_change_set_id is not None
    else:
        assert output.err == "The requested deposited file was not found.\n"
        assert run.status is IngestionRunStatus.ERROR
        assert run.failure_code is IngestionFailureCode.FILE_NOT_FOUND
    assert config_reads == 1
    assert other_ledger.read_bytes() == other_bytes
    assert not (other / "state" / "archive").exists()


@pytest.mark.parametrize(
    ("content", "diagnostic"),
    [
        (None, "No KoteKomi configuration found"),
        ("[processing\n", "Invalid KoteKomi configuration"),
        ('[processing]\nrepresentation_policy_version = ""\n', "must be a non-empty string"),
    ],
)
def test_user_ingest_config_failure_creates_no_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    content: str | None,
    diagnostic: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    config_path = tmp_path / "operator.toml"
    if content is not None:
        config_path.write_text(content)

    assert (
        main(["--config", str(config_path), "ingest", str(FIXTURE_PATH), "--url", SOURCE_URL]) == 1
    )
    output = capsys.readouterr()
    assert output.out == ""
    assert diagnostic in output.err
    assert not (tmp_path / "data").exists()


def test_user_ingest_records_unexpected_capture_failure_without_a_traceback(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_path = write_fixture_ingestion_config(tmp_path)

    def raise_capture_failure(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise RuntimeError("internal source text must not be displayed")

    monkeypatch.setattr(
        "kotekomi_pipelines.ingestion_workflow.commit_authoritative_capture", raise_capture_failure
    )

    assert (
        main(["--config", str(config_path), "ingest", str(FIXTURE_PATH), "--url", SOURCE_URL]) == 1
    )
    output = capsys.readouterr()
    assert output.out.startswith("Ingestion run: igr_")
    assert output.out.count("\n") == 1
    assert "could not be captured" in output.err
    assert "internal source text" not in output.err
    with sqlite_ledger_transaction(tmp_path / "state" / "kotekomi.db") as repository:
        runs = repository.list_ingestion_runs()
    assert runs[0].status is IngestionRunStatus.ERROR
