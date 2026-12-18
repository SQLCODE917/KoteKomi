"""One fresh-ingestion workflow shared by every Pipeline interface.

The workflow composes two Application Layer use cases in order: user ingestion,
then the derived composition pass. Interfaces keep their own presentation and
call this workflow instead of calling ingestion directly, so presentation mode
cannot change the persisted composition outcomes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from kotekomi_application import (
    EventCompositionRecord,
    IngestionRunIdFactory,
    LinguisticAnalyzer,
)
from kotekomi_application.ingestion_inspection import (
    HybridParagraphProgress,
    HybridParagraphStageProgress,
)

from kotekomi_pipelines.hybrid_document_ingestion import build_linguistic_analyzer
from kotekomi_pipelines.ingestion_composition_pass import compose_ingested_run
from kotekomi_pipelines.model_runtime import build_model_task_runtime

if TYPE_CHECKING:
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
) -> IngestionWorkflowResult:
    """Ingest the source, then derive composition bound to the assigned run.

    The derived pass never changes the ingestion exit code. A derived failure
    reports one diagnostic line on the caller's error stream.
    """
    from kotekomi_pipelines.cli import run_user_ingestion

    ingestion = run_user_ingestion(
        config_path=config_path,
        source_file_path=source_file_path,
        source_url=source_url,
        stage_progress=stage_progress,
        paragraph_progress=paragraph_progress,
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
        configured_analyzer = analyzer or build_linguistic_analyzer(
            config, build_model_task_runtime(config.model_execution)
        )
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
