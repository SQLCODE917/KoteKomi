"""UI-neutral accumulation of phase results through inspection Ports."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from threading import Event

from kotekomi_domain import DocumentRepresentationBundle

from kotekomi_application.event_review_readiness import EventReviewReadiness
from kotekomi_application.hybrid_document_orchestration import HybridParagraphStageRecord
from kotekomi_application.ingestion_inspection import (
    STAGE_ORDER,
    ArtifactHandle,
    CompositionAnnotation,
    HybridParagraphProgress,
    HybridParagraphStageProgress,
    InspectionArtifactPort,
    InspectionContext,
    InspectionProgressPort,
    InspectionSourcePort,
    ParagraphAnnotationProfile,
    ParagraphInput,
    ParagraphSnapshot,
    build_profile,
)


@dataclass(frozen=True)
class _ParagraphMeta:
    text: str
    representation_id: str
    paragraph_node_id: str
    node_start_char: int
    bundle: DocumentRepresentationBundle | None = None


class InspectionSession:
    """Build validated snapshots; preserve the last valid view on presentation errors."""

    def __init__(
        self,
        source: InspectionSourcePort,
        *,
        context: InspectionContext | None = None,
        artifacts_port: InspectionArtifactPort | None = None,
        on_snapshot: InspectionProgressPort | None = None,
        select_ordinal: int | None = None,
        composition_source: (
            Callable[[tuple[str, ...]], tuple[CompositionAnnotation, ...]] | None
        ) = None,
        review_source: Callable[[ParagraphInput], Mapping[str, EventReviewReadiness]] | None = None,
    ) -> None:
        self._artifact_port = artifacts_port
        self._source = source
        self._context = context
        self._on_snapshot = on_snapshot
        self._select_ordinal = select_ordinal
        self._composition_source = composition_source
        self._review_source = review_source
        self._artifacts: tuple[ArtifactHandle, ...] = ()
        self._bundle: DocumentRepresentationBundle | None = None
        self._outputs: dict[int, dict[str, object]] = {}
        self._snapshots: dict[int, ParagraphSnapshot] = {}

    @property
    def presentation_failed(self) -> bool:
        return any(snapshot.error is not None for snapshot in self._snapshots.values())

    def on_stage_progress(self, event: HybridParagraphStageProgress) -> None:
        if self._select_ordinal is not None and event.ordinal != self._select_ordinal:
            return
        if event.finished:
            self._outputs.pop(event.ordinal, None)
            return
        meta = self._meta(event.representation_id, event.paragraph_node_id)
        if event.stage_id is None:
            self._artifacts = ()
        outputs = self._outputs.setdefault(event.ordinal, {})
        if event.stage_id is not None and event.stage_output is not None:
            outputs[event.stage_id.value] = event.stage_output
            output_id = getattr(event.stage_output, "id", None)
            self._artifacts = tuple(a for a in self._artifacts if a.stage != event.stage_id.value)
            if (
                self._artifact_port is not None
                and isinstance(output_id, str)
                and event.stage_output_sha256 is not None
            ):
                node_id = getattr(event.stage_output, "paragraph_node_id", event.paragraph_node_id)
                if node_id != event.paragraph_node_id:
                    raise ValueError("Inspection artifact belongs to another paragraph.")
                self._artifacts += (
                    self._artifact_port.describe_stage(
                        event.stage_id, output_id, event.stage_output_sha256
                    ),
                )
        self._publish(meta, outputs, event.ordinal, event.total)

    def on_paragraph_progress(self, event: HybridParagraphProgress) -> None:
        checkpoint = event.checkpoint
        snapshot = self._snapshots.get(checkpoint.ordinal)
        if snapshot is None:
            return
        receipt = event.receipt
        context = snapshot.context
        if (
            checkpoint.receipt_id != receipt.id
            or checkpoint.paragraph_node_id != receipt.paragraph_node_id
            or snapshot.profile.paragraph_node_id != receipt.paragraph_node_id
            or snapshot.profile.representation_id != receipt.representation_id
            or (context is not None and context.ingestion_run_id != checkpoint.ingestion_run_id)
        ):
            raise ValueError("The committed receipt does not match this live paragraph.")
        if context is not None:
            context = replace(
                context, receipt_id=receipt.id, policy_manifest_id=receipt.policy_manifest_id
            )
        self._emit(
            replace(
                snapshot,
                profile=snapshot.profile.with_receipt_stages(receipt.stages),
                status=receipt.status.value,
                context=context,
                receipt_reused=event.receipt_reused,
                gap_reasons=receipt.gap_reasons,
            )
        )

    def _meta(self, representation_id: str, paragraph_node_id: str) -> _ParagraphMeta:
        if self._bundle is None or self._bundle.representation.id != representation_id:
            self._bundle = self._source.get_document_representation_bundle(representation_id)
            if self._bundle is None:
                raise ValueError("paragraph references a missing document representation.")
        node = next((item for item in self._bundle.nodes if item.id == paragraph_node_id), None)
        if node is None:
            raise ValueError("paragraph references a missing document node.")
        view = next(item for item in self._bundle.text_views if item.id == node.text_view_id)
        return _ParagraphMeta(
            view.text[node.start_char : node.end_char],
            representation_id,
            paragraph_node_id,
            node.start_char,
            self._bundle,
        )

    def _composition_annotations(
        self, profile: ParagraphAnnotationProfile
    ) -> tuple[CompositionAnnotation, ...]:
        if self._composition_source is None or not profile.events:
            return ()
        return self._composition_source(tuple(event.event_id for event in profile.events))

    def _publish(
        self,
        meta: _ParagraphMeta,
        outputs: dict[str, object],
        ordinal: int,
        total: int,
        status: str = "processing",
        gap_reasons: tuple[str, ...] = (),
        *,
        phase_records: tuple[HybridParagraphStageRecord, ...] = (),
        saved_paragraph: ParagraphInput | None = None,
    ) -> None:
        try:
            profile = build_profile(
                text=meta.text,
                representation_id=meta.representation_id,
                paragraph_node_id=meta.paragraph_node_id,
                node_start_char=meta.node_start_char,
                stage_outputs=outputs,
                bundle=meta.bundle,
                receipt_stages=phase_records,
            )
            profile = replace(
                profile,
                artifacts=tuple(a for a in self._artifacts if a.stage in outputs),
                composition=self._composition_annotations(profile),
            )
            if saved_paragraph is not None and self._review_source is not None and profile.events:
                readiness = self._review_source(saved_paragraph)
                profile = replace(
                    profile,
                    events=tuple(
                        replace(event, review_readiness=readiness.get(event.event_id))
                        for event in profile.events
                    ),
                )
            snapshot = ParagraphSnapshot(
                ordinal, total, profile, status, context=self._context, gap_reasons=gap_reasons
            )
        except Exception as error:
            # Derived presentation failure: never changes canonical ingestion state.
            previous = self._snapshots.get(ordinal)
            if previous is None:
                empty = build_profile(
                    text=meta.text,
                    representation_id=meta.representation_id,
                    paragraph_node_id=meta.paragraph_node_id,
                    node_start_char=meta.node_start_char,
                    stage_outputs={},
                    bundle=meta.bundle,
                )
                previous = ParagraphSnapshot(ordinal, total, empty, status, context=self._context)
            snapshot = replace(previous, error=f"Presentation error: {error}")
        self._emit(snapshot)

    def _emit(self, snapshot: ParagraphSnapshot) -> None:
        self._snapshots[snapshot.ordinal] = snapshot
        if self._on_snapshot is not None:
            self._on_snapshot(snapshot)

    def refresh_composition(self) -> None:
        """Re-emit stored snapshots with freshly persisted composition outcomes.

        A snapshot whose composition outcome did not change is not re-emitted, so
        the live screen updates only where the derived pass produced a result.
        """
        for ordinal in sorted(self._snapshots):
            snapshot = self._snapshots[ordinal]
            composition = self._composition_annotations(snapshot.profile)
            if composition == snapshot.profile.composition:
                continue
            self._emit(
                replace(snapshot, profile=replace(snapshot.profile, composition=composition))
            )

    def replay_stored(
        self,
        paragraphs: Sequence[ParagraphInput],
        select_ordinal: int | None,
        delay: float = 0.0,
        stop: Event | None = None,
        *,
        document_total: int | None = None,
        emit_progress: bool = True,
        wait_for_phase: Callable[[], None] | None = None,
    ) -> None:
        total = len(paragraphs) if document_total is None else document_total
        for paragraph in paragraphs:
            if stop is not None and stop.is_set():
                return
            if select_ordinal is not None and paragraph.ordinal != select_ordinal:
                continue
            meta = _ParagraphMeta(
                paragraph.text,
                paragraph.representation_id,
                paragraph.paragraph_node_id,
                paragraph.node_start_char,
                paragraph.bundle,
            )
            self._context = paragraph.context or self._context
            self._artifacts = paragraph.artifacts
            outputs: dict[str, object] = {}
            if emit_progress:
                self._publish(
                    meta,
                    outputs,
                    paragraph.ordinal,
                    total,
                    "replaying",
                    phase_records=paragraph.phase_records,
                )
            for stage in STAGE_ORDER:
                if stop is not None and stop.is_set():
                    return
                if stage not in paragraph.stage_outputs:
                    continue
                if emit_progress and delay:
                    if wait_for_phase is not None:
                        wait_for_phase()
                    elif stop is None:
                        time.sleep(delay)
                    elif stop.wait(delay):
                        return
                outputs[stage] = paragraph.stage_outputs[stage]
                if emit_progress:
                    self._publish(
                        meta,
                        outputs,
                        paragraph.ordinal,
                        total,
                        "replaying",
                        phase_records=paragraph.phase_records,
                    )
            self._publish(
                meta,
                outputs,
                paragraph.ordinal,
                total,
                paragraph.status,
                paragraph.gap_reasons,
                phase_records=paragraph.phase_records,
                saved_paragraph=paragraph,
            )
