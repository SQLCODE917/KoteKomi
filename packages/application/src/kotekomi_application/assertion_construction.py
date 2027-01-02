"""Production ownership of source ranges and inspectable Assertion construction.

Production composition and experiment runners both consume these contracts. The
caller supplies the construction timestamp: a live workflow passes the current
inspection-clock time, and a historical runner passes its documented logical epoch.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Self

from kotekomi_domain import (
    Assertion,
    AssertionStatus,
    AssertionType,
    AttributionBasis,
    EpistemicScope,
    EventConstructionReview,
    SourceAuthority,
)
from kotekomi_domain.models import JsonValue
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.decontextualization_composition import (
    DecontextualizationAttributionKind,
    DecontextualizationStatus,
    DecontextualizedProposition,
)
from kotekomi_application.hybrid_event_semantics import source_grounded_event_record_id
from kotekomi_application.source_ranges import SourceRange

_EventId = Annotated[
    str, Field(pattern=r"^(?:(?:TGE|AHE)-[0-9]{3}|sge_[A-Za-z0-9][A-Za-z0-9_-]*)$")
]


class AssertionBlockReason(StrEnum):
    """Typed reason one inspectable Assertion cannot be constructed."""

    PROPOSITION_REQUIRED = "proposition_required"
    UNMAPPED_PREDICATE = "unmapped_predicate"
    UNRESOLVED_SUBJECT_IDENTITY = "unresolved_subject_identity"
    UNRESOLVED_REPORTER = "unresolved_reporter"
    MISSING_OBJECT = "missing_object"


class AssertionConstructionStatus(StrEnum):
    """Terminal state of one inspectable Assertion construction."""

    CONSTRUCTED = "constructed"
    BLOCKED = "blocked"


class AssertionConstructionOutcome(BaseModel):
    """One Event's constructed Assertion or one typed construction block."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    event_id: _EventId
    status: AssertionConstructionStatus
    assertion: Assertion | None = None
    block_reason: AssertionBlockReason | None = None

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if self.status is AssertionConstructionStatus.CONSTRUCTED:
            if self.assertion is None or self.block_reason is not None:
                raise ValueError("A constructed outcome requires one Assertion and no block.")
            if self.assertion.status is not AssertionStatus.PROPOSED:
                raise ValueError("The inspectable Assertion must stay proposed.")
        elif self.assertion is not None or self.block_reason is None:
            raise ValueError("A blocked outcome requires a block reason and no Assertion.")
        return self


@dataclass(frozen=True)
class AssertionConstructionInputs:
    """Resolved inputs one inspectable Assertion construction consumes."""

    predicate_by_label: Mapping[str, str]
    identity_by_entity: Mapping[str, str]
    assertion_type: AssertionType
    source_authority: SourceAuthority
    attribution_basis: AttributionBasis
    source_id: str
    evidence_target_id: str
    constructed_at: datetime
    reviewed_subject_ids: tuple[str, ...] = ()
    predicate_review: EventConstructionReview | None = None
    recipient_review: EventConstructionReview | None = None
    quoted_value_review: EventConstructionReview | None = None
    reporting_origin_review: EventConstructionReview | None = None


