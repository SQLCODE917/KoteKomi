"""Shared inspection of composed Assertions and held Events; no composition is rerun."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from kotekomi_domain import (
    Actor,
    Assertion,
    AssertionStatus,
    Organization,
    ProposedAssertion,
    ProposedChange,
    ReviewStatus,
)
from kotekomi_domain.models import JsonValue

from kotekomi_application.ingestion_inspection import (
    STAGE_ORDER,
    CompositionAnnotation,
    InspectionRecord,
    ParagraphAnnotationProfile,
    Span,
)
from kotekomi_application.multiword_predicates import reviewed_action_span

COMPOSITION_LAYER = "composition"
INSPECTION_LAYERS = (*STAGE_ORDER, COMPOSITION_LAYER)


class CompositionSourceMismatchError(ValueError):
    """Saved Composition evidence disagrees with its authoritative Source."""


class CompositionSourceDigestMismatchError(CompositionSourceMismatchError):
    """A saved Composition outcome belongs to different paragraph text."""


class CompositionEventMismatchError(ValueError):
    """A saved Composition outcome names an Event other than its file's Event."""


def verify_composition_event_id(expected: str, actual: str) -> None:
    if expected != actual:
        raise CompositionEventMismatchError("Composition outcome filename and Event ID disagree.")


def verify_composition_source_digest(expected: str, actual: str) -> None:
    if expected != actual:
        raise CompositionSourceDigestMismatchError(
            "Composition inspection source digest differs from the paragraph."
        )


@dataclass(frozen=True)
class EventCompositionBinding:
    """Expected Event and exact paragraph text for a saved outcome read."""

    event_id: str
    source_text_sha256: str

    def verify(self, *, event_id: str, source_text_sha256: str) -> None:
        verify_composition_event_id(self.event_id, event_id)
        verify_composition_source_digest(self.source_text_sha256, source_text_sha256)


@dataclass(frozen=True)
class CompositionInspection:
    """An outcome and the display values resolved against its exact source spans."""

    outcome: CompositionAnnotation
    spans: tuple[Span, ...]
    subject: str | None
    object_value: JsonValue
    recipient_span: Span | None

    @property
    def key(self) -> str:
        return f"composition:{self.outcome.event_id}"


def validate_composition_outcome_handle(path: str, sha256: str) -> None:
    """Validate the same relative file handle in inspection and copied summaries."""
    parsed = PurePosixPath(path)
    if (
        parsed.is_absolute()
        or ".." in parsed.parts
        or len(parsed.parts) != 2
        or parsed.suffix != ".json"
    ):
        raise ValueError("Composition outcome handle must be relative to the state root.")
    if len(sha256) != 64 or any(char not in "0123456789abcdef" for char in sha256):
        raise ValueError("Composition outcome handle requires a SHA-256 digest.")


def composition_assertion_proposal(assertion: Assertion, relation_label: str) -> ProposedAssertion:
    """Project the saved composition's claim and evidence into its proposal body."""
    return ProposedAssertion(
        id=assertion.id,
        assertion_type=assertion.assertion_type,
        epistemic_scope=assertion.epistemic_scope,
        subject_entity_id=assertion.subject_entity_id,
        subject_value=assertion.subject_value,
        relation_label=relation_label,
        object_entity_id=assertion.object_entity_id,
        object_value=assertion.object_value,
        source_authority=assertion.source_authority,
        attribution_basis=assertion.attribution_basis,
        attributed_to_id=assertion.attributed_to_id,
        qualifiers=assertion.qualifiers,
        source_ids=assertion.source_ids,
        evidence_target_ids=assertion.evidence_target_ids,
    )


@dataclass(frozen=True)
class CompositionProposalReview:
    id: str
    review_status: ReviewStatus


@dataclass(frozen=True)
class CompositionReviewEvidence:
    proposals: tuple[CompositionProposalReview, ...] = ()
    accepted_assertion_id: str | None = None


