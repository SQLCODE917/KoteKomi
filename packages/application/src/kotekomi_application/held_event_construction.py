"""Typed exact manual Event construction and operator choices."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Annotated, Literal

from kotekomi_domain import (
    Actor,
    AssertionType,
    AttributionBasis,
    EventConstructionReview,
    EvidenceTarget,
    EvidenceValidationAttempt,
    IdentityOccurrence,
    IdentityOccurrenceKind,
    Organization,
    ProposedChange,
    ProvenanceActivity,
    SourceAuthority,
)
from kotekomi_domain.models import ReviewedSourceIdentity
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from kotekomi_application.decontextualization_composition import ObjectContentCompletion
from kotekomi_application.event_construction_review import (
    ControllerReferenceEvidence,
    EventConstructionDecisionInput,
    EventReviewPacket,
    NativeLiteralReviewOption,
    ReportingOriginEvidence,
)
from kotekomi_application.proposed_change_review import PreparedProposedChangeAcceptance
from kotekomi_application.source_grounded_reference_composition import EventCompositionRecord
from kotekomi_application.source_ranges import SourceRange


@dataclass(frozen=True)
class HeldSourceIdentityOperation:
    __pydantic_config__ = ConfigDict(extra="forbid", strict=True)

    identity: ReviewedSourceIdentity
    accepted_record: Actor | Organization
    approval_provenance: ProvenanceActivity
    prepared_acceptance: Annotated[
        PreparedProposedChangeAcceptance | None, Field(exclude_if=lambda value: value is None)
    ] = None


@dataclass(frozen=True)
class HeldEventConstruction:
    """Materialized exact manual construction, not a durable decision."""

    __pydantic_config__ = ConfigDict(extra="forbid", strict=True)

    packet_sha256: str
    decision: EventConstructionDecisionInput
    review: EventConstructionReview
    identity_proposal: ProposedChange | None
    identity: Actor | Organization | None
    occurrence: IdentityOccurrence | None
    identity_evidence: EvidenceTarget | None
    occurrence_provenance: ProvenanceActivity | None
    construction_provenance: ProvenanceActivity
    statement_evidence: EvidenceTarget
    statement_validation: EvidenceValidationAttempt
    composition: EventCompositionRecord
    assertion_proposal: ProposedChange
    prepared_assertion: PreparedProposedChangeAcceptance
    pending_subject_acceptance: Annotated[
        PreparedProposedChangeAcceptance | None, Field(exclude_if=lambda value: value is None)
    ] = None
    native_participant_operations: Annotated[
        tuple[HeldSourceIdentityOperation, ...], Field(exclude_if=lambda value: not value)
    ] = ()
    reporting_origin_operation: Annotated[
        HeldSourceIdentityOperation | None, Field(exclude_if=lambda value: value is None)
    ] = None

    @property
    def revision_sha256(self) -> str:
        return hashlib.sha256(TypeAdapter(HeldEventConstruction).dump_json(self)).hexdigest()


def held_event_packet_sha256(packet: EventReviewPacket) -> str:
    return hashlib.sha256(TypeAdapter(EventReviewPacket).dump_json(packet)).hexdigest()


class HeldEventChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    packet_sha256: str
    decision: EventConstructionDecisionInput
    pending_subject_proposal_id: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class HeldSubjectChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    start: int
    end: int
    exact_text: str
    identity_name: str | None


class HeldAcceptedIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    id: str
    name: str
    identity_kind: IdentityOccurrenceKind


class HeldPendingSubjectIdentity(ReviewedSourceIdentity):
    """An exact named identity anchor, optionally selected through a reviewed reference."""

    subject_reference_choice_id: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class HeldNativeLiteralParticipantChoice(BaseModel):
    """Stable source identity role and the current explicit review operation."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    identity: ReviewedSourceIdentity
    disposition: Literal["pending", "accepted", "held"]


class HeldSubjectReferenceChoice(BaseModel):
    """An exact antecedent option, never an accepted identity choice."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    choice_id: str
    controller: SourceRange
    evidence: ControllerReferenceEvidence


class HeldObjectTitleChoice(BaseModel):
    """Exact existing offered title, not an inferred object attachment."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    choice_id: str
    evidence: ObjectContentCompletion


class HeldNativeLiteralChoice(BaseModel):
    """Explicit full source statement; optional Event remains pending."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    choice_id: str
    option: NativeLiteralReviewOption
    participants: tuple[HeldNativeLiteralParticipantChoice, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    reporting_origin_disposition: Literal["pending", "accepted", "held"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class HeldEventChoices(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    event_id: str
    packet_sha256: str
    hold_reason: str | None
    supported: bool
    subject_choices: tuple[HeldSubjectChoice, ...]
    accepted_identities: tuple[HeldAcceptedIdentity, ...]
    pending_subject_identities: tuple[HeldPendingSubjectIdentity, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    identity_kinds: tuple[IdentityOccurrenceKind, ...] = tuple(IdentityOccurrenceKind)
    source_authorities: tuple[SourceAuthority, ...] = tuple(SourceAuthority)
    assertion_type: AssertionType = AssertionType.REPORTED_OBSERVATION
    attribution_basis: AttributionBasis = AttributionBasis.DIRECT_DOCUMENT
    source_subject: str | None
    source_relation: str
    source_object: str | None
    source_time: str | None
    subject_reference_choice: HeldSubjectReferenceChoice | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    object_title_choice: HeldObjectTitleChoice | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    native_literal_choice: HeldNativeLiteralChoice | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    reporting_origin_evidence: ReportingOriginEvidence | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    reviewed_reporting_origin: ReviewedSourceIdentity | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


def held_event_scope_blocker(packet: EventReviewPacket) -> str | None:
    if packet.scope_prerequisite is not None or (
        packet.reporting_carrier is not None
        and (
            packet.native_literal_option is None
            or packet.native_literal_option.reporting_origin_identity is None
        )
    ):
        return "Independent source scope or reporting attribution is unresolved."
    if (
        packet.existing_review_id is not None
        or packet.continued_quote is not None
        or packet.recipient_candidate is not None
        or packet.subject_members
        or packet.unsupported_coordination
        or packet.source_subject_option is not None
    ):
        return "This Event requires a different manual construction path."
    if packet.subject_text is None or packet.object_text is None:
        return "Exact source subject or object is unavailable."
    if (
        packet.native_literal_option is not None
        and packet.native_literal_option.subject_name is None
    ):
        return None
    if not any(candidate.subject_role for candidate in packet.candidates):
        return "No exact subject identity choice is available."
    return None
