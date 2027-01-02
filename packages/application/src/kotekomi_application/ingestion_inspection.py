"""Pure per-paragraph annotation model for the replay reader.

Two persisted coordinate systems are preserved for source-aware presentation:

* Segment-local spans are rebuilt by re-running the HP-1 segmenter and deriving
  each ``SourceSegment`` identity with ``hybrid_source_segment_id``.
* Text-View absolute spans (``ReferenceSpan``) retain their source identities.
  Local targets also receive paragraph offsets; external targets remain absolute.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Protocol, cast

from kotekomi_domain import (
    Actor,
    Assertion,
    DocumentReferenceKind,
    DocumentRepresentationBundle,
    Event,
    Organization,
    PdfTargetUriEvidence,
    ProposedAssertion,
)
from kotekomi_domain.models import JsonValue, ReviewStatus

from kotekomi_application.context_planning import (
    PARAGRAPH_SEGMENT_V2,
    SourceSegment,
    paragraph_source_segments,
)
from kotekomi_application.event_entity_connections import (
    EventEntityLinguisticToken,
    event_entity_linguistic_evidence_from_trace,
)
from kotekomi_application.event_review_readiness import EventReviewReadiness
from kotekomi_application.hybrid_document_orchestration import (
    HYBRID_STAGE_ORDER,
    HybridParagraphReceipt,
    HybridParagraphStageRecord,
    HybridStageDisposition,
    HybridStageId,
    IngestionParagraphCheckpoint,
    hybrid_stage_output_status,
)
from kotekomi_application.hybrid_document_references import HybridReferencePreview, ReferenceSpan
from kotekomi_application.hybrid_entity_grounding import HybridEntityGroundingPreview
from kotekomi_application.hybrid_event_semantics import (
    SOURCE_BOUND_TIME_PRESENTATION_POLICIES,
    HybridEventSemanticsPreview,
)
from kotekomi_application.hybrid_event_triggers import (
    HybridEventTriggerPreview,
    event_trigger_paragraph_ranges,
)
from kotekomi_application.hybrid_mention_boundary_adjudication import (
    effective_mention_candidate_ids,
)
from kotekomi_application.hybrid_mention_interpretation import (
    HybridExtractionPreview,
    MentionBoundaryStatus,
    hybrid_source_segment_id,
)
from kotekomi_application.hybrid_proposed_changes import HybridProposalPlan, PlannedProposedChange
from kotekomi_application.hybrid_standing_facts import StandingFactPlan
from kotekomi_application.ingestion_event_inputs import (
    IngestionEventInput,
    ingestion_event_inputs,
)
from kotekomi_application.predicate_argument_receipt import (
    CORE_PREDICATE_ROLES,
    PREDICATE_ARGUMENT_OBSERVATION_STAGE,
    PREDICATE_ARGUMENT_STAGE,
    replay_predicate_argument_stage_evidence,
)
from kotekomi_application.source_ranges import SourceRange, document_reference_sha256

STAGE_ORDER: tuple[str, ...] = tuple(item.value for item in HYBRID_STAGE_ORDER)


@dataclass(frozen=True)
class Span:
    """One exact half-open range in paragraph-local character offsets."""

    start: int
    end: int
    text: str


@dataclass(frozen=True)
class Segment:
    """One authoritative paragraph SourceSegment with its HP-1 identity."""

    segment_id: str
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class MentionAnnotation:
    span: Span
    type_hints: tuple[str, ...]
    selected: bool
    producers: int


@dataclass(frozen=True)
class ReferenceTargetAnnotation:
    node_id: str
    text_view_id: str
    start_char: int
    end_char: int
    text: str
    local_span: Span | None
    uri_links: tuple[PdfTargetUriEvidence, ...] = ()


@dataclass(frozen=True)
class ReferenceAnnotation:
    source_span: Span
    targets: tuple[ReferenceTargetAnnotation, ...]
    kind: str
    status: str
    reason: str
    source_reference_id: str | None = None
    source_reference_sha256: str | None = None
    source_bundle_sha256: str | None = None


@dataclass(frozen=True)
class GroundingAnnotation:
    span: Span
    top_id: str | None
    top_label: str | None
    score: float | None


@dataclass(frozen=True)
class TriggerAnnotation:
    trigger_id: str
    span: Span
    head_span: Span
    label: str


@dataclass(frozen=True)
class EventAnnotation:
    event_id: str
    trigger_span: Span
    trigger_label: str
    head_text: str
    review_readiness: EventReviewReadiness | None = None


@dataclass(frozen=True)
class StandingFactAnnotation:
    subject_span: Span | None
    relation_span: Span | None
    object_span: Span | None
    subject_label: str
    relation_label: str
    object_selector: str
    disposition: str


@dataclass(frozen=True)
class ProposedChangeAnnotation:
    """One display-resolved PlannedProposedChange for the HP-7 plan."""

    change_id: str
    record_type: str
    record_id: str
    name: str
    assertion: ProposedAssertion | None = None
    evidence_spans: tuple[Span, ...] = ()


@dataclass(frozen=True)
class ProposalPlanAnnotation:
    """One HP-7 proposal decision binding a source event to its changes."""

    event_id: str
    trigger_span: Span
    proposed_changes: tuple[ProposedChangeAnnotation, ...]

    @property
    def evidence_spans(self) -> tuple[Span, ...]:
        return tuple(
            dict.fromkeys(
                span
                for change in self.proposed_changes
                for span in change.evidence_spans
                if span != self.trigger_span
            )
        )


@dataclass(frozen=True)
class ParagraphAnnotationProfile:
    """UI-neutral derived intelligence for exactly one authoritative paragraph."""

    text: str
    representation_id: str
    paragraph_node_id: str
    node_start_char: int
    text_view_id: str | None
    segments: tuple[Segment, ...]
    mentions: tuple[MentionAnnotation, ...]
    references: tuple[ReferenceAnnotation, ...]
    groundings: tuple[GroundingAnnotation, ...]
    triggers: tuple[TriggerAnnotation, ...]
    events: tuple[EventAnnotation, ...]
    standing_facts: tuple[StandingFactAnnotation, ...]
    present_stages: frozenset[str]
    source_citations: tuple[ReferenceAnnotation, ...] = ()
    proposal_plan: tuple[ProposalPlanAnnotation, ...] = ()
    stage_statuses: tuple[tuple[str, str], ...] = ()
    records: tuple[InspectionRecord, ...] = ()
    artifacts: tuple[ArtifactHandle, ...] = ()
    phase_diagnostics: tuple[tuple[str, tuple[str, ...]], ...] = ()
    composition: tuple[CompositionAnnotation, ...] = ()

    def with_receipt_stages(
        self, stages: tuple[HybridParagraphStageRecord, ...]
    ) -> ParagraphAnnotationProfile:
        if not stages:
            return self
        visible = tuple(
            stage
            for stage in stages
            if stage.stage_id.value in self.present_stages
            or stage.disposition is HybridStageDisposition.NOT_RUN
        )
        return replace(
            self,
            stage_statuses=tuple(
                (stage.stage_id.value, stage.terminal_status or "not run") for stage in visible
            ),
            phase_diagnostics=tuple((stage.stage_id.value, stage.diagnostics) for stage in visible),
        )


@dataclass(frozen=True)
class CompositionProposalReview:
    id: str
    review_status: ReviewStatus


@dataclass(frozen=True)
class CompositionAnnotation:
    """One Event's source-grounded composition outcome for the replay view."""

    event_id: str
    status: str
    source_text_sha256: str
    span: Span | None = None
    object_span: Span | None = None
    assertion: Assertion | None = None
    hold_reason: str | None = None
    unavailable_reference: str | None = None
    subject_name: str | None = None
    proposals: tuple[CompositionProposalReview, ...] = ()
    outcome_path: str | None = None
    outcome_sha256: str | None = None


