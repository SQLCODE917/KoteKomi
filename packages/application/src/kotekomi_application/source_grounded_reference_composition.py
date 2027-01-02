"""Source-grounded Event composition from a live reference resolution (R20).

The composition use case consumes a ``ReferenceResolution`` that carries both
accepted references and typed diagnostics. It runs the selection, the composer,
and the inspectable Assertion constructor, then returns one persisted-shape
``EventCompositionRecord``. A diagnostic that explains an unavailable reference
becomes the Event-specific hold reason instead of a generic composer hold.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Protocol, Self

from kotekomi_domain import Assertion
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.assertion_construction import (
    AssertionConstructionInputs,
    AssertionConstructionStatus,
    construct_inspectable_assertion,
)
from kotekomi_application.decontextualization_composition import (
    DecontextualizationHoldReason,
    DecontextualizationStatus,
    DecontextualizedProposition,
    DecontextualizedRole,
    ObjectContentCompletion,
    ReviewedQuotedSubject,
    ReviewedReportingOrigin,
    build_decontextualized_proposition,
)
from kotekomi_application.event_construction_review import NativeLiteralReviewOption
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.event_entity_reference_provider import EventEntityReferences
from kotekomi_application.ingestion_inspection import CompositionAnnotation, Span
from kotekomi_application.parser_constituent_candidate_generation import (
    ConstituentCandidateInventory,
    with_verified_native_literal_roles,
)
from kotekomi_application.source_grounded_selection import (
    SourceGroundedSelectionStatus,
    select_source_grounded_constituents,
)
from kotekomi_application.source_ranges import SourceRange

#: Accepts the experiment residual IDs and the live SourceGroundedEvent IDs.
_EventId = Annotated[
    str, Field(pattern=r"^(?:(?:TGE|AHE)-[0-9]{3}|sge_[A-Za-z0-9][A-Za-z0-9_-]*)$")
]
_SHA256 = r"^[a-f0-9]{64}$"


class ReferenceDiagnosticReason(StrEnum):
    """Typed reason one accepted mention leaves no reference for an Event."""

    AMBIGUOUS_MENTION = "ambiguous_mention"
    MENTION_NOT_FOUND = "mention_not_found"
    AWAITING_ACCEPTANCE = "awaiting_acceptance"
    CROSS_VIEW_UNSUPPORTED = "cross_view_unsupported"


class ReferenceDiagnostic(BaseModel):
    """One explicit explanation for an unavailable Event reference."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    occurrence_id: Annotated[str, Field(min_length=1)]
    identity_id: Annotated[str, Field(min_length=1)]
    reason: ReferenceDiagnosticReason
    detail: Annotated[str, Field(min_length=1)]


class ReferenceResolution(BaseModel):
    """One Event's accepted references plus every unresolved-mention diagnostic."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    references: EventEntityReferences
    diagnostics: tuple[ReferenceDiagnostic, ...]


class EventCompositionStatus(StrEnum):
    """Terminal state of one ingested Event composition."""

    HELD = "held"
    COMPOSED = "composed"


class EventCompositionRecord(BaseModel):
    """One Event's persisted composition outcome and its supporting spans."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    event_id: _EventId
    source_text_sha256: Annotated[str, Field(pattern=_SHA256)]
    status: EventCompositionStatus
    relation_label: Annotated[str, Field(min_length=1)] | None = None
    subject_text: Annotated[str, Field(min_length=1)] | None = None
    object_text: Annotated[str, Field(min_length=1)] | None = None
    assertion: Assertion | None = None
    supporting_subject_span: SourceRange | None = None
    supporting_object_span: SourceRange | None = None
    supporting_relation_span: SourceRange | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    hold_reason: Annotated[str, Field(min_length=1)] | None = None
    unavailable_reference: Annotated[str, Field(min_length=1)] | None = None

    @classmethod
    def held(
        cls,
        event_id: str,
        source_text_sha256: str,
        hold_reason: str,
        *,
        unavailable_reference: str | None = None,
    ) -> Self:
        """Build the durable outcome for an Event that could not compose."""
        return cls(
            event_id=event_id,
            source_text_sha256=source_text_sha256,
            status=EventCompositionStatus.HELD,
            hold_reason=hold_reason,
            unavailable_reference=unavailable_reference,
        )

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if self.status is EventCompositionStatus.COMPOSED:
            if self.assertion is None or self.hold_reason is not None:
                raise ValueError("A composed record requires an Assertion and no hold.")
        elif self.hold_reason is None or self.assertion is not None:
            raise ValueError("A held record requires a hold reason and no Assertion.")
        return self


