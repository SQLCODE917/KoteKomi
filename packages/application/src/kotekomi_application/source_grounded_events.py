"""Deterministic construction and validation for source-grounded Events."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from kotekomi_domain import Event, EvidenceTarget
from kotekomi_domain.models import JsonValue

from kotekomi_application.clause_content import governed_action_controller
from kotekomi_application.event_entity_connections import (
    event_entity_linguistic_evidence_from_trace,
)
from kotekomi_application.extraction_stage_trace import ExtractionStageTrace
from kotekomi_application.hybrid_event_semantics import (
    EventScopePrerequisite,
    SourceGroundedEventDraft,
    event_scope_prerequisite_id,
    source_grounded_event_record_id,
)
from kotekomi_application.hybrid_event_triggers import EventTriggerDraft
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import trigger_head_token


def derive_event_scope_prerequisite(
    trigger: EventTriggerDraft, source_text: str, traces: tuple[ExtractionStageTrace, ...]
) -> EventScopePrerequisite | None:
    """Resolve one governing dependency from verified HP-4 linguistic evidence."""
    linguistic = tuple(
        trace
        for trace in traces
        if trace.source_segment_id == trigger.source_segment_id
        and trace.stage_id == "linguistic_analysis"
    )
    if not linguistic:
        return None
    if len(linguistic) != 1:
        raise ValueError("Event scope requires one linguistic trace for its Source segment.")
    (trace,) = linguistic
    evidence = event_entity_linguistic_evidence_from_trace(trace, source_text=source_text)
    if evidence.source_text_sha256 != trigger.source_text_sha256:
        raise ValueError("Event scope linguistic evidence belongs to another Source segment.")
    head = trigger_head_token(trigger.head_start, trigger.head_end, evidence.tokens)
    if head is None or (head.start, head.end) != (trigger.head_start, trigger.head_end):
        return None
    controller = governed_action_controller(head, evidence.tokens)
    if controller is None:
        return None
    governor = SourceRange(start=controller.start, end=controller.end, text=controller.text)
    action = SourceRange(start=head.start, end=head.end, text=head.text)
    return EventScopePrerequisite(
        id=event_scope_prerequisite_id(
            trigger.id, trigger.source_text_sha256, trace.id, governor, action
        ),
        trigger_id=trigger.id,
        source_text_sha256=trigger.source_text_sha256,
        trace_id=trace.id,
        governor=governor,
        action=action,
    )


def replay_event_scope_prerequisite(
    draft: SourceGroundedEventDraft,
    trigger: EventTriggerDraft,
    source_text: str,
    traces: tuple[ExtractionStageTrace, ...],
) -> EventScopePrerequisite | None:
    """Verify the HP-6 receipt. Earlier lexical drafts can acquire a read-only hold."""
    derived = derive_event_scope_prerequisite(trigger, source_text, traces)
    if draft.scope_prerequisite is not None and draft.scope_prerequisite != derived:
        raise ValueError("Event scope prerequisite does not replay against its HP-4 trace.")
    return derived


def source_grounded_event_id(draft_id: str) -> str:
    """Derive an Event identity without optional semantic enrichment."""
    return source_grounded_event_record_id(draft_id)


def build_source_grounded_event(draft: SourceGroundedEventDraft) -> Event:
    """Construct the reviewable Event body from exact source grounding."""
    return Event(
        id=source_grounded_event_id(draft.id),
        name=draft.expression_text,
        mentions=(draft.mention,),
    )


def validate_source_grounded_event(
    event: Event,
    evidence_by_id: Mapping[str, EvidenceTarget],
) -> None:
    """Validate one Event and its embedded mention against authoritative targets."""
    if len(event.mentions) != 1:
        raise ValueError("A source-grounded Event requires exactly one EventMention.")
    mention = event.mentions[0]
    target_ids = (
        mention.head_evidence_target_id,
        mention.expression_evidence_target_id,
        mention.support_evidence_target_id,
    )
    missing = tuple(item for item in target_ids if item not in evidence_by_id)
    if missing:
        raise ValueError(
            "A source-grounded Event references missing EvidenceTarget records: "
            + ", ".join(missing)
        )
    head, expression, support = (evidence_by_id[item] for item in target_ids)
    lineage = {
        (
            target.source_id,
            target.document_id,
            target.representation_id,
            target.text_view_id,
            target.text_view_digest,
        )
        for target in (head, expression, support)
    }
    if len(lineage) != 1:
        raise ValueError("EventMention EvidenceTargets must share authoritative lineage.")
    if not (support.start_char <= expression.start_char < expression.end_char <= support.end_char):
        raise ValueError("EventMention expression must lie inside its support evidence.")
    if not (expression.start_char <= head.start_char < head.end_char <= expression.end_char):
        raise ValueError("EventMention head must lie inside its expression evidence.")
    if event.name != expression.exact_text:
        raise ValueError("A source-grounded Event name must equal its exact expression text.")


def load_event_mention_evidence(
    event: Event,
    get_evidence_target: Callable[[str], EvidenceTarget | None],
) -> dict[str, EvidenceTarget]:
    """Load every embedded EventMention target through one declared Ledger Port."""
    evidence: dict[str, EvidenceTarget] = {}
    for mention in event.mentions:
        for target_id in (
            mention.head_evidence_target_id,
            mention.expression_evidence_target_id,
            mention.support_evidence_target_id,
        ):
            target = get_evidence_target(target_id)
            if target is not None:
                evidence[target.id] = target
    return evidence


def participant_field_for_type(record_type: str) -> str:
    if record_type not in {"Actor", "Organization"}:
        raise ValueError("Event participant must be a typed Actor or Organization.")
    return "participant_actor_ids" if record_type == "Actor" else "participant_organization_ids"


def reviewed_event_subject_body(
    original: dict[str, JsonValue], subject_record_type: str, subject_id: str, *, present: bool
) -> dict[str, JsonValue]:
    """Change only the explicit typed subject participant after its source owner validates it."""
    field = participant_field_for_type(subject_record_type)
    participants = original.get(field)
    if not isinstance(participants, list):
        raise ValueError("Selected Event has no typed participant field.")
    if not present and subject_id in participants:
        raise ValueError("Cannot remove a retained source subject connection; recompose it.")
    revised = list(participants)
    if present and subject_id not in participants:
        revised.append(subject_id)
    return {**original, field: revised}
