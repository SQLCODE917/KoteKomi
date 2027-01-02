"""Reviewed construction decisions for one ingested Event.

The pipeline builds an Event review packet from stored ingestion records. The
operator supplies the meaning-bearing decisions. This module validates those
decisions, accepts the identity occurrence through the existing use case, and
persists one approved construction review bound to the Event's source revision.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Literal, Protocol

from kotekomi_domain import (
    AssertionType,
    AttributionBasis,
    EventConstructionReview,
    EvidenceTarget,
    IdentityOccurrence,
    IdentityOccurrenceKind,
    ProposedChange,
    ProvenanceActivity,
    ReviewStatus,
    SourceAuthority,
)
from kotekomi_domain.models import (
    ReviewedEventParticipant,
    ReviewedRecipient,
    ReviewedSourceIdentity,
    complete_action_predicate,
)
from pydantic import BaseModel, ConfigDict, Field

from kotekomi_application.assertion_construction import AssertionConstructionInputs
from kotekomi_application.coordinated_subjects import SubjectMember
from kotekomi_application.decontextualization_composition import (
    DecontextualizationHoldReason,
    ObjectContentCompletion,
    has_source_subject_report_scope,
)
from kotekomi_application.event_entity_connections import (
    EventEntityCandidateSelection,
    EventEntityDenotationRule,
    EventEntityLinguisticToken,
    event_entity_linguistic_evidence_from_trace,
)
from kotekomi_application.evidence_targets import ensure_evidence_target
from kotekomi_application.extraction_stage_trace import ExtractionStageStatus
from kotekomi_application.hybrid_document_references import ReferenceSpan
from kotekomi_application.hybrid_event_semantics import (
    EventScopePrerequisite,
    SourceGroundedEventDraft,
)
from kotekomi_application.hybrid_event_triggers import HybridEventTriggerPreview
from kotekomi_application.hybrid_mention_boundary_adjudication import (
    effective_mention_candidate_ids,
)
from kotekomi_application.hybrid_mention_interpretation import (
    DiscourseRole,
    HybridExtractionPreview,
    Referentiality,
)
from kotekomi_application.identity_occurrence_acceptance import (
    IdentityOccurrenceAcceptanceLedger,
    IdentityOccurrenceProposalInput,
    IngestedGroundingCandidate,
    SourceSubjectReviewOption,
    accept_identity_occurrence,
    build_identity_occurrence_evidence_target,
    propose_reviewed_identity_occurrence,
)
from kotekomi_application.multiword_predicates import reviewed_action_span
from kotekomi_application.quoted_reporting import ContinuedQuotationAttribution
from kotekomi_application.recipient_roles import RecipientArguments
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import direct_dependents
from kotekomi_application.trigger_scope_split import (
    TriggerScopeSourceRange,
    inspect_fronted_reporting_scope,
)

if TYPE_CHECKING:
    from kotekomi_application.ingestion_inspection import ParagraphInput

_REVIEW_RECORD_TYPE = "EventConstructionReview"


class EventConstructionReviewError(ValueError):
    """A reviewed decision cannot apply to the selected Event."""


class AmbiguousReviewCandidate(EventConstructionReviewError):
    """Repeated candidate text requires an explicit paragraph start."""


class EventConstructionReviewConflict(EventConstructionReviewError):
    """An approved review for this Event records a different decision."""


class ReviewCandidateIdentity(IngestedGroundingCandidate):
    """An eligible occurrence with the selected Event's role context."""

    subject_role: bool = False

    @property
    def identity_name(self) -> str:
        """The packet's existing display label does not constitute a decision."""
        label = self.alternatives[0].label if self.alternatives else None
        return label or self.exact_text


class ControllerReferenceEvidence(BaseModel):
    """A resolved source reference, with no authority to accept an identity."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    reference_decision_id: Annotated[str, Field(pattern=r"^rfd_[a-f0-9]{24}$")]
    denotation_decision_id: Annotated[str, Field(pattern=r"^edd_[a-f0-9]{24}$")]
    antecedent: ReferenceSpan
    identity_status: Literal["unverified"] = "unverified"


def controller_reference_evidence(
    selection: EventEntityCandidateSelection,
    paragraph: ParagraphInput,
    text_view_id: str,
    support: SourceRange,
    controller: SourceRange,
    candidates: tuple[IngestedGroundingCandidate, ...],
) -> ControllerReferenceEvidence | None:
    """Keep a unique resolved controller's exact independently grounded antecedent."""
    matches = tuple(
        mention
        for mention in selection.mentions
        if (
            support.start + mention.source_span.start,
            support.start + mention.source_span.end,
            mention.source_span.text,
        )
        == (controller.start, controller.end, controller.text)
    )
    if len(matches) != 1:
        return None
    (mention,) = matches
    antecedent = mention.resolved_antecedent_span
    reference_id = mention.source_span.reference_decision_id
    if antecedent is None or reference_id is None:
        return None
    start = antecedent.start_char - paragraph.node_start_char
    end = antecedent.end_char - paragraph.node_start_char
    if (
        antecedent.representation_id != paragraph.representation_id
        or antecedent.node_id != paragraph.paragraph_node_id
        or antecedent.text_view_id != text_view_id
        or not 0 <= start < end <= controller.start
        or paragraph.text[start:end] != antecedent.text
        or sum((c.start, c.end, c.exact_text) == (start, end, antecedent.text) for c in candidates)
        != 1
    ):
        return None
    decision = next(
        item for item in selection.denotation_decisions if item.id == mention.denotation_decision_id
    )
    if decision.rule_id is not EventEntityDenotationRule.RESOLVED_REFERENCE:
        return None
    return ControllerReferenceEvidence(
        reference_decision_id=reference_id,
        denotation_decision_id=decision.id,
        antecedent=antecedent,
    )


class GovernedActionEvidence(BaseModel):
    """Source evidence for review of a governed action with unresolved scope."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    scope_prerequisite_id: str
    support_evidence_target_id: str
    controller: SourceRange
    governing_clause: SourceRange
    support: SourceRange
    controller_reference: ControllerReferenceEvidence | None = Field(
        default=None, exclude_if=lambda reference: reference is None
    )


class ReportingOriginEvidence(BaseModel):
    """Source-owned origin and governed wording, explicitly not a reporter identity."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    split_id: str
    source_segment_id: str
    source_text_sha256: str
    linguistic_trace_id: str
    support_evidence_target_id: str
    mention_candidate_id: str
    mention_interpretation_id: str
    identity_status: Literal["unverified"] = "unverified"
    origin: SourceRange
    carrier: SourceRange
    governed_clause: SourceRange
    support: SourceRange