def compose_event_from_resolution(
    *,
    event_id: str,
    source_text: str,
    source_text_sha256: str,
    inventory: ConstituentCandidateInventory,
    trigger_head_start: int,
    trigger_head_end: int,
    tokens: tuple[EventEntityLinguisticToken, ...],
    resolution: ReferenceResolution,
    assertion_inputs: AssertionConstructionInputs,
    object_completion: ObjectContentCompletion | None = None,
    reviewed_quotation: ReviewedQuotedSubject | None = None,
    reviewed_reporting_origin: ReviewedReportingOrigin | None = None,
    reviewed_native_literal: NativeLiteralReviewOption | None = None,
    capture_source_relation: bool = False,
) -> EventCompositionRecord:
    """Compose one ingested Event, turning reference diagnostics into holds."""
    quoted_review = assertion_inputs.quoted_value_review
    if (reviewed_quotation is None and quoted_review is not None) or (
        reviewed_quotation is not None
        and (
            quoted_review is None
            or reviewed_quotation.subject_authorization.exclusion_id != quoted_review.id
            or reviewed_quotation.reporter != quoted_review.quoted_reporter
        )
    ):
        return EventCompositionRecord.held(event_id, source_text_sha256, "attribution_ambiguous")
    offered_origin = (
        reviewed_native_literal.reporting_origin_identity
        if reviewed_native_literal is not None
        else None
    )
    if (
        (offered_origin is None) != (reviewed_reporting_origin is None)
        or (offered_origin is None) != (assertion_inputs.reporting_origin_review is None)
        or (
            offered_origin is not None
            and (
                reviewed_reporting_origin is None
                or reviewed_reporting_origin.identity_id != offered_origin.record_id
            )
        )
    ):
        return EventCompositionRecord.held(event_id, source_text_sha256, "attribution_ambiguous")
    if reviewed_native_literal is not None:
        native_inventory = with_verified_native_literal_roles(
            inventory,
            source_text,
            tokens,
            reviewed_native_literal.predicate,
            reviewed_native_literal.subject,
            reviewed_native_literal.object,
            time=reviewed_native_literal.time,
        )
        if native_inventory is None:
            return EventCompositionRecord.held(event_id, source_text_sha256, "selection_gap")
        inventory = native_inventory
    selection = select_source_grounded_constituents(
        review_recipient=assertion_inputs.recipient_review is not None,
        event_id=event_id,
        source_text=source_text,
        inventory=inventory,
        trigger_head_start=trigger_head_start,
        trigger_head_end=trigger_head_end,
        tokens=tokens,
    )
    if selection.status is SourceGroundedSelectionStatus.BOUNDARY_GAP or selection.answer is None:
        return EventCompositionRecord.held(event_id, source_text_sha256, "selection_gap")

    proposition = build_decontextualized_proposition(
        event_id=event_id,
        source_text=source_text,
        source_text_sha256=source_text_sha256,
        inventory=inventory,
        answer=selection.answer,
        trigger_head_start=trigger_head_start,
        trigger_head_end=trigger_head_end,
        tokens=tokens,
        entities=resolution.references.entities,
        subject_value_authorizations=resolution.references.subject_value_authorizations,
        reviewed_quotation=reviewed_quotation,
        reviewed_reporting_origin=reviewed_reporting_origin,
        object_completion=object_completion,
        reviewed_subject_ids=assertion_inputs.reviewed_subject_ids,
        reviewed_recipient_id=assertion_inputs.recipient_review.recipient.identity_id
        if assertion_inputs.recipient_review and assertion_inputs.recipient_review.recipient
        else None,
        reviewed_predicate_phrase=assertion_inputs.predicate_review.predicate_phrase
        if assertion_inputs.predicate_review
        else None,
    )

    if proposition.status is DecontextualizationStatus.PROPOSITION:
        if reviewed_native_literal is not None:
            _require_reviewed_native_literal(proposition, reviewed_native_literal, source_text)
        construction = construct_inspectable_assertion(
            proposition,
            assertion_inputs,
            reviewed_manner=reviewed_native_literal.manner
            if reviewed_native_literal is not None
            else None,
        )
        if construction.status is AssertionConstructionStatus.CONSTRUCTED:
            return EventCompositionRecord(
                event_id=event_id,
                source_text_sha256=source_text_sha256,
                status=EventCompositionStatus.COMPOSED,
                relation_label=proposition.relation_label,
                subject_text=_role_text(proposition.subject),
                object_text=_role_text(proposition.object),
                assertion=construction.assertion,
                supporting_subject_span=(
                    proposition.subject.exact_fragment if proposition.subject else None
                ),
                supporting_object_span=(
                    proposition.object.exact_fragment if proposition.object else None
                ),
                supporting_relation_span=(
                    proposition.predicate_phrase or proposition.relation_range
                    if capture_source_relation
                    else None
                ),
            )
        reason = construction.block_reason.value if construction.block_reason else "assertion"
        return EventCompositionRecord.held(event_id, source_text_sha256, reason)

    reason = (
        proposition.hold_reason.value if proposition.hold_reason is not None else "composition_held"
    )
    unavailable: str | None = None
    if (
        proposition.hold_reason is DecontextualizationHoldReason.SUBJECT_UNAVAILABLE
        and resolution.diagnostics
    ):
        diagnostic = resolution.diagnostics[0]
        reason = diagnostic.reason.value
        unavailable = diagnostic.identity_id
    return EventCompositionRecord.held(
        event_id, source_text_sha256, reason, unavailable_reference=unavailable
    )