@dataclass(frozen=True)
class InspectionRecord:
    key: str
    stage: str
    record_id: str
    record_type: str
    spans: tuple[Span, ...]
    data: dict[str, JsonValue]
    related_ids: tuple[str, ...] = ()
    trace_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ArtifactHandle:
    stage: str
    output_id: str
    path: str
    sha256: str


@dataclass(frozen=True)
class InspectionContext:
    ingestion_run_id: str
    state_root: str
    receipt_id: str | None = None
    policy_manifest_id: str | None = None
    coverage_report_id: str | None = None
    archive_root: str | None = None


@dataclass(frozen=True)
class ParagraphSnapshot:
    ordinal: int
    total: int
    profile: ParagraphAnnotationProfile
    status: str = "processing"
    error: str | None = None
    context: InspectionContext | None = None
    receipt_reused: bool = False
    gap_reasons: tuple[str, ...] = ()


class InspectionSourcePort(Protocol):
    def get_document_representation_bundle(
        self, record_id: str
    ) -> DocumentRepresentationBundle | None: ...


class InspectionProgressPort(Protocol):
    def __call__(self, snapshot: ParagraphSnapshot, /) -> None: ...


class InspectionControlPort(Protocol):
    def __call__(self) -> None: ...


class InspectionClipboardPort(Protocol):
    def copy(self, text: str) -> str: ...


def _to_segment(segment_id: str, segment: SourceSegment) -> Segment:
    return Segment(
        segment_id=segment_id,
        start=segment.start_char,
        end=segment.end_char,
        text=segment.exact_text,
    )


def normalize_segment_span(*, segment: SourceSegment, start: int, end: int) -> Span:
    """Map a segment-local start/end pair to a paragraph-global ``Span``."""
    if start < 0 or end <= start or end > len(segment.exact_text):
        raise ValueError("segment-local span falls outside its SourceSegment.")
    return Span(
        start=segment.start_char + start,
        end=segment.start_char + end,
        text=segment.exact_text[start:end],
    )


def normalize_text_view_span(
    *, start_char: int, end_char: int, text: str, node_start_char: int
) -> Span:
    """Map a Text-View absolute span to a paragraph-global ``Span``."""
    start = start_char - node_start_char
    end = end_char - node_start_char
    if start < 0 or end <= start:
        raise ValueError("reference span falls outside its paragraph node.")
    return Span(start=start, end=end, text=text)


def _resolve_segment(by_id: Mapping[str, SourceSegment], source_segment_id: str) -> SourceSegment:
    segment = by_id.get(source_segment_id)
    if segment is None:
        raise ValueError(f"stage output references unknown SourceSegment {source_segment_id}.")
    return segment


def _optional_span(segment: SourceSegment, start: int | None, end: int | None) -> Span | None:
    if (start is None) != (end is None):
        raise ValueError("optional annotation span has incomplete coordinates.")
    if start is None or end is None:
        return None
    return normalize_segment_span(segment=segment, start=start, end=end)


def _stage[T](
    stage_outputs: Mapping[str, object], stage: HybridStageId, expected: type[T]
) -> T | None:
    if stage.value not in stage_outputs:
        return None
    value = stage_outputs[stage.value]
    if not isinstance(value, expected):
        raise ValueError(f"{stage.value} output is not a {expected.__name__}.")
    return value


def _mentions(
    preview: HybridExtractionPreview, by_id: Mapping[str, SourceSegment]
) -> tuple[MentionAnnotation, ...]:
    selected_ids = set(
        effective_mention_candidate_ids(preview.boundary_decisions, preview.boundary_adjudications)
    )
    mentions: list[MentionAnnotation] = []
    for candidate in preview.candidates:
        segment = _resolve_segment(by_id, candidate.source_segment_id)
        mentions.append(
            MentionAnnotation(
                span=normalize_segment_span(
                    segment=segment, start=candidate.start, end=candidate.end
                ),
                type_hints=tuple(item.value for item in candidate.type_hints),
                selected=candidate.id in selected_ids,
                producers=len(candidate.observation_ids),
            )
        )
    return tuple(mentions)


