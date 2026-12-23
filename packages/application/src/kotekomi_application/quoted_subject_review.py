"""A human-approved quoted subject value and its already accepted speaker occurrence."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from kotekomi_domain import (
    Assertion,
    AssertionType,
    AttributionBasis,
    EventConstructionReview,
    EvidenceTarget,
    IdentityOccurrence,
    IdentityOccurrenceKind,
    ProvenanceActivity,
    SourceAuthority,
)
from kotekomi_domain.models import ReviewedEventParticipant

from kotekomi_application.decontextualization_composition import (
    DecontextualizationExclusion,
    ReviewedQuotedSubject,
)
from kotekomi_application.event_construction_review import (
    EventConstructionReviewError,
    EventConstructionReviewLedger,
    EventReviewPacket,
    RenewalValidator,
    bind_review_decision,
    ensure_packet_evidence,
    validate_packet_bindings,
)
from kotekomi_application.source_ranges import SourceRange


@dataclass(frozen=True)
class QuotedSubjectDecision:
    text: str
    start: int
    reporter_occurrence_id: str
    predicate: str
    source_authority: SourceAuthority
    reviewer: str


def offered_quoted_subject(packet: EventReviewPacket) -> SourceRange | None:
    """Return the exact subject the continued-quotation route can review."""
    start, end, text = packet.subject_start, packet.subject_end, packet.subject_text
    if (
        packet.continued_quote is None
        or start is None
        or end is None
        or not text
        or not text.strip()
        or packet.unsupported_coordination
        or packet.subject_members
        or packet.recipient_candidate is not None
        or not packet.object_text
        or not packet.continued_quote.continuation.start
        < start
        < end
        <= packet.continued_quote.continuation.end
    ):
        return None
    return SourceRange(start=start, end=end, text=text)


def _subject(packet: EventReviewPacket, text: str, start: int) -> SourceRange:
    span = offered_quoted_subject(packet)
    if span is None or span.text != text or span.start != start:
        raise EventConstructionReviewError("Choose the exact offered quoted subject value.")
    return span


def _matches(packet: EventReviewPacket, target: EvidenceTarget | None, span: SourceRange) -> bool:
    return target is not None and (
        target.source_id,
        target.document_id,
        target.representation_id,
        target.text_view_id,
        target.text_view_digest,
        target.start_char,
        target.end_char,
        target.exact_text,
    ) == (
        packet.source_id,
        packet.document_id,
        packet.representation_id,
        packet.text_view_id,
        packet.text_view_digest,
        packet.node_start_char + span.start,
        packet.node_start_char + span.end,
        span.text,
    )


def quoted_reporter_options(
    packet: EventReviewPacket, evidence_by_occurrence: Mapping[str, EvidenceTarget | None]
) -> tuple[str, ...]:
    quote = packet.continued_quote
    if quote is None:
        return ()
    return tuple(
        occurrence_id
        for occurrence_id, target in evidence_by_occurrence.items()
        if _matches(packet, target, quote.speaker)
    )


def _reporter(
    packet: EventReviewPacket, occurrence_id: str, repository: EventConstructionReviewLedger
) -> ReviewedEventParticipant:
    quote = packet.continued_quote
    occurrence = repository.get_identity_occurrence(occurrence_id)
    if (
        quote is None
        or occurrence is None
        or occurrence.id != occurrence_id
        or not _matches(
            packet, repository.get_evidence_target(occurrence.evidence_target_id), quote.speaker
        )
    ):
        raise EventConstructionReviewError(
            "Choose an accepted occurrence of the exact quoted speaker."
        )
    identity = (
        repository.get_actor(occurrence.identity_id)
        if occurrence.identity_kind is IdentityOccurrenceKind.ACTOR
        else repository.get_organization(occurrence.identity_id)
    )
    if identity is None:
        raise EventConstructionReviewError("The quoted speaker has no accepted identity.")
    return ReviewedEventParticipant(
        identity_id=occurrence.identity_id,
        occurrence_id=occurrence.id,
        evidence_target_id=occurrence.evidence_target_id,
    )


def record_quoted_subject_decision(
    packet: EventReviewPacket,
    decision: QuotedSubjectDecision,
    repository: EventConstructionReviewLedger,
    *,
    now: datetime,
    validate_renewal: RenewalValidator | None = None,
) -> EventConstructionReview:
    validate_packet_bindings(packet)
    packet.require_resolved_scope()
    if not decision.predicate.strip() or not decision.reviewer.strip():
        raise EventConstructionReviewError("A quoted review requires a predicate and a reviewer.")
    span = _subject(packet, decision.text, decision.start)
    reporter = _reporter(packet, decision.reporter_occurrence_id, repository)
    digest = hashlib.sha256(
        json.dumps(
            [
                "quoted_subject_v1",
                packet.ingestion_run_id,
                packet.event_id,
                packet.text_view_id,
                packet.source_text_sha256,
                span.model_dump(mode="json"),
                reporter.model_dump(mode="json"),
                decision.predicate,
                decision.source_authority.value,
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    digest, existing = bind_review_decision(
        packet, digest, decision.reviewer, repository, now=now, validate_renewal=validate_renewal
    )
    if existing is not None:
        return existing
    subject = ensure_packet_evidence(packet, span.start, span.end, repository)
    statement = ensure_packet_evidence(
        packet, packet.statement_start, packet.statement_end, repository
    )
    review = EventConstructionReview(
        id="ecr_" + digest[:24],
        event_id=packet.event_id,
        ingestion_run_id=packet.ingestion_run_id,
        paragraph_node_id=packet.paragraph_node_id,
        representation_id=packet.representation_id,
        text_view_id=packet.text_view_id,
        source_text_sha256=packet.source_text_sha256,
        token_artifact_sha256=packet.token_artifact_sha256,
        source_id=packet.source_id,
        document_id=packet.document_id,
        evidence_target_id=subject.id,
        statement_evidence_target_id=statement.id,
        quoted_subject_value=span.text,
        quoted_reporter=reporter,
        predicate=decision.predicate,
        assertion_type=AssertionType.REPORTED_OBSERVATION,
        source_authority=decision.source_authority,
        attribution_basis=AttributionBasis.QUOTED_STATEMENT,
        reviewer=decision.reviewer,
        decision_sha256=digest,
        provenance_activity_id="prv_" + digest[:24],
        created_at=now,
        updated_at=now,
    )
    repository.save_provenance_activity(
        ProvenanceActivity(
            id=review.provenance_activity_id,
            activity_type="review_quoted_subject",
            agent=decision.reviewer,
            input_ids=(reporter.occurrence_id, reporter.evidence_target_id),
            output_ids=(review.id, subject.id, statement.id),
            occurred_at=now,
        )
    )
    repository.save_event_construction_review(review)
    return review


def replay_quoted_subject(
    packet: EventReviewPacket,
    review: EventConstructionReview,
    repository: EventConstructionReviewLedger,
) -> ReviewedQuotedSubject | None:
    """Replay the two source-bound decisions that Composition consumes together."""
    if review.quoted_subject_value is None:
        return None
    quote = packet.continued_quote
    if (
        quote is None
        or review.quoted_reporter is None
        or packet.subject_start is None
        or (review.ingestion_run_id, review.event_id, review.paragraph_node_id, review.text_view_id)
        != (packet.ingestion_run_id, packet.event_id, packet.paragraph_node_id, packet.text_view_id)
        or (review.source_id, review.document_id, review.representation_id)
        != (packet.source_id, packet.document_id, packet.representation_id)
    ):
        raise EventConstructionReviewError(
            "The quoted review belongs to different source evidence."
        )
    subject = _subject(packet, review.quoted_subject_value, packet.subject_start)
    if not _matches(packet, repository.get_evidence_target(review.evidence_target_id), subject):
        raise EventConstructionReviewError(
            "The reviewed subject no longer matches its source evidence."
        )
    statement = SourceRange(
        start=packet.statement_start,
        end=packet.statement_end,
        text=packet.source_text[packet.statement_start : packet.statement_end],
    )
    if not _matches(
        packet, repository.get_evidence_target(review.statement_evidence_target_id), statement
    ):
        raise EventConstructionReviewError(
            "The reviewed statement evidence does not match the current statement."
        )
    reporter = _reporter(packet, review.quoted_reporter.occurrence_id, repository)
    if reporter != review.quoted_reporter:
        raise EventConstructionReviewError(
            "The reviewed speaker no longer matches its accepted evidence."
        )
    return ReviewedQuotedSubject(
        subject_authorization=DecontextualizationExclusion(
            exclusion_id=review.id,
            contextual_kind="non_entity_value",
            source_range=subject,
            rationale="Operator approved this exact quoted subject as a non-entity value.",
        ),
        reporter=reporter,
        carrier=quote.carrier,
    )


@runtime_checkable
class QuotedReviewEvidence(Protocol):
    def get_event_construction_review(self, record_id: str) -> EventConstructionReview | None: ...
    def get_evidence_target(self, record_id: str) -> EvidenceTarget | None: ...
    def get_identity_occurrence(self, record_id: str) -> IdentityOccurrence | None: ...


@dataclass(frozen=True)
class ReviewedQuotation:
    speaker_id: str
    speaker: EvidenceTarget
    statement: EvidenceTarget


def load_reviewed_quotation(assertion: Assertion, ledger: object) -> ReviewedQuotation | None:
    """Resolve the Statement and speaker from the bound review and occurrence."""
    review_id = assertion.qualifiers.get("quoted_value_review_id")
    if review_id is None:
        return None
    if not isinstance(review_id, str) or not isinstance(ledger, QuotedReviewEvidence):
        raise ValueError("A quoted value requires a stored review.")
    review = ledger.get_event_construction_review(review_id)
    if (
        review is None
        or review.id != review_id
        or review.quoted_reporter is None
        or review.quoted_subject_value is None
        or assertion.attributed_to_id != review.quoted_reporter.identity_id
        or assertion.subject_value != review.quoted_subject_value
        or assertion.subject_entity_id is not None
        or assertion.predicate != review.predicate
        or assertion.attribution_basis != review.attribution_basis
        or assertion.assertion_type != review.assertion_type
        or assertion.source_authority != review.source_authority
        or assertion.source_ids != (review.source_id,)
        or assertion.evidence_target_ids != (review.statement_evidence_target_id,)
    ):
        raise ValueError("The quoted Assertion differs from its review.")
    reporter = review.quoted_reporter
    occurrence = ledger.get_identity_occurrence(reporter.occurrence_id)
    subject = ledger.get_evidence_target(review.evidence_target_id)
    statement = ledger.get_evidence_target(review.statement_evidence_target_id)
    speaker = ledger.get_evidence_target(reporter.evidence_target_id)
    if (
        occurrence is None
        or occurrence.identity_id != reporter.identity_id
        or occurrence.evidence_target_id != reporter.evidence_target_id
        or subject is None
        or statement is None
        or speaker is None
        or subject.exact_text != assertion.subject_value
        or subject.start_char < statement.start_char
        or subject.end_char > statement.end_char
        or speaker.end_char > statement.start_char
        or any(
            (target.source_id, target.document_id, target.representation_id, target.text_view_id)
            != (review.source_id, review.document_id, review.representation_id, review.text_view_id)
            for target in (subject, statement, speaker)
        )
    ):
        raise ValueError("The quoted Assertion no longer has its reviewed evidence.")
    return ReviewedQuotation(reporter.identity_id, speaker, statement)