def _require_reviewed_native_literal(
    proposition: DecontextualizedProposition, option: NativeLiteralReviewOption, source_text: str
) -> None:
    """Verify that composition retained the already selected complete native statement."""
    obj = proposition.object
    if (
        proposition.subject is None
        or proposition.subject.exact_fragment != option.subject
        or (
            option.subject_name is None
            and (
                proposition.subject.subject_value != option.subject.text
                or proposition.subject.entity_ref is not None
            )
        )
        or proposition.relation_range != option.predicate
        or proposition.recipient is not None
        or proposition.predicate_phrase is not None
        or obj is None
        or obj.exact_fragment != option.object
        or obj.object_value != option.object.text
        or obj.entity_ref is not None
        or (proposition.adjunct_qualifier.exact_range if proposition.adjunct_qualifier else None)
        != option.time
        or any(
            source_text[r.start : r.end] != r.text
            for r in (
                option.subject,
                option.predicate_expression,
                option.object,
                option.statement,
                *((option.manner,) if option.manner is not None else ()),
            )
        )
    ):
        raise ValueError("Complete native literal differs from the exact reviewed statement scope.")


def _role_text(role: DecontextualizedRole | None) -> str | None:
    return None if role is None else role.exact_fragment.text


class EventCompositionStore(Protocol):
    """Persistence operations ingestion, recomposition, and inspection require."""

    def save(self, record: EventCompositionRecord) -> None: ...

    def load(self, event_id: str) -> EventCompositionRecord: ...

    def annotations(self, event_ids: tuple[str, ...]) -> tuple[CompositionAnnotation, ...]: ...


def composition_annotation(record: EventCompositionRecord) -> CompositionAnnotation:
    """Map one persisted composition record to the replay-view annotation."""
    source_span = record.supporting_subject_span
    span = None
    if source_span is not None:
        span = Span(start=source_span.start, end=source_span.end, text=source_span.text)
    return CompositionAnnotation(
        event_id=record.event_id,
        status=record.status.value,
        source_text_sha256=record.source_text_sha256,
        span=span,
        object_span=(
            None
            if record.supporting_object_span is None
            else Span(
                record.supporting_object_span.start,
                record.supporting_object_span.end,
                record.supporting_object_span.text,
            )
        ),
        assertion=record.assertion,
        hold_reason=record.hold_reason,
        unavailable_reference=record.unavailable_reference,
    )