def _reference_target(
    span: ReferenceSpan,
    bundle: DocumentRepresentationBundle,
    paragraph_node_id: str,
    node_start_char: int,
) -> ReferenceTargetAnnotation:
    nodes = {node.id: node for node in bundle.nodes}
    views = {view.id: view for view in bundle.text_views}
    node = nodes.get(span.node_id)
    view = views.get(span.text_view_id)
    if node is None or view is None:
        raise ValueError("reference target source is missing.")
    if (
        span.representation_id != bundle.representation.id
        or node.text_view_id != view.id
        or not node.start_char <= span.start_char < span.end_char <= node.end_char
        or view.text[span.start_char : span.end_char] != span.text
    ):
        raise ValueError("reference target does not match its source.")
    local = None
    if span.node_id == paragraph_node_id:
        local = normalize_text_view_span(
            start_char=span.start_char,
            end_char=span.end_char,
            text=span.text,
            node_start_char=node_start_char,
        )
    return ReferenceTargetAnnotation(
        node_id=span.node_id,
        text_view_id=span.text_view_id,
        start_char=span.start_char,
        end_char=span.end_char,
        text=span.text,
        local_span=local,
    )


def _references(
    preview: HybridReferencePreview,
    bundle: DocumentRepresentationBundle | None,
    paragraph_node_id: str,
    node_start_char: int,
) -> tuple[ReferenceAnnotation, ...]:
    if bundle is None:
        raise ValueError("reference annotations require source context.")
    spans_by_id = preview.antecedent_spans_by_id()
    references: list[ReferenceAnnotation] = []
    for decision in preview.reference_decisions:
        source = _reference_target(
            decision.reference_span, bundle, paragraph_node_id, node_start_char
        )
        if source.local_span is None:
            raise ValueError("reference source is outside its paragraph.")
        targets: list[ReferenceTargetAnnotation] = []
        for span_id in decision.antecedent_span_ids:
            target = spans_by_id.get(span_id)
            if target is None:
                raise ValueError("reference target is missing.")
            targets.append(_reference_target(target, bundle, paragraph_node_id, node_start_char))
        references.append(
            ReferenceAnnotation(
                source_span=source.local_span,
                targets=tuple(targets),
                kind=decision.reference_kind.value,
                status=decision.status.value,
                reason=decision.reason.value,
            )
        )
    return tuple(references)


def _source_citations(
    bundle: DocumentRepresentationBundle | None, paragraph_node_id: str, node_start_char: int
) -> tuple[ReferenceAnnotation, ...]:
    """Project an existing source link, not a new HP-2 semantic reference decision."""
    if bundle is None:
        return ()
    nodes = {node.id: node for node in bundle.nodes}
    views = {view.id: view for view in bundle.text_views}
    citations: list[ReferenceAnnotation] = []
    for reference in bundle.references:
        native = reference.pdf_native_evidence
        if (
            reference.kind is not DocumentReferenceKind.CITATION
            or native is None
            or reference.marker_node_id != paragraph_node_id
        ):
            continue
        target = nodes[reference.target_node_id]
        view = views[target.text_view_id]
        citations.append(
            ReferenceAnnotation(
                source_span=normalize_text_view_span(
                    start_char=reference.marker_start_char,
                    end_char=reference.marker_end_char,
                    text=reference.marker_text,
                    node_start_char=node_start_char,
                ),
                targets=(
                    ReferenceTargetAnnotation(
                        node_id=target.id,
                        text_view_id=view.id,
                        start_char=target.start_char,
                        end_char=target.end_char,
                        text=view.text[target.start_char : target.end_char],
                        local_span=None,
                        uri_links=native.target_uri_links,
                    ),
                ),
                kind="citation",
                status="source_bound",
                reason=(
                    f"PDF destination name and page match label {native.target_label_text} "
                    f"on page {native.destination_page_number}. Raw anchor coordinates are not "
                    "verified target-region geometry. Source link, not a semantic assertion."
                ),
                source_reference_id=reference.id,
                source_reference_sha256=document_reference_sha256(reference),
                source_bundle_sha256=bundle.representation.canonical_output_digest,
            )
        )
    return tuple(citations)


def _groundings(
    preview: HybridEntityGroundingPreview, by_id: Mapping[str, SourceSegment]
) -> tuple[GroundingAnnotation, ...]:
    groundings: list[GroundingAnnotation] = []
    for link in preview.link_evidence:
        segment = _resolve_segment(by_id, link.source_segment_id)
        top = link.candidates[0] if link.candidates else None
        groundings.append(
            GroundingAnnotation(
                span=normalize_segment_span(segment=segment, start=link.start, end=link.end),
                top_id=top.wikidata_id if top else None,
                top_label=top.label if top else None,
                score=top.score if top else None,
            )
        )
    return tuple(groundings)


def _triggers(
    preview: HybridEventTriggerPreview, by_id: Mapping[str, SourceSegment]
) -> tuple[TriggerAnnotation, ...]:
    triggers: list[TriggerAnnotation] = []
    for trigger in preview.triggers:
        expression, head = event_trigger_paragraph_ranges(trigger, by_id)
        triggers.append(
            TriggerAnnotation(
                trigger_id=trigger.id,
                span=Span(expression.start, expression.end, expression.text),
                head_span=Span(head.start, head.end, head.text),
                label=trigger.event_type_label,
            )
        )
    return tuple(triggers)


def _events(inputs: tuple[IngestionEventInput, ...]) -> tuple[EventAnnotation, ...]:
    return tuple(
        EventAnnotation(
            event_id=item.event_id,
            trigger_span=Span(item.trigger.start, item.trigger.end, item.trigger.text),
            trigger_label=item.trigger_label,
            head_text=item.trigger_head.text,
        )
        for item in inputs
    )


