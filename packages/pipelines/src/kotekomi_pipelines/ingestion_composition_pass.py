"""Ingestion composition pass (R20).

After normal ingestion finalizes, retain the exact whole-paragraph token
artifact and initial hold for every Event requiring possible human review.
Already-qualified open assertions belong to the committed ingestion plan.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from kotekomi_adapters.composition_outcome_store import CompositionOutcomeStore
from kotekomi_application import (
    EventCompositionRecord,
    EventEntityLinguisticToken,
    IngestionTokenArtifact,
    LinguisticAnalysis,
    LinguisticAnalysisInput,
    LinguisticAnalyzer,
)
from kotekomi_application.hybrid_event_triggers import HybridEventTriggerPreview
from kotekomi_application.ingestion_event_inputs import ingestion_event_inputs
from kotekomi_application.ingestion_inspection import ParagraphInput
from kotekomi_application.ingestion_token_artifact import replay_whole_paragraph_analysis
from kotekomi_application.linguistic_analysis import IdentifiedLinguisticAnalyzer

from kotekomi_pipelines.ingestion_composition_stage import record_initial_paragraph_holds
from kotekomi_pipelines.ingestion_run_inputs import load_ingestion_run_inputs
from kotekomi_pipelines.ingestion_token_artifact import LocalTokenArtifactWriter


def event_entity_tokens(
    analysis: LinguisticAnalysis,
) -> tuple[EventEntityLinguisticToken, ...]:
    return tuple(
        EventEntityLinguisticToken(
            token_id=token.token_id,
            sentence_id=token.sentence_id,
            text=token.text,
            start=token.start,
            end=token.end,
            lemma=token.lemma,
            part_of_speech=token.part_of_speech.value,
            dependency_relation=token.dependency_relation,
            head_token_id=token.head_token_id,
        )
        for token in analysis.tokens
    )


def compose_ingested_run(
    *,
    ledger_path: Path,
    archive_path: Path,
    analyzer: LinguisticAnalyzer,
    ingestion_run_id: str,
) -> tuple[EventCompositionRecord, ...]:
    """Retain the initial review inventory for every Event of the assigned Run.

    No Event is skipped and no reviewed assertion is invented or accepted.
    """
    paragraphs = load_ingestion_run_inputs(
        ledger_path, archive_path, ingestion_run_id=ingestion_run_id
    )
    store = CompositionOutcomeStore(ledger_path.parent / "composition-outcomes")
    token_root = ledger_path.parent / "token-artifacts"
    records: list[EventCompositionRecord] = []
    for paragraph in paragraphs:
        event_inputs = ingestion_event_inputs(
            source_text=paragraph.text,
            representation_id=paragraph.representation_id,
            paragraph_node_id=paragraph.paragraph_node_id,
            node_start_char=paragraph.node_start_char,
            stage_outputs=paragraph.stage_outputs,
            bundle=paragraph.bundle,
        )
        if not event_inputs:
            continue
        events = tuple(
            (event.event_id, event.trigger_span.start, event.trigger_span.end)
            for event in event_inputs
        )
        hp4 = paragraph.stage_outputs.get("hp4_event_triggers")
        analysis = (
            replay_whole_paragraph_analysis(
                source_text=paragraph.text,
                traces=hp4.traces,
                event_segment_ids=frozenset(event.source_segment_id for event in event_inputs),
                expected_identity=analyzer.configured_identity,
            )
            if isinstance(analyzer, IdentifiedLinguisticAnalyzer)
            and isinstance(hp4, HybridEventTriggerPreview)
            else None
        )
        if analysis is None:
            try:
                analysis = analyzer.analyze(LinguisticAnalysisInput(paragraph.text))
            except (ValueError, RuntimeError):
                # A recoverable analyzer failure stays visible as a typed hold.
                records.extend(
                    _paragraph_holds(
                        paragraph=paragraph,
                        events=events,
                        store=store,
                        hold_reason="inventory_unavailable",
                    )
                )
                continue
        # An invalid deterministic binding is a defect, not a recoverable hold.
        artifact = IngestionTokenArtifact(
            representation_id=paragraph.representation_id,
            text_view_id=event_inputs[0].text_view_id or "",
            paragraph_node_id=paragraph.paragraph_node_id,
            node_start_char=paragraph.node_start_char,
            node_end_char=paragraph.node_start_char + len(paragraph.text),
            source_text_sha256=hashlib.sha256(paragraph.text.encode()).hexdigest(),
            analyzer_identity=analysis.identity.artifact_identity,
            tokens=event_entity_tokens(analysis),
        )
        try:
            LocalTokenArtifactWriter(token_root).write(artifact)
        except OSError:
            # Persistence failure stays durable before it reaches the error stream.
            records.extend(
                _paragraph_holds(
                    paragraph=paragraph,
                    events=events,
                    store=store,
                    hold_reason="artifact_persistence_failed",
                )
            )
            raise
        records.extend(
            record_initial_paragraph_holds(
                source_text=paragraph.text,
                tokens=artifact.tokens,
                events=events,
                store=store,
                unresolved_scope_events=frozenset(
                    event.event_id for event in event_inputs if event.scope_prerequisite is not None
                ),
            )
        )
    return tuple(records)


def _paragraph_holds(
    *,
    paragraph: ParagraphInput,
    events: tuple[tuple[str, int, int], ...],
    store: CompositionOutcomeStore,
    hold_reason: str,
) -> tuple[EventCompositionRecord, ...]:
    """Persist one typed hold per Event when the paragraph cannot be composed."""
    source_text_sha256 = hashlib.sha256(paragraph.text.encode()).hexdigest()
    records: list[EventCompositionRecord] = []
    for event_id, _, _ in events:
        record = EventCompositionRecord.held(event_id, source_text_sha256, hold_reason)
        store.save(record)
        records.append(record)
    return tuple(records)
