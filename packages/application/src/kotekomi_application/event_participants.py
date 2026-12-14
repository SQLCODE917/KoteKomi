"""Attach reviewed subjects to the existing pending Event in the assertion transaction."""

import json
from datetime import datetime
from typing import Protocol, runtime_checkable

from kotekomi_domain import (
    Assertion,
    Event,
    EventConstructionReview,
    IdentityOccurrence,
    ProposedChange,
    ReviewStatus,
)
from kotekomi_domain.models import JsonValue

from kotekomi_application.event_construction_review import (
    EventConstructionReviewError,
    EventReviewPacket,
)
from kotekomi_application.evidence_targets import (
    EvidenceTargetStore,
    validate_evidence_target_record,
)
from kotekomi_application.hybrid_event_semantics import source_grounded_event_record_id


@runtime_checkable
class ReviewedEvents(Protocol):
    def get_event_construction_review_for_event(
        self, event_id: str
    ) -> EventConstructionReview | None: ...


class ParticipantLedger(EvidenceTargetStore, Protocol):
    def list_proposed_changes(self) -> tuple[ProposedChange, ...]: ...
    def get_identity_occurrence(self, record_id: str) -> IdentityOccurrence | None: ...
    def save_proposed_change(self, record: ProposedChange) -> None: ...


def _with_participants(
    original: dict[str, JsonValue], review: EventConstructionReview
) -> dict[str, JsonValue]:
    record = original.get("record")
    lineage = original.get("hybrid_lineage")
    event_id = source_grounded_event_record_id(review.event_id)
    if (
        original.get("record_type") != "Event"
        or original.get("stable_label") != event_id
        or not isinstance(record, dict)
        or record.get("id") != event_id
        or not isinstance(lineage, dict)
        or lineage.get("source_grounded_event_id") != review.event_id
        or not review.additional_subjects
    ):
        raise EventConstructionReviewError("The Event proposal does not match the reviewed Event.")
    event = Event.model_validate_json(json.dumps(record))
    if (
        event.participant_actor_ids
        or event.participant_organization_ids
        or len(event.mentions) != 1
    ):
        raise EventConstructionReviewError(
            "Cannot replace existing Event participants or mentions."
        )
    updated: dict[str, JsonValue] = dict(record)
    updated["participant_actor_ids"] = [
        s.identity_id for s in review.subjects if s.identity_id.startswith("act_")
    ]
    updated["participant_organization_ids"] = [
        s.identity_id for s in review.subjects if s.identity_id.startswith("org_")
    ]
    Event.model_validate_json(json.dumps(updated))
    return {**original, "record": updated}


def matches_reviewed_event(
    change: ProposedChange, planned: dict[str, JsonValue], ledger: object
) -> bool:
    """Allow exactly the participant delta backed by an immutable review on batch replay."""
    lineage = planned.get("hybrid_lineage")
    if (
        planned.get("record_type") != "Event"
        or change.original_proposed_json != planned
        or not isinstance(lineage, dict)
        or not isinstance(ledger, ReviewedEvents)
    ):
        return False
    event_id = lineage.get("source_grounded_event_id")
    if not isinstance(event_id, str):
        return False
    review = ledger.get_event_construction_review_for_event(event_id)
    return (
        review is not None
        and review.source_id == change.source_id
        and review.document_id == change.document_id
        and change.proposed_json == _with_participants(planned, review)
    )


def bind_event_participants(
    packet: EventReviewPacket,
    review: EventConstructionReview,
    assertion: Assertion,
    ledger: ParticipantLedger,
    now: datetime,
) -> None:
    event_id = source_grounded_event_record_id(review.event_id)
    if (
        assertion.qualifiers.get("event_id") != event_id
        or assertion.subject_value != packet.subject_text
        or assertion.qualifiers.get("subject_ids") != [s.identity_id for s in review.subjects]
        or len(review.subjects) != len(packet.subject_members)
    ):
        raise EventConstructionReviewError(
            "The composed subject differs from the reviewed participants."
        )
    for member, ref in zip(packet.subject_members, review.subjects, strict=True):
        occurrence = ledger.get_identity_occurrence(ref.occurrence_id)
        evidence = ledger.get_evidence_target(ref.evidence_target_id)
        if (
            occurrence is None
            or occurrence.identity_id != ref.identity_id
            or occurrence.evidence_target_id != ref.evidence_target_id
            or evidence is None
            or evidence.text_view_id != packet.text_view_id
            or evidence.source_id != packet.source_id
            or not member.matches(
                evidence.start_char - packet.node_start_char,
                evidence.end_char - packet.node_start_char,
            )
        ):
            raise EventConstructionReviewError(
                "The reviewed occurrence no longer matches this subject."
            )
        validate_evidence_target_record(evidence, ledger)
    changes = [
        c
        for c in ledger.list_proposed_changes()
        if c.proposed_json.get("record_type") == "Event"
        and c.proposed_json.get("stable_label") == event_id
        and c.document_id == review.document_id
        and c.source_id == review.source_id
    ]
    if len(changes) != 1:
        raise EventConstructionReviewError("Expected exactly one matching Event proposal.")
    change = changes[0]
    original = (
        change.original_proposed_json
        if change.original_proposed_json is not None
        else change.proposed_json
    )
    payload = _with_participants(original, review)
    if change.review_status == ReviewStatus.REJECTED:
        raise EventConstructionReviewError("Cannot recompose a rejected Event.")
    if change.proposed_json == payload:
        return
    if change.review_status != ReviewStatus.PENDING or change.original_proposed_json is not None:
        raise EventConstructionReviewError(
            "Cannot overwrite a reviewed or conflicting Event proposal."
        )
    ledger.save_proposed_change(
        change.model_copy(
            update={
                "original_proposed_json": original,
                "proposed_json": payload,
                "updated_at": now,
            }
        )
    )