def _standing_facts(
    plan: StandingFactPlan, by_id: Mapping[str, SourceSegment]
) -> tuple[StandingFactAnnotation, ...]:
    decision_by_draft = {decision.draft_id: decision for decision in plan.decisions}
    facts: list[StandingFactAnnotation] = []
    for draft in plan.drafts:
        segment = _resolve_segment(by_id, draft.source_segment_id)
        decision = decision_by_draft.get(draft.id)
        if decision is None:
            raise ValueError("standing fact references a missing decision.")
        facts.append(
            StandingFactAnnotation(
                subject_span=_optional_span(segment, draft.subject_start, draft.subject_end),
                relation_span=_optional_span(segment, draft.relation_start, draft.relation_end),
                object_span=_optional_span(segment, draft.object_start, draft.object_end),
                subject_label=draft.subject_label,
                relation_label=draft.relation_label,
                object_selector=draft.object_selector,
                disposition=decision.disposition.value,
            )
        )
    return tuple(facts)


def _proposed_change_annotation(
    change: PlannedProposedChange, support_spans: Mapping[str, Span]
) -> ProposedChangeAnnotation:
    """Parse planned Domain records, without interpreting an Assertion as accepted."""
    record = cast(dict[str, object], change.proposed_json["record"])
    record_type = cast(str, change.proposed_json["record_type"])
    record_bytes = json.dumps(record, ensure_ascii=False)
    if record_type == "Assertion":
        assertion = ProposedAssertion.model_validate_json(record_bytes)
        if any(target not in support_spans for target in assertion.evidence_target_ids):
            raise ValueError("Planned Assertion has no retained Source support span.")
        value = (
            assertion.object_value
            if assertion.object_value is not None
            else assertion.object_entity_id
        )
        return ProposedChangeAnnotation(
            change.id,
            record_type,
            assertion.id,
            f"{assertion.relation_label} {value}",
            assertion,
            tuple(support_spans[target] for target in assertion.evidence_target_ids),
        )
    if record_type == "Actor":
        parsed = Actor.model_validate_json(record_bytes)
    elif record_type == "Organization":
        parsed = Organization.model_validate_json(record_bytes)
    elif record_type == "Event":
        parsed = Event.model_validate_json(record_bytes)
    else:
        raise ValueError(f"unsupported HP-7 record type: {record_type}.")
    return ProposedChangeAnnotation(
        change_id=change.id,
        record_type=record_type,
        record_id=parsed.id,
        name=parsed.name,
    )


def _proposals(
    plan: HybridProposalPlan,
    events: tuple[EventAnnotation, ...],
    support_spans: Mapping[str, Span],
) -> tuple[ProposalPlanAnnotation, ...]:
    event_by_id = {event.event_id: event for event in events}
    change_by_id = {
        change.id: _proposed_change_annotation(change, support_spans)
        for change in plan.proposed_changes
    }
    proposals: list[ProposalPlanAnnotation] = []
    for decision in plan.decisions:
        event = event_by_id.get(decision.source_grounded_event_id)
        if event is None:
            raise ValueError("proposal references a missing source-grounded Event.")
        proposals.append(
            ProposalPlanAnnotation(
                event_id=decision.source_grounded_event_id,
                trigger_span=event.trigger_span,
                proposed_changes=tuple(
                    change_by_id[change_id] for change_id in decision.proposed_change_ids
                ),
            )
        )
    return tuple(proposals)


def _check(span: Span, text: str) -> None:
    if not (0 <= span.start < span.end <= len(text)):
        raise ValueError("annotation span is outside the paragraph.")
    if text[span.start : span.end] != span.text:
        raise ValueError("annotation span text does not match the paragraph.")


