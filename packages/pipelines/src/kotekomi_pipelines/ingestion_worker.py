"""Spawn entry point for the single ordinary ingestion Pipeline."""

from __future__ import annotations

import faulthandler
import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from multiprocessing import parent_process
from multiprocessing.connection import Connection
from pathlib import Path
from time import monotonic

from kotekomi_adapters.docling_pdf_parser import close_docling_workers
from kotekomi_adapters.ingestion_process import (
    ProcessOutput,
    arm_post_terminal_diagnostic,
    send_event,
)
from kotekomi_application.ingestion_execution import (
    AssignedIngestionRunIdFactory,
    CompositionFailure,
    FinishedEvent,
    IngestionProcessRequest,
    ParagraphEvent,
)
from kotekomi_application.ingestion_inspection import ParagraphSnapshot


def run_ingestion_worker(request: IngestionProcessRequest, connection: Connection) -> None:
    """Spawn entry point; owns all expensive runtime resources in its process group."""
    owned_worker = parent_process() is not None
    if owned_worker and sys.__stderr__ is not None:
        # A native failure cannot publish a progress frame. Keep the first
        # stack on the inherited diagnostic stream, outside Ledger and Archive.
        try:
            faulthandler.enable(file=sys.__stderr__)
        except (OSError, RuntimeError, ValueError):
            pass

    from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow

    if os.name == "posix":
        os.setsid()
    # Revalidate the process request before opening canonical state.
    request = IngestionProcessRequest.model_validate_json(request.model_dump_json())
    out, err = (
        (ProcessOutput(connection), ProcessOutput(connection, is_error=True))
        if request.inspection_requested
        else (sys.stdout, sys.stderr)
    )
    admission_refused = False
    workflow_start = monotonic()

    def publish(snapshot: ParagraphSnapshot) -> None:
        send_event(connection, ParagraphEvent(snapshot=snapshot))

    try:
        ledger_path = Path(request.ledger_path).resolve()
        inspection = None
        if request.inspection_requested:
            from kotekomi_pipelines.replay_reader.live import LiveIngestionInspection

            inspection = LiveIngestionInspection(
                on_snapshot=publish,
                select_ordinal=request.paragraph_ordinal,
                stderr=err,
            )

        def refresh_composition(_records: object) -> None:
            if inspection is not None:
                inspection.refresh_composition()

        with redirect_stdout(out), redirect_stderr(err):
            result = run_ingestion_workflow(
                config_path=Path(request.config_path),
                source_file_path=Path(request.source_path),
                source_url=request.source_url,
                stdout=out,
                stderr=err,
                ingestion_run_id_factory=AssignedIngestionRunIdFactory(request.ingestion_run_id),
                inspection_ledger_path=ledger_path,
                prepare_inspection=inspection.prepare if inspection is not None else None,
                on_composed=refresh_composition if inspection is not None else None,
                named_source_context_requested=request.named_source_context_requested,
            )
            code = result.ingestion_code
            admission_refused = code != 0 and result.ingestion_run_id is None
            composition_failure = None
            if result.composition_error is not None:
                if result.ingestion_run_id is None:
                    raise RuntimeError(
                        "Composition failed without a captured IngestionRun identity."
                    )
                composition_failure = CompositionFailure(
                    ingestion_run_id=result.ingestion_run_id,
                    diagnostic=result.composition_error,
                )
                # Composition may persist outcomes before it raises. Read those
                # back without letting a readback problem replace the diagnostic.
                if inspection is not None:
                    try:
                        inspection.refresh_composition()
                    except Exception as error:
                        out.write(f"Composition readback failed: {error}\n")
    except Exception as error:
        err.write(f"Ingestion worker failed: {error}\n")
        code = 1
        composition_failure = None
    finally:
        # This process owns the cached PDF workers. Release them before the
        # terminal protocol starts the supervisor's short post-result exit wait.
        cleanup_start = monotonic()
        cleanup_succeeded = False
        try:
            close_docling_workers()
            cleanup_succeeded = True
        except Exception as error:
            err.write(f"Ingestion worker resource cleanup failed ({type(error).__name__}).\n")
            code = 1
        cleanup_ms = int((monotonic() - cleanup_start) * 1000)
        out.flush()
        err.flush()
    send_event(
        connection,
        FinishedEvent(
            code=code, composition_failure=composition_failure, admission_refused=admission_refused
        ),
    )
    if not owned_worker:
        connection.close()
    else:
        # The daemon holds the owned pipe only until process teardown; it
        # neither joins nor keeps the child alive. The OS closes it on exit.
        arm_post_terminal_diagnostic(
            connection,
            workflow_elapsed_ms=int((cleanup_start - workflow_start) * 1000),
            docling_cleanup_ms=cleanup_ms,
            docling_cleanup_succeeded=cleanup_succeeded,
        )
