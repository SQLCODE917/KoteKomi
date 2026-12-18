"""Spawn entry point composing the existing ingestion Pipeline with inspection."""

from __future__ import annotations

import os
from contextlib import redirect_stderr, redirect_stdout
from multiprocessing.connection import Connection
from pathlib import Path

from kotekomi_adapters.extraction_view.execution import ProcessOutput, send_event
from kotekomi_application.ingestion_execution import (
    AssignedIngestionRunIdFactory,
    CompositionFailure,
    FinishedEvent,
    IngestionProcessRequest,
    ParagraphEvent,
)
from kotekomi_application.ingestion_inspection import InspectionContext, ParagraphSnapshot


def run_ingestion_worker(request: IngestionProcessRequest, connection: Connection) -> None:
    """Spawn entry point; owns all expensive runtime resources in its process group."""
    from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow
    from kotekomi_pipelines.replay_reader.live import create_inspection_session

    if os.name == "posix":
        os.setsid()
    # Revalidate the process request before opening canonical state.
    request = IngestionProcessRequest.model_validate_json(request.model_dump_json())
    out, err = ProcessOutput(connection), ProcessOutput(connection, is_error=True)
    admission_refused = False

    def publish(snapshot: ParagraphSnapshot) -> None:
        send_event(connection, ParagraphEvent(snapshot=snapshot))

    try:
        ledger_path = Path(request.ledger_path).resolve()
        presenter = create_inspection_session(
            ledger_path,
            on_snapshot=publish,
            select_ordinal=request.paragraph_ordinal,
            context=InspectionContext(request.ingestion_run_id, str(ledger_path.parent)),
        )
        with redirect_stdout(out), redirect_stderr(err):
            result = run_ingestion_workflow(
                config_path=Path(request.config_path),
                source_file_path=Path(request.source_path),
                source_url=request.source_url,
                stdout=out,
                stderr=err,
                stage_progress=presenter.on_stage_progress,
                paragraph_progress=presenter.on_paragraph_progress,
                ingestion_run_id_factory=AssignedIngestionRunIdFactory(request.ingestion_run_id),
                inspection_ledger_path=ledger_path,
                on_composed=lambda _records: presenter.refresh_composition(),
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
                try:
                    presenter.refresh_composition()
                except Exception as error:
                    out.write(f"Composition readback failed: {error}\n")
    except Exception as error:
        err.write(f"Ingestion worker failed: {error}\n")
        code = 1
        composition_failure = None
    finally:
        out.flush()
        err.flush()
    send_event(
        connection,
        FinishedEvent(
            code=code, composition_failure=composition_failure, admission_refused=admission_refused
        ),
    )
    connection.close()