def build_profile(
    *,
    text: str,
    representation_id: str,
    paragraph_node_id: str,
    node_start_char: int,
    stage_outputs: Mapping[str, object],
    bundle: DocumentRepresentationBundle | None = None,
    receipt_stages: tuple[HybridParagraphStageRecord, ...] = (),
) -> ParagraphAnnotationProfile:
    """Build source annotations and prefer committed stage records for status and diagnostics."""
    identified_segments = tuple(
        (hybrid_source_segment_id(representation_id, paragraph_node_id, segment), segment)
        for segment in paragraph_source_segments(text, PARAGRAPH_SEGMENT_V2)
    )
    by_id = dict(identified_segments)
    if set(stage_outputs) - set(STAGE_ORDER):
        raise ValueError("unknown replay stage.")
    if bundle is not None and bundle.representation.id != representation_id:
        raise ValueError("source context belongs to another representation.")

    mentions_preview = _stage(stage_outputs, HybridStageId.HP1_MENTIONS, HybridExtractionPreview)
    references_preview = _stage(stage_outputs, HybridStageId.HP2_REFERENCES, HybridReferencePreview)
    grounding_preview = _stage(
        stage_outputs, HybridStageId.HP3_GROUNDING, HybridEntityGroundingPreview
    )
    triggers_preview = _stage(
        stage_outputs, HybridStageId.HP4_EVENT_TRIGGERS, HybridEventTriggerPreview
    )
    semantics_preview = _stage(
        stage_outputs, HybridStageId.HP6_EVENT_SEMANTICS, HybridEventSemanticsPreview
    )
    standing_facts_plan = _stage(stage_outputs, HybridStageId.HP10_STANDING_FACTS, StandingFactPlan)
    proposal_plan = _stage(stage_outputs, HybridStageId.HP7_PROPOSAL_PLAN, HybridProposalPlan)
    phase_outputs = (
        (HybridStageId.HP1_MENTIONS, mentions_preview),
        (HybridStageId.HP2_REFERENCES, references_preview),
        (HybridStageId.HP3_GROUNDING, grounding_preview),
        (HybridStageId.HP4_EVENT_TRIGGERS, triggers_preview),
        (HybridStageId.HP6_EVENT_SEMANTICS, semantics_preview),
        (HybridStageId.HP10_STANDING_FACTS, standing_facts_plan),
        (HybridStageId.HP7_PROPOSAL_PLAN, proposal_plan),
    )
    for _, preview in phase_outputs:
        if preview is not None and preview.representation_id != representation_id:
            raise ValueError("stage output belongs to another representation.")

    mentions = _mentions(mentions_preview, by_id) if mentions_preview else ()
    references = (
        _references(references_preview, bundle, paragraph_node_id, node_start_char)
        if references_preview
        else ()
    )
    source_citations = _source_citations(bundle, paragraph_node_id, node_start_char)
    groundings = _groundings(grounding_preview, by_id) if grounding_preview else ()
    triggers = _triggers(triggers_preview, by_id) if triggers_preview else ()
    events = _events(
        ingestion_event_inputs(
            source_text=text,
            representation_id=representation_id,
            paragraph_node_id=paragraph_node_id,
            node_start_char=node_start_char,
            stage_outputs=stage_outputs,
            bundle=bundle,
        )
    )
    standing_facts = _standing_facts(standing_facts_plan, by_id) if standing_facts_plan else ()
    # Direct Event proposals reference the same exact HP-6 support target as
    # their source-grounded Event. Preserve that paragraph-local source span.
    support_spans: dict[str, Span] = {}
    for event in semantics_preview.source_grounded_events if semantics_preview else ():
        segment = _resolve_segment(by_id, event.source_segment_id)
        target = event.mention.support_evidence_target_id
        support = normalize_segment_span(segment=segment, start=0, end=len(segment.exact_text))
        if support_spans.setdefault(target, support) != support:
            raise ValueError("Event support target refers to conflicting Source spans.")
    proposals = _proposals(proposal_plan, events, support_spans) if proposal_plan else ()

    for mention in mentions:
        _check(mention.span, text)
    for reference in (*references, *source_citations):
        _check(reference.source_span, text)
        for target in reference.targets:
            if target.local_span is not None:
                _check(target.local_span, text)
    for grounding in groundings:
        _check(grounding.span, text)
    for trigger in triggers:
        _check(trigger.span, text)
        _check(trigger.head_span, text)
    for event in events:
        _check(event.trigger_span, text)
    for fact in standing_facts:
        if fact.subject_span is not None:
            _check(fact.subject_span, text)
        if fact.relation_span is not None:
            _check(fact.relation_span, text)
        if fact.object_span is not None:
            _check(fact.object_span, text)
    for proposal in proposals:
        _check(proposal.trigger_span, text)
        for support in proposal.evidence_spans:
            _check(support, text)

    profile = ParagraphAnnotationProfile(
        text=text,
        representation_id=representation_id,
        paragraph_node_id=paragraph_node_id,
        node_start_char=node_start_char,
        text_view_id=next(
            (node.text_view_id for node in bundle.nodes if node.id == paragraph_node_id), None
        )
        if bundle is not None
        else None,
        segments=tuple(
            _to_segment(segment_id, segment) for segment_id, segment in identified_segments
        ),
        mentions=mentions,
        references=references,
        source_citations=source_citations,
        groundings=groundings,
        triggers=triggers,
        events=events,
        standing_facts=standing_facts,
        present_stages=frozenset(stage_outputs),
        proposal_plan=proposals,
    )
    records = inspection_records(stage_outputs, profile)
    if receipt_stages:
        return replace(profile.with_receipt_stages(receipt_stages), records=records)
    return replace(
        profile,
        records=records,
        stage_statuses=tuple(
            (stage.value, hybrid_stage_output_status(preview))
            for stage, preview in phase_outputs
            if preview is not None
        ),
        phase_diagnostics=tuple(
            (stage, tuple(getattr(output, "diagnostics", ())))
            for stage, output in stage_outputs.items()
        ),
    )


@dataclass(frozen=True)
class HybridParagraphProgress:
    checkpoint: IngestionParagraphCheckpoint
    total: int
    receipt: HybridParagraphReceipt
    receipt_reused: bool


@dataclass(frozen=True)
class HybridParagraphStageProgress:
    """One live event inside a single paragraph route.

    ``stage_id`` is ``None`` for the paragraph-started and paragraph-finished
    boundary events; otherwise it names the stage that just completed and
    ``stage_output`` carries that stage's parsed preview or plan object. The digest pins the
    published Archive bytes.
    """

    ordinal: int
    total: int
    representation_id: str
    paragraph_node_id: str
    stage_id: HybridStageId | None
    stage_output: object | None
    finished: bool
    stage_output_sha256: str | None = None


@dataclass(frozen=True)
class ParagraphInput:
    """One authoritative paragraph plus the persisted stage outputs behind it."""

    ordinal: int
    text: str
    representation_id: str
    paragraph_node_id: str
    node_start_char: int
    status: str
    gap_reasons: tuple[str, ...]
    stage_outputs: Mapping[str, object]
    bundle: DocumentRepresentationBundle | None = None
    context: InspectionContext | None = None
    artifacts: tuple[ArtifactHandle, ...] = ()
    phase_records: tuple[HybridParagraphStageRecord, ...] = ()