def source_bound_reporting_origin(
    *,
    draft: SourceGroundedEventDraft,
    support_evidence_target_id: str,
    support: SourceRange,
    carrier: SourceRange,
    triggers: HybridEventTriggerPreview,
    mentions: HybridExtractionPreview,
) -> ReportingOriginEvidence | None:
    """Bind the read-only origin witness to its existing HP1 and HP4 records."""
    if (
        triggers.mention_preview_id != mentions.id
        or not support.start <= carrier.start < carrier.end <= support.end
        or support.text[carrier.start - support.start : carrier.end - support.start] != carrier.text
    ):
        return None
    traces = [
        trace
        for trace in triggers.traces
        if trace.stage_id == "linguistic_analysis"
        and trace.source_segment_id == draft.source_segment_id
        and trace.status is ExtractionStageStatus.COMPLETED
    ]
    trigger = next((item for item in triggers.triggers if item.id == draft.trigger_id), None)
    if len(traces) != 1 or trigger is None:
        return None
    parsed = event_entity_linguistic_evidence_from_trace(traces[0], source_text=support.text)
    split = inspect_fronted_reporting_scope(
        source_text=support.text,
        trigger=trigger,
        event=draft,
        linguistic_evidence=parsed,
        expected_carrier=SourceRange(
            start=carrier.start - support.start,
            end=carrier.end - support.start,
            text=carrier.text,
        ),
    )
    if split is None:
        return None
    origin, reported, clause = (
        split.reporting_origin,
        split.reporting_carrier,
        split.governed_complement,
    )
    if origin is None or reported is None or clause is None:
        return None
    eligible = effective_mention_candidate_ids(
        mentions.boundary_decisions, mentions.boundary_adjudications
    )
    candidates = [
        item
        for item in mentions.candidates
        if item.id in eligible
        and item.source_segment_id == split.source_segment_id
        and item.source_text_sha256 == split.source_text_sha256
        and (item.start, item.end, item.text) == (origin.start, origin.end, origin.text)
    ]
    if len(candidates) != 1:
        return None
    (candidate,) = candidates
    interpretations = [
        item
        for item in mentions.interpretations
        if item.candidate_id == candidate.id and item.support_segment_id == split.source_segment_id
    ]
    if len(interpretations) != 1:
        return None
    (interpretation,) = interpretations
    if (
        interpretation.discourse_role is not DiscourseRole.ORIGIN
        or interpretation.referentiality is not Referentiality.SPECIFIC_ENTITY
    ):
        return None

    def paragraph_range(span: TriggerScopeSourceRange) -> SourceRange:
        return SourceRange(
            start=support.start + span.start, end=support.start + span.end, text=span.text
        )

    return ReportingOriginEvidence(
        split_id=split.id,
        source_segment_id=split.source_segment_id,
        source_text_sha256=split.source_text_sha256,
        linguistic_trace_id=parsed.trace_id,
        support_evidence_target_id=support_evidence_target_id,
        mention_candidate_id=candidate.id,
        mention_interpretation_id=interpretation.id,
        origin=paragraph_range(origin),
        carrier=carrier,
        governed_clause=paragraph_range(clause),
        support=support,
    )


class NativeLiteralReviewOption(BaseModel):
    """One exact complete native literal available for an explicit human source choice.

    All ranges are paragraph-relative and bound to the retained role receipt and
    exact segment support. This is structural evidence, not model qualification.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    predicate_argument_trace_id: str
    linguistic_trace_id: str
    support_target_id: str
    subject: SourceRange
    subject_name: SourceRange | None
    predicate: SourceRange
    predicate_expression: SourceRange
    selected_object: SourceRange
    object: SourceRange
    time: SourceRange | None
    manner: SourceRange | None = Field(default=None, exclude_if=lambda value: value is None)
    statement: SourceRange
    native_inventory_required: bool = Field(default=False, exclude_if=lambda value: not value)
    unasserted_prefix: SourceRange | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    reporting_origin_identity: ReviewedSourceIdentity | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


@dataclass(frozen=True)
class EventReviewPacket:
    """One Event's review packet assembled from stored ingestion records."""

    ingestion_run_id: str
    event_id: str
    paragraph_node_id: str
    representation_id: str
    text_view_id: str
    text_view_digest: str
    source_text_sha256: str
    token_artifact_sha256: str
    source_id: str
    document_id: str
    node_start_char: int
    source_text: str
    trigger_start: int
    trigger_end: int
    relation_label: str
    subject_start: int | None
    subject_end: int | None
    subject_text: str | None
    object_start: int | None
    object_end: int | None
    object_text: str | None
    statement_start: int
    statement_end: int
    candidates: tuple[ReviewCandidateIdentity, ...]
    accepted_identity_ids: tuple[str, ...]
    required_decisions: tuple[str, ...]
    hold_reason: str | None
    existing_review_id: str | None
    evidence_target_id: str | None
    object_completion: ObjectContentCompletion | None = None
    subject_reference: ControllerReferenceEvidence | None = None
    reviewed_subject_reference_id: str | None = None
    object_title_option: ObjectContentCompletion | None = None
    reviewed_object_title_id: str | None = None
    time_qualifier_start: int | None = None
    time_qualifier_end: int | None = None
    time_qualifier_text: str | None = None
    subject_name_start: int | None = None
    subject_members: tuple[SubjectMember, ...] = ()
    unsupported_coordination: bool = False
    predicate_candidate: SourceRange | None = None
    reviewed_predicate_phrase: str | None = None
    recipient_candidate: RecipientArguments | None = None
    continued_quote: ContinuedQuotationAttribution | None = None
    quoted_reporter_occurrence_ids: tuple[str, ...] = ()
    scope_prerequisite: EventScopePrerequisite | None = None
    governed_action_evidence: GovernedActionEvidence | None = None
    reporting_carrier: SourceRange | None = None
    reporting_origin_evidence: ReportingOriginEvidence | None = None
    source_subject_option: SourceSubjectReviewOption | None = None
    native_literal_option: Annotated[
        NativeLiteralReviewOption | None, Field(exclude_if=lambda value: value is None)
    ] = None
    native_literal_participants: Annotated[
        tuple[ReviewedSourceIdentity, ...], Field(exclude_if=lambda value: not value)
    ] = ()

    def require_resolved_scope(self) -> None:
        if self.scope_prerequisite is not None:
            raise EventConstructionReviewError(
                "This Event requires independently resolved source scope."
            )
        if self.reporting_carrier is not None:
            raise EventConstructionReviewError(
                "This Event requires independently resolved reporting attribution."
            )

    @property
    def suggested_predicate(self) -> str | None:
        if self.predicate_candidate is None:
            return None
        return complete_action_predicate(self.predicate_candidate.text)

    def chosen_phrase(self, predicate: str) -> str | None:
        if self.predicate_candidate and predicate == self.suggested_predicate:
            return self.predicate_candidate.text
        return None

    def select_candidate(self, text: str, start: int | None) -> ReviewCandidateIdentity:
        """Select one offered occurrence without relying on candidate order."""
        matches = self._matching_candidates(text, start)
        if not matches:
            position = "" if start is None else f" at paragraph start {start}"
            raise EventConstructionReviewError(f"No review candidate matches {text!r}{position}.")
        if len(matches) > 1:
            if start is None:
                raise AmbiguousReviewCandidate(f"Repeated candidate {text!r}.")
            raise EventConstructionReviewError("Multiple candidates share the same text and start.")
        return matches[0]

    def select_source_subject_option(
        self, option_id: str, text: str, start: int | None
    ) -> SourceSubjectReviewOption:
        option = self.source_subject_option
        if option is None or (
            option.id != option_id
            or option.occurrence.text != text
            or option.occurrence.start != start
        ):
            raise EventConstructionReviewError(
                "The source subject option does not match this Event, occurrence or analysis. "
                "Reload the event packet."
            )
        return option

    def has_unambiguous_candidate(self, text: str, start: int) -> bool:
        return len(self._matching_candidates(text, start)) == 1

    @property
    def has_recipient_option(self) -> bool:
        roles = self.recipient_candidate
        return roles is not None and self.has_unambiguous_candidate(
            roles.name.text, roles.name.start
        )

    def _matching_candidates(self, text: str, start: int | None) -> list[ReviewCandidateIdentity]:
        return [
            item
            for item in self.candidates
            if item.exact_text == text and (start is None or item.start == start)
        ]


def _review_choice_source_binding(packet: EventReviewPacket) -> tuple[str, ...]:
    return (
        packet.event_id,
        packet.ingestion_run_id,
        packet.source_id,
        packet.representation_id,
        packet.text_view_id,
        packet.text_view_digest,
        packet.source_text_sha256,
        packet.token_artifact_sha256,
    )


def _source_subject_option_id(
    packet: EventReviewPacket, occurrence: SourceRange, predicate_token_id: str
) -> str:
    payload = (
        *_review_choice_source_binding(packet),
        packet.paragraph_node_id,
        packet.document_id,
        packet.node_start_char,
        packet.statement_start,
        packet.statement_end,
        packet.trigger_start,
        packet.trigger_end,
        packet.relation_label,
        predicate_token_id,
        occurrence.model_dump(mode="json"),
    )
    return "sro_" + hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:24]


