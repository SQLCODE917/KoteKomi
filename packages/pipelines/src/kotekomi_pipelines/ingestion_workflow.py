"""Fresh ingestion and its capture and extraction operation.

The batch CLI, plain live interface, and Textual worker share the same
ingestion and derived Composition sequence.
"""

from __future__ import annotations

import os
import signal
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import current_thread, main_thread
from typing import TYPE_CHECKING, TextIO

from kotekomi_adapters import (
    DoclingPdfParser,
    DoclingPdfParserConfig,
    LocalArchiveStore,
    SQLiteLedgerInitializer,
    sqlite_ledger_transaction,
)
from kotekomi_adapters.docling_pdf_parser import close_docling_workers
from kotekomi_adapters.ingestion_process import IngestionProcess, IngestionWorkerStopped
from kotekomi_application import (
    AuthoritativeCaptureOutcome,
    AuthoritativeCaptureRequest,
    AuthoritativePdfCaptureOutcome,
    AuthoritativePdfCaptureRequest,
    CompleteIngestionRunErrorInput,
    EventCompositionRecord,
    IngestionRunIdFactory,
    LinguisticAnalyzer,
    ModelRuntimeError,
    StartIngestionRunInput,
    UtcIngestionRunClock,
    Uuid4IngestionRunIdFactory,
    Uuid4ModelRunIdFactory,
    Uuid4ProcessingAttemptIdFactory,
    commit_authoritative_capture,
    commit_authoritative_pdf_capture,
    complete_ingestion_run_as_error,
    normalize_source_url,
    start_ingestion_run,
)
from kotekomi_application.accepted_graph_base import pin_accepted_graph_base
from kotekomi_application.document_entity_reconciliation import (
    GRAPH_IDENTITY_RECONCILIATION_POLICY_ID,
)
from kotekomi_application.hybrid_document_orchestration import (
    HybridParagraphContextPacket,
    HybridParagraphWork,
)
from kotekomi_application.ingestion_execution import (
    FinishedEvent,
    StoppedExecutionInput,
    StoppedExecutionResult,
    finalize_ingestion_execution,
)
from kotekomi_application.ingestion_inspection import (
    HybridParagraphProgress,
    HybridParagraphStageProgress,
)
from kotekomi_application.predicate_argument_receipt import PredicateArgumentUnavailable
from kotekomi_domain import (
    IngestionFailureCode,
    IngestionFailureStage,
    IngestionRunStatus,
)

from kotekomi_pipelines.config import (
    ProcessingConfigurationError,
    load_ingestion_config,
    load_processing_storage_config,
    select_config_path,
)
from kotekomi_pipelines.hybrid_document_ingestion import (
    HybridDocumentIngestionInput,
    HybridStageExecutionError,
    build_linguistic_analyzer,
    run_hybrid_document_ingestion,
)
from kotekomi_pipelines.ingestion_composition_pass import compose_ingested_run
from kotekomi_pipelines.ingestion_worker import run_ingestion_worker
from kotekomi_pipelines.model_resources import (
    inspect_configured_model_resources,
    model_resource_report_text,
)

if TYPE_CHECKING:
    from types import FrameType

    from kotekomi_application.ingestion_runs import IngestionRunClock
    from kotekomi_application.inspection_session import InspectionSession
    from kotekomi_domain import IngestionRun

    from kotekomi_pipelines.config import PipelineConfig


@dataclass(frozen=True)
class IngestionWorkflowResult:
    """Terminal result of one fresh-ingestion workflow."""

    ingestion_code: int
    ingestion_run_id: str | None
    composition_records: tuple[EventCompositionRecord, ...]
    composition_error: str | None


def finalize_stopped_ingestion(
    ledger_path: Path, execution: StoppedExecutionInput
) -> StoppedExecutionResult:
    """Close a reaped worker's admitted Run without creating storage."""
    try:
        with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
            return finalize_ingestion_execution(execution, ledger, UtcIngestionRunClock())
    except sqlite3.OperationalError as error:
        if error.sqlite_errorcode == sqlite3.SQLITE_CANTOPEN and not ledger_path.exists():
            return StoppedExecutionResult("not_started", None)
        # A worker stopped during initialization may have created the file without the Run table.
        if error.sqlite_errorcode == sqlite3.SQLITE_ERROR and str(error) == (
            "no such table: ingestion_runs"
        ):
            return StoppedExecutionResult("not_started", None)
        raise


