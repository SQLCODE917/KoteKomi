"""One source-bound candidate for an authored quote and its committed predecessor."""

from __future__ import annotations

import json
from dataclasses import dataclass

from kotekomi_domain import (
    DocumentNode,
    DocumentRepresentationBundle,
    canonical_evidence_target_digest,
)

from kotekomi_application.context_planning import authored_quote_predecessor
from kotekomi_application.document_entity_reconciliation import entity_mention_evidence
from kotekomi_application.event_entity_connections import (
    event_entity_linguistic_evidence_from_trace,
)
from kotekomi_application.evidence_targets import EvidenceTargetReplayLedger
from kotekomi_application.hybrid_event_semantics import (
    AuthoredQuoteCarrierCandidate,
    AuthoredQuoteContextPacket,
    HybridEventSemanticsPreview,
    authored_quote_evidence_target,
)
from kotekomi_application.hybrid_event_semantics_preview import hybrid_event_evidence_attempt_id
from kotekomi_application.hybrid_event_triggers import HybridEventTriggerPreview
from kotekomi_application.hybrid_standing_facts import StandingFactPlan
from kotekomi_application.predicate_argument_receipt import (
    CORE_PREDICATE_ROLES,
    PREDICATE_ARGUMENT_STAGE,
    PredicateArgumentReceipt,
)
from kotekomi_application.trigger_dependencies import trigger_head_token
from kotekomi_application.trigger_scope_split import REPORTING_PREDICATE_LEMMAS


@dataclass(frozen=True)
class CommittedQuotePredecessor:
    """One already validated receipt and its retained original carrier stages."""

    receipt_id: str
    receipt_sha256: str
    node_id: str
    triggers: object
    semantics: object
    standing_plan: object


def build_authored_quote_context_packet(
    bundle: DocumentRepresentationBundle,
    quote: DocumentNode,
    predecessor: CommittedQuotePredecessor | None,
    source_id: str,
    ledger: EvidenceTargetReplayLedger,
) -> AuthoredQuoteContextPacket | None:
    """No source quote edge, no contextual route. Never infer a speaker from adjacency."""
    structural = authored_quote_predecessor(quote, bundle)
    if structural is None:
        return None
    prior, path = structural
    if predecessor is None or predecessor.node_id != prior.id:
        raise ValueError("Authored quote requires its exact committed predecessor receipt.")
    target = authored_quote_evidence_target(bundle, quote, source_id)
    candidate = _reporting_carrier_candidate(bundle, prior, predecessor, source_id, ledger)
    return AuthoredQuoteContextPacket(
        representation_id=bundle.representation.id,
        prior_receipt_id=predecessor.receipt_id,
        prior_receipt_sha256=predecessor.receipt_sha256,
        prior_node_id=prior.id,
        quote_node_id=quote.id,
        quote_edge_id=path[1],
        reading_order_edge_id=path[2],
        quote_evidence_target_id=target.id,
        quote_evidence_sha256=canonical_evidence_target_digest(target),
        candidate=candidate,
        hold_reason="no_unique_admitted_reporting_carrier" if candidate is None else None,
    )


