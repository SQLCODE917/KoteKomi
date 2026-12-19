"""Read current saved Composition outcomes for one retained IngestionRun.

The selected run's archived paragraphs define the denominator. Outcomes are read
one Event at a time; a later recomposition can replace one. The report therefore
describes current saved outcomes, not historical completion of that attempt.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Literal

from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_adapters.composition_outcome_store import CompositionOutcomeStore
from kotekomi_application import EventCompositionRecord, EventCompositionStatus
from kotekomi_application.composition_inspection import (
    CompositionEventMismatchError,
    CompositionReviewEvidence,
    CompositionSourceDigestMismatchError,
    EventCompositionBinding,
    composition_review_evidence,
)
from kotekomi_application.ingestion_event_inputs import ingestion_event_inputs
from kotekomi_domain import Assertion
from pydantic import ValidationError

from kotekomi_pipelines.ingestion_run_inputs import load_ingestion_run_inputs

type EventEvidence = tuple[int, str]
type CompositionStatus = Literal["composed", "held", "missing", "invalid"]
_STATUSES: tuple[CompositionStatus, ...] = ("composed", "held", "missing", "invalid")


@dataclass(frozen=True)
class InspectCompositionOutcomesInput:
    ledger_path: Path
    archive_path: Path
    ingestion_run_id: str


@dataclass(frozen=True)
class CompositionOutcomeRow:
    event_id: str
    status: CompositionStatus
    paragraphs: tuple[int, ...]
    hold_reason: str | None = None
    diagnostic: str | None = None
    review: CompositionReviewEvidence | None = None


@dataclass(frozen=True)
class InspectCompositionOutcomesResult:
    ingestion_run_id: str
    total_events: int
    counts: dict[str, int]
    rows: tuple[CompositionOutcomeRow, ...]


def realized_event_evidence(
    paragraphs: Iterable[tuple[int, str, Iterable[str]]],
) -> dict[str, tuple[EventEvidence, ...]]:
    """Group unique Event IDs; repeated identical evidence counts once."""
    grouped: dict[str, list[EventEvidence]] = {}
    for paragraph, source_text_sha256, event_ids in paragraphs:
        for event_id in event_ids:
            evidence = (paragraph, source_text_sha256)
            if evidence not in grouped.setdefault(event_id, []):
                grouped[event_id].append(evidence)
    return {event_id: tuple(items) for event_id, items in grouped.items()}


def inspect_composition_outcomes(
    input: InspectCompositionOutcomesInput,
) -> InspectCompositionOutcomesResult:
    """Report current saved outcomes for the selected run's realized Events."""
    with sqlite_ledger_transaction(input.ledger_path, create=False) as ledger:
        paragraphs = load_ingestion_run_inputs(
            input.ledger_path,
            input.archive_path,
            ingestion_run_id=input.ingestion_run_id,
            ledger=ledger,
        )
        run = ledger.get_ingestion_run(input.ingestion_run_id)
    if run is None:
        raise ValueError("The selected ingestion run is missing.")
    evidence_by_event = realized_event_evidence(
        (
            paragraph.ordinal + 1,
            hashlib.sha256(paragraph.text.encode()).hexdigest(),
            tuple(
                event.event_id
                for event in ingestion_event_inputs(
                    source_text=paragraph.text,
                    representation_id=paragraph.representation_id,
                    paragraph_node_id=paragraph.paragraph_node_id,
                    node_start_char=paragraph.node_start_char,
                    stage_outputs=paragraph.stage_outputs,
                    bundle=paragraph.bundle,
                )
            ),
        )
        for paragraph in paragraphs
    )
    store = CompositionOutcomeStore(input.ledger_path.parent / "composition-outcomes")
    resolved = [
        _resolve_outcome(event_id=event_id, evidence=evidence, load=store.load)
        for event_id, evidence in evidence_by_event.items()
    ]
    assertion_ids = tuple(
        dict.fromkeys(assertion.id for _, assertion in resolved if assertion is not None)
    )
    if assertion_ids:
        with sqlite_ledger_transaction(input.ledger_path, create=False) as ledger:
            proposals = ledger.list_proposed_changes_for_stable_labels(assertion_ids)
            rows = [
                row
                if assertion is None
                else replace(
                    row,
                    review=composition_review_evidence(
                        assertion,
                        source_id=run.source_id,
                        document_id=run.document_id,
                        proposals=proposals,
                        accepted=ledger.get_assertion(assertion.id),
                    ),
                )
                for row, assertion in resolved
            ]
    else:
        rows = [row for row, _ in resolved]
    return InspectCompositionOutcomesResult(
        ingestion_run_id=input.ingestion_run_id,
        total_events=len(rows),
        counts={status: sum(1 for row in rows if row.status == status) for status in _STATUSES},
        rows=tuple(sorted(rows, key=lambda row: (row.paragraphs, row.event_id))),
    )


def _resolve_outcome(
    *,
    event_id: str,
    evidence: tuple[EventEvidence, ...],
    load: Callable[[str], EventCompositionRecord],
) -> tuple[CompositionOutcomeRow, Assertion | None]:
    """Resolve one Event from exactly one retained evidence set."""
    paragraphs = tuple(sorted({paragraph for paragraph, _digest in evidence}))
    if len(evidence) != 1:
        return _invalid(event_id, paragraphs, "conflicting paragraph evidence"), None
    try:
        record = load(event_id)
    except FileNotFoundError:
        return CompositionOutcomeRow(event_id, "missing", paragraphs), None
    except OSError:
        return _invalid(event_id, paragraphs, "outcome is unreadable"), None
    except ValidationError:
        return _invalid(event_id, paragraphs, "outcome is malformed"), None
    binding = EventCompositionBinding(event_id, evidence[0][1])
    try:
        binding.verify(event_id=record.event_id, source_text_sha256=record.source_text_sha256)
    except CompositionEventMismatchError:
        return _invalid(event_id, paragraphs, "Event ID differs from its file name"), None
    except CompositionSourceDigestMismatchError:
        return _invalid(event_id, paragraphs, "source text digest differs from the paragraph"), None
    if record.status is EventCompositionStatus.HELD:
        assert record.hold_reason is not None
        return CompositionOutcomeRow(event_id, "held", paragraphs, record.hold_reason), None
    if record.status is EventCompositionStatus.COMPOSED:
        return CompositionOutcomeRow(event_id, "composed", paragraphs), record.assertion
    return _invalid(event_id, paragraphs, "unsupported outcome status"), None


def _invalid(event_id: str, paragraphs: tuple[int, ...], diagnostic: str) -> CompositionOutcomeRow:
    return CompositionOutcomeRow(event_id, "invalid", paragraphs, None, diagnostic)


def composition_inspection_to_json(
    result: InspectCompositionOutcomesResult,
) -> dict[str, object]:
    """Serialize the same counts and rows the text report prints."""
    payload = asdict(result)
    payload["schema_version"] = 1
    payload["events"] = payload.pop("rows")
    return payload