def _native_role_records(
    parent: HybridEventTriggerPreview,
    semantics: HybridEventSemanticsPreview | None,
    profile: ParagraphAnnotationProfile,
    mentions: tuple[InspectionRecord, ...],
    start_indices: Mapping[str, int],
) -> tuple[InspectionRecord, ...]:
    """Project existing source-local receipts; neither qualify nor publish their roles."""
    rows: list[InspectionRecord] = []
    by_segment = {s.segment_id: s for s in profile.segments}
    by_trace = {t.id: t for t in parent.traces}
    # One retained parser projection per segment, reused by all its role candidates.
    linguistic: dict[str, dict[str, EventEntityLinguisticToken]] = {}

    def token_data(t: EventEntityLinguisticToken, offset: int) -> dict[str, JsonValue]:
        return {
            "id": t.token_id,
            "text": t.text,
            "range": [offset + t.start, offset + t.end],
            **({"xpos": t.xpos} if t.xpos is not None else {}),
            **({"ud_features": t.ud_features} if t.ud_features is not None else {}),
        }

    indices = dict(start_indices)
    for evidence in replay_predicate_argument_stage_evidence(
        parent,
        {key: segment.text for key, segment in by_segment.items()},
        derived_traces=tuple(t for t in semantics.traces if t.stage_id == PREDICATE_ARGUMENT_STAGE)
        if semantics is not None
        else None,
    ):
        receipt = evidence.receipt
        observation, derived = evidence.observation, evidence.derived
        segment = by_segment[receipt.source_segment_id]
        stage = "hp4_event_triggers" if observation else "hp6_event_semantics"
        trace = observation or derived
        assert trace is not None
        frame_prefix = f"{trace.id}:sentence:{receipt.sentence_id}" if observation else trace.id
        if receipt.linguistic_trace_id not in linguistic:
            evidence = event_entity_linguistic_evidence_from_trace(
                by_trace[receipt.linguistic_trace_id], source_text=segment.text
            )
            linguistic[receipt.linguistic_trace_id] = {t.token_id: t for t in evidence.tokens}
        tokens = linguistic[receipt.linguistic_trace_id]

        def span(role_range: SourceRange, segment: Segment = segment) -> Span:
            result = Span(
                segment.start + role_range.start,
                segment.start + role_range.end,
                role_range.text,
            )
            _check(result, profile.text)
            return result

        for frame_index, frame in enumerate(receipt.frames):
            frame_id = f"{frame_prefix}:frame:{frame_index}"
            predicate_spans = tuple(span(r.source_range) for r in frame.roles if r.label == "PRED")
            trigger_ids = {t.trigger_id for t in profile.triggers if t.head_span in predicate_spans}
            event_ids = {
                e.id
                for e in (semantics.source_grounded_events if semantics else ())
                if e.trigger_id in trigger_ids
            }
            assessments = tuple(
                a
                for a in (semantics.direct_assessments if semantics else ())
                if derived is not None
                and a.predicate_argument_trace_id == derived.id
                and a.source_grounded_event_id in event_ids
            )
            for role_index, role in enumerate(frame.roles):
                value = span(role.source_range)
                local_tokens = tuple(tokens[t] for t in role.token_ids)
                token_ids = set(role.token_ids)
                # Independently retained parser context that the native role
                # frame omits is still exact source evidence, not a modality.
                auxiliary_context = tuple(
                    t
                    for t in tokens.values()
                    if role.label == "PRED"
                    and t.sentence_id == receipt.sentence_id
                    and t.head_token_id in token_ids
                    and t.part_of_speech == "AUX"
                    and t.dependency_relation in {"aux", "aux:pass"}
                )
                heads = tuple(
                    t
                    for t in local_tokens
                    if t.part_of_speech != "PUNCT" and t.head_token_id not in token_ids
                )

                inner_mentions = tuple(
                    m
                    for m in mentions
                    if m.data.get("effective_selected") is True
                    and value.start <= m.spans[0].start < m.spans[0].end <= value.end
                )
                predicate_morphology = tuple(
                    t
                    for t in local_tokens
                    if role.label == "PRED" and (t.xpos is not None or t.ud_features is not None)
                )
                carried_time = tuple(
                    a
                    for a in assessments
                    if semantics is not None
                    and semantics.route_policy_id in SOURCE_BOUND_TIME_PRESENTATION_POLICIES
                    and role.label == "ARGM-TMP"
                    and a.bound.time == role.source_range
                    and a.bound.time_attachment_token_id is not None
                )
                carried_context = tuple(
                    a for a in assessments if role in a.bound.predicate_context_roles
                )
                data: dict[str, JsonValue] = {
                    "authority": "source_candidate_only",
                    "frame_id": frame_id,
                    "frame_status": frame.status,
                    "hold_reason": frame.hold_reason,
                    "role_label": role.label,
                    "sentence_id": receipt.sentence_id,
                    "token_ids": list(role.token_ids),
                    "value_head": token_data(heads[0], segment.start)
                    if role.label in CORE_PREDICATE_ROLES and len(heads) == 1
                    else None,
                    "syntax_links": [
                        {
                            "dependent": token_data(t, segment.start),
                            "head": token_data(tokens[t.head_token_id], segment.start),
                            "dependency_relation": t.dependency_relation,
                        }
                        for t in local_tokens
                        if t.head_token_id is not None
                        and t.head_token_id in token_ids
                        and t.part_of_speech != "PUNCT"
                    ],
                    "syntax_authority": "parser_dependency_only",
                    **(
                        {
                            "predicate_morphology": [
                                token_data(t, segment.start) for t in predicate_morphology
                            ],
                            "morphology_authority": "parser_annotation_only",
                        }
                        if predicate_morphology
                        else {}
                    ),
                    **(
                        {
                            "auxiliary_context": [
                                {
                                    **token_data(t, segment.start),
                                    "dependency_relation": t.dependency_relation,
                                }
                                for t in auxiliary_context
                            ],
                            "auxiliary_role_diagnostics": [
                                reason
                                for reason in (semantics.diagnostics if semantics else ())
                                if any(
                                    reason == f"direct_auxiliary_actuality_held:{event_id}"
                                    for event_id in event_ids
                                )
                            ],
                        }
                        if auxiliary_context
                        else {}
                    ),
                    "native_assessments": [
                        {
                            "proposition_id": a.proposition.id,
                            "disposition": a.decision.disposition.value,
                        }
                        for a in assessments
                    ],
                    **(
                        {
                            "source_bound_time": [
                                {
                                    "proposition_id": a.proposition.id,
                                    "attachment_token_id": a.bound.time_attachment_token_id,
                                    "presentation_trace_id": a.presentation_trace_id,
                                }
                                for a in carried_time
                            ],
                        }
                        if carried_time
                        else {}
                    ),
                    **(
                        {
                            "predicate_context_role": [
                                {
                                    "proposition_id": a.proposition.id,
                                    "presentation_trace_id": a.presentation_trace_id,
                                }
                                for a in carried_context
                            ]
                        }
                        if carried_context
                        else {}
                    ),
                    **({"source_observation_trace_id": observation.id} if observation else {}),
                    **({"derived_receipt_trace_id": derived.id} if observation and derived else {}),
                    "model_fingerprint": receipt.model_fingerprint,
                    "raw_result_sha256": receipt.raw_result_sha256,
                }
                # Keep related exact ranges and source occurrence IDs visible; a
                # candidate link is not a semantic owner/topic or accepted edge.
                spans = tuple(
                    dict.fromkeys(
                        (
                            value,
                            *predicate_spans,
                            *(
                                span(SourceRange(start=t.start, end=t.end, text=t.text))
                                for t in auxiliary_context
                            ),
                            *(m.spans[0] for m in inner_mentions),
                        )
                    )
                )
                rows.append(
                    InspectionRecord(
                        f"{stage}:{indices[stage]}",
                        stage,
                        f"{frame_id}:role:{role_index}",
                        "PredicateArgumentRoleCandidate",
                        spans,
                        data,
                        (
                            *sorted(trigger_ids if observation else ()),
                            *sorted(event_ids),
                            *(m.record_id for m in inner_mentions),
                        ),
                        (
                            trace.id,
                            receipt.linguistic_trace_id,
                            *((derived.id,) if observation and derived else ()),
                            *(
                                a.presentation_trace_id
                                for a in carried_time
                                if a.presentation_trace_id is not None
                            ),
                        ),
                    )
                )
                indices[stage] += 1
    return tuple(rows)