def construct_inspectable_assertion(
    proposition: DecontextualizedProposition,
    inputs: AssertionConstructionInputs,
    *,
    reviewed_manner: SourceRange | None = None,
) -> AssertionConstructionOutcome:
    """Build one proposed source-report Assertion or one typed block.

    The construction is deterministic and fail-closed. It requires a composed
    proposition, a reviewed predicate for its relation label, and an identity
    mapping for every entity reference the Assertion actually emits. An object
    entity with no reviewed identity mapping stays an object value.
    """
    if proposition.status is not DecontextualizationStatus.PROPOSITION:
        return AssertionConstructionOutcome(
            event_id=proposition.event_id,
            status=AssertionConstructionStatus.BLOCKED,
            block_reason=AssertionBlockReason.PROPOSITION_REQUIRED,
        )

    relation_label = proposition.relation_label
    if relation_label is None:
        return AssertionConstructionOutcome(
            event_id=proposition.event_id,
            status=AssertionConstructionStatus.BLOCKED,
            block_reason=AssertionBlockReason.PROPOSITION_REQUIRED,
        )
    predicate = inputs.predicate_by_label.get(relation_label)
    if predicate is None:
        return AssertionConstructionOutcome(
            event_id=proposition.event_id,
            status=AssertionConstructionStatus.BLOCKED,
            block_reason=AssertionBlockReason.UNMAPPED_PREDICATE,
        )

    subject = proposition.subject
    if subject is None:
        return AssertionConstructionOutcome(
            event_id=proposition.event_id,
            status=AssertionConstructionStatus.BLOCKED,
            block_reason=AssertionBlockReason.PROPOSITION_REQUIRED,
        )
    subject_entity_id: str | None
    subject_value: str | None
    if subject.entity_ref is not None:
        resolved_subject = inputs.identity_by_entity.get(subject.entity_ref)
        if resolved_subject is None:
            return AssertionConstructionOutcome(
                event_id=proposition.event_id,
                status=AssertionConstructionStatus.BLOCKED,
                block_reason=AssertionBlockReason.UNRESOLVED_SUBJECT_IDENTITY,
            )
        subject_entity_id = resolved_subject
        subject_value = None
    elif subject.subject_value is not None:
        subject_entity_id = None
        subject_value = subject.subject_value
    else:
        return AssertionConstructionOutcome(
            event_id=proposition.event_id,
            status=AssertionConstructionStatus.BLOCKED,
            block_reason=AssertionBlockReason.UNRESOLVED_SUBJECT_IDENTITY,
        )

    obj = proposition.object
    object_entity_id: str | None = None
    object_value: str | None = None
    review = inputs.predicate_review
    if review is not None:
        if (
            obj is not None
            or proposition.predicate_phrase is None
            or proposition.predicate_phrase.text != review.predicate_phrase
            or review.event_id != proposition.event_id
            or review.source_text_sha256 != proposition.source_text_sha256
            or review.predicate != predicate
            or review.source_id != inputs.source_id
            or review.statement_evidence_target_id != inputs.evidence_target_id
            or tuple(s.identity_id for s in review.subjects)
            != (subject.participant_refs or (subject_entity_id,))
        ):
            raise ValueError("The complete action must match its construction review.")
    elif obj is not None and obj.entity_ref is not None:
        object_entity_id = inputs.identity_by_entity.get(obj.entity_ref)
        if object_entity_id is None:
            object_value = obj.exact_fragment.text
    elif obj is not None and obj.object_value is not None:
        object_value = obj.object_value
    else:
        return AssertionConstructionOutcome(
            event_id=proposition.event_id,
            status=AssertionConstructionStatus.BLOCKED,
            block_reason=AssertionBlockReason.MISSING_OBJECT,
        )

    attributed_to_id: str | None = None
    attribution = proposition.attribution
    if attribution is None:
        return AssertionConstructionOutcome(
            event_id=proposition.event_id,
            status=AssertionConstructionStatus.BLOCKED,
            block_reason=AssertionBlockReason.PROPOSITION_REQUIRED,
        )
    qualifiers: dict[str, JsonValue] = {}
    quoted_review = inputs.quoted_value_review
    if quoted_review is not None:
        if (
            quoted_review.quoted_reporter is None
            or attribution.reporter_ref != quoted_review.quoted_reporter.identity_id
            or not subject_value
            or subject_value != quoted_review.quoted_subject_value
            or quoted_review.event_id != proposition.event_id
            or quoted_review.source_text_sha256 != proposition.source_text_sha256
            or quoted_review.statement_evidence_target_id != inputs.evidence_target_id
        ):
            return AssertionConstructionOutcome(
                event_id=proposition.event_id,
                status=AssertionConstructionStatus.BLOCKED,
                block_reason=AssertionBlockReason.UNRESOLVED_REPORTER,
            )
        attributed_to_id = quoted_review.quoted_reporter.identity_id
        qualifiers["quoted_value_review_id"] = quoted_review.id
    elif inputs.reporting_origin_review is not None:
        reporting_review = inputs.reporting_origin_review
        origin = reporting_review.reviewed_reporting_origin
        if (
            origin is None
            or attribution.kind is not DecontextualizationAttributionKind.TARGETED
            or attribution.reporter_ref != origin.record_id
            or attribution.exact_carrier is None
            or subject_value != reporting_review.literal_subject_value
            or reporting_review.event_id != proposition.event_id
            or reporting_review.source_text_sha256 != proposition.source_text_sha256
            or reporting_review.statement_evidence_target_id != inputs.evidence_target_id
            or inputs.assertion_type is not AssertionType.SOURCE_CLAIM
            or inputs.attribution_basis is not AttributionBasis.REPORTED_BY_SOURCE
            or inputs.source_authority is not SourceAuthority.SECONDARY
        ):
            return AssertionConstructionOutcome(
                event_id=proposition.event_id,
                status=AssertionConstructionStatus.BLOCKED,
                block_reason=AssertionBlockReason.UNRESOLVED_REPORTER,
            )
        attributed_to_id = origin.record_id
        qualifiers["reporting_origin"] = origin.exact_text
        qualifiers["reporting_carrier"] = attribution.exact_carrier.text
    elif attribution.kind is DecontextualizationAttributionKind.TARGETED:
        reporter = attribution.reporter_ref
        attributed_to_id = inputs.identity_by_entity.get(reporter) if reporter is not None else None
        if attributed_to_id is None:
            return AssertionConstructionOutcome(
                event_id=proposition.event_id,
                status=AssertionConstructionStatus.BLOCKED,
                block_reason=AssertionBlockReason.UNRESOLVED_REPORTER,
            )

    recipient_review = inputs.recipient_review
    if proposition.recipient or recipient_review:
        if (
            recipient_review is None
            or recipient_review.recipient is None
            or proposition.recipient is None
            or proposition.relation_range is None
            or recipient_review.event_id != proposition.event_id
            or recipient_review.source_text_sha256 != proposition.source_text_sha256
            or recipient_review.subject_identity_id != subject_entity_id
            or recipient_review.predicate != predicate
            or predicate != proposition.relation_range.text
            or recipient_review.source_id != inputs.source_id
            or recipient_review.statement_evidence_target_id != inputs.evidence_target_id
            or recipient_review.recipient.object_value != object_value
            or recipient_review.recipient.start != proposition.recipient.start
            or recipient_review.recipient.exact_text != proposition.recipient.text
        ):
            raise ValueError("The recipient differs from the construction review.")
        qualifiers.update(
            recipient_id=recipient_review.recipient.identity_id,
            recipient_review_id=recipient_review.id,
            recipient_text=proposition.recipient.text,
            recipient_start=proposition.recipient.start,
            event_id=source_grounded_event_record_id(proposition.event_id),
        )
    if subject.participant_refs:
        if subject.participant_refs != inputs.reviewed_subject_ids or any(
            inputs.identity_by_entity.get(item) != item for item in subject.participant_refs
        ):
            return AssertionConstructionOutcome(
                event_id=proposition.event_id,
                status=AssertionConstructionStatus.BLOCKED,
                block_reason=AssertionBlockReason.UNRESOLVED_SUBJECT_IDENTITY,
            )
        qualifiers["subject_ids"] = list(subject.participant_refs)
        qualifiers["event_id"] = source_grounded_event_record_id(proposition.event_id)
    if proposition.predicate_phrase is not None:
        qualifiers["predicate_phrase"] = proposition.predicate_phrase.text
    if review is not None:
        qualifiers["predicate_review_id"] = review.id
    if obj is not None and obj.action_verb is not None:
        qualifiers["action_complement"] = {"verb": obj.action_verb.text, "scope": "content_only"}
    if obj is not None and obj.partners is not None:
        qualifiers["partners"] = list(obj.partners)
    if proposition.polarity is not None:
        qualifiers["polarity"] = proposition.polarity.value
    if proposition.modality is not None:
        qualifiers["modality"] = proposition.modality.value
    if proposition.adjunct_qualifier is not None:
        qualifiers["time"] = proposition.adjunct_qualifier.exact_range.text
    if reviewed_manner is not None:
        qualifiers["manner"] = reviewed_manner.text

    assertion = Assertion(
        id=_deterministic_assertion_id(
            proposition,
            inputs.source_id,
            reporting_origin_id=attributed_to_id
            if inputs.reporting_origin_review is not None
            else None,
        ),
        assertion_type=inputs.assertion_type,
        epistemic_scope=(
            EpistemicScope.ATTRIBUTED_STATEMENT
            if inputs.reporting_origin_review is not None
            else EpistemicScope.SOURCE_REPORT
        ),
        subject_entity_id=subject_entity_id,
        subject_value=subject_value,
        predicate=predicate,
        object_entity_id=object_entity_id,
        object_value=object_value,
        status=AssertionStatus.PROPOSED,
        source_authority=inputs.source_authority,
        attribution_basis=inputs.attribution_basis,
        attributed_to_id=attributed_to_id,
        qualifiers=qualifiers,
        source_ids=(inputs.source_id,),
        evidence_target_ids=(inputs.evidence_target_id,),
        created_at=inputs.constructed_at,
        updated_at=inputs.constructed_at,
    )
    return AssertionConstructionOutcome(
        event_id=proposition.event_id,
        status=AssertionConstructionStatus.CONSTRUCTED,
        assertion=assertion,
    )


