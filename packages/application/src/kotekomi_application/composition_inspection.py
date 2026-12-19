"""Shared inspection of composed Assertions and held Events; no composition is rerun."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from kotekomi_domain import Actor, Organization, ProposedChange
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


class CompositionSourceDigestMismatchError(ValueError):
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


def enrich_composition_annotation(
    annotation: CompositionAnnotation,
    *,
    subject: Actor | Organization | None,
    proposals: tuple[ProposedChange, ...],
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
    handles = tuple(
        (proposal.id, proposal.review_status.value)
        for proposal in proposals
        if proposal.proposed_json.get("record_type") == "Assertion"
        and proposal.proposed_json.get("stable_label") == assertion.id
    )
    return replace(
        annotation,
        subject_name=None if subject is None else subject.name,
        proposal_handles=handles,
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
                raise ValueError("The recipient predicate must follow its subject.")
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
                raise ValueError("Composition inspection span lies outside the paragraph.")
            if profile.text[span.start : span.end] != span.text:
                raise ValueError("Composition inspection span differs from authoritative text.")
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
