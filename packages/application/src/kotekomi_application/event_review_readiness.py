"""Read-side projection of the decisions and blockers an Event packet offers."""

from dataclasses import dataclass
from typing import Literal

from kotekomi_application.assertion_construction import AssertionBlockReason
from kotekomi_application.decontextualization_composition import DecontextualizationHoldReason
from kotekomi_application.event_construction_review import EventReviewPacket
from kotekomi_application.hybrid_event_semantics import EVENT_SCOPE_UNRESOLVED
from kotekomi_application.quoted_subject_review import offered_quoted_subject


@dataclass(frozen=True)
class EventReviewReadiness:
    ingestion_run_id: str
    event_id: str
    status: Literal["ready", "blocked", "reviewed"]
    blocker: str | None = None

    @property
    def label(self) -> str:
        return f"{self.status} ({self.blocker})" if self.blocker is not None else self.status


def event_review_readiness(packet: EventReviewPacket) -> EventReviewReadiness:
    """Report whether the retained packet offers a coherent explicit decision."""
    blocker = _review_blocker(packet)
    if blocker is not None:
        return EventReviewReadiness(packet.ingestion_run_id, packet.event_id, "blocked", blocker)
    return EventReviewReadiness(
        packet.ingestion_run_id,
        packet.event_id,
        "ready" if packet.required_decisions else "reviewed",
    )


def _review_blocker(packet: EventReviewPacket) -> str | None:
    if packet.scope_prerequisite is not None:
        return EVENT_SCOPE_UNRESOLVED
    if packet.hold_reason != "assertion_inputs_unavailable" and packet.hold_reason is not None:
        return packet.hold_reason
    if not packet.required_decisions:
        return None if packet.existing_review_id is not None else "review_decisions_unavailable"
    if packet.unsupported_coordination:
        return DecontextualizationHoldReason.UNSUPPORTED_COORDINATION.value
    if not packet.subject_text:
        return DecontextualizationHoldReason.SUBJECT_UNAVAILABLE.value
    if not packet.object_text:
        return AssertionBlockReason.MISSING_OBJECT.value
    if packet.recipient_candidate is not None and not packet.has_recipient_option:
        return "recipient_identity_unavailable"
    if packet.continued_quote is not None:
        if offered_quoted_subject(packet) is None:
            return "quoted_subject_unavailable"
        return (
            None
            if packet.quoted_reporter_occurrence_ids
            else AssertionBlockReason.UNRESOLVED_REPORTER.value
        )
    if packet.source_subject_option is not None:
        return None
    subjects = tuple(
        candidate
        for candidate in packet.candidates
        if candidate.subject_role
        and packet.has_unambiguous_candidate(candidate.exact_text, candidate.start)
    )
    if subjects and all(
        any(member.matches(candidate.start, candidate.end) for candidate in subjects)
        for member in packet.subject_members
    ):
        return None
    return AssertionBlockReason.UNRESOLVED_SUBJECT_IDENTITY.value
