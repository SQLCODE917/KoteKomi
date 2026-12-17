"""Validated saved paragraph inputs for one retained IngestionRun."""

from __future__ import annotations

from pathlib import Path

from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction
from kotekomi_application import hybrid_document_coverage_report_from_bytes
from kotekomi_application.ingestion_inspection import ParagraphInput
from kotekomi_application.ingestion_inspection_reader import (
    InspectParagraphInput,
    load_inspection_paragraph,
)


def load_ingestion_run_inputs(
    ledger_path: Path, archive_path: Path, *, ingestion_run_id: str
) -> tuple[ParagraphInput, ...]:
    """Load one explicit run through coverage, Archive, and paragraph validation."""
    archive = LocalArchiveStore(archive_path)
    with sqlite_ledger_transaction(ledger_path) as ledger:
        run = ledger.get_ingestion_run(ingestion_run_id)
        if run is None:
            raise ValueError(f"IngestionRun not found: {ingestion_run_id}")
        if run.ingestion_change_set_id is None:
            raise ValueError(
                f"IngestionRun {ingestion_run_id} has no completed Hybrid coverage report."
            )
        change_set = ledger.get_ingestion_change_set(run.ingestion_change_set_id)
        if change_set is None:
            raise ValueError("Missing IngestionChangeSet.")
        report_id = archive.find_hybrid_document_coverage_report_by_sha256(
            change_set.coverage_report_digest
        )
        if report_id is None:
            raise ValueError(
                f"IngestionRun {ingestion_run_id}: coverage report is missing from the Archive."
            )
        report = hybrid_document_coverage_report_from_bytes(
            archive.read_hybrid_document_coverage_report(report_id)
        )
        return tuple(
            load_inspection_paragraph(
                InspectParagraphInput(
                    ingestion_run_id=ingestion_run_id,
                    paragraph_node_id=record.paragraph_node_id,
                    state_root=str(ledger_path.parent),
                ),
                ledger,
                archive,
            )
            for record in report.records
        )