def composition_review_evidence(
    assertion: Assertion,
    *,
    source_id: str | None,
    document_id: str | None,
    proposals: tuple[ProposedChange, ...],
    get_assertion: Callable[[str], Assertion | None] | None = None,
) -> CompositionReviewEvidence:
    """Attach only review evidence for this precise claim and document."""
    if document_id is None or assertion.source_ids != (source_id,):
        return CompositionReviewEvidence()
    expected = composition_assertion_proposal(assertion, assertion.predicate).model_dump(
        mode="json"
    )
    matches = tuple(
        change
        for change in proposals
        if (change.source_id, change.document_id) == (source_id, document_id)
        and change.proposed_json.get("record_type") == "Assertion"
        and change.proposed_json.get("stable_label") == assertion.id
        and change.proposed_json.get("record") == expected
    )
    accepted_id = None
    if get_assertion is not None and matches:
        binding = assertion.model_dump(
            mode="json", include={"id", "source_ids", "evidence_target_ids"}
        )
        if any(
            change.review_status in (ReviewStatus.APPROVED, ReviewStatus.EDITED)
            and change.accepted_json is not None
            and all(change.accepted_json.get(field) == value for field, value in binding.items())
            for change in matches
        ):
            accepted = get_assertion(assertion.id)
            if (
                accepted is not None
                and accepted.id == assertion.id
                and accepted.status is not AssertionStatus.PROPOSED
                and accepted.source_ids == assertion.source_ids
                and accepted.evidence_target_ids == assertion.evidence_target_ids
            ):
                accepted_id = accepted.id
    return CompositionReviewEvidence(
        tuple(CompositionProposalReview(change.id, change.review_status) for change in matches),
        accepted_id,
    )


def enrich_composition_annotation(
    annotation: CompositionAnnotation,
    *,
    subject: Actor | Organization | None,
    proposals: tuple[ProposedChange, ...],
    document_id: str | None = None,
) -> CompositionAnnotation:
    """Attach accepted identity names and canonical proposal review handles."""
    assertion = annotation.assertion
    if assertion is None:
        return annotation
    if assertion.subject_entity_id is not None:
        if subject is None or subject.id != assertion.subject_entity_id:
            raise ValueError(
                "Composition inspection references a missing accepted subject identity."
            )
    elif subject is not None:
        raise ValueError("A value subject cannot name an accepted identity.")
    review = composition_review_evidence(
        assertion,
        source_id=assertion.source_ids[0] if len(assertion.source_ids) == 1 else None,
        document_id=document_id,
        proposals=proposals,
    )
    return replace(
        annotation,
        subject_name=None if subject is None else subject.name,
        proposal_handles=tuple(
            (proposal.id, proposal.review_status.value) for proposal in review.proposals
        ),
    )


def composition_inspections(
    profile: ParagraphAnnotationProfile,
) -> tuple[CompositionInspection, ...]:
    """Resolve and validate saved Composition evidence for the Viewer and copied summaries."""
    events = {event.event_id: event for event in profile.events}
    digest = hashlib.sha256(profile.text.encode()).hexdigest()
    inspections: list[CompositionInspection] = []
    for item in sorted(
        profile.composition, key=lambda item: (item.status != "composed", item.event_id)
    ):
        verify_composition_source_digest(digest, item.source_text_sha256)
        event = events.get(item.event_id)
        if event is None:
            raise ValueError("Composition inspection Event is missing from the paragraph.")
        predicate_span = None
        if item.assertion and "predicate_review_id" in item.assertion.qualifiers:
            phrase = item.assertion.qualifiers["predicate_phrase"]
            trigger = event.trigger_span
            action = (
                reviewed_action_span(profile.text, trigger.start, trigger.end, phrase)
                if isinstance(phrase, str)
                else None
            )
            if (
                action is None
                or profile.text[trigger.start : trigger.end] != trigger.text
                or item.object_span is not None
            ):
                raise ValueError(
                    "A complete predicate must include its trigger and have no object span."
                )
            predicate_span = Span(action.start, action.end, action.text)
        recipient_span = None
        if item.assertion and "recipient_id" in item.assertion.qualifiers:
            start = item.assertion.qualifiers["recipient_start"]
            name = item.assertion.qualifiers["recipient_text"]
            if type(start) is not int or not isinstance(name, str):
                raise ValueError("A recipient requires a source occurrence.")
            recipient_span = Span(start, start + len(name), name)
            if item.span is None or item.object_span is None:
                raise ValueError("A recipient needs the subject and object spans.")
            # The reviewed verb follows the subject even when the noun owns the Event.
            tail = profile.text[item.span.end :]
            action_start = len(profile.text) - len(tail.lstrip())
            verb = item.assertion.predicate
            action_end = action_start + len(verb)
            if (
                action_start == item.span.end
                or action_end >= min(start, item.object_span.start)
                or not profile.text[action_end : min(start, item.object_span.start)].isspace()
            ):
                raise CompositionSourceMismatchError(
                    "Composition recipient span does not match the source action."
                )
            predicate_span = Span(action_start, action_end, verb)
        spans = tuple(
            dict.fromkeys(
                span
                for span in (
                    predicate_span or event.trigger_span,
                    item.span,
                    item.object_span,
                    recipient_span,
                )
                if span is not None
            )
        )
        for span in spans:
            if not 0 <= span.start < span.end <= len(profile.text):
                raise CompositionSourceMismatchError(
                    "Composition inspection span lies outside the paragraph."
                )
            if profile.text[span.start : span.end] != span.text:
                raise CompositionSourceMismatchError(
                    "Composition inspection span differs from authoritative text."
                )
        subject = None
        object_value: JsonValue = None
        if item.status == "composed":
            assertion = item.assertion
            if (
                assertion is None
                or item.span is None
                or (item.object_span is None and predicate_span is None)
            ):
                raise ValueError(
                    "Composed inspection requires an Assertion and both argument spans."
                )
            subject = item.subject_name or item.span.text
            object_value = (
                assertion.object_value
                if assertion.object_entity_id is None
                else item.object_span.text
                if item.object_span
                else None
            )
        elif item.status == "held":
            if item.assertion is not None or not item.hold_reason:
                raise ValueError("Held inspection requires a reason and no Assertion.")
        else:
            raise ValueError("Unknown composition inspection status.")
        if item.outcome_path is not None or item.outcome_sha256 is not None:
            validate_composition_outcome_handle(item.outcome_path or "", item.outcome_sha256 or "")
        inspections.append(
            CompositionInspection(
                outcome=item,
                spans=spans,
                subject=subject,
                object_value=object_value,
                recipient_span=recipient_span,
            )
        )
    return tuple(inspections)