def run_supervised_ingestion(
    *,
    config_path: Path | None,
    source_file_path: Path,
    source_url: str,
    stdout: TextIO,
    stderr: TextIO,
    named_source_context_requested: bool = False,
) -> int:
    """Survive a fatal native worker exit while retaining ordinary ingestion evidence."""
    selected_config = select_config_path(config_path).expanduser()
    try:
        storage = load_processing_storage_config(
            config_path=selected_config,
            ledger_path_override=None,
            archive_path_override=None,
        ).storage
    except ProcessingConfigurationError as error:
        print(str(error), file=stderr)
        return 1
    except (OSError, sqlite3.Error) as error:
        print(f"Unable to open KoteKomi storage: {error}", file=stderr)
        return 1

    def stopped(execution: StoppedExecutionInput) -> None:
        finalize_stopped_ingestion(storage.ledger_path, execution)

    process = IngestionProcess(
        config_path=str(selected_config),
        source_path=str(source_file_path),
        source_url=source_url,
        ledger_path=str(storage.ledger_path),
        paragraph_ordinal=None,
        worker=run_ingestion_worker,
        on_stopped=stopped,
        inspection_requested=False,
        named_source_context_requested=named_source_context_requested,
    )
    # The ordinary console owns its worker session. A catchable supervisor
    # termination requests cleanup on the normal run loop, never in a signal handler.
    previous_handlers: dict[
        signal.Signals, Callable[[int, FrameType | None], object] | int | signal.Handlers | None
    ] = {}
    if current_thread() is main_thread():
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.signal(
                signum, lambda signum, _frame: process.request_interruption(signum)
            )
    try:
        result = process.run(lambda _snapshot: None, stdout, stderr)
    except IngestionWorkerStopped as error:
        detail = f" Observed {error.worker_exit.diagnostic}." if error.worker_exit else ""
        print(
            f"{error} Assigned IngestionRun: {process.request.ingestion_run_id}.{detail}",
            file=stderr,
        )
        return error.worker_exit.cli_code if error.worker_exit else 1
    finally:
        for signum, handler in previous_handlers.items():
            if handler is not None:
                signal.signal(signum, handler)
    return result.code if isinstance(result, FinishedEvent) else result


def run_ingestion_workflow(
    *,
    config_path: Path | None,
    source_file_path: Path,
    source_url: str,
    stdout: TextIO,
    stderr: TextIO,
    stage_progress: Callable[[HybridParagraphStageProgress], None] | None = None,
    paragraph_progress: Callable[[HybridParagraphProgress], None] | None = None,
    ingestion_run_id_factory: IngestionRunIdFactory | None = None,
    analyzer: LinguisticAnalyzer | None = None,
    on_composed: Callable[[tuple[EventCompositionRecord, ...]], None] | None = None,
    inspection_ledger_path: Path | None = None,
    prepare_inspection: Callable[[PipelineConfig, IngestionRun], InspectionSession] | None = None,
    named_source_context_requested: bool = False,
) -> IngestionWorkflowResult:
    """Ingest the source, then derive composition bound to the assigned run.

    The derived pass never changes the ingestion exit code. A derived failure
    reports one diagnostic line on the caller's error stream.
    """
    ingestion = run_user_ingestion(
        config_path=config_path,
        source_file_path=source_file_path,
        source_url=source_url,
        stage_progress=stage_progress,
        paragraph_progress=paragraph_progress,
        named_source_context_requested=named_source_context_requested,
        stdout=stdout,
        stderr=stderr,
        ingestion_run_id_factory=ingestion_run_id_factory,
        inspection_ledger_path=inspection_ledger_path,
        prepare_inspection=prepare_inspection,
    )
    identity = ingestion.run.id if ingestion.run is not None else None
    if ingestion.code != 0:
        return IngestionWorkflowResult(ingestion.code, identity, (), None)
    config = ingestion.config
    if identity is None or config is None:
        raise RuntimeError("Successful ingestion requires a captured Run and its configuration.")
    try:
        configured_analyzer = analyzer or build_linguistic_analyzer(config)
        records = compose_ingested_run(
            ledger_path=config.ledger_path,
            archive_path=config.archive_path,
            analyzer=configured_analyzer,
            ingestion_run_id=identity,
        )
    except Exception as error:
        stderr.write(f"Composition pass failed: {error}\n")
        return IngestionWorkflowResult(ingestion.code, identity, (), str(error))
    if on_composed is not None:
        on_composed(records)
    return IngestionWorkflowResult(ingestion.code, identity, records, None)