def offer_source_subject_review(
    packet: EventReviewPacket,
    head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> SourceSubjectReviewOption | None:
    """Offer one exact nominal subject of a directly reported clause for explicit review."""
    if (
        head.part_of_speech != "VERB"
        or packet.relation_label != head.lemma.casefold()
        or (head.start, head.end) != (packet.trigger_start, packet.trigger_end)
        or packet.object_start is None
        or packet.object_end is None
        or packet.object_text is None
        or packet.hold_reason not in (None, "assertion_inputs_unavailable")
        or packet.scope_prerequisite is not None
        or packet.reporting_carrier is not None
        or packet.subject_reference is not None
        or packet.object_title_option is not None
        or packet.predicate_candidate is not None
        or packet.time_qualifier_text is not None
        or packet.subject_members
        or packet.unsupported_coordination
        or packet.subject_name_start is not None
        or packet.recipient_candidate is not None
        or packet.continued_quote is not None
        or any(candidate.subject_role for candidate in packet.candidates)
    ):
        return None
    subjects = tuple(
        token
        for token in direct_dependents(head, tokens)
        if token.dependency_relation in {"nsubj", "nsubj:pass", "csubj"}
    )
    if len(subjects) != 1:
        return None
    (subject,) = subjects
    if (
        subject.dependency_relation != "nsubj"
        or subject.part_of_speech not in {"NOUN", "PROPN"}
        or direct_dependents(subject, tokens)
        or (subject.start, subject.end, subject.text)
        != (packet.subject_start, packet.subject_end, packet.subject_text)
        or not subject.end <= head.start < head.end <= packet.object_start
        or not has_source_subject_report_scope(
            packet.source_text,
            head,
            subject,
            SourceRange(start=packet.object_start, end=packet.object_end, text=packet.object_text),
            tokens,
        )
    ):
        return None
    occurrence = SourceRange(start=subject.start, end=subject.end, text=subject.text)
    return SourceSubjectReviewOption(
        _source_subject_option_id(packet, occurrence, head.token_id), occurrence, head.token_id
    )


def subject_reference_choice_id(packet: EventReviewPacket) -> str | None:
    """Bind the independent antecedent proof to this Event's own exact subject."""
    option = packet.subject_reference
    if option is None:
        return None
    payload = (
        *_review_choice_source_binding(packet),
        packet.subject_start,
        packet.subject_end,
        packet.subject_text,
        option.model_dump(mode="json"),
    )
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def object_title_choice_id(packet: EventReviewPacket) -> str | None:
    """Bind the offered quote and completed statement to this exact analysis and source."""
    option = packet.object_title_option
    if option is None:
        return None
    payload = (
        *_review_choice_source_binding(packet),
        packet.statement_start,
        packet.statement_end,
        option.model_dump(mode="json"),
    )
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def apply_reviewed_object_title(
    packet: EventReviewPacket, choice_id: str | None
) -> EventReviewPacket:
    """Expand roles and support only for the expressly selected exact choice."""
    if choice_id is None:
        return packet
    option = packet.object_title_option
    if option is None or choice_id != object_title_choice_id(packet):
        raise EventConstructionReviewError(
            "The selected title does not match this Event's exact offer."
        )
    completed = option.completed_range
    return replace(
        packet,
        object_start=completed.start,
        object_end=completed.end,
        object_text=completed.text,
        object_completion=option,
        statement_end=max(packet.statement_end, completed.end),
    )


def native_literal_choice_id(packet: EventReviewPacket, *, historical: bool = False) -> str | None:
    """Bind the exact native choice and its current source endpoint proof contract."""
    option = packet.native_literal_option
    if option is None:
        return None
    payload = (
        *_review_choice_source_binding(packet),
        option.model_dump(mode="json"),
        *(
            (packet.reporting_origin_evidence.model_dump(mode="json"),)
            if option.reporting_origin_identity is not None
            and packet.reporting_origin_evidence is not None
            else ()
        ),
        *(
            ("named_source_endpoints_v2",)
            if option.subject_name is not None and not historical
            else ()
        ),
    )
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def reviewed_native_choice_has_endpoints(packet: EventReviewPacket, choice_id: str) -> bool:
    """Rebind an exact historical or current choice; only current named choices add endpoints."""
    option = packet.native_literal_option
    if option is not None:
        if choice_id == native_literal_choice_id(packet):
            return option.subject_name is not None
        if choice_id == native_literal_choice_id(packet, historical=True):
            return False
    raise EventConstructionReviewError("The selected native literal differs from its exact offer.")


def exact_native_literal_participants(
    packet: EventReviewPacket, selected: tuple[ReviewedSourceIdentity, ...]
) -> bool:
    """Only exact, source-ordered, independently offered identity roles may be reviewed."""
    return (
        len({item.proposal_id for item in selected}) == len(selected)
        and tuple(item for item in packet.native_literal_participants if item in selected)
        == selected
    )


def apply_reviewed_native_literal(
    packet: EventReviewPacket, choice_id: str | None, *, historical: bool = False
) -> EventReviewPacket:
    if choice_id is None:
        return packet
    if historical:
        reviewed_native_choice_has_endpoints(packet, choice_id)
    option = packet.native_literal_option
    if option is None or (not historical and choice_id != native_literal_choice_id(packet)):
        raise EventConstructionReviewError(
            "The selected native literal differs from its exact offer."
        )
    return replace(
        packet,
        object_start=option.object.start,
        object_end=option.object.end,
        object_text=option.object.text,
        statement_start=option.statement.start,
        statement_end=option.statement.end,
    )


def packet_source_digest(packet: EventReviewPacket) -> str:
    """Return the digest of the exact source text the packet displays."""
    return hashlib.sha256(packet.source_text.encode()).hexdigest()


def _check_span(packet: EventReviewPacket, start: int, end: int, text: str) -> None:
    if not (0 <= start < end <= len(packet.source_text)):
        raise EventConstructionReviewError("A displayed span lies outside the source text.")
    if packet.source_text[start:end] != text:
        raise EventConstructionReviewError("A displayed span does not match the source text.")


def _check_controller_antecedent(
    packet: EventReviewPacket, reference: ControllerReferenceEvidence, controller_start: int
) -> tuple[int, int]:
    antecedent = reference.antecedent
    start = antecedent.start_char - packet.node_start_char
    end = antecedent.end_char - packet.node_start_char
    if (
        antecedent.representation_id != packet.representation_id
        or antecedent.node_id != packet.paragraph_node_id
        or antecedent.text_view_id != packet.text_view_id
        or not 0 <= start < end <= controller_start
    ):
        raise EventConstructionReviewError(
            "Controller reference differs from its Event source occurrence."
        )
    _check_span(packet, start, end, antecedent.text)
    return start, end


def _reviewed_origin_matches_packet(
    packet: EventReviewPacket, review: EventConstructionReview | None
) -> bool:
    """An unresolved origin cannot claim a review merely by displaying its ID."""
    origin = packet.reporting_origin_evidence
    if review is None or origin is None or review.reviewed_reporting_origin is None:
        return False
    selected = review.reviewed_reporting_origin
    native = packet.native_literal_option
    return (
        review.reviewed_native_literal_id is not None
        and review.literal_subject_value is not None
        and (
            review.id,
            review.event_id,
            review.ingestion_run_id,
            review.paragraph_node_id,
            review.representation_id,
            review.text_view_id,
            review.source_text_sha256,
            review.token_artifact_sha256,
            review.source_id,
            review.document_id,
            review.evidence_target_id,
        )
        == (
            packet.existing_review_id,
            packet.event_id,
            packet.ingestion_run_id,
            packet.paragraph_node_id,
            packet.representation_id,
            packet.text_view_id,
            packet.source_text_sha256,
            packet.token_artifact_sha256,
            packet.source_id,
            packet.document_id,
            packet.evidence_target_id,
        )
        and (selected.start, selected.end, selected.exact_text)
        == (origin.origin.start, origin.origin.end, origin.origin.text)
        and (native is None or native.reporting_origin_identity == selected)
    )


def validate_packet_bindings(
    packet: EventReviewPacket, *, existing_review: EventConstructionReview | None = None
) -> None:
    """Reject a packet whose displayed content does not match its bindings."""
    if packet_source_digest(packet) != packet.source_text_sha256:
        raise EventConstructionReviewError("The packet source text digest does not match.")
    _check_span(
        packet,
        packet.trigger_start,
        packet.trigger_end,
        packet.source_text[packet.trigger_start : packet.trigger_end],
    )
    if packet.reporting_carrier is not None:
        carrier = packet.reporting_carrier
        _check_span(packet, carrier.start, carrier.end, carrier.text)
        if carrier.end > packet.trigger_start or packet.required_decisions:
            raise EventConstructionReviewError(
                "The reporting carrier must precede its Event and remain unresolved."
            )
    if packet.reporting_origin_evidence is not None:
        reporting = packet.reporting_origin_evidence
        origin, carrier, clause, support = (
            reporting.origin,
            reporting.carrier,
            reporting.governed_clause,
            reporting.support,
        )
        if (
            carrier != packet.reporting_carrier
            or packet.required_decisions
            or (
                packet.existing_review_id is not None
                and not _reviewed_origin_matches_packet(packet, existing_review)
            )
            or packet.hold_reason != "attribution_unresolved"
            or hashlib.sha256(support.text.encode()).hexdigest() != reporting.source_text_sha256
            or not (
                support.start
                <= carrier.start
                <= origin.start
                < origin.end
                <= carrier.end
                <= clause.start
                <= packet.trigger_start
                < packet.trigger_end
                <= clause.end
                <= support.end
            )
        ):
            raise EventConstructionReviewError("Reporting origin evidence differs from its Event.")
        for span in (origin, carrier, clause, support):
            _check_span(packet, span.start, span.end, span.text)
    if packet.governed_action_evidence is not None:
        evidence = packet.governed_action_evidence
        scope = packet.scope_prerequisite
        controller, clause, support = (
            evidence.controller,
            evidence.governing_clause,
            evidence.support,
        )
        if (
            scope is None
            or scope.id != evidence.scope_prerequisite_id
            or not (
                support.start
                <= clause.start
                == controller.start
                < controller.end
                <= packet.trigger_start
                < packet.trigger_end
                <= clause.end
                <= support.end
            )
        ):
            raise EventConstructionReviewError(
                "Governed action evidence does not match the held Event."
            )
        for span in (controller, clause, support):
            _check_span(packet, span.start, span.end, span.text)
        if evidence.controller_reference is not None:
            _check_controller_antecedent(packet, evidence.controller_reference, controller.start)
    if packet.subject_reference is not None:
        if (
            packet.scope_prerequisite is not None
            or packet.subject_start is None
            or packet.subject_text is None
        ):
            raise EventConstructionReviewError(
                "A subject reference requires an exact governing subject."
            )
        reference = packet.subject_reference
        start, end = _check_controller_antecedent(packet, reference, packet.subject_start)
        grounding = packet.select_candidate(reference.antecedent.text, start)
        controller = packet.select_candidate(packet.subject_text, packet.subject_start)
        if (
            grounding.end != end
            or controller.end != packet.subject_end
            or not controller.subject_role
            or controller.alternatives
        ):
            raise EventConstructionReviewError(
                "A subject reference requires independently grounded evidence."
            )
    if packet.subject_start is not None and packet.subject_end is not None:
        if packet.subject_text is None:
            raise EventConstructionReviewError("A subject span requires its subject text.")
        _check_span(packet, packet.subject_start, packet.subject_end, packet.subject_text)
    if packet.subject_members:
        members = packet.subject_members
        if (
            len(members) < 2
            or packet.subject_name_start is not None
            or packet.subject_start != members[0].phrase.start
            or packet.subject_end != members[-1].phrase.end
            or packet.statement_start > members[0].phrase.start
            or packet.statement_end < members[-1].phrase.end
        ):
            raise EventConstructionReviewError(
                "The statement must cover the whole coordinated subject."
            )
        previous = -1
        for member in members:
            span = member.phrase
            _check_span(packet, span.start, span.end, span.text)
            if not previous < span.start <= member.name_start < span.end:
                raise EventConstructionReviewError(
                    "Coordinated names must be distinct and in source order."
                )
            previous = span.end
    if packet.subject_name_start is not None:
        if (
            packet.subject_start is None
            or packet.subject_end is None
            or not packet.subject_start < packet.subject_name_start < packet.subject_end
        ):
            raise EventConstructionReviewError("The name must follow the title inside the subject.")
        if (
            not packet.statement_start
            <= packet.subject_start
            < packet.subject_end
            <= packet.statement_end
        ):
            raise EventConstructionReviewError("The statement must include the complete subject.")
        for candidate in packet.candidates:
            matches = (
                candidate.start in (packet.subject_start, packet.subject_name_start)
                and candidate.end == packet.subject_end
            )
            if candidate.subject_role != matches:
                raise EventConstructionReviewError(
                    "The candidate disagrees with the titled subject."
                )
    if packet.object_start is not None and packet.object_end is not None:
        if packet.object_text is None:
            raise EventConstructionReviewError("An object span requires its object text.")
        _check_span(packet, packet.object_start, packet.object_end, packet.object_text)
    if packet.recipient_candidate:
        roles = packet.recipient_candidate
        name = roles.name
        verb = roles.verb
        _check_span(packet, name.start, name.end, name.text)
        _check_span(packet, verb.start, verb.end, verb.text)
        if (
            packet.subject_members
            or packet.predicate_candidate
            or packet.time_qualifier_text
            or (packet.subject_start, packet.subject_end)
            != (roles.subject_range.start, roles.subject_range.end)
            or (packet.object_start, packet.object_end)
            != (roles.object_range.start, roles.object_range.end)
            or packet.statement_start != roles.subject_range.start
            or packet.statement_end != max(name.end, roles.object_range.end)
            or (packet.trigger_start, packet.trigger_end)
            not in ((verb.start, verb.end), (roles.object_head.start, roles.object_head.end))
            or not roles.subject_range.end
            <= verb.start
            < verb.end
            <= min(name.start, roles.object_range.start)
            or not (name.end <= roles.object_range.start or roles.object_range.end <= name.start)
        ):
            raise EventConstructionReviewError(
                "The recipient must be separate from the subject and object."
            )
    if packet.predicate_candidate is not None:
        phrase = packet.predicate_candidate
        _check_span(packet, phrase.start, phrase.end, phrase.text)
        anchored = reviewed_action_span(
            packet.source_text, packet.trigger_start, packet.trigger_end, phrase.text
        )
        if anchored != phrase:
            raise EventConstructionReviewError("The action must match the selected trigger.")
        verb_end = phrase.start + len(phrase.text.split(maxsplit=1)[0])
        if (
            phrase.end != packet.object_end
            or packet.object_start is None
            or verb_end >= packet.object_start
            or packet.object_text is None
            or not packet.source_text[verb_end : packet.object_start].isspace()
            or not packet.statement_start <= phrase.start < phrase.end <= packet.statement_end
        ):
            raise EventConstructionReviewError(
                "The predicate must cover the verb and its exact complement."
            )
    time_fields = (
        packet.time_qualifier_start,
        packet.time_qualifier_end,
        packet.time_qualifier_text,
    )
    if any(value is not None for value in time_fields) and any(
        value is None for value in time_fields
    ):
        raise EventConstructionReviewError(
            "A time qualifier requires both coordinates and its text."
        )
    if packet.time_qualifier_start is not None and packet.time_qualifier_end is not None:
        assert packet.time_qualifier_text is not None
        if not packet.time_qualifier_text.strip():
            raise EventConstructionReviewError("A time qualifier requires non-whitespace text.")
        if not (
            packet.statement_start
            <= packet.time_qualifier_start
            < packet.time_qualifier_end
            <= packet.statement_end
        ):
            raise EventConstructionReviewError("Statement evidence must cover the time qualifier.")
        _check_span(
            packet,
            packet.time_qualifier_start,
            packet.time_qualifier_end,
            packet.time_qualifier_text,
        )
    for candidate in packet.candidates:
        _check_span(packet, candidate.start, candidate.end, candidate.exact_text)
    native = packet.native_literal_option
    if native is not None and native.manner is not None:
        manner = native.manner
        _check_span(packet, manner.start, manner.end, manner.text)
        covered = (native.subject, native.predicate_expression, native.object, native.time)
        if not native.statement.start <= manner.start < manner.end <= native.statement.end or any(
            span is not None and span.start < manner.end and manner.start < span.end
            for span in covered
        ):
            raise EventConstructionReviewError(
                "Reviewed manner differs from the complete source roles."
            )
    if native is not None and native.reporting_origin_identity is not None:
        origin = packet.reporting_origin_evidence
        identity = native.reporting_origin_identity
        if (
            origin is None
            or native.subject_name is not None
            or native.statement.start != origin.carrier.start
            or native.subject.start != origin.governed_clause.start
            or native.statement.end > origin.governed_clause.end
            or (identity.start, identity.end, identity.exact_text)
            != (origin.origin.start, origin.origin.end, origin.origin.text)
        ):
            raise EventConstructionReviewError(
                "Native review differs from its exact reporting origin."
            )
    if native is not None and native.subject_name is None:
        for span in (native.subject, native.predicate_expression, native.object, native.statement):
            _check_span(packet, span.start, span.end, span.text)
            if not native.statement.start <= span.start < span.end <= native.statement.end:
                raise EventConstructionReviewError(
                    "Literal source role lies outside its exact statement."
                )
        if native.unasserted_prefix is not None:
            prefix = native.unasserted_prefix
            _check_span(packet, prefix.start, prefix.end, prefix.text)
            if prefix.end != native.statement.start:
                raise EventConstructionReviewError(
                    "Unasserted prefix differs from the reviewed source boundary."
                )
    if option := packet.source_subject_option:
        span = option.occurrence
        if (
            (span.start, span.end, span.text)
            != (packet.subject_start, packet.subject_end, packet.subject_text)
            or not packet.statement_start <= span.start < span.end <= packet.statement_end
            or option.id != _source_subject_option_id(packet, span, option.predicate_token_id)
        ):
            raise EventConstructionReviewError("The source subject option has an invalid binding.")


@dataclass(frozen=True)
class ParticipantDecision:
    """One exact occurrence and the identity chosen for it."""

    __pydantic_config__ = ConfigDict(extra="forbid", strict=True)

    candidate_start: int
    candidate_end: int
    exact_text: str
    identity_kind: IdentityOccurrenceKind | None
    identity_decision: Literal["new_identity", "existing_identity", "literal_source"]
    identity_name: str | None
    existing_identity_id: str | None

    def __post_init__(self) -> None:
        if self.identity_decision == "literal_source":
            if any(
                value is not None
                for value in (self.identity_kind, self.identity_name, self.existing_identity_id)
            ):
                raise ValueError("A literal source subject has no identity selection.")
        elif self.identity_kind is None:
            raise ValueError("A named subject choice requires its identity kind.")


@dataclass(frozen=True)
class EventConstructionDecisionInput(ParticipantDecision):
    """One action and every explicitly reviewed subject."""

    __pydantic_config__ = ConfigDict(extra="forbid", strict=True)

    predicate: str
    assertion_type: AssertionType
    source_authority: SourceAuthority
    attribution_basis: AttributionBasis
    reviewer: str
    additional_subjects: tuple[ParticipantDecision, ...] = ()
    recipient: ParticipantDecision | None = None
    subject_reference_choice_id: str | None = None
    object_title_choice_id: str | None = None
    source_subject_option_id: str | None = None
    source_statement_only: Annotated[bool, Field(exclude_if=lambda value: not value)] = False
    native_literal_choice_id: Annotated[
        str | None, Field(exclude_if=lambda value: value is None)
    ] = None

    native_literal_participants: Annotated[
        tuple[ReviewedSourceIdentity, ...], Field(exclude_if=lambda value: not value)
    ] = ()
    reporting_origin_identity: Annotated[
        ReviewedSourceIdentity | None, Field(exclude_if=lambda value: value is None)
    ] = None

    @property
    def source_only(self) -> bool:
        return self.source_statement_only or self.native_literal_choice_id is not None

    @property
    def choices(self) -> tuple[ParticipantDecision, ...]:
        return tuple(sorted((self, *self.additional_subjects), key=lambda c: c.candidate_start))


def reviewed_reporting_origin_choice(
    packet: EventReviewPacket, decision: EventConstructionDecisionInput
) -> ReviewedSourceIdentity | None:
    """Require an explicit exact publisher choice, never infer it from a name."""
    option = packet.native_literal_option
    expected = option.reporting_origin_identity if option is not None else None
    if expected is None and decision.reporting_origin_identity is None:
        return None
    if (
        expected is None
        or decision.reporting_origin_identity != expected
        or packet.reporting_origin_evidence is None
        or decision.native_literal_choice_id != native_literal_choice_id(packet)
        or decision.identity_decision != "literal_source"
        or decision.assertion_type is not AssertionType.SOURCE_CLAIM
        or decision.attribution_basis is not AttributionBasis.REPORTED_BY_SOURCE
        or decision.source_authority is not SourceAuthority.SECONDARY
    ):
        raise EventConstructionReviewError(
            "Select the exact offered reporting origin and attributed source claim."
        )
    return expected


def decision_sha256(packet: EventReviewPacket, decision: EventConstructionDecisionInput) -> str:
    def payload_for(c: ParticipantDecision) -> dict[str, str | int | None]:
        return {
            "candidate_start": c.candidate_start,
            "candidate_end": c.candidate_end,
            "exact_text": c.exact_text,
            "identity_kind": c.identity_kind.value if c.identity_kind is not None else None,
            "identity_decision": c.identity_decision,
            "identity_name": c.identity_name,
            "existing_identity_id": c.existing_identity_id,
        }

    choices = [payload_for(c) for c in decision.choices]
    payload = json.dumps(
        {
            "event_id": packet.event_id,
            "ingestion_run_id": packet.ingestion_run_id,
            "paragraph_node_id": packet.paragraph_node_id,
            "source_text_sha256": packet.source_text_sha256,
            **(choices[0] if len(choices) == 1 else {"subjects": choices}),
            **(
                {"recipient": payload_for(decision.recipient), "object": packet.object_text}
                if decision.recipient
                else {}
            ),
            **(
                {"reviewed_subject_reference_id": decision.subject_reference_choice_id}
                if decision.subject_reference_choice_id is not None
                else {}
            ),
            **(
                {"reviewed_object_title_id": decision.object_title_choice_id}
                if decision.object_title_choice_id
                else {}
            ),
            **(
                {"source_subject_option_id": decision.source_subject_option_id}
                if decision.source_subject_option_id is not None
                else {}
            ),
            **({"source_statement_only": True} if decision.source_statement_only else {}),
            **(
                {"reviewed_native_literal_id": decision.native_literal_choice_id}
                if decision.native_literal_choice_id is not None
                else {}
            ),
            **(
                {
                    "reviewed_native_literal_participants": [
                        item.model_dump(mode="json")
                        for item in decision.native_literal_participants
                    ]
                }
                if decision.native_literal_participants
                else {}
            ),
            **(
                {
                    "reviewed_reporting_origin": decision.reporting_origin_identity.model_dump(
                        mode="json"
                    )
                }
                if decision.reporting_origin_identity is not None
                else {}
            ),
            "predicate": decision.predicate,
            **(
                {"predicate_phrase": phrase}
                if (phrase := packet.chosen_phrase(decision.predicate))
                else {}
            ),
            "assertion_type": decision.assertion_type.value,
            "source_authority": decision.source_authority.value,
            "attribution_basis": decision.attribution_basis.value,
        },
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()


class EventConstructionReviewLedger(IdentityOccurrenceAcceptanceLedger, Protocol):
    """The Ledger capabilities the reviewed-decision use case requires."""

    def get_identity_occurrence(self, record_id: str) -> IdentityOccurrence | None: ...

    def save_event_construction_review(self, record: EventConstructionReview) -> None: ...

    def get_event_construction_review_for_event(
        self, event_id: str
    ) -> EventConstructionReview | None: ...


def ensure_packet_evidence(
    packet: EventReviewPacket,
    start: int,
    end: int,
    repository: EventConstructionReviewLedger,
    *,
    now: datetime | None = None,
) -> EvidenceTarget:
    """Persist one source span with the same binding as the review packet."""
    target = _packet_evidence(packet, start, end)
    if now is not None:
        target = target.model_copy(update={"created_at": now})
    return _save_packet_evidence(target, repository)


def _packet_evidence(packet: EventReviewPacket, start: int, end: int) -> EvidenceTarget:
    text = packet.source_text[start:end]
    _check_span(packet, start, end, text)
    start += packet.node_start_char
    end += packet.node_start_char
    digest = hashlib.sha256(
        f"{packet.source_id}:{packet.document_id}:{packet.text_view_id}:{start}:{end}:{text}".encode()
    ).hexdigest()
    return EvidenceTarget(
        id="etg_" + digest[:24],
        source_id=packet.source_id,
        document_id=packet.document_id,
        representation_id=packet.representation_id,
        text_view_id=packet.text_view_id,
        text_view_digest=packet.text_view_digest,
        start_char=start,
        end_char=end,
        exact_text=text,
        normalization_policy="utf8_identity_v1",
        node_ids=(packet.paragraph_node_id,),
    )


def _save_packet_evidence(
    target: EvidenceTarget, repository: EventConstructionReviewLedger
) -> EvidenceTarget:
    try:
        ensure_evidence_target(target, repository)
    except ValueError as error:
        raise EventConstructionReviewError(str(error)) from error
    return target


RECORD_EVENT_CONSTRUCTION_REVIEW = "record_event_construction_review"
RENEW_EVENT_CONSTRUCTION_REVIEW = "renew_event_construction_review"
RENEW_EVENT_OBJECT_TITLE = "renew_event_object_title"
type RenewalValidator = Callable[[EventConstructionReview, EventConstructionReview], None]


def review_decision_binding_sha256(packet: EventReviewPacket, decision_digest: str) -> str:
    """Bind the human decision to the exact retained token-analysis revision."""
    return hashlib.sha256(
        f"event_construction_analysis_v1:{decision_digest}:{packet.token_artifact_sha256}".encode()
    ).hexdigest()


def verify_direct_statement_decision_binding(
    packet: EventReviewPacket,
    review: EventConstructionReview,
    identity_proposal: ProposedChange,
) -> None:
    """Rebind the persisted direct review from its original exact identity decision."""
    payload = identity_proposal.proposed_json
    occurrence = payload.get("occurrence")
    mode = payload.get("decision")
    name = payload.get("identity_name")
    existing = payload.get("existing_identity_id")
    if (
        not review.direct_single_statement
        or review.subject_identity_kind is None
        or identity_proposal.review_status is not ReviewStatus.APPROVED
        or payload.get("record_type") != "IdentityOccurrence"
        or payload.get("basis") != "operator"
        or payload.get("identity_kind") != review.subject_identity_kind.value
        or not isinstance(occurrence, dict)
        or mode not in ("new_identity", "existing_identity")
        or (name is not None and not isinstance(name, str))
        or (existing is not None and not isinstance(existing, str))
        or identity_proposal.accepted_json is None
    ):
        raise EventConstructionReviewError(
            "Direct review decision binding lost its identity proof."
        )
    target = build_identity_occurrence_evidence_target(occurrence)
    accepted = IdentityOccurrence.model_validate_json(json.dumps(identity_proposal.accepted_json))
    start = target.start_char - packet.node_start_char
    end = target.end_char - packet.node_start_char
    candidate = packet.select_candidate(target.exact_text, start)
    if (
        target.id != review.evidence_target_id
        or target.source_id != packet.source_id
        or target.document_id != packet.document_id
        or target.representation_id != packet.representation_id
        or target.text_view_id != packet.text_view_id
        or target.text_view_digest != packet.text_view_digest
        or target.node_ids != (packet.paragraph_node_id,)
        or candidate.end != end
        or accepted.id != review.identity_occurrence_id
        or accepted.identity_id != review.subject_identity_id
        or accepted.identity_kind != review.subject_identity_kind
        or accepted.evidence_target_id != target.id
        or (mode == "existing_identity" and existing != accepted.identity_id)
    ):
        raise EventConstructionReviewError(
            "Direct review decision binding differs from its source."
        )
    decision = EventConstructionDecisionInput(
        candidate_start=start,
        candidate_end=end,
        exact_text=target.exact_text,
        identity_kind=review.subject_identity_kind,
        identity_decision="new_identity" if mode == "new_identity" else "existing_identity",
        identity_name=name,
        existing_identity_id=existing,
        predicate=review.predicate,
        assertion_type=review.assertion_type,
        source_authority=review.source_authority,
        attribution_basis=review.attribution_basis,
        reviewer=review.reviewer,
        subject_reference_choice_id=review.reviewed_subject_reference_id,
        object_title_choice_id=review.reviewed_object_title_id,
        source_statement_only=review.reviewed_source_statement_only,
    )
    digest = decision_sha256(packet, decision)
    if review.token_artifact_sha256 is not None:
        digest = review_decision_binding_sha256(packet, digest)
    if digest != review.decision_sha256 or review.id != "ecr_" + digest[:24]:
        raise EventConstructionReviewError(
            "Direct review decision binding differs from its authorization."
        )


def bind_review_decision(
    packet: EventReviewPacket,
    decision_digest: str,
    reviewer: str,
    repository: EventConstructionReviewLedger,
    *,
    now: datetime,
    validate_renewal: RenewalValidator | None = None,
    title_choice_id: str | None = None,
    untitled_decision_digest: str | None = None,
) -> tuple[str, EventConstructionReview | None]:
    """Bind a decision to analysis, or explicitly renew the same legacy decision."""
    digest = review_decision_binding_sha256(packet, decision_digest)
    prior = repository.get_event_construction_review_for_event(packet.event_id)
    if prior is None:
        return digest, None
    if (
        prior.decision_sha256 == digest
        and prior.token_artifact_sha256 == packet.token_artifact_sha256
    ):
        return digest, prior
    title_refinement = (
        title_choice_id is not None
        and untitled_decision_digest is not None
        and prior.reviewed_object_title_id is None
        and prior.token_artifact_sha256 == packet.token_artifact_sha256
        and prior.decision_sha256
        == review_decision_binding_sha256(packet, untitled_decision_digest)
        and validate_renewal is not None
    )
    historical_rebind = (
        title_choice_id is None
        and prior.token_artifact_sha256 is None
        and prior.decision_sha256 == decision_digest
    )
    if (
        not (title_refinement or historical_rebind)
        or prior.ingestion_run_id != packet.ingestion_run_id
        or prior.paragraph_node_id != packet.paragraph_node_id
        or prior.representation_id != packet.representation_id
        or prior.text_view_id != packet.text_view_id
        or prior.source_text_sha256 != packet.source_text_sha256
        or prior.source_id != packet.source_id
        or prior.document_id != packet.document_id
    ):
        raise EventConstructionReviewConflict(
            "An approved review for this Event records a different decision or source binding."
        )

    statement = _packet_evidence(packet, packet.statement_start, packet.statement_end).model_copy(
        update={"created_at": now}
    )
    review = EventConstructionReview.model_validate(
        {
            **prior.model_dump(),
            "id": "ecr_" + digest[:24],
            "token_artifact_sha256": packet.token_artifact_sha256,
            "statement_evidence_target_id": statement.id,
            "reviewed_object_title_id": title_choice_id,
            "decision_sha256": digest,
            "provenance_activity_id": "prv_" + digest[:24],
            "reviewer": reviewer,
            "created_at": now,
            "updated_at": now,
        }
    )
    if validate_renewal is not None:
        validate_renewal(prior, review)
    _save_packet_evidence(statement, repository)
    repository.save_provenance_activity(
        ProvenanceActivity(
            id=review.provenance_activity_id,
            activity_type=RENEW_EVENT_OBJECT_TITLE
            if title_refinement
            else RENEW_EVENT_CONSTRUCTION_REVIEW,
            agent=reviewer,
            input_ids=(prior.id,),
            output_ids=(review.id, statement.id),
            occurred_at=now,
        )
    )
    repository.save_event_construction_review(review)
    return digest, review


def _record_literal_source_subject_decision(
    packet: EventReviewPacket,
    decision: EventConstructionDecisionInput,
    repository: EventConstructionReviewLedger,
    *,
    now: datetime,
) -> EventConstructionReview:
    """Record the exact offered nonentity subject with the same review and evidence authority."""
    option = packet.native_literal_option
    reporting = reviewed_reporting_origin_choice(packet, decision)
    if (
        option is None
        or option.subject_name is not None
        or not option.native_inventory_required
        or decision.native_literal_choice_id != native_literal_choice_id(packet)
        or decision.source_statement_only
        or decision.identity_decision != "literal_source"
        or (decision.candidate_start, decision.candidate_end, decision.exact_text)
        != (option.subject.start, option.subject.end, option.subject.text)
        or decision.predicate not in (packet.relation_label, option.predicate.text)
        or (
            reporting is None
            and (
                decision.assertion_type is not AssertionType.REPORTED_OBSERVATION
                or decision.attribution_basis is not AttributionBasis.DIRECT_DOCUMENT
            )
        )
        or decision.additional_subjects
        or decision.recipient is not None
        or decision.native_literal_participants
        or decision.subject_reference_choice_id is not None
        or decision.object_title_choice_id is not None
        or decision.source_subject_option_id is not None
    ):
        raise EventConstructionReviewError("Select the exact complete literal source statement.")
    digest, prior = bind_review_decision(
        packet, decision_sha256(packet, decision), decision.reviewer, repository, now=now
    )
    if prior is not None:
        return prior
    subject_target = ensure_packet_evidence(
        packet, option.subject.start, option.subject.end, repository, now=now
    )
    statement_target = ensure_packet_evidence(
        packet, option.statement.start, option.statement.end, repository, now=now
    )
    return _persist_bound_construction_review(
        packet,
        decision,
        repository,
        digest=digest,
        subject_evidence_id=subject_target.id,
        statement_evidence_id=statement_target.id,
        literal_subject_value=option.subject.text,
        now=now,
    )


def _persist_bound_construction_review(
    packet: EventReviewPacket,
    decision: EventConstructionDecisionInput,
    repository: EventConstructionReviewLedger,
    *,
    digest: str,
    subject_evidence_id: str,
    statement_evidence_id: str,
    now: datetime,
    occurrences: tuple[IdentityOccurrence, ...] = (),
    recipient: ReviewedRecipient | None = None,
    predicate_phrase: str | None = None,
    literal_subject_value: str | None = None,
) -> EventConstructionReview:
    """Persist the single source-bound review record and its actual effects."""
    occurrence = occurrences[0] if occurrences else None
    review_id = "ecr_" + digest[:24]
    provenance_id = (
        "prv_"
        + hashlib.sha256(f"record_event_construction_review:{review_id}".encode()).hexdigest()[:24]
    )
    review = EventConstructionReview(
        id=review_id,
        event_id=packet.event_id,
        ingestion_run_id=packet.ingestion_run_id,
        paragraph_node_id=packet.paragraph_node_id,
        representation_id=packet.representation_id,
        text_view_id=packet.text_view_id,
        source_text_sha256=packet.source_text_sha256,
        token_artifact_sha256=packet.token_artifact_sha256,
        source_id=packet.source_id,
        document_id=packet.document_id,
        evidence_target_id=subject_evidence_id,
        statement_evidence_target_id=statement_evidence_id,
        literal_subject_value=literal_subject_value,
        reviewed_subject_reference_id=decision.subject_reference_choice_id,
        reviewed_object_title_id=decision.object_title_choice_id,
        reviewed_source_statement_only=decision.source_statement_only,
        reviewed_native_literal_id=decision.native_literal_choice_id,
        reviewed_native_literal_participants=decision.native_literal_participants,
        reviewed_reporting_origin=decision.reporting_origin_identity,
        source_subject_option_id=decision.source_subject_option_id,
        identity_occurrence_id=occurrence.id if occurrence is not None else None,
        subject_identity_id=occurrence.identity_id if occurrence is not None else None,
        subject_identity_kind=occurrence.identity_kind if occurrence is not None else None,
        additional_subjects=tuple(
            ReviewedEventParticipant(
                identity_id=o.identity_id,
                occurrence_id=o.id,
                evidence_target_id=o.evidence_target_id,
            )
            for o in occurrences[1 : len(decision.choices)]
        ),
        recipient=recipient,
        predicate=decision.predicate,
        predicate_phrase=predicate_phrase,
        assertion_type=decision.assertion_type,
        source_authority=decision.source_authority,
        attribution_basis=decision.attribution_basis,
        reviewer=decision.reviewer,
        review_status=ReviewStatus.APPROVED,
        decision_sha256=digest,
        provenance_activity_id=provenance_id,
        created_at=now,
        updated_at=now,
    )
    output_ids = (
        tuple(item for o in occurrences for item in (o.id, o.evidence_target_id))
        if occurrences
        else (subject_evidence_id, statement_evidence_id)
    )
    repository.save_provenance_activity(
        ProvenanceActivity(
            id=provenance_id,
            activity_type=RECORD_EVENT_CONSTRUCTION_REVIEW,
            agent=decision.reviewer,
            output_ids=(review_id, *output_ids),
            occurred_at=now,
        )
    )
    repository.save_event_construction_review(review)
    return review


def record_event_construction_decision(
    packet: EventReviewPacket,
    decision: EventConstructionDecisionInput,
    repository: EventConstructionReviewLedger,
    *,
    now: datetime,
    validate_renewal: RenewalValidator | None = None,
) -> EventConstructionReview:
    """Validate reviewed decisions and commit the accepted prerequisites.

    The use case accepts the identity occurrence through the existing use case and
    persists one approved construction review bound to the Event's source revision.
    A repeated identical decision returns the stored review and writes nothing.
    """
    existing_review = (
        repository.get_event_construction_review_for_event(packet.event_id)
        if packet.reporting_origin_evidence is not None and packet.existing_review_id is not None
        else None
    )
    validate_packet_bindings(packet, existing_review=existing_review)
    if reviewed_reporting_origin_choice(packet, decision) is None:
        packet.require_resolved_scope()
    if packet.hold_reason == DecontextualizationHoldReason.UNREPRESENTED_GOVERNED_QUOTATION:
        raise EventConstructionReviewError(
            "This Event has a governed quotation outside its exact reviewed object."
        )
    if not decision.predicate.strip() or not decision.reviewer.strip():
        raise EventConstructionReviewError("A decision requires one predicate and one reviewer.")
    if decision.identity_decision == "literal_source":
        return _record_literal_source_subject_decision(packet, decision, repository, now=now)
    if any(
        choice.identity_decision == "literal_source"
        for choice in (
            *decision.additional_subjects,
            *((decision.recipient,) if decision.recipient else ()),
        )
    ):
        raise EventConstructionReviewError("Literal source subjects cannot be named participants.")
    chosen_phrase = packet.chosen_phrase(decision.predicate)
    if chosen_phrase and decision.assertion_type is not AssertionType.REPORTED_OBSERVATION:
        raise EventConstructionReviewError("A complete action requires a reported observation.")
    choices = decision.choices
    if packet.unsupported_coordination:
        raise EventConstructionReviewError("The coordinated subject cannot be reviewed safely.")
    if len(choices) != (len(packet.subject_members) or 1):
        raise EventConstructionReviewError("Choose one occurrence for each named subject.")
    source_subject = None
    if decision.source_subject_option_id is not None:
        source_subject = packet.select_source_subject_option(
            decision.source_subject_option_id, decision.exact_text, decision.candidate_start
        )
        if (
            decision.candidate_end != source_subject.occurrence.end
            or decision.predicate != packet.relation_label
            or decision.identity_kind is not IdentityOccurrenceKind.ACTOR
            or decision.identity_decision != "new_identity"
            or decision.identity_name != source_subject.occurrence.text
            or decision.existing_identity_id is not None
            or decision.additional_subjects
            or decision.recipient is not None
            or decision.subject_reference_choice_id is not None
            or decision.object_title_choice_id is not None
            or packet.recipient_candidate is not None
            or decision.assertion_type is not AssertionType.REPORTED_OBSERVATION
            or decision.attribution_basis is not AttributionBasis.DIRECT_DOCUMENT
        ):
            raise EventConstructionReviewError(
                "Review the exact source-local Actor and directly reported predicate."
            )
    candidates: list[ReviewCandidateIdentity] = []
    for index, choice in enumerate(choices if source_subject is None else ()):
        candidate = packet.select_candidate(choice.exact_text, choice.candidate_start)
        if candidate.end != choice.candidate_end:
            raise EventConstructionReviewError(
                "The decision does not select one review candidate from this packet."
            )
        if chosen_phrase and not candidate.subject_role:
            raise EventConstructionReviewError("Select an exact subject for the complete action.")
        if packet.subject_name_start is not None and not candidate.subject_role:
            raise EventConstructionReviewError(
                "Select the complete subject name with or without its title."
            )
        if packet.subject_members and not packet.subject_members[index].matches(
            candidate.start, candidate.end
        ):
            raise EventConstructionReviewError("Choose each complete subject exactly once.")
        candidates.append(candidate)
    roles = packet.recipient_candidate
    if (decision.recipient is None) != (roles is None):
        raise EventConstructionReviewError("Choose the offered recipient explicitly or defer.")
    if roles and decision.recipient:
        recipient = decision.recipient
        candidate = packet.select_candidate(recipient.exact_text, recipient.candidate_start)
        subject = candidates[0]
        if (
            not subject.subject_role
            or subject.start not in (packet.subject_start, packet.subject_name_start)
            or subject.end != packet.subject_end
            or (candidate.start, candidate.end) != (roles.name.start, roles.name.end)
            or recipient.candidate_end != candidate.end
            or decision.predicate != roles.verb.text
            or decision.assertion_type is not AssertionType.REPORTED_OBSERVATION
        ):
            raise EventConstructionReviewError(
                "Select the exact subject, verb and recipient of the reported action."
            )
        choices = (*choices, recipient)
        candidates.append(candidate)
    exact_reported_action = (
        decision.predicate
        in (
            packet.relation_label,
            packet.source_text[packet.trigger_start : packet.trigger_end],
        )
        and decision.assertion_type is AssertionType.REPORTED_OBSERVATION
        and decision.attribution_basis is AttributionBasis.DIRECT_DOCUMENT
    )
    if packet.subject_reference is not None or decision.subject_reference_choice_id is not None:
        choice_id = subject_reference_choice_id(packet)
        if choice_id is None or decision.subject_reference_choice_id != choice_id:
            raise EventConstructionReviewError(
                "Select this Event's exact subject reference choice."
            )
        if (
            len(choices) != 1
            or (candidates[0].start, candidates[0].end, candidates[0].exact_text)
            != (packet.subject_start, packet.subject_end, packet.subject_text)
            or not candidates[0].subject_role
            or not exact_reported_action
        ):
            raise EventConstructionReviewError(
                "Review the exact governed Event's subject and action."
            )
    if decision.source_statement_only and decision.native_literal_choice_id is not None:
        raise EventConstructionReviewError("Select one explicit source-statement choice.")
    if decision.native_literal_choice_id is not None and (
        len(choices) != 1
        or not candidates
        or not candidates[0].subject_role
        or not exact_reported_action
        or chosen_phrase is not None
        or decision.subject_reference_choice_id is not None
        or decision.object_title_choice_id is not None
        or decision.source_subject_option_id is not None
        or decision.recipient is not None
    ):
        raise EventConstructionReviewError("Review one exact complete direct source statement.")
    if decision.native_literal_participants and (
        decision.native_literal_choice_id is None
        or not exact_native_literal_participants(packet, decision.native_literal_participants)
    ):
        raise EventConstructionReviewError("Select only the exact offered source participants.")
    decision_digest = decision_sha256(packet, decision)
    if decision.native_literal_choice_id is not None:
        packet = apply_reviewed_native_literal(packet, decision.native_literal_choice_id)
        validate_packet_bindings(packet)
    untitled_digest = None
    if decision.object_title_choice_id is not None:
        if len(choices) != 1 or not candidates[0].subject_role or not exact_reported_action:
            raise EventConstructionReviewError(
                "Choose the signing Event's exact subject and action."
            )
        untitled_digest = decision_sha256(packet, replace(decision, object_title_choice_id=None))
        packet = apply_reviewed_object_title(packet, decision.object_title_choice_id)
    digest, existing = bind_review_decision(
        packet,
        decision_digest,
        decision.reviewer,
        repository,
        now=now,
        validate_renewal=validate_renewal,
        title_choice_id=decision.object_title_choice_id,
        untitled_decision_digest=untitled_digest,
    )
    if existing is not None:
        return existing

    reviewed_occurrences = (source_subject,) if source_subject is not None else tuple(candidates)
    occurrences: list[IdentityOccurrence] = []
    for index, (choice, candidate) in enumerate(zip(choices, reviewed_occurrences, strict=True)):
        proposal_digest = (
            digest if index == 0 else hashlib.sha256(f"{digest}:{index}".encode()).hexdigest()
        )
        assert choice.identity_kind is not None and choice.identity_decision != "literal_source"
        proposal_input = IdentityOccurrenceProposalInput(
            identity_kind=choice.identity_kind,
            decision=choice.identity_decision,
            existing_identity_id=choice.existing_identity_id,
            identity_name=choice.identity_name,
            source_id=packet.source_id,
            document_id=packet.document_id,
            representation_id=packet.representation_id,
            text_view_id=packet.text_view_id,
            text_view_digest=packet.text_view_digest,
            start_char=packet.node_start_char + choice.candidate_start,
            end_char=packet.node_start_char + choice.candidate_end,
            exact_text=choice.exact_text,
            node_id=packet.paragraph_node_id,
        )
        proposal = propose_reviewed_identity_occurrence(
            candidate,
            proposal_input,
            node_start_char=packet.node_start_char,
            proposal_id="pcg_" + proposal_digest[:24],
            now=now,
        )
        repository.save_proposed_change(proposal)
        occurrence = accept_identity_occurrence(
            proposal, repository, agent=decision.reviewer, now=now
        )
        occurrences.append(occurrence)
    if len({o.identity_id for o in occurrences}) != len(occurrences):
        raise EventConstructionReviewError("Event participants must have distinct identities.")
    occurrence = occurrences[0]
    statement_target = ensure_packet_evidence(
        packet, packet.statement_start, packet.statement_end, repository, now=now
    )

    return _persist_bound_construction_review(
        packet,
        decision,
        repository,
        digest=digest,
        subject_evidence_id=occurrence.evidence_target_id,
        statement_evidence_id=statement_target.id,
        occurrences=tuple(occurrences),
        recipient=ReviewedRecipient(
            identity_id=occurrences[-1].identity_id,
            occurrence_id=occurrences[-1].id,
            evidence_target_id=occurrences[-1].evidence_target_id,
            exact_text=roles.name.text,
            start=roles.name.start,
            object_value=roles.object_range.text,
        )
        if roles
        else None,
        predicate_phrase=chosen_phrase,
        now=now,
    )


def assertion_inputs_from_review(
    review: EventConstructionReview, *, relation_label: str, constructed_at: datetime
) -> AssertionConstructionInputs:
    """Build the retained Assertion construction inputs from a review."""
    return AssertionConstructionInputs(
        predicate_by_label={relation_label: review.predicate},
        recipient_review=review if review.recipient else None,
        predicate_review=review if review.predicate_phrase is not None else None,
        identity_by_entity={
            item.identity_id: item.identity_id
            for item in (
                *review.subjects,
                *((review.quoted_reporter,) if review.quoted_reporter else ()),
            )
        },
        quoted_value_review=review if review.quoted_subject_value is not None else None,
        reporting_origin_review=review if review.reviewed_reporting_origin is not None else None,
        reviewed_subject_ids=tuple(s.identity_id for s in review.subjects)
        if review.additional_subjects
        else (),
        assertion_type=review.assertion_type,
        source_authority=review.source_authority,
        attribution_basis=review.attribution_basis,
        source_id=review.source_id,
        evidence_target_id=review.statement_evidence_target_id,
        constructed_at=constructed_at,
    )
