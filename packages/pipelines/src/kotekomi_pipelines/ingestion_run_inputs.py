"""Validated saved paragraph inputs for one retained IngestionRun."""

from __future__ import annotations

from pathlib import Path

from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction
from kotekomi_application.ingestion_inspection import ParagraphInput
from kotekomi_application.ingestion_inspection_reader import load_run_inspection_paragraphs


def load_ingestion_run_inputs(
    ledger_path: Path, archive_path: Path, *, ingestion_run_id: str
) -> tuple[ParagraphInput, ...]:
    """Load one explicit run through coverage, Archive, and paragraph validation."""
    archive = LocalArchiveStore(archive_path)
    with sqlite_ledger_transaction(ledger_path) as ledger:
        return load_run_inspection_paragraphs(
            ingestion_run_id, str(ledger_path.parent), ledger, archive
        )