def _deterministic_assertion_id(
    proposition: DecontextualizedProposition,
    source_id: str,
    *,
    reporting_origin_id: str | None = None,
) -> str:
    payload = json.dumps(
        {
            "event_id": proposition.event_id,
            "source_text_sha256": proposition.source_text_sha256,
            "relation_label": proposition.relation_label,
            **(
                {"predicate_phrase": proposition.predicate_phrase.text}
                if proposition.predicate_phrase
                else {}
            ),
            "subject": proposition.subject.exact_fragment.text if proposition.subject else None,
            **(
                {"subject_ids": proposition.subject.participant_refs}
                if proposition.subject and proposition.subject.participant_refs
                else {}
            ),
            **(
                {"recipient": proposition.recipient.model_dump(), "event": proposition.event_id}
                if proposition.recipient
                else {}
            ),
            "object": proposition.object.exact_fragment.text if proposition.object else None,
            "polarity": proposition.polarity.value if proposition.polarity else None,
            "modality": proposition.modality.value if proposition.modality else None,
            **(
                {"time": proposition.adjunct_qualifier.exact_range.text}
                if proposition.adjunct_qualifier
                else {}
            ),
            **(
                {"partners": proposition.object.partners}
                if proposition.object is not None and proposition.object.partners is not None
                else {}
            ),
            **(
                {"action_verb": proposition.object.action_verb.text}
                if proposition.object is not None and proposition.object.action_verb is not None
                else {}
            ),
            "source_id": source_id,
            **(
                {"reporting_origin_id": reporting_origin_id}
                if reporting_origin_id is not None
                else {}
            ),
        },
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "ast_" + hashlib.sha256(payload.encode()).hexdigest()[:32]
