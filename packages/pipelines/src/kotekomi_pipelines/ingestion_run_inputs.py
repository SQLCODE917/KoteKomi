"""Validated saved paragraph inputs for one retained IngestionRun."""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path

from kotekomi_adapters import LocalArchiveStore, SQLiteLedgerRepository, sqlite_ledger_transaction
from kotekomi_application.ingestion_inspection import ParagraphInput
from kotekomi_application.ingestion_inspection_reader import (
    load_run_inspection_paragraphs,
    load_running_inspection_paragraphs,
)


def inspection_archive_root(ledger_path: Path, archive_path: Path) -> str | None:
    """Record an explicit Archive root when it differs from the legacy layout."""
    return None if archive_path == ledger_path.parent / "archive" else str(archive_path)


def load_ingestion_run_inputs(
    ledger_path: Path,
    archive_path: Path,
    *,
    ingestion_run_id: str | None,
    ledger: SQLiteLedgerRepository | None = None,
) -> tuple[ParagraphInput, ...]:
    """Validate saved inputs for the requested Run or the latest Run in Ledger history."""
    archive = LocalArchiveStore(archive_path)
    with (
        nullcontext(ledger)
        if ledger is not None
        else sqlite_ledger_transaction(ledger_path, create=False)
    ) as ledger:
        if ingestion_run_id is None:
            ingestion_run_id = ledger.latest_ingestion_run_id()
            if ingestion_run_id is None:
                raise ValueError("The Ledger contains no IngestionRuns to replay.")
        return load_run_inspection_paragraphs(
            ingestion_run_id,
            str(ledger_path.parent),
            ledger,
            archive,
            archive_root=inspection_archive_root(ledger_path, archive_path),
        )


def load_running_ingestion_paragraphs(
    ledger_path: Path,
    archive_path: Path,
    *,
    ingestion_run_id: str,
    ordinal: int | None,
    paragraph_node_id: str | None,
    include_linked: bool = False,
) -> tuple[tuple[ParagraphInput, ...], int] | None:
    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        return load_running_inspection_paragraphs(
            ingestion_run_id,
            str(ledger_path.parent),
            ledger,
            LocalArchiveStore(archive_path),
            ordinal=ordinal,
            paragraph_node_id=paragraph_node_id,
            archive_root=inspection_archive_root(ledger_path, archive_path),
            include_linked=include_linked,
        )