def _reporting_carrier_candidate(
    bundle: DocumentRepresentationBundle,
    prior: DocumentNode,
    predecessor: CommittedQuotePredecessor,
    source_id: str,
    ledger: EvidenceTargetReplayLedger,
) -> AuthoredQuoteCarrierCandidate | None:
    hp4, hp6, plan = predecessor.triggers, predecessor.semantics, predecessor.standing_plan
    if (
        not isinstance(hp4, HybridEventTriggerPreview)
        or not isinstance(hp6, HybridEventSemanticsPreview)
        or not isinstance(plan, StandingFactPlan)
    ):
        return None
    if any(
        (item.representation_id, item.paragraph_node_id) != (bundle.representation.id, prior.id)
        for item in (hp4, hp6, plan)
    ):
        raise ValueError("Authored quote carrier has foreign prior source stages.")
    view = next(item for item in bundle.text_views if item.id == prior.text_view_id)
    triggers = {item.id: item for item in hp4.triggers}
    native = tuple(
        (trace, PredicateArgumentReceipt.model_validate_json(json.dumps(trace.output["receipt"])))
        for trace in hp6.traces
        if trace.stage_id == PREDICATE_ARGUMENT_STAGE
    )
    if not native:
        return None
    members = entity_mention_evidence(plan.proposed_changes, bundle)
    reporting_occurrences = 0
    candidates: list[AuthoredQuoteCarrierCandidate] = []
    for event in hp6.source_grounded_events:
        support_id = event.mention.support_evidence_target_id
        support = ledger.get_evidence_target(support_id)
        if support is None:
            raise ValueError("Authored quote carrier support is missing.")
        if (
            support.node_ids != (prior.id,)
            or support.source_id != source_id
            or support.document_id != bundle.representation.document_id
            or support.representation_id != bundle.representation.id
        ):
            raise ValueError("Authored quote carrier support belongs to a foreign source.")
        # Only the terminal source segment can offer a candidate. Earlier
        # distinct Events remain independent rather than swallowing the quote.
        if view.text[support.end_char : prior.end_char].strip():
            continue
        trigger = triggers[event.trigger_id]
        linguistic = tuple(
            trace
            for trace in hp4.traces
            if trace.stage_id == "linguistic_analysis"
            and trace.source_segment_id == event.source_segment_id
        )
        if len(linguistic) != 1:
            continue
        (trace,) = linguistic
        parsed = event_entity_linguistic_evidence_from_trace(trace, source_text=support.exact_text)
        head = trigger_head_token(trigger.head_start, trigger.head_end, parsed.tokens)
        if head is None or head.lemma.casefold() not in REPORTING_PREDICATE_LEMMAS:
            continue
        reporting_occurrences += 1
        if (
            head.dependency_relation != "root"
            or head.part_of_speech != "VERB"
            or event.scope_prerequisite is not None
            or (head.start, head.end) != (trigger.head_start, trigger.head_end)
        ):
            continue
        event_changes = tuple(
            change
            for change in plan.proposed_changes
            if change.proposed_json.get("record_type") == "Event"
            and isinstance(lineage := change.proposed_json.get("hybrid_lineage"), dict)
            and lineage.get("source_grounded_event_id") == event.id
        )
        if len(event_changes) != 1:
            continue
        attempt_id = hybrid_event_evidence_attempt_id(support.id)
        if (
            support.id not in hp6.evidence_target_ids
            or attempt_id not in hp6.evidence_validation_attempt_ids
        ):
            raise ValueError("Authored quote carrier lacks retained validated support.")
        for native_trace, receipt in native:
            if receipt.linguistic_trace_id != trace.id:
                continue
            for frame in receipt.frames:
                if frame.status != "complete":
                    continue
                predicates = tuple(role for role in frame.roles if role.label == "PRED")
                actors = tuple(role for role in frame.roles if role.label == "ARG0")
                if (
                    len(predicates) != 1
                    or len(actors) != 1
                    or any(role.label in CORE_PREDICATE_ROLES - {"ARG0"} for role in frame.roles)
                    or (predicates[0].source_range.start, predicates[0].source_range.end)
                    != (head.start, head.end)
                ):
                    continue
                speaker = actors[0].source_range
                eligible = tuple(
                    member
                    for member in members
                    if member.evidence.location.node_ids == (prior.id,)
                    and (member.evidence.location.start_char, member.evidence.location.end_char)
                    == (support.start_char + speaker.start, support.start_char + speaker.end)
                    and member.evidence.exact_text == speaker.text
                )
                if len(eligible) != 1:
                    continue
                (member,) = eligible
                subject_id = member.hybrid_lineage.get("mention_candidate_id")
                if not isinstance(subject_id, str):
                    raise ValueError("Authored quote carrier lacks its admitted named occurrence.")
                candidates.append(
                    AuthoredQuoteCarrierCandidate(
                        source_grounded_event_id=event.id,
                        event_mention_id=event.mention.id,
                        event_proposal_id=event_changes[0].id,
                        subject_candidate_id=subject_id,
                        subject_record_id=member.original_record_id,
                        subject_proposal_id=member.proposed_change_id,
                        predicate_argument_trace_id=native_trace.id,
                        linguistic_trace_id=trace.id,
                        predicate_lemma=head.lemma,
                        subject=speaker,
                        predicate=predicates[0].source_range,
                        carrier_evidence_target_id=support.id,
                        carrier_evidence_sha256=canonical_evidence_target_digest(support),
                        carrier_validation_attempt_id=attempt_id,
                    )
                )
    return candidates[0] if reporting_occurrences == 1 and len(candidates) == 1 else None