def inspection_records(
    outputs: Mapping[str, object], profile: ParagraphAnnotationProfile
) -> tuple[InspectionRecord, ...]:
    """Canonical IDs and decisions; presentation never reinterprets candidates."""
    rows: list[InspectionRecord] = []

    def add(
        stage: str,
        record_id: str,
        kind: str,
        spans: tuple[Span, ...],
        data: dict[str, JsonValue],
        related: tuple[str, ...] = (),
        traces: tuple[str, ...] = (),
    ) -> None:
        index = sum(r.stage == stage for r in rows)
        rows.append(
            InspectionRecord(
                f"{stage}:{index}", stage, record_id, kind, spans, data, related, traces
            )
        )

    hp1 = _stage(outputs, HybridStageId.HP1_MENTIONS, HybridExtractionPreview)
    if hp1 is not None:
        interpretations = {i.candidate_id: i for i in hp1.interpretations}
        judgments = {
            j.candidate_id: j.status.value for a in hp1.boundary_adjudications for j in a.judgments
        }
        source_exclusions = {
            candidate_id: d.rule_id
            for d in hp1.boundary_decisions
            if d.status is MentionBoundaryStatus.SOURCE_EXCLUDED
            for candidate_id in d.candidate_ids
        }
        for c, item in zip(hp1.candidates, profile.mentions, strict=True):
            related = tuple(d.id for d in hp1.boundary_decisions if c.id in d.candidate_ids)
            adjudications = tuple(
                a
                for a in hp1.boundary_adjudications
                if any(j.candidate_id == c.id for j in a.judgments)
            )
            interpretation = interpretations.get(c.id)
            data: dict[str, JsonValue] = {
                "effective_selected": item.selected,
                "type_hints": list(item.type_hints),
                "boundary_status": judgments.get(
                    c.id, "selected" if item.selected else "unresolved"
                ),
            }
            if c.id in source_exclusions:
                data.update(
                    boundary_status="source_excluded", boundary_source_rule=source_exclusions[c.id]
                )
            if interpretation is not None:
                data.update(
                    contextual_kind=interpretation.contextual_kind.value,
                    referentiality=interpretation.referentiality.value,
                    discourse_role=interpretation.discourse_role.value,
                )
            add(
                "hp1_mentions",
                c.id,
                "MentionCandidate",
                (item.span,),
                data,
                related
                + tuple(a.id for a in adjudications)
                + (() if interpretation is None else (interpretation.id,)),
                tuple(a.trace_id for a in adjudications)
                + (() if interpretation is None else (interpretation.trace_id,)),
            )
    hp2 = _stage(outputs, HybridStageId.HP2_REFERENCES, HybridReferencePreview)
    if hp2 is not None:
        for d, item in zip(hp2.reference_decisions, profile.references, strict=True):
            add(
                "hp2_references",
                d.id,
                "ReferenceDecision",
                (item.source_span,),
                {
                    "kind": item.kind,
                    "status": item.status,
                    "reason": item.reason,
                    "targets": [
                        {
                            "node_id": t.node_id,
                            "text_view_id": t.text_view_id,
                            "range": [t.start_char, t.end_char],
                        }
                        for t in item.targets
                    ],
                },
                tuple(d.antecedent_span_ids) + tuple(d.declaration_ids),
                (d.trace_id,),
            )
    for citation in profile.source_citations:
        assert citation.source_reference_id is not None
        add(
            "hp2_references",
            citation.source_reference_id,
            "DocumentReference",
            (citation.source_span,),
            {
                "kind": citation.kind,
                "status": citation.status,
                "reason": citation.reason,
                "authority": "named_page_printed_label_corroboration",
                "source_reference_sha256": citation.source_reference_sha256,
                "source_bundle_sha256": citation.source_bundle_sha256,
                **(
                    {
                        "target_uri_links": cast(
                            JsonValue,
                            [
                                link.model_dump(mode="json")
                                for target in citation.targets
                                for link in target.uri_links
                            ],
                        )
                    }
                    if any(target.uri_links for target in citation.targets)
                    else {}
                ),
                "targets": [
                    {
                        "node_id": target.node_id,
                        "text_view_id": target.text_view_id,
                        "range": [target.start_char, target.end_char],
                    }
                    for target in citation.targets
                ],
            },
            tuple(target.node_id for target in citation.targets),
        )
    hp3 = _stage(outputs, HybridStageId.HP3_GROUNDING, HybridEntityGroundingPreview)
    if hp3 is not None:
        for evidence, item in zip(hp3.link_evidence, profile.groundings, strict=True):
            data = {
                "candidate_id": evidence.candidate_id,
                "score": item.score,
                "identity": item.top_id or "NIL",
            }
            add(
                "hp3_grounding",
                evidence.id,
                "EntityLinkEvidence",
                (item.span,),
                data,
                (evidence.candidate_id,),
                (evidence.trace_id,),
            )
    hp4 = _stage(outputs, HybridStageId.HP4_EVENT_TRIGGERS, HybridEventTriggerPreview)
    if hp4 is not None:
        for trigger, item in zip(hp4.triggers, profile.triggers, strict=True):
            add(
                "hp4_event_triggers",
                trigger.id,
                "EventTriggerDraft",
                (item.span, item.head_span),
                {"type": item.label},
                traces=(trigger.trace_id,),
            )
    hp6 = _stage(outputs, HybridStageId.HP6_EVENT_SEMANTICS, HybridEventSemanticsPreview)
    if hp6 is not None:
        for event, item in zip(hp6.source_grounded_events, profile.events, strict=True):
            add(
                "hp6_event_semantics",
                event.id,
                "SourceGroundedEventDraft",
                (item.trigger_span,),
                {"type": item.trigger_label},
                (event.trigger_id,),
                tuple(
                    e.frame_selection_trace_id
                    for e in hp6.semantic_events
                    if e.event_subject_id == event.event_subject_id
                ),
            )
    if (
        hp4 is not None
        and any(t.stage_id == PREDICATE_ARGUMENT_OBSERVATION_STAGE for t in hp4.traces)
    ) or (hp6 is not None and any(t.stage_id == PREDICATE_ARGUMENT_STAGE for t in hp6.traces)):
        if hp4 is None:
            raise ValueError("Native role inspection requires its retained HP4 parent.")
        rows.extend(
            _native_role_records(
                hp4,
                hp6,
                profile,
                tuple(r for r in rows if r.record_type == "MentionCandidate"),
                {
                    stage: sum(r.stage == stage for r in rows)
                    for stage in ("hp4_event_triggers", "hp6_event_semantics")
                },
            )
        )
    hp7 = _stage(outputs, HybridStageId.HP7_PROPOSAL_PLAN, HybridProposalPlan)
    if hp7 is not None:
        for decision, item in zip(hp7.decisions, profile.proposal_plan, strict=True):
            add(
                "hp7_proposal_plan",
                decision.id,
                "ProposalAdmissionDecision",
                (item.trigger_span, *item.evidence_spans),
                {
                    "disposition": decision.disposition,
                    "proposed_change_ids": list(decision.proposed_change_ids),
                    **(
                        {
                            "planned_assertions": [
                                {
                                    "change_id": c.change_id,
                                    "record": cast(JsonValue, c.assertion.model_dump(mode="json")),
                                }
                                for c in item.proposed_changes
                                if c.assertion is not None
                            ]
                        }
                        if any(c.assertion is not None for c in item.proposed_changes)
                        else {}
                    ),
                },
                (decision.source_grounded_event_id,),
                tuple(
                    t.id
                    for t in hp7.traces
                    if decision.source_grounded_event_id in t.input_record_ids
                ),
            )
    hp10 = _stage(outputs, HybridStageId.HP10_STANDING_FACTS, StandingFactPlan)
    if hp10 is not None:
        decisions = {d.draft_id: d for d in hp10.decisions}
        for draft, item in zip(hp10.drafts, profile.standing_facts, strict=True):
            decision = decisions[draft.id]
            spans = tuple(
                s
                for s in (item.relation_span, item.subject_span, item.object_span)
                if s is not None
            )
            span_roles = (
                (["relation"] if item.relation_span is not None else [])
                + (["subject"] if item.subject_span is not None else [])
                + (["object"] if item.object_span is not None else [])
            )
            role = draft.role_assignment
            binding = draft.native_literal_role_binding
            if role is not None:
                segment = next(
                    s for s in profile.segments if s.segment_id == draft.source_segment_id
                )
                title = Span(
                    segment.start + role.title.start,
                    segment.start + role.title.end,
                    role.title.text,
                )
                assert item.subject_span is not None
                spans = (item.subject_span, title)
                span_roles = ["person", "title"]
                if role.organization is not None:
                    assert item.object_span is not None
                    spans += (item.object_span,)
                    span_roles.append("organization")
            add(
                "hp10_standing_facts",
                draft.id,
                "StandingFactDraft",
                spans,
                {
                    "disposition": decision.disposition.value,
                    "reason_codes": [r.value for r in decision.reason_codes],
                    "event_alternatives": [
                        cast(JsonValue, event.model_dump(mode="json"))
                        for event in decision.event_alternatives
                    ],
                    "span_roles": cast(JsonValue, span_roles),
                    **(
                        {"role_assignment": cast(JsonValue, role.model_dump(mode="json"))}
                        if role
                        else {}
                    ),
                    **(
                        {
                            "native_literal_role_binding": cast(
                                JsonValue, binding.model_dump(mode="json")
                            )
                        }
                        if binding
                        else {}
                    ),
                },
                (decision.id,)
                + tuple(
                    x
                    for x in (decision.qualification_id, decision.proposition_decision_id)
                    if x is not None
                ),
                tuple(
                    t.id
                    for t in hp10.traces
                    if draft.model_run_id in t.execution_record_ids
                    or (draft.source_derived and draft.id in t.input_record_ids)
                )
                + (
                    (binding.linguistic_trace_id, binding.predicate_argument_trace_id)
                    if binding is not None
                    else ()
                ),
            )
    return tuple(rows)


class InspectionArtifactPort(Protocol):
    def describe_stage(
        self, stage: HybridStageId, output_id: str, expected_sha256: str
    ) -> ArtifactHandle: ...