@dataclass(frozen=True)
class UserIngestionResult:
    """The admitted Run and the configuration used for a successful capture."""

    code: int
    run: IngestionRun | None = None
    config: PipelineConfig | None = None


def ingest_user_file(
    *,
    config_path: Path | None,
    source_file_path: Path,
    source_url: str,
    stage_progress: Callable[[HybridParagraphStageProgress], None] | None = None,
    paragraph_progress: Callable[[HybridParagraphProgress], None] | None = None,
    paragraph_context_packet: Callable[[HybridParagraphWork], HybridParagraphContextPacket | None]
    | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    ingestion_run_id_factory: IngestionRunIdFactory | None = None,
    named_source_context_requested: bool = False,
) -> int:
    """Run user ingestion and return its command exit code."""
    return run_user_ingestion(
        config_path=config_path,
        source_file_path=source_file_path,
        source_url=source_url,
        stage_progress=stage_progress,
        paragraph_progress=paragraph_progress,
        paragraph_context_packet=paragraph_context_packet,
        named_source_context_requested=named_source_context_requested,
        stdout=stdout,
        stderr=stderr,
        ingestion_run_id_factory=ingestion_run_id_factory,
    ).code


def run_user_ingestion(
    *,
    config_path: Path | None,
    source_file_path: Path,
    source_url: str,
    stage_progress: Callable[[HybridParagraphStageProgress], None] | None = None,
    paragraph_progress: Callable[[HybridParagraphProgress], None] | None = None,
    paragraph_context_packet: Callable[[HybridParagraphWork], HybridParagraphContextPacket | None]
    | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    ingestion_run_id_factory: IngestionRunIdFactory | None = None,
    inspection_ledger_path: Path | None = None,
    prepare_inspection: Callable[[PipelineConfig, IngestionRun], InspectionSession] | None = None,
    named_source_context_requested: bool = False,
) -> UserIngestionResult:
    """Return the admitted Run and pass its configuration to Composition on success."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    try:
        config, build_identity = load_ingestion_config(
            config_path=config_path, inspection_ledger_path=inspection_ledger_path
        )
        if config.model_execution.adapter != "fixture":
            resource_report = inspect_configured_model_resources(config)
            if not resource_report.ready:
                print("model_resources_not_ready", file=err)
                print(
                    model_resource_report_text(resource_report, config_path=config_path),
                    file=err,
                )
                return UserIngestionResult(1)
        SQLiteLedgerInitializer(config.ledger_path).initialize()
    except ProcessingConfigurationError as error:
        print(str(error), file=err)
        return UserIngestionResult(1)
    except (OSError, sqlite3.Error) as error:
        print(f"Unable to open KoteKomi storage: {error}", file=err)
        return UserIngestionResult(1)

    display_filename = source_file_path.name
    if not display_filename:
        print("The requested path must identify a file.", file=err)
        return UserIngestionResult(2)

    clock = UtcIngestionRunClock()
    archive_store = LocalArchiveStore(config.archive_path)
    try:
        archive_store.initialize()
        with sqlite_ledger_transaction(config.ledger_path) as repository:
            accepted_base_sha256 = pin_accepted_graph_base(repository, archive_store)
            run = start_ingestion_run(
                input=StartIngestionRunInput(
                    requested_path=str(source_file_path),
                    display_filename=display_filename,
                    requested_source_url=source_url,
                    accepted_graph_base_sha256=accepted_base_sha256,
                    document_reconciliation_policy_id=GRAPH_IDENTITY_RECONCILIATION_POLICY_ID,
                ),
                repository=repository,
                id_factory=(
                    Uuid4IngestionRunIdFactory()
                    if ingestion_run_id_factory is None
                    else ingestion_run_id_factory
                ),
                clock=clock,
            )
    except ValueError as error:
        print(
            f"Unable to start the ingestion run: accepted graph base validation failed ({error}).",
            file=err,
        )
        return UserIngestionResult(1)
    except (OSError, sqlite3.Error):
        print(
            "Unable to start the ingestion run: accepted graph base or storage unavailable.",
            file=err,
        )
        return UserIngestionResult(1)
    print(f"Ingestion run: {run.id}", file=out)

    if source_file_path.suffix.lower() not in {".pdf", ".md", ".txt"}:
        return _record_user_ingestion_error(
            ledger_path=config.ledger_path,
            stderr=err,
            run=run,
            clock=clock,
            failure_stage=IngestionFailureStage.SOURCE_VALIDATION,
            failure_code=IngestionFailureCode.UNSUPPORTED_FILE_TYPE,
            safe_failure_message="The deposited file type is not supported.",
        )
    try:
        normalized_source_url = normalize_source_url(source_url)
    except ValueError:
        return _record_user_ingestion_error(
            ledger_path=config.ledger_path,
            stderr=err,
            run=run,
            clock=clock,
            failure_stage=IngestionFailureStage.SOURCE_VALIDATION,
            failure_code=IngestionFailureCode.SOURCE_URL_INVALID,
            safe_failure_message="The Source URL must be an absolute HTTPS URL.",
        )
    try:
        raw_bytes = source_file_path.read_bytes()
    except FileNotFoundError:
        return _record_user_ingestion_error(
            ledger_path=config.ledger_path,
            stderr=err,
            run=run,
            clock=clock,
            failure_stage=IngestionFailureStage.SOURCE_VALIDATION,
            failure_code=IngestionFailureCode.FILE_NOT_FOUND,
            safe_failure_message="The requested deposited file was not found.",
            normalized_source_url=normalized_source_url,
        )
    except OSError:
        return _record_user_ingestion_error(
            ledger_path=config.ledger_path,
            stderr=err,
            run=run,
            clock=clock,
            failure_stage=IngestionFailureStage.SOURCE_CAPTURE,
            failure_code=IngestionFailureCode.SOURCE_CAPTURE_FAILED,
            safe_failure_message="The deposited file could not be read.",
            normalized_source_url=normalized_source_url,
        )

    text_capture_result: AuthoritativeCaptureOutcome | None = None
    pdf_capture_result: AuthoritativePdfCaptureOutcome | None = None
    capture_failed = False
    pdf_cleanup_failure: str | None = None
    try:
        with sqlite_ledger_transaction(config.ledger_path) as repository:
            if source_file_path.suffix.lower() == ".pdf":
                pdf_capture_result = commit_authoritative_pdf_capture(
                    AuthoritativePdfCaptureRequest(
                        local_file_path=str(source_file_path),
                        filename=display_filename,
                        raw_bytes=raw_bytes,
                        source_url=normalized_source_url,
                        ingested_at=datetime.now(UTC),
                        build_identity=build_identity,
                    ),
                    archive_store,
                    repository,
                    DoclingPdfParser(DoclingPdfParserConfig()),
                    Uuid4ProcessingAttemptIdFactory(),
                    ingestion_run=run,
                )
            else:
                text_capture_result = commit_authoritative_capture(
                    AuthoritativeCaptureRequest(
                        local_file_path=str(source_file_path),
                        filename=display_filename,
                        raw_bytes=raw_bytes,
                        ingested_at=datetime.now(UTC),
                        build_identity=build_identity,
                        source_url=normalized_source_url,
                    ),
                    archive_store,
                    repository,
                    Uuid4ProcessingAttemptIdFactory(),
                    ingestion_run=run,
                )
    except Exception:
        capture_failed = True
    finally:
        # PDF capture owns the native parser, not the subsequent semantic
        # analysis. Release its cached children after the capture transaction
        # has exited, even on failure. The worker's terminal cleanup is a
        # fallback; source add-file and adapter batch reuse stay unchanged.
        if source_file_path.suffix.lower() == ".pdf":
            try:
                close_docling_workers()
            except Exception as error:
                pdf_cleanup_failure = (
                    f"PDF parser resource cleanup failed ({type(error).__name__})."
                )

    if capture_failed:
        failure = _record_user_ingestion_error(
            ledger_path=config.ledger_path,
            stderr=err,
            run=run,
            clock=clock,
            failure_stage=IngestionFailureStage.SOURCE_CAPTURE,
            failure_code=IngestionFailureCode.SOURCE_CAPTURE_FAILED,
            safe_failure_message="The deposited source could not be captured.",
            normalized_source_url=normalized_source_url,
        )
        if pdf_cleanup_failure is not None:
            print(pdf_cleanup_failure, file=err)
        return failure

    if pdf_capture_result is not None and (
        pdf_capture_result.failed or pdf_capture_result.blocking_reasons
    ):
        if pdf_capture_result.parser_diagnostic is not None:
            from kotekomi_adapters.docling_pdf_parser import cached_docling_model_snapshots

            runner = os.environ.get("RUNNER_OS")
            runner_info = f" runner_os={runner}" if runner in {"Linux", "macOS", "Windows"} else ""
            print(
                f"PDF parser classification: {pdf_capture_result.parser_diagnostic} "
                f"sha={build_identity.source_revision}{runner_info} "
                f"{' '.join(cached_docling_model_snapshots())}",
                file=err,
            )
        failure = _record_user_ingestion_error(
            ledger_path=config.ledger_path,
            stderr=err,
            run=run,
            clock=clock,
            failure_stage=IngestionFailureStage.DOCUMENT_REPRESENTATION,
            failure_code=(
                IngestionFailureCode.DOCUMENT_REPRESENTATION_FAILED
                if pdf_capture_result.failed
                else IngestionFailureCode.DOCUMENT_REPRESENTATION_BLOCKED
            ),
            safe_failure_message=(
                "The deposited PDF representation failed."
                if pdf_capture_result.failed
                else "The deposited PDF representation is blocked."
            ),
            normalized_source_url=normalized_source_url,
            source_id=pdf_capture_result.source_id,
            document_id=pdf_capture_result.document_id,
            representation_id=pdf_capture_result.representation_id,
            provenance_activity_id=pdf_capture_result.provenance_activity_id,
        )
        if pdf_cleanup_failure is not None:
            print(pdf_cleanup_failure, file=err)
        return failure

    if pdf_capture_result is not None:
        if (
            pdf_capture_result.representation_id is None
            or pdf_capture_result.provenance_activity_id is None
        ):
            return _record_user_ingestion_error(
                ledger_path=config.ledger_path,
                stderr=err,
                run=run,
                clock=clock,
                failure_stage=IngestionFailureStage.DOCUMENT_REPRESENTATION,
                failure_code=IngestionFailureCode.DOCUMENT_REPRESENTATION_FAILED,
                safe_failure_message="The deposited PDF representation is incomplete.",
                normalized_source_url=normalized_source_url,
                source_id=pdf_capture_result.source_id,
                document_id=pdf_capture_result.document_id,
            )
        source_id = pdf_capture_result.source_id
        document_id = pdf_capture_result.document_id
        representation_id = pdf_capture_result.representation_id
        provenance_activity_id = pdf_capture_result.provenance_activity_id
    elif text_capture_result is not None:
        source_id = text_capture_result.source_id
        document_id = text_capture_result.document_id
        representation_id = text_capture_result.representation_id
        provenance_activity_id = text_capture_result.provenance_activity_id
    else:
        return _record_user_ingestion_error(
            ledger_path=config.ledger_path,
            stderr=err,
            run=run,
            clock=clock,
            failure_stage=IngestionFailureStage.SOURCE_CAPTURE,
            failure_code=IngestionFailureCode.SOURCE_CAPTURE_FAILED,
            safe_failure_message="The deposited source did not produce a capture result.",
            normalized_source_url=normalized_source_url,
        )

    if pdf_cleanup_failure is not None:
        # The representation is already committed. Do not start model work
        # while the previous resource may still be resident.
        return _record_user_ingestion_error(
            ledger_path=config.ledger_path,
            stderr=err,
            run=run,
            clock=clock,
            failure_stage=IngestionFailureStage.AUTOMATIC_EXTRACTION,
            failure_code=IngestionFailureCode.AUTOMATIC_EXTRACTION_FAILED,
            safe_failure_message=pdf_cleanup_failure,
            normalized_source_url=normalized_source_url,
            source_id=source_id,
            document_id=document_id,
            representation_id=representation_id,
            provenance_activity_id=provenance_activity_id,
        )

    try:
        if prepare_inspection is not None:
            presenter = prepare_inspection(config, run)
            stage_progress = presenter.on_stage_progress
            paragraph_progress = presenter.on_paragraph_progress
        extraction = run_hybrid_document_ingestion(
            input=HybridDocumentIngestionInput(
                ingestion_run_id=run.id,
                source_id=source_id,
                document_id=document_id,
                representation_id=representation_id,
                capture_provenance_activity_id=provenance_activity_id,
                normalized_source_url=normalized_source_url,
            ),
            config=config,
            archive=archive_store,
            clock=clock,
            progress=(
                paragraph_progress
                if paragraph_progress is not None
                else lambda item: _print_hybrid_paragraph_progress(item, stream=out)
            ),
            stage_progress=stage_progress,
            paragraph_context_packet=paragraph_context_packet,
            named_source_context_requested=named_source_context_requested,
            model_run_id_factory=Uuid4ModelRunIdFactory(),
        )
        captured = extraction.closure.ingestion_run
    except (
        ModelRuntimeError,
        PredicateArgumentUnavailable,
        OSError,
        sqlite3.Error,
        ValueError,
    ) as error:
        diagnostic = (
            error.safe_failure_message
            if isinstance(error, (ModelRuntimeError, HybridStageExecutionError))
            else None
        )
        if isinstance(error, PredicateArgumentUnavailable):
            diagnostic = "Configured predicate-argument specialist could not complete."
        return _record_user_ingestion_error(
            ledger_path=config.ledger_path,
            stderr=err,
            run=run,
            clock=clock,
            failure_stage=IngestionFailureStage.AUTOMATIC_EXTRACTION,
            failure_code=IngestionFailureCode.AUTOMATIC_EXTRACTION_FAILED,
            safe_failure_message=(
                diagnostic or f"Automatic extraction could not complete ({type(error).__name__})."
            ),
            normalized_source_url=normalized_source_url,
            source_id=source_id,
            document_id=document_id,
            representation_id=representation_id,
            provenance_activity_id=provenance_activity_id,
        )
    print(_user_ingestion_row(captured), file=out)
    report = extraction.closure.report
    print(
        "Extraction: "
        f"{len(extraction.closure.change_set.proposed_change_ids)} proposed changes; "
        f"{report.complete_paragraph_count}/{report.required_paragraph_count} paragraphs complete; "
        f"{report.gap_paragraph_count} gaps; "
        f"{extraction.reused_paragraph_count} reused; "
        f"{len(extraction.closure.reconciliation_preview.clusters)} candidate identities; "
        f"reconciliation {extraction.closure.reconciliation_preview.id}; "
        f"proposal plan {extraction.closure.document_proposal_plan.id}",
        file=out,
    )
    if extraction.resource_cleanup_failure is not None:
        # The document is captured; a resource failure is an operational error,
        # not grounds to rewrite its durable successful closure as extraction failure.
        print(extraction.resource_cleanup_failure, file=err)
        return UserIngestionResult(1, run=captured, config=config)
    return UserIngestionResult(0, run=captured, config=config)


def _print_hybrid_paragraph_progress(
    progress: HybridParagraphProgress, *, stream: TextIO | None = None
) -> None:
    disposition = "reused" if progress.receipt_reused else "executed"
    print(
        f"Extraction paragraph {progress.checkpoint.ordinal + 1}/{progress.total}: "
        f"{progress.receipt.status.value} ({disposition})",
        file=sys.stdout if stream is None else stream,
    )


def _record_user_ingestion_error(
    *,
    ledger_path: Path,
    stderr: TextIO | None = None,
    run: IngestionRun,
    clock: IngestionRunClock,
    failure_stage: IngestionFailureStage,
    failure_code: IngestionFailureCode,
    safe_failure_message: str,
    normalized_source_url: str | None = None,
    source_id: str | None = None,
    document_id: str | None = None,
    representation_id: str | None = None,
    provenance_activity_id: str | None = None,
) -> UserIngestionResult:
    err = sys.stderr if stderr is None else stderr
    print(safe_failure_message, file=err)
    try:
        with sqlite_ledger_transaction(ledger_path) as repository:
            persisted = complete_ingestion_run_as_error(
                input=CompleteIngestionRunErrorInput(
                    ingestion_run_id=run.id,
                    failure_stage=failure_stage,
                    failure_code=failure_code,
                    safe_failure_message=safe_failure_message,
                    normalized_source_url=normalized_source_url,
                    source_id=source_id,
                    document_id=document_id,
                    representation_id=representation_id,
                    provenance_activity_id=provenance_activity_id,
                ),
                repository=repository,
                clock=clock,
            )
    except (OSError, sqlite3.Error, ValueError) as error:
        print(
            f"Unable to persist the ingestion failure ({type(error).__name__}). "
            "The run may still be recorded as running.",
            file=err,
        )
        return UserIngestionResult(1, run=run)
    return UserIngestionResult(1, run=persisted)


def _user_ingestion_row(run: IngestionRun) -> str:
    status = {
        IngestionRunStatus.RUNNING: "[RUNNING]",
        IngestionRunStatus.CAPTURED: "[CAPTURED]",
        IngestionRunStatus.ERROR: "[ERROR]",
    }[run.status]
    timestamp = run.started_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M")
    return f"{run.display_filename}\t{status}\t{timestamp}"