def composition_inspection_records(
    profile: ParagraphAnnotationProfile,
) -> tuple[InspectionRecord, ...]:
    """Serialize the validated Composition projection for inspection summaries."""
    records: list[InspectionRecord] = []
    for inspection in composition_inspections(profile):
        item = inspection.outcome
        data: dict[str, JsonValue] = {"event_id": item.event_id, "status": item.status}
        related_ids = [item.event_id]
        record_id = item.event_id
        assertion = item.assertion
        if assertion is not None:
            record_id = assertion.id
            data.update(
                {
                    "assertion_status": assertion.status.value,
                    "subject": inspection.subject,
                    "subject_entity_id": assertion.subject_entity_id,
                    "predicate": assertion.predicate,
                    "object": inspection.object_value,
                    "object_entity_id": assertion.object_entity_id,
                    "epistemic_scope": assertion.epistemic_scope.value,
                    "source_authority": assertion.source_authority.value,
                    "attribution_basis": assertion.attribution_basis.value,
                    "qualifiers": assertion.qualifiers,
                    "source_ids": list(assertion.source_ids),
                    "evidence_target_ids": list(assertion.evidence_target_ids),
                    "proposals": [
                        {"id": identity, "review_status": status}
                        for identity, status in item.proposal_handles
                    ],
                }
            )
            if inspection.recipient_span is not None:
                data["recipient"] = inspection.recipient_span.text
                data["recipient_id"] = assertion.qualifiers["recipient_id"]
                related_ids.extend(
                    (
                        str(assertion.qualifiers["recipient_id"]),
                        str(assertion.qualifiers["event_id"]),
                    )
                )
            related_ids.extend((*assertion.source_ids, *assertion.evidence_target_ids))
            related_ids.extend(identity for identity, _status in item.proposal_handles)
        else:
            data.update(
                {
                    "hold_reason": item.hold_reason,
                    "unavailable_reference": item.unavailable_reference,
                }
            )
        if item.outcome_path is not None:
            data.update({"outcome_path": item.outcome_path, "outcome_sha256": item.outcome_sha256})
        records.append(
            InspectionRecord(
                key=inspection.key,
                stage=COMPOSITION_LAYER,
                record_id=record_id,
                record_type="Assertion" if assertion is not None else "EventCompositionHold",
                spans=inspection.spans,
                data=data,
                related_ids=tuple(related_ids),
            )
        )
    return tuple(records)
