"""HP-10 source-bound standing-fact proposal planning."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Literal, Protocol, Self, cast

from kotekomi_domain import (
    Actor,
    AssertionType,
    AttributionBasis,
    DocumentRepresentationBundle,
    EpistemicScope,
    EvidenceNecessity,
    EvidencePolarity,
    EvidenceTarget,
    EvidenceValidationAttempt,
    EvidenceValidationAttemptStatus,
    ExtractionTask,
    ModelRun,
    ModelRunStatus,
    Organization,
    ProposedAssertion,
    ProposedChange,
    SourceAuthority,
    StandingFactQualificationOutcome,
    canonical_evidence_target_digest,
)
from kotekomi_domain.models import JsonValue
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_core import PydanticCustomError

from kotekomi_application.context_planning import (
    HYBRID_MENTION_EVIDENCE_SELECTION_V1,
    PARAGRAPH_SEGMENT_V3,
    ContextManifest,
    ContextManifestInput,
    ContextManifestStatus,
    ContextModelProfile,
    ContextTokenizer,
    RetrievalSelectionAnalysisUnitInput,
    SourceCopyView,
    SourceSegment,
    build_context_manifest,
    create_analysis_unit_from_retrieval_selection,
    derive_source_copy_view,
    load_context_manifest,
    paragraph_source_segments,
    source_copy_view,
    verify_context_manifest,
)
from kotekomi_application.event_entity_connections import (
    EventEntityLinguisticEvidence,
    event_entity_linguistic_evidence_from_trace,
)
from kotekomi_application.evidence_targets import (
    EvidenceTargetLedger,
    validate_evidence_target_record,
    verify_evidence_target,
)
from kotekomi_application.extraction_stage_trace import (
    ExtractionStageStatus,
    ExtractionStageTrace,
    build_extraction_stage_trace,
    validate_extraction_stage_trace_chain,
)
from kotekomi_application.hybrid_document_references import (
    HybridReferencePreview,
    QualifiedNamedRoleWitness,
    ReferenceStatus,
)
from kotekomi_application.hybrid_event_trigger_preview import source_occurrences
from kotekomi_application.hybrid_event_triggers import event_trigger_paragraph_ranges
from kotekomi_application.hybrid_mention_boundary_adjudication import (
    effective_mention_candidate_ids,
)
from kotekomi_application.hybrid_mention_interpretation import (
    ContextualKind,
    DiscourseRole,
    HybridExtractionPreview,
    MentionCandidate,
    MentionInterpretation,
    Referentiality,
    hybrid_source_segment_id,
)
from kotekomi_application.hybrid_proposed_changes import (
    AuthoredQuoteSubjectDependency,
    HybridProposalArchive,
    HybridProposalLedger,
    HybridProposalPlan,
    PlannedProposedChange,
    ReplayedHybridProposalPlan,
    canonical_hybrid_proposal_plan_bytes,
    replay_hybrid_proposal_plan,
    validate_planned_proposed_changes,
)
from kotekomi_application.hybrid_standing_fact_model_output import (
    STANDING_FACT_LITERAL_SELECTOR_PATTERN,
    STANDING_FACT_SCHEMA_ID,
    StandingFactObjectKind,
    StandingFactProposal,
    StandingFactProposalBatch,
    parse_standing_fact_output,
    standing_fact_schema_bytes,
)
from kotekomi_application.hybrid_standing_fact_qualification_model_output import (
    StandingFactQualificationOutput,
    parse_standing_fact_qualification_output,
    standing_fact_qualification_schema_bytes,
)
from kotekomi_application.ports import ArchivePutOutcome
from kotekomi_application.predicate_argument_receipt import PredicateArgumentCandidate
from kotekomi_application.semantic_proposition import (
    CompleteProposition,
    NaturalLanguageInferenceInput,
    NaturalLanguageInferencePort,
    NliObservation,
    PropositionDecision,
    PropositionDisposition,
    PropositionKind,
    build_complete_proposition,
    build_nli_observation,
    build_proposition_decision,
)
from kotekomi_application.source_grounded_events import source_grounded_event_id
from kotekomi_application.source_occurrences import SourceOccurrence
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.source_role_assignment import (
    RoleAssignmentEvidence,
    source_role_assignment_candidate,
)
from kotekomi_application.staged_model_extraction import (
    BoundedExtractionInput,
    ExecutionSetting,
    ModelExecutionSpec,
    ModelRunIdFactory,
    ModelTaskRuntime,
    PinnedTaskSchema,
    StagedExtractionLedger,
    TaskSchemaRegistry,
    build_bounded_extraction_task,
    model_execution_spec_from_payload,
    render_bounded_extraction_input,
    run_bounded_extraction,
)
from kotekomi_application.standing_fact_appositive import (
    appositive_relation_range,
    organization_class_range,
)
from kotekomi_application.standing_fact_implicit_evidence import (
    IMPLICIT_PRODUCT_EVIDENCE_STAGE,
    ImplicitProductEvidence,
    implicit_product_geometry,
)
from kotekomi_application.trigger_dependencies import selects_subject_possessor, trigger_head_token

STANDING_FACT_PROPOSAL_CONTEXT_VERSION = "hybrid_standing_fact_proposal_context_v5"
NATIVE_LITERAL_STANDING_FACT_POLICY_ID = "hybrid_standing_fact_v9"
DETERMINER_ROLE_STANDING_FACT_POLICY_ID = "hybrid_standing_fact_v10"
NATIVE_LITERAL_STANDING_FACT_POLICIES = frozenset(
    (NATIVE_LITERAL_STANDING_FACT_POLICY_ID, DETERMINER_ROLE_STANDING_FACT_POLICY_ID)
)
HYBRID_STANDING_FACT_POLICY_ID = DETERMINER_ROLE_STANDING_FACT_POLICY_ID
HYBRID_STANDING_FACT_SCHEMA_ID = STANDING_FACT_SCHEMA_ID
HYBRID_STANDING_FACT_PROMPT_ID = "hybrid_standing_fact_task_v3"
_DOUBLE_QUOTATION = re.compile(r'“[^“”]*”|"[^"]*"')
HYBRID_STANDING_FACT_QUALIFICATION_SCHEMA_ID = "standing_fact_qualification_text_v1"
HYBRID_STANDING_FACT_QUALIFICATION_PROMPT_ID = "hybrid_standing_fact_qualification_v1"
_QUALIFICATION_TASK = "hybrid_standing_fact_qualification"
_BOUND_STANDING_FACT_PLAN_VERSION = "standing_fact_plan_v7"
HYBRID_STANDING_FACT_EVIDENCE_VALIDATOR = "hybrid_standing_fact_evidence_v1"
HYBRID_STANDING_FACT_ACTIVITY_TYPE = "hybrid_standing_fact_batch_planned"
HYBRID_STANDING_FACT_NLI_ENTAILMENT_THRESHOLD = 0.5
_SHA256 = r"^[a-f0-9]{64}$"


class StandingFactDisposition(StrEnum):
    PROPOSED = "proposed"
    HELD = "held"


class StandingFactHoldReason(StrEnum):
    AUTHORED_QUOTE_ATTRIBUTION_REQUIRED = "authored_quote_attribution_required"
    COMPLETE_PROPOSITION_HELD = "complete_proposition_held"
    EVENT_ROUTE_REQUIRED = "event_route_required"
    INCOMPLETE_OR_WRONG_ARGUMENTS = "incomplete_or_wrong_arguments"
    UNKNOWN_SUBJECT = "unknown_subject"
    UNKNOWN_ENTITY_OBJECT = "unknown_entity_object"
    SELF_RELATION = "self_relation"
    LITERAL_NOT_IN_SOURCE = "literal_not_in_source"
    PARTIAL_QUOTATION_BOUNDARY = "partial_quotation_boundary"
    PROPOSITION_NOT_SOURCE_ORDERED = "proposition_not_source_ordered"
    QUALIFICATION_AMBIGUOUS = "qualification_ambiguous"
    QUALIFICATION_MISSING = "qualification_missing"
    RELATION_OVERLAPS_MENTION = "relation_overlaps_mention"
    SEMANTICALLY_UNSUPPORTED = "semantically_unsupported"
    SOURCE_SPAN_MISMATCH = "source_span_mismatch"
    SUBJECT_IS_POSSESSIVE_MODIFIER = "subject_is_possessive_modifier"


class StandingFactPlanStatus(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"


class StandingFactObjectMapping(StrEnum):
    """How KoteKomi mapped a fallible literal selector to authoritative characters."""

    EXACT_SELECTOR = "exact_selector"
    COMPLETED_POST_RELATION = "completed_post_relation"


class ImplicitOrganizationClassification(BaseModel):
    """A typed relation proved by an exact HP4 apposition, without predicate characters."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["classification"] = "classification"
    source_text_sha256: Annotated[str, Field(pattern=_SHA256)]
    linguistic_trace_id: Annotated[str, Field(pattern=r"^xst_[a-f0-9]{24}$")]


class NativeLiteralRoleBinding(BaseModel):
    """An exact native frame and resolved source-only subject, prior to qualification."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    reference_candidate_id: str
    source_text_sha256: Annotated[str, Field(pattern=_SHA256)]
    linguistic_trace_id: Annotated[str, Field(pattern=r"^xst_[a-f0-9]{24}$")]
    predicate_argument_trace_id: Annotated[str, Field(pattern=r"^xst_[a-f0-9]{24}$")]


class StandingFactDraft(BaseModel):
    """One parsed model proposal with deterministic source mapping."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=r"^sfd_[a-f0-9]{24}$")]
    source_segment_id: Annotated[str, Field(min_length=1)]
    subject_label: Annotated[
        str,
        Field(pattern=r"^(?:c[1-9][0-9]*|o[1-9][0-9]*(?:-o[1-9][0-9]*)?)$"),
    ]
    subject_candidate_id: str | None = None
    subject_text: Annotated[str, Field(min_length=1)] | None = None
    subject_start: Annotated[int, Field(ge=0)] | None = None
    subject_end: Annotated[int, Field(gt=0)] | None = None
    relation_label: Annotated[str, Field(min_length=1, max_length=160)]
    relation_start: Annotated[int, Field(ge=0)] | None
    relation_end: Annotated[int, Field(gt=0)] | None
    implicit_classification: ImplicitOrganizationClassification | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    role_assignment: RoleAssignmentEvidence | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    native_literal_role_binding: NativeLiteralRoleBinding | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    rebound_relation_selector: (
        Annotated[str, Field(pattern=r"^o[1-9][0-9]*-o[1-9][0-9]*$")] | None
    ) = Field(default=None, exclude_if=lambda v: v is None)
    object_kind: StandingFactObjectKind
    object_selector: Annotated[str, Field(min_length=1)]
    object_mapping: StandingFactObjectMapping
    object_text: Annotated[str, Field(min_length=1)]
    object_start: Annotated[int, Field(ge=0)] | None = None
    object_end: Annotated[int, Field(gt=0)] | None = None
    object_candidate_id: str | None = None
    extraction_task_id: Annotated[str, Field(min_length=1)] | None
    model_run_id: Annotated[str, Field(min_length=1)] | None

    @property
    def implicit_source_fact(
        self,
    ) -> ImplicitOrganizationClassification | RoleAssignmentEvidence | None:
        return self.implicit_classification or self.role_assignment

    @property
    def source_derived(self) -> bool:
        return self.implicit_source_fact is not None or self.native_literal_role_binding is not None

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        proof = self.implicit_source_fact
        binding = self.native_literal_role_binding
        if binding is not None and (
            proof is not None
            or self.extraction_task_id is not None
            or self.model_run_id is not None
            or not self.subject_label.startswith("o")
            or self.object_kind is not StandingFactObjectKind.LITERAL
            or self.rebound_relation_selector is not None
        ):
            raise ValueError("Native literal binding requires exact source-only literal roles.")
        if self.implicit_classification is not None and self.role_assignment is not None:
            raise ValueError("Standing Fact can have only one implicit source relation.")
        if proof is None:
            if (
                self.relation_start is None
                or self.relation_end is None
                or self.relation_end - self.relation_start != len(self.relation_label)
                or (
                    binding is None
                    and (self.extraction_task_id is None or self.model_run_id is None)
                )
            ):
                raise ValueError("StandingFactDraft requires its exact relation and execution.")
        elif (
            any(
                value is not None
                for value in (
                    self.relation_start,
                    self.relation_end,
                    self.extraction_task_id,
                    self.model_run_id,
                    self.rebound_relation_selector,
                )
            )
            or self.relation_label != proof.kind
            or self.subject_candidate_id is None
            or (
                isinstance(proof, ImplicitOrganizationClassification)
                and self.object_kind is not StandingFactObjectKind.LITERAL
            )
        ):
            raise ValueError("Implicit source fact requires exact roles and source-only lineage.")
        if self.role_assignment is not None:
            target = self.role_assignment.target
            if (
                (self.object_start, self.object_end, self.object_text)
                != (target.start, target.end, target.text)
                or (self.object_kind is StandingFactObjectKind.ENTITY)
                != (self.role_assignment.organization is not None)
                or (self.object_candidate_id is not None)
                != (self.role_assignment.organization is not None)
            ):
                raise ValueError("Role assignment object must match its exact role evidence.")
        subject_values = (self.subject_text, self.subject_start, self.subject_end)
        if self.subject_label.startswith("o"):
            if self.subject_candidate_id is not None or any(
                value is None for value in subject_values
            ):
                raise ValueError("A literal Standing Fact subject requires its exact source span.")
        elif self.subject_candidate_id is None:
            if any(value is not None for value in subject_values):
                raise ValueError("An unresolved Standing Fact subject cannot have a source span.")
        elif self.subject_text is None or self.subject_start is None or self.subject_end is None:
            raise ValueError("A resolved Standing Fact subject requires its exact source span.")
        if (
            self.subject_text is not None
            and self.subject_start is not None
            and self.subject_end is not None
            and self.subject_end - self.subject_start != len(self.subject_text)
        ):
            raise ValueError("StandingFactDraft subject range does not match its text.")
        if self.object_kind is StandingFactObjectKind.LITERAL and self.object_candidate_id:
            raise ValueError("A literal Standing Fact cannot name an object candidate.")
        if self.object_kind is StandingFactObjectKind.LITERAL and not re.fullmatch(
            STANDING_FACT_LITERAL_SELECTOR_PATTERN, self.object_selector
        ):
            raise ValueError("A literal Standing Fact requires a source-occurrence selector.")
        if self.object_kind is StandingFactObjectKind.ENTITY and not re.fullmatch(
            r"c[1-9][0-9]*", self.object_selector
        ):
            raise ValueError("An entity Standing Fact requires a candidate selector.")
        object_values = (self.object_start, self.object_end)
        if self.object_kind is StandingFactObjectKind.LITERAL:
            if any(value is None for value in object_values):
                raise ValueError("A literal Standing Fact requires an exact source span.")
        elif self.object_candidate_id is None:
            if any(value is not None for value in object_values):
                raise ValueError("An unresolved entity object cannot have a source span.")
        elif any(value is None for value in object_values):
            raise ValueError("A resolved entity object requires its exact source span.")
        if (
            self.object_start is not None
            and self.object_end is not None
            and self.object_end - self.object_start != len(self.object_text)
        ):
            raise ValueError("StandingFactDraft object range does not match its text.")
        expected = _id(
            "sfd",
            self.source_segment_id,
            self.subject_label,
            self.subject_candidate_id or "",
            self.subject_text or "",
            str(self.subject_start) if self.subject_start is not None else "",
            str(self.subject_end) if self.subject_end is not None else "",
            self.relation_label,
            str(self.relation_start),
            str(self.relation_end),
            self.object_kind.value,
            self.object_selector,
            self.object_mapping.value,
            self.object_text,
            str(self.object_start) if self.object_start is not None else "",
            str(self.object_end) if self.object_end is not None else "",
            self.object_candidate_id or "",
            self.extraction_task_id or "",
            self.model_run_id or "",
            *((self.rebound_relation_selector,) if self.rebound_relation_selector else ()),
            *((binding.model_dump_json(),) if binding is not None else ()),
        )
        if proof is not None:
            expected = _implicit_fact_draft_id(
                self.source_segment_id, self.subject_candidate_id or "", self.object_selector, proof
            )
        if self.id != expected:
            raise ValueError("StandingFactDraft ID does not match its contents.")
        return self


# Compatibility name; selectors return the canonical exact source range.
StandingFactRelationSpan = SourceRange


class StandingFactCandidateProposition(BaseModel):
    """Exact roles proposed by HP10, separate from the source excerpt and its scope."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["standing_fact_candidate_proposition_v1"] = (
        "standing_fact_candidate_proposition_v1"
    )
    draft_id: Annotated[str, Field(pattern=r"^sfd_[a-f0-9]{24}$")]
    source_segment_id: Annotated[str, Field(min_length=1)]
    coordinate_system: Literal["source_segment"] = "source_segment"
    subject: SourceRange
    subject_kind: Literal["literal", "Actor", "Organization"]
    relation: SourceRange | ImplicitOrganizationClassification | RoleAssignmentEvidence
    object: SourceRange
    object_kind: Literal["literal", "Actor", "Organization"]
    proposed_scope: None = None
    verified_scope: None = None
    open_judgments: tuple[
        Literal["source_support"],
        Literal["speaker"],
        Literal["reference_time"],
        Literal["polarity"],
        Literal["modality"],
    ] = ("source_support", "speaker", "reference_time", "polarity", "modality")

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        if isinstance(self.relation, RoleAssignmentEvidence):
            proof = self.relation
            if (
                self.subject_kind != "Actor"
                or self.object != proof.target
                or self.object_kind != ("Organization" if proof.organization else "literal")
                or not (
                    self.subject.end <= proof.description.start
                    or proof.description.end <= self.subject.start
                )
                or not (
                    proof.source_role.start
                    <= self.subject.start
                    < self.subject.end
                    <= proof.source_role.end
                )
                or proof.source_role.text[
                    self.subject.start - proof.source_role.start : self.subject.end
                    - proof.source_role.start
                ]
                != self.subject.text
            ):
                raise ValueError(
                    "Role assignment requires disjoint exact person and descriptor evidence."
                )
            return self
        if (
            self.subject.end > self.object.start
            or isinstance(self.relation, SourceRange)
            and (self.subject.end > self.relation.start or self.relation.end > self.object.start)
            or isinstance(self.relation, ImplicitOrganizationClassification)
            and (self.subject_kind != "Organization" or self.object_kind != "literal")
        ):
            raise ValueError("Standing Fact candidate role ranges must be ordered and disjoint.")
        return self

    @property
    def sha256(self) -> str:
        return hashlib.sha256(_canonical_json(self.model_dump(mode="json")).encode()).hexdigest()


class StandingFactQualification(BaseModel):
    """One fallible Qwen classification of a complete standing proposition."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=r"^sfq_[a-f0-9]{24}$")]
    draft_id: Annotated[str, Field(pattern=r"^sfd_[a-f0-9]{24}$")]
    proposition_id: Annotated[str, Field(pattern=r"^cpr_[a-f0-9]{24}$")]
    outcome: StandingFactQualificationOutcome
    reason: Annotated[str, Field(min_length=1)]
    extraction_task_id: Annotated[str, Field(min_length=1)]
    model_run_id: Annotated[str, Field(min_length=1)]

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        if self.reason != self.reason.strip() or "\n" in self.reason or "\r" in self.reason:
            raise ValueError("Standing Fact qualification reason must be one trimmed line.")
        expected = _id(
            "sfq",
            self.draft_id,
            self.proposition_id,
            self.outcome.value,
            self.reason,
            self.extraction_task_id,
            self.model_run_id,
        )
        if self.id != expected:
            raise ValueError("StandingFactQualification ID does not match its contents.")
        return self


class StandingFactEventAlternative(BaseModel):
    """Reference to an existing HP-7 Event and its exact expression EvidenceTarget."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    trigger_id: Annotated[str, Field(pattern=r"^etd_[a-f0-9]{24}$")]
    event_id: Annotated[str, Field(pattern=r"^evt_[a-f0-9]{24}$")]
    expression_evidence_target_id: Annotated[str, Field(pattern=r"^etg_[a-f0-9]{24}$")]


STANDING_FACT_EVENT_ALTERNATIVE_HOLD_REQUIRED = "standing_fact_event_alternative_hold_required"


class StandingFactDecision(BaseModel):
    """One deterministic admission decision for one StandingFactDraft."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=r"^sfdc_[a-f0-9]{24}$")]
    draft_id: Annotated[str, Field(pattern=r"^sfd_[a-f0-9]{24}$")]
    disposition: StandingFactDisposition
    qualification_id: Annotated[str, Field(pattern=r"^sfq_[a-f0-9]{24}$")] | None = None
    proposition_decision_id: Annotated[str, Field(pattern=r"^pdc_[a-f0-9]{24}$")] | None = None
    reason_codes: tuple[StandingFactHoldReason, ...] = ()
    proposed_change_ids: tuple[Annotated[str, Field(pattern=r"^pcg_[a-f0-9]{24}$")], ...] = ()
    event_alternatives: tuple[StandingFactEventAlternative, ...] = Field(
        default=(), exclude_if=lambda items: not items
    )

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        _ordered_distinct("Standing Fact reason codes", tuple(x.value for x in self.reason_codes))
        _ordered_distinct("Standing Fact ProposedChange IDs", self.proposed_change_ids)
        if self.disposition is StandingFactDisposition.PROPOSED:
            if (
                self.reason_codes
                or not self.proposed_change_ids
                or self.qualification_id is None
                or self.proposition_decision_id is None
            ):
                raise ValueError("A proposed Standing Fact requires semantic evidence and changes.")
        elif not self.reason_codes or self.proposed_change_ids:
            raise ValueError("A held Standing Fact requires reasons and no changes.")
        _ordered_distinct(
            "Standing Fact Event alternatives", tuple(x.event_id for x in self.event_alternatives)
        )
        if self.event_alternatives and (
            StandingFactHoldReason.EVENT_ROUTE_REQUIRED not in self.reason_codes
            or self.qualification_id is not None
            or self.proposition_decision_id is not None
        ):
            raise PydanticCustomError(
                STANDING_FACT_EVENT_ALTERNATIVE_HOLD_REQUIRED,
                "Standing Fact Event alternatives require a deterministic Event hold.",
            )
        expected = _decision_id(
            self.draft_id,
            self.disposition,
            self.qualification_id,
            self.proposition_decision_id,
            self.reason_codes,
            self.proposed_change_ids,
            self.event_alternatives,
        )
        if self.id != expected:
            raise ValueError("StandingFactDecision ID does not match its contents.")
        return self


class StandingFactPlan(BaseModel):
    """Immutable combined event and standing-fact paragraph proposal plan."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["standing_fact_plan_v6", "standing_fact_plan_v7"] = (
        "standing_fact_plan_v6"
    )
    id: Annotated[str, Field(pattern=r"^sfp_[a-f0-9]{24}$")]
    parent_plan_id: Annotated[str, Field(pattern=r"^hpp_[a-f0-9]{24}$")]
    parent_plan_sha256: Annotated[str, Field(pattern=_SHA256)]
    mention_preview_id: Annotated[str, Field(pattern=r"^hxp_[a-f0-9]{24}$")]
    mention_preview_sha256: Annotated[str, Field(pattern=_SHA256)]
    reference_preview_id: Annotated[str, Field(pattern=r"^hrp_[a-f0-9]{24}$")]
    reference_preview_sha256: Annotated[str, Field(pattern=_SHA256)]
    representation_id: Annotated[str, Field(min_length=1)]
    paragraph_node_id: Annotated[str, Field(min_length=1)]
    context_manifest_id: str | None = None
    qualification_context_manifest_id: str | None = None
    policy_id: Literal[
        "hybrid_standing_fact_v6",
        "hybrid_standing_fact_v7",
        "hybrid_standing_fact_v8",
        "hybrid_standing_fact_v9",
        "hybrid_standing_fact_v10",
    ] = HYBRID_STANDING_FACT_POLICY_ID
    provenance_activity_id: Annotated[str, Field(pattern=r"^prv_[a-f0-9]{24}$")]
    drafts: tuple[StandingFactDraft, ...] = ()
    propositions: tuple[CompleteProposition, ...] = ()
    qualifications: tuple[StandingFactQualification, ...] = ()
    nli_observations: tuple[NliObservation, ...] = ()
    proposition_decisions: tuple[PropositionDecision, ...] = ()
    decisions: tuple[StandingFactDecision, ...] = ()
    extraction_task_ids: tuple[Annotated[str, Field(min_length=1)], ...] = ()
    model_run_ids: tuple[Annotated[str, Field(min_length=1)], ...] = ()
    traces: tuple[ExtractionStageTrace, ...] = ()
    proposed_changes: tuple[PlannedProposedChange, ...] = ()
    terminal_status: StandingFactPlanStatus
    diagnostics: tuple[Annotated[str, Field(min_length=1)], ...] = ()

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if self.policy_id not in NATIVE_LITERAL_STANDING_FACT_POLICIES and any(
            draft.native_literal_role_binding is not None for draft in self.drafts
        ):
            raise ValueError("Native literal role proof requires its current Standing Fact policy.")
        if self.policy_id != DETERMINER_ROLE_STANDING_FACT_POLICY_ID and any(
            draft.role_assignment is not None
            and draft.role_assignment.leading_determiner is not None
            for draft in self.drafts
        ):
            raise ValueError(
                "Native role determiner proof requires its current Standing Fact policy."
            )
        for label, values in (
            ("Standing Fact draft IDs", tuple(x.id for x in self.drafts)),
            ("Standing Fact proposition IDs", tuple(x.id for x in self.propositions)),
            ("Standing Fact qualification IDs", tuple(x.id for x in self.qualifications)),
            ("Standing Fact NLI observation IDs", tuple(x.id for x in self.nli_observations)),
            (
                "Standing Fact proposition decision IDs",
                tuple(x.id for x in self.proposition_decisions),
            ),
            ("Standing Fact decision IDs", tuple(x.id for x in self.decisions)),
            ("Standing Fact task IDs", self.extraction_task_ids),
            ("Standing Fact ModelRun IDs", self.model_run_ids),
            ("Standing Fact trace IDs", tuple(x.id for x in self.traces)),
            ("Standing Fact ProposedChange IDs", tuple(x.id for x in self.proposed_changes)),
            ("Standing Fact diagnostics", self.diagnostics),
        ):
            _ordered_distinct(label, values)
        if len(self.extraction_task_ids) != len(self.model_run_ids):
            raise ValueError("Every Standing Fact task requires one ModelRun.")
        trace_execution_ids = {item for trace in self.traces for item in trace.execution_record_ids}
        if not set(self.extraction_task_ids).issubset(trace_execution_ids):
            raise ValueError("Every Standing Fact task requires stage trace evidence.")
        if {x.draft_id for x in self.decisions} != {x.id for x in self.drafts}:
            raise ValueError("Standing Fact decisions must cover every mapped draft.")
        if len(self.decisions) != len(self.drafts):
            raise ValueError("Each Standing Fact draft requires exactly one decision.")
        proposition_by_draft = {item.subject_record_id: item for item in self.propositions}
        qualification_by_id = {item.id: item for item in self.qualifications}
        proposition_decision_by_id = {item.id: item for item in self.proposition_decisions}
        for decision in self.decisions:
            if decision.qualification_id is None and decision.proposition_decision_id is None:
                continue
            qualification = qualification_by_id.get(decision.qualification_id or "")
            proposition_decision = proposition_decision_by_id.get(
                decision.proposition_decision_id or ""
            )
            proposition = proposition_by_draft.get(decision.draft_id)
            if (
                qualification is None
                or proposition_decision is None
                or proposition is None
                or qualification.draft_id != decision.draft_id
                or qualification.proposition_id != proposition.id
                or proposition_decision.proposition_id != proposition.id
            ):
                raise ValueError("Standing Fact decision semantic evidence does not match.")
        planned_ids = {x.id for x in self.proposed_changes}
        if any(not set(x.proposed_change_ids).issubset(planned_ids) for x in self.decisions):
            raise ValueError("Standing Fact decision references an unknown ProposedChange.")
        if any(
            x.provenance_activity_id != self.provenance_activity_id for x in self.proposed_changes
        ):
            raise ValueError("Standing Fact changes must share one provenance activity.")
        traces_by_run: dict[str, list[ExtractionStageTrace]] = defaultdict(list)
        for trace in self.traces:
            if trace.stage_id == IMPLICIT_PRODUCT_EVIDENCE_STAGE:
                ImplicitProductEvidence.model_validate(trace.output)
                if (
                    trace.status is not ExtractionStageStatus.BLOCKED
                    or trace.execution_record_ids
                    or trace.diagnostics != ("scope_unresolved",)
                ):
                    raise ValueError(
                        "Implicit product evidence must remain blocked and unexecuted."
                    )
            traces_by_run[trace.trace_run_id].append(trace)
        for traces in traces_by_run.values():
            validate_extraction_stage_trace_chain(
                tuple(sorted(traces, key=lambda item: item.ordinal))
            )
        if self.terminal_status is StandingFactPlanStatus.COMPLETE and self.diagnostics:
            raise ValueError("A complete Standing Fact Plan cannot record diagnostics.")
        if self.id != _content_id("sfp", self.model_dump(mode="json", exclude={"id"})):
            raise ValueError("StandingFactPlan ID does not match its contents.")
        return self


@dataclass(frozen=True)
class QualifiedStandingFactMember:
    """One exact qualified HP-10 assertion member, shared by read consumers."""

    plan_id: str
    draft: StandingFactDraft
    qualification: StandingFactQualification
    proposition: CompleteProposition
    proposition_decision: PropositionDecision
    assertion: PlannedProposedChange

    def named_role_witness(self) -> QualifiedNamedRoleWitness | None:
        """Carry the already qualified role, never rediscover its title or organization."""
        role = self.draft.role_assignment
        if role is None or self.draft.subject_candidate_id is None:
            return None
        return QualifiedNamedRoleWitness(
            plan_id=self.plan_id,
            draft_id=self.draft.id,
            qualification_id=self.qualification.id,
            proposition_decision_id=self.proposition_decision.id,
            assertion_proposal_id=self.assertion.id,
            source_segment_id=self.draft.source_segment_id,
            source_text_sha256=role.source_text_sha256,
            title=role.title,
            organization=role.organization,
            description=role.description,
            linguistic_trace_id=role.linguistic_trace_id,
            predicate_argument_trace_id=role.predicate_argument_trace_id,
        )


def qualified_standing_fact_members(
    plan: StandingFactPlan,
) -> tuple[QualifiedStandingFactMember, ...]:
    """Select already qualified source facts; no new qualification or identity decision."""
    drafts = {draft.id: draft for draft in plan.drafts}
    changes = {change.id: change for change in plan.proposed_changes}
    qualifications = {qualification.id: qualification for qualification in plan.qualifications}
    propositions = {proposition.subject_record_id: proposition for proposition in plan.propositions}
    decisions = {decision.id: decision for decision in plan.proposition_decisions}
    members: list[QualifiedStandingFactMember] = []
    for decision in plan.decisions:
        if decision.disposition is not StandingFactDisposition.PROPOSED:
            continue
        draft = drafts[decision.draft_id]
        assertions = tuple(
            changes[item]
            for item in decision.proposed_change_ids
            if changes[item].proposed_json.get("record_type") == "Assertion"
        )
        qualification = qualifications.get(decision.qualification_id or "")
        proposition = propositions.get(draft.id)
        semantic = decisions.get(decision.proposition_decision_id or "")
        if (
            len(assertions) != 1
            or qualification is None
            or proposition is None
            or semantic is None
            or qualification.outcome is not StandingFactQualificationOutcome.SUPPORTED_STANDING_FACT
            or semantic.disposition is not PropositionDisposition.SUPPORTED
            or qualification.proposition_id != proposition.id
            or semantic.proposition_id != proposition.id
            or proposition.kind is not PropositionKind.STANDING_ASSERTION
        ):
            raise ValueError("Standing Fact member lacks its exact qualified HP10 proof.")
        (assertion,) = assertions
        lineage = assertion.proposed_json.get("hybrid_lineage")
        if (
            not isinstance(lineage, dict)
            or lineage.get("hp10_standing_fact_draft_id") != draft.id
            or (
                lineage.get("standing_fact_complete_proposition_id") != proposition.id
                if _standing_fact_proposition_lineage_required(draft)
                else "standing_fact_complete_proposition_id" in lineage
            )
        ):
            raise ValueError("Standing Fact member differs from its qualified Assertion.")
        members.append(
            QualifiedStandingFactMember(
                plan.id, draft, qualification, proposition, semantic, assertion
            )
        )
    return tuple(members)


class HybridStandingFactLedger(
    HybridProposalLedger,
    StagedExtractionLedger,
    EvidenceTargetLedger,
    Protocol,
):
    def get_extraction_task(self, record_id: str) -> ExtractionTask | None: ...
    def get_model_run(self, record_id: str) -> ModelRun | None: ...


class HybridStandingFactArchive(HybridProposalArchive, Protocol):
    def put_standing_fact_plan(
        self,
        plan: StandingFactPlan,
        payload: bytes,
        expected_sha256: str,
    ) -> ArchivePutOutcome: ...

    def read_standing_fact_plan(self, plan_id: str) -> bytes: ...


@dataclass(frozen=True)
class HybridStandingFactCommand:
    parent_plan_id: str
    model_profile: ContextModelProfile
    generation_parameters: tuple[ExecutionSetting, ...]
    recorded_at: datetime


@dataclass(frozen=True)
class HybridStandingFactResult:
    plan: StandingFactPlan
    sha256: str
    archive_path: str


@dataclass(frozen=True)
class _EligibleMention:
    label: str
    candidate: MentionCandidate
    interpretation: MentionInterpretation
    display_name: str
    identity_key: str
    record_type: Literal["Actor", "Organization"]


@dataclass(frozen=True)
class _SourceContext:
    parent_plan: HybridProposalPlan
    quote_subject_dependency: AuthoredQuoteSubjectDependency | None
    authored_quote_scope: bool
    mentions: HybridExtractionPreview
    mention_preview_sha256: str
    references: HybridReferencePreview
    reference_preview_sha256: str
    bundle: DocumentRepresentationBundle
    document_id: str
    source_id: str
    paragraph_text: str
    segments: tuple[SourceSegment, ...]
    segment_ids: dict[str, str]
    event_trigger_ranges: dict[str, tuple[tuple[int, int, str], ...]]
    event_alternatives_by_trigger: dict[str, StandingFactEventAlternative]
    source_linguistic_traces: tuple[ExtractionStageTrace, ...]
    native_role_candidates: tuple[PredicateArgumentCandidate, ...]
    selected_mention_ids: frozenset[str]
    text_view_id: str
    text_view_digest: str
    paragraph_start_char: int


@dataclass(frozen=True)
class _TaskObservation:
    segment: SourceSegment
    segment_id: str
    candidates: tuple[_EligibleMention, ...]
    source_occurrences: tuple[SourceOccurrence, ...]
    extraction_task_id: str
    model_run_id: str
    model_status: ModelRunStatus
    raw_output_sha256: str | None
    abstention_reason: str | None
    batch: StandingFactProposalBatch | None


@dataclass(frozen=True)
class _MappingRejection:
    proposal: StandingFactProposal
    reason: str


@dataclass(frozen=True)
class _QualificationObservation:
    draft: StandingFactDraft
    proposition: CompleteProposition
    source_text: str
    candidate: StandingFactCandidateProposition
    candidate_sha256: str
    rendered_task: bytes
    extraction_task_id: str
    model_run_id: str
    model_status: ModelRunStatus
    raw_output_sha256: str | None
    qualification: StandingFactQualification | None
    nli_observation: NliObservation | None
    proposition_decision: PropositionDecision | None
    nli_error: str | None


class _StandingFactSchemaRegistry:
    def resolve(self, schema_id: str) -> PinnedTaskSchema:
        if schema_id == HYBRID_STANDING_FACT_SCHEMA_ID:
            return PinnedTaskSchema(
                schema_id,
                standing_fact_schema_bytes(),
                schema_id,
                parse_standing_fact_output,
            )
        if schema_id == HYBRID_STANDING_FACT_QUALIFICATION_SCHEMA_ID:
            return PinnedTaskSchema(
                schema_id,
                standing_fact_qualification_schema_bytes(),
                schema_id,
                parse_standing_fact_qualification_output,
            )
        raise ValueError(f"Unsupported Standing Fact schema: {schema_id}")


def _qualify_standing_fact_draft(
    *,
    draft: StandingFactDraft,
    context: _SourceContext,
    evidence_target: EvidenceTarget,
    candidate_kinds: Mapping[str, Literal["Actor", "Organization"]],
    qualification_manifest: ContextManifest,
    qualification_schema: PinnedTaskSchema,
    generation_parameters: tuple[ExecutionSetting, ...],
    ledger: HybridStandingFactLedger,
    archive: HybridStandingFactArchive,
    model_runtime: ModelTaskRuntime,
    model_run_id_factory: ModelRunIdFactory,
    tokenizer: ContextTokenizer,
    registry: TaskSchemaRegistry,
    nli_runtime: NaturalLanguageInferencePort,
) -> _QualificationObservation:
    """Qualify one eligible, source-bound draft through the ordinary model and NLI owners."""
    segment = _segment_by_id(context, draft.source_segment_id)
    proposition = build_standing_fact_proposition(
        draft,
        segment.exact_text,
        evidence_target.id,
    )
    candidate = build_standing_fact_candidate_proposition(
        draft, segment.exact_text, candidate_kinds
    )
    candidate_sha256 = candidate.sha256
    task_input = _qualification_task_input(segment.exact_text, proposition)
    outcome = run_bounded_extraction(
        _qualification_input(
            context,
            qualification_manifest,
            _execution_spec(
                qualification_manifest,
                model_runtime,
                generation_parameters,
                qualification_schema,
                task_input,
            ),
            task_input,
            candidate.draft_id,
            candidate_sha256,
        ),
        ledger,
        archive,
        model_runtime,
        model_run_id_factory,
        tokenizer,
        registry,
    )
    parsed = outcome.standing_fact_qualification
    qualification = (
        _qualification_record(
            draft,
            proposition,
            parsed,
            outcome.extraction_task.id,
            outcome.model_run.id,
        )
        if parsed is not None and outcome.model_run.status is ModelRunStatus.SUCCEEDED
        else None
    )
    nli_observation: NliObservation | None = None
    proposition_decision: PropositionDecision | None = None
    nli_error: str | None = None
    if qualification is not None:
        try:
            execution = nli_runtime.classify(
                NaturalLanguageInferenceInput(
                    premise=segment.exact_text,
                    hypothesis=proposition.text,
                )
            )
            nli_observation = build_nli_observation(
                proposition_id=proposition.id,
                premise=segment.exact_text,
                hypothesis=proposition.text,
                execution=execution,
            )
        except (OSError, RuntimeError, ValueError) as error:
            nli_observation = None
            nli_error = f"{type(error).__name__}: {error}"
        proposition_decision = build_proposition_decision(
            proposition_id=proposition.id,
            qwen_judgment_id=_qualification_judgment_id(qualification),
            nli_observation=nli_observation,
            qwen_directly_supported=(
                qualification.outcome is StandingFactQualificationOutcome.SUPPORTED_STANDING_FACT
            ),
            entailment_threshold=HYBRID_STANDING_FACT_NLI_ENTAILMENT_THRESHOLD,
        )
    return _QualificationObservation(
        draft,
        proposition,
        segment.exact_text,
        candidate,
        candidate_sha256,
        task_input,
        outcome.extraction_task.id,
        outcome.model_run.id,
        outcome.model_run.status,
        outcome.model_run.output_digest,
        qualification,
        nli_observation,
        proposition_decision,
        nli_error,
    )


def run_hybrid_standing_fact_plan(
    *,
    command: HybridStandingFactCommand,
    ledger: HybridStandingFactLedger,
    archive: HybridStandingFactArchive,
    model_runtime: ModelTaskRuntime,
    model_run_id_factory: ModelRunIdFactory,
    tokenizer: ContextTokenizer,
    prompt_bytes: bytes,
    qualification_prompt_bytes: bytes,
    nli_runtime: NaturalLanguageInferencePort,
) -> HybridStandingFactResult:
    """Propose paragraph-local standing facts without writing accepted state."""
    parent = replay_hybrid_proposal_plan(command.parent_plan_id, ledger, archive)
    context = _source_context(parent)
    candidates_by_segment = _eligible_candidates(context)
    source_value_subject_segments = frozenset(
        context.segment_ids[segment.label]
        for segment in context.segments
        if admits_standing_fact_source_value_subject(segment.exact_text)
    )
    registry: TaskSchemaRegistry = _StandingFactSchemaRegistry()
    schema = registry.resolve(HYBRID_STANDING_FACT_SCHEMA_ID)
    manifest = (
        _build_manifest(
            context,
            command.model_profile,
            prompt_bytes,
            schema,
            ledger,
            tokenizer,
            prompt_id=HYBRID_STANDING_FACT_PROMPT_ID,
            task_type="hybrid_standing_fact_proposal",
        )
        if candidates_by_segment or source_value_subject_segments
        else None
    )
    qualification_schema = registry.resolve(HYBRID_STANDING_FACT_QUALIFICATION_SCHEMA_ID)
    observations: list[_TaskObservation] = []
    for segment in context.segments:
        segment_id = context.segment_ids[segment.label]
        candidates = candidates_by_segment.get(segment_id, ())
        if not candidates and segment_id not in source_value_subject_segments:
            continue
        assert manifest is not None
        occurrences = source_occurrences(derive_source_copy_view(segment.exact_text))
        task_input = _task_input(segment, candidates, occurrences)
        outcome = run_bounded_extraction(
            BoundedExtractionInput(
                source_id=context.source_id,
                document_id=context.document_id,
                representation_id=context.bundle.representation.id,
                context_manifest_id=manifest.id,
                prompt_bytes=prompt_bytes,
                execution_spec=_execution_spec(
                    manifest,
                    model_runtime,
                    command.generation_parameters,
                    schema,
                    task_input,
                ),
                validator_version="hybrid_standing_fact_output_v4",
                task_type="hybrid_standing_fact_proposal",
                input_candidate_ids=tuple(x.candidate.id for x in candidates),
                task_local_input=task_input,
            ),
            ledger,
            archive,
            model_runtime,
            model_run_id_factory,
            tokenizer,
            registry,
        )
        observations.append(
            _TaskObservation(
                segment,
                segment_id,
                candidates,
                occurrences,
                outcome.extraction_task.id,
                outcome.model_run.id,
                outcome.model_run.status,
                outcome.model_run.output_digest,
                outcome.model_run.abstention_reason,
                outcome.standing_fact_proposals,
            )
        )

    source_syntax = _source_linguistic_evidence(
        context,
        set(candidates_by_segment)
        | (
            set(_source_only_reference_mentions(context))
            if HYBRID_STANDING_FACT_POLICY_ID in NATIVE_LITERAL_STANDING_FACT_POLICIES
            else set[str]()
        )
        | {o.segment_id for o in observations if o.batch and o.batch.proposals},
    )
    mapped_drafts = list(_source_only_drafts(context, candidates_by_segment, source_syntax))
    mapping_diagnostics: list[str] = []
    mapping_rejections_by_run: dict[str, list[_MappingRejection]] = defaultdict(list)
    for observation in observations:
        if observation.batch is None:
            continue
        for proposal in observation.batch.proposals:
            try:
                same_roles = sum(
                    (item.subject_label, item.object_kind, item.object_selector)
                    == (proposal.subject_label, proposal.object_kind, proposal.object_selector)
                    for item in observation.batch.proposals
                )
                mapped_drafts.append(
                    _draft(
                        observation,
                        proposal,
                        source_syntax.get(observation.segment_id) if same_roles == 1 else None,
                    )
                )
            except ValueError as error:
                mapping_rejections_by_run[observation.model_run_id].append(
                    _MappingRejection(proposal, str(error))
                )
                mapping_diagnostics.append(
                    f"standing_fact_relation_rejected:{observation.segment_id}:"
                    f"{proposal.relation_selector}:{error}"
                )
    drafts = tuple(sorted(mapped_drafts, key=lambda item: item.id))
    decisions: list[StandingFactDecision] = []
    evidence_by_segment: dict[str, tuple[EvidenceTarget, EvidenceValidationAttempt]] = {}
    candidates_by_id = {
        item.candidate.id: item for values in candidates_by_segment.values() for item in values
    }
    candidate_kinds: dict[str, Literal["Actor", "Organization"]] = {
        key: item.record_type for key, item in candidates_by_id.items()
    }
    linguistic_evidence = source_syntax
    matching_triggers = {
        draft.id: _draft_trigger_ids(
            draft, context, linguistic_evidence.get(draft.source_segment_id)
        )
        for draft in drafts
    }
    deterministic_reasons = {
        draft.id: _hold_reasons(
            draft,
            context,
            candidates_by_segment,
            matching_triggers[draft.id],
            linguistic_evidence.get(draft.source_segment_id),
        )
        for draft in drafts
    }
    eligible_drafts = tuple(draft for draft in drafts if not deterministic_reasons[draft.id])
    qualification_manifest = (
        _build_manifest(
            context,
            command.model_profile,
            qualification_prompt_bytes,
            qualification_schema,
            ledger,
            tokenizer,
            prompt_id=HYBRID_STANDING_FACT_QUALIFICATION_PROMPT_ID,
            task_type=_QUALIFICATION_TASK,
        )
        if eligible_drafts
        else None
    )
    qualification_observations: list[_QualificationObservation] = []
    for draft in eligible_drafts:
        evidence = evidence_by_segment.get(draft.source_segment_id)
        if evidence is None:
            evidence = _prepare_segment_evidence(
                context,
                draft.source_segment_id,
                command.recorded_at,
                ledger,
            )
            evidence_by_segment[draft.source_segment_id] = evidence
        assert qualification_manifest is not None
        qualification_observations.append(
            _qualify_standing_fact_draft(
                draft=draft,
                context=context,
                evidence_target=evidence[0],
                candidate_kinds=candidate_kinds,
                qualification_manifest=qualification_manifest,
                qualification_schema=qualification_schema,
                generation_parameters=command.generation_parameters,
                ledger=ledger,
                archive=archive,
                model_runtime=model_runtime,
                model_run_id_factory=model_run_id_factory,
                tokenizer=tokenizer,
                registry=registry,
                nli_runtime=nli_runtime,
            )
        )
    qualification_by_draft = {item.draft.id: item for item in qualification_observations}
    provenance_id = _id(
        "prv",
        HYBRID_STANDING_FACT_ACTIVITY_TYPE,
        context.parent_plan.id,
        *(x.model_run_id for x in observations),
        *(x.id for x in drafts),
        *(x.model_run_id for x in qualification_observations),
        *(x.proposition.id for x in qualification_observations),
        *(x.qualification.id for x in qualification_observations if x.qualification is not None),
        *(
            x.nli_observation.id
            for x in qualification_observations
            if x.nli_observation is not None
        ),
        *(
            x.proposition_decision.id
            for x in qualification_observations
            if x.proposition_decision is not None
        ),
    )
    changes_by_record_id = _rewrapped_parent_changes(context.parent_plan, provenance_id)
    for draft in drafts:
        semantic = qualification_by_draft.get(draft.id)
        semantic_reasons = (
            () if deterministic_reasons[draft.id] else _semantic_hold_reasons(semantic)
        )
        reasons = tuple(
            sorted(
                {
                    *deterministic_reasons[draft.id],
                    *semantic_reasons,
                },
                key=lambda item: item.value,
            )
        )
        proposal_ids: tuple[str, ...] = ()
        if not reasons:
            assert semantic is not None
            evidence = evidence_by_segment.get(draft.source_segment_id)
            if evidence is None:
                evidence = _prepare_segment_evidence(
                    context,
                    draft.source_segment_id,
                    command.recorded_at,
                    ledger,
                )
                evidence_by_segment[draft.source_segment_id] = evidence
            new_changes = _standing_fact_changes(
                draft=draft,
                proposition=semantic.proposition,
                candidates_by_id=candidates_by_id,
                evidence=evidence,
                context=context,
                provenance_activity_id=provenance_id,
                existing_record_ids=set(changes_by_record_id),
            )
            for record_id, change in new_changes.items():
                prior = changes_by_record_id.get(record_id)
                if prior is not None and prior.proposed_json != change.proposed_json:
                    raise ValueError("HP-10 produced conflicting proposal bodies for one record.")
                changes_by_record_id.setdefault(record_id, change)
            proposal_ids = tuple(sorted(change.id for change in new_changes.values()))
        disposition = StandingFactDisposition.HELD if reasons else StandingFactDisposition.PROPOSED
        event_alternatives = _existing_events(
            matching_triggers[draft.id], context.event_alternatives_by_trigger
        )
        qualification_id = (
            semantic.qualification.id
            if semantic is not None and semantic.qualification is not None
            else None
        )
        proposition_decision_id = (
            semantic.proposition_decision.id
            if semantic is not None and semantic.proposition_decision is not None
            else None
        )
        decisions.append(
            StandingFactDecision(
                id=_decision_id(
                    draft.id,
                    disposition,
                    qualification_id,
                    proposition_decision_id,
                    reasons,
                    proposal_ids,
                    event_alternatives,
                ),
                draft_id=draft.id,
                disposition=disposition,
                qualification_id=qualification_id,
                proposition_decision_id=proposition_decision_id,
                reason_codes=reasons,
                proposed_change_ids=proposal_ids,
                event_alternatives=event_alternatives,
            )
        )

    diagnostics = tuple(sorted({*_diagnostics(observations, decisions), *mapping_diagnostics}))
    proposal_traces = tuple(
        sorted(
            (
                _trace(
                    item,
                    drafts,
                    tuple(decisions),
                    tuple(mapping_rejections_by_run[item.model_run_id]),
                    prompt_bytes,
                    schema,
                )
                for item in observations
            ),
            key=lambda item: item.id,
        )
    )
    qualification_traces = tuple(
        trace
        for item in qualification_observations
        for trace in _qualification_traces(
            item,
            qualification_prompt_bytes,
            qualification_schema,
        )
    )
    traces = tuple(
        sorted(
            (*proposal_traces, *qualification_traces, *_implicit_product_traces(context)),
            key=lambda item: item.id,
        )
    )
    changes = tuple(sorted(changes_by_record_id.values(), key=lambda item: item.id))
    validate_planned_proposed_changes(
        changes,
        ledger,
        error_label="HP-10",
        quote_subject_dependency=context.quote_subject_dependency,
    )
    plan = _build_plan(
        context=context,
        manifest=manifest,
        provenance_activity_id=provenance_id,
        drafts=drafts,
        propositions=tuple(
            sorted(
                (item.proposition for item in qualification_observations),
                key=lambda item: item.id,
            )
        ),
        qualifications=tuple(
            sorted(
                (
                    item.qualification
                    for item in qualification_observations
                    if item.qualification is not None
                ),
                key=lambda item: item.id,
            )
        ),
        nli_observations=tuple(
            sorted(
                (
                    item.nli_observation
                    for item in qualification_observations
                    if item.nli_observation is not None
                ),
                key=lambda item: item.id,
            )
        ),
        proposition_decisions=tuple(
            sorted(
                (
                    item.proposition_decision
                    for item in qualification_observations
                    if item.proposition_decision is not None
                ),
                key=lambda item: item.id,
            )
        ),
        decisions=tuple(sorted(decisions, key=lambda item: item.id)),
        observations=tuple(observations),
        qualification_observations=tuple(qualification_observations),
        traces=traces,
        proposed_changes=changes,
        diagnostics=diagnostics,
        qualification_manifest=qualification_manifest,
    )
    payload = canonical_standing_fact_plan_bytes(plan)
    digest = hashlib.sha256(payload).hexdigest()
    stored = archive.put_standing_fact_plan(plan, payload, digest)
    return HybridStandingFactResult(
        plan,
        digest,
        stored.object.relative_path,
    )


def load_standing_fact_plan(
    plan_id: str,
    ledger: HybridStandingFactLedger,
    archive: HybridStandingFactArchive,
    *,
    source_bundle: DocumentRepresentationBundle | None = None,
    replayed_parent: ReplayedHybridProposalPlan | None = None,
) -> StandingFactPlan:
    """Replay a Plan, optionally using evidence verified in this Ledger snapshot."""
    payload = archive.read_standing_fact_plan(plan_id)
    plan = standing_fact_plan_from_bytes(payload)
    if plan.id != plan_id:
        raise ValueError("Standing Fact Plan identity does not match its path.")
    parent = replayed_parent
    if parent is None:
        parent = replay_hybrid_proposal_plan(
            plan.parent_plan_id, ledger, archive, source_bundle=source_bundle
        )
    if (
        parent.plan.id != plan.parent_plan_id
        or hashlib.sha256(canonical_hybrid_proposal_plan_bytes(parent.plan)).hexdigest()
        != plan.parent_plan_sha256
    ):
        raise ValueError("Standing Fact Plan parent digest is stale.")
    context = _source_context(parent)
    if (
        context.mentions.id != plan.mention_preview_id
        or context.mention_preview_sha256 != plan.mention_preview_sha256
        or context.references.id != plan.reference_preview_id
        or context.reference_preview_sha256 != plan.reference_preview_sha256
    ):
        raise ValueError("Standing Fact Plan mention or reference lineage is stale.")
    implicit = tuple(t for t in plan.traces if t.stage_id == IMPLICIT_PRODUCT_EVIDENCE_STAGE)
    if implicit and implicit != _implicit_product_traces(context):
        raise ValueError("Standing Fact implicit product evidence is stale.")
    # HP10 may add qualified standing facts, but it may never reinterpret
    # or drop the already replayed HP7 proposal bodies. Use the exact writer
    # rewrap, including source/document scope and provenance, not just IDs.
    carried = _rewrapped_parent_changes(context.parent_plan, plan.provenance_activity_id)
    changes_by_id = {item.id: item for item in plan.proposed_changes}
    if any(changes_by_id.get(expected.id) != expected for expected in carried.values()):
        raise ValueError("HP-10 carried parent proposal differs from verified HP-7.")
    carried_ids = {original.id for original in carried.values()}
    if context.authored_quote_scope and (
        any(
            decision.disposition is not StandingFactDisposition.HELD
            or StandingFactHoldReason.AUTHORED_QUOTE_ATTRIBUTION_REQUIRED
            not in decision.reason_codes
            for decision in plan.decisions
        )
        or any(
            item.proposed_json.get("record_type") == "Assertion" and item.id not in carried_ids
            for item in plan.proposed_changes
        )
    ):
        raise ValueError("HP-10 authored quote inner content cannot publish as narrator fact.")
    _validate_qualification_bindings(plan, context, ledger)
    _validate_rebound_relations(plan, context)
    drafts_by_id = {draft.id: draft for draft in plan.drafts}
    for decision in plan.decisions:
        if decision.event_alternatives:
            draft = drafts_by_id[decision.draft_id]
            trigger_ids = _draft_trigger_ids(draft, context)
            if not trigger_ids:
                linguistic = _draft_linguistic_evidence(context, (draft,))
                trigger_ids = _draft_trigger_ids(
                    draft, context, linguistic.get(draft.source_segment_id)
                )
            if decision.event_alternatives != _existing_events(
                trigger_ids, context.event_alternatives_by_trigger
            ):
                raise ValueError("Standing Fact Event alternatives disagree with parent evidence.")
    validate_planned_proposed_changes(
        plan.proposed_changes,
        ledger,
        error_label="HP-10",
        quote_subject_dependency=context.quote_subject_dependency,
    )
    return plan


def canonical_standing_fact_plan_bytes(plan: StandingFactPlan) -> bytes:
    return (_canonical_json(plan.model_dump(mode="json")) + "\n").encode()


def standing_fact_plan_from_bytes(payload: bytes) -> StandingFactPlan:
    try:
        plan = StandingFactPlan.model_validate_json(payload)
    except (ValueError, json.JSONDecodeError) as error:
        raise ValueError("Standing Fact Plan is not valid JSON.") from error
    if canonical_standing_fact_plan_bytes(plan) != payload:
        raise ValueError("Standing Fact Plan does not use canonical encoding.")
    return plan


def _source_context(replayed_parent: ReplayedHybridProposalPlan) -> _SourceContext:
    parent = replayed_parent.plan
    hp4 = replayed_parent.trigger_preview
    mentions = replayed_parent.mention_preview
    references = replayed_parent.reference_preview
    bundle = replayed_parent.bundle
    node = next((x for x in bundle.nodes if x.id == parent.paragraph_node_id), None)
    if node is None or node.node_type != "paragraph":
        raise ValueError("HP-10 parent paragraph is missing or invalid.")
    view = next((x for x in bundle.text_views if x.id == node.text_view_id), None)
    if view is None:
        raise ValueError("HP-10 paragraph TextView is missing.")
    paragraph_text = view.text[node.start_char : node.end_char]
    segments = paragraph_source_segments(paragraph_text, PARAGRAPH_SEGMENT_V3)
    segment_ids = {
        segment.label: hybrid_source_segment_id(parent.representation_id, node.id, segment)
        for segment in segments
    }
    candidate_segment_ids = {x.source_segment_id for x in mentions.candidates}
    if not candidate_segment_ids.issubset(segment_ids.values()):
        raise ValueError("HP-10 MentionCandidate references an unknown SourceSegment.")
    event_trigger_ranges: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
    segments_by_id = {segment_ids[segment.label]: segment for segment in segments}
    events_by_trigger = {
        event.trigger_id: event for event in replayed_parent.source_grounded_events
    }
    alternatives: dict[str, StandingFactEventAlternative] = {}
    for trigger in hp4.triggers:
        expression, _ = event_trigger_paragraph_ranges(trigger, segments_by_id)
        event_trigger_ranges[trigger.source_segment_id].append(
            (trigger.start, trigger.end, trigger.id)
        )
        event = events_by_trigger.get(trigger.id)
        if event is None:
            continue
        target = replayed_parent.evidence_by_id[event.mention.expression_evidence_target_id]
        if (
            target.representation_id != parent.representation_id
            or target.text_view_id != view.id
            or target.start_char != node.start_char + expression.start
            or target.end_char != node.start_char + expression.end
        ):
            raise ValueError("HP-10 Event expression EvidenceTarget disagrees with its trigger.")
        alternatives[trigger.id] = StandingFactEventAlternative(
            trigger_id=trigger.id,
            event_id=source_grounded_event_id(event.id),
            expression_evidence_target_id=target.id,
        )
    return _SourceContext(
        parent_plan=parent,
        quote_subject_dependency=replayed_parent.quote_subject_dependency,
        authored_quote_scope=replayed_parent.authored_quote_scope,
        mentions=mentions,
        mention_preview_sha256=hp4.mention_preview_sha256,
        references=references,
        reference_preview_sha256=hp4.reference_preview_sha256,
        bundle=bundle,
        document_id=replayed_parent.document_id,
        source_id=replayed_parent.source_id,
        paragraph_text=paragraph_text,
        segments=segments,
        segment_ids=segment_ids,
        event_trigger_ranges={
            segment_id: tuple(sorted(values)) for segment_id, values in event_trigger_ranges.items()
        },
        event_alternatives_by_trigger=alternatives,
        native_role_candidates=replayed_parent.native_role_candidates,
        source_linguistic_traces=tuple(
            trace for trace in hp4.traces if trace.stage_id == "linguistic_analysis"
        ),
        selected_mention_ids=frozenset(
            effective_mention_candidate_ids(
                mentions.boundary_decisions, mentions.boundary_adjudications
            )
        ),
        text_view_id=view.id,
        text_view_digest=view.content_digest,
        paragraph_start_char=node.start_char,
    )


def _implicit_product_traces(context: _SourceContext) -> tuple[ExtractionStageTrace, ...]:
    products = {
        i.candidate_id: i.id
        for i in context.mentions.interpretations
        if i.candidate_id in context.selected_mention_ids
        and i.contextual_kind is ContextualKind.PRODUCT
        and i.referentiality is Referentiality.SPECIFIC_ENTITY
    }
    traces: list[ExtractionStageTrace] = []
    for segment in context.segments:
        segment_id = context.segment_ids[segment.label]
        candidates = tuple(
            c
            for c in context.mentions.candidates
            if c.id in products and c.source_segment_id == segment_id
        )
        if not candidates:
            continue
        syntax = tuple(
            t for t in context.source_linguistic_traces if t.source_segment_id == segment_id
        )
        if len(syntax) != 1:
            continue
        (trace,) = syntax
        text = segment.exact_text
        try:
            linguistic = event_entity_linguistic_evidence_from_trace(trace, source_text=text)
        except ValueError:
            continue
        for candidate in candidates:
            if (
                candidate.source_text_sha256 != linguistic.source_text_sha256
                or text[candidate.start : candidate.end] != candidate.text
            ):
                continue
            focus = SourceRange(start=candidate.start, end=candidate.end, text=candidate.text)
            try:
                evidence = implicit_product_geometry(
                    text, focus, linguistic.tokens, segment.start_char
                )
            except ValueError:
                continue
            if evidence is None:
                continue
            traces.append(
                build_extraction_stage_trace(
                    trace_run_id=f"implicit_product:{candidate.id}:{trace.id}",
                    ordinal=0,
                    stage_id=IMPLICIT_PRODUCT_EVIDENCE_STAGE,
                    stage_version="1",
                    producer_id="kotekomi",
                    source_segment_id=segment_id,
                    source_text_sha256=linguistic.source_text_sha256,
                    input_record_ids=tuple(
                        sorted(
                            (candidate.id, products[candidate.id], context.mentions.id, trace.id)
                        )
                    ),
                    configuration={"status_effect": "diagnostic_only"},
                    input_payload={
                        "source_id": context.source_id,
                        "document_id": context.document_id,
                        "representation_id": context.bundle.representation.id,
                        "paragraph_node_id": context.parent_plan.paragraph_node_id,
                        "paragraph_start_char": context.paragraph_start_char,
                        "text_view_id": context.text_view_id,
                        "text_view_digest": context.text_view_digest,
                        "mention_preview_sha256": context.mention_preview_sha256,
                        "source_segment_policy": PARAGRAPH_SEGMENT_V3,
                    },
                    output_payload=cast(dict[str, JsonValue], evidence.model_dump(mode="json")),
                    status=ExtractionStageStatus.BLOCKED,
                    diagnostics=("scope_unresolved",),
                )
            )
    return tuple(sorted(traces, key=lambda t: t.id))


def _eligible_candidates(
    context: _SourceContext,
) -> dict[str, tuple[_EligibleMention, ...]]:
    interpretation_by_id = {x.candidate_id: x for x in context.mentions.interpretations}
    reference_by_id = {x.candidate_id: x for x in context.references.reference_decisions}
    antecedent_by_id = context.references.antecedent_spans_by_id()
    grouped: dict[str, list[_EligibleMention]] = {}
    for candidate in context.mentions.candidates:
        interpretation = interpretation_by_id.get(candidate.id)
        if candidate.id not in context.selected_mention_ids or interpretation is None:
            continue
        reference = reference_by_id.get(candidate.id)
        resolved_anaphor = (
            interpretation.referentiality is Referentiality.ANAPHORIC
            and reference is not None
            and reference.status is ReferenceStatus.RESOLVED
        )
        if (
            interpretation.referentiality is not Referentiality.SPECIFIC_ENTITY
            and not resolved_anaphor
        ):
            continue
        is_person = interpretation.contextual_kind is ContextualKind.PERSON
        is_organization = interpretation.contextual_kind in {
            ContextualKind.ORGANIZATION,
            ContextualKind.GOVERNMENT,
        } or (
            interpretation.contextual_kind is ContextualKind.GEOPOLITICAL_ENTITY
            and interpretation.discourse_role in {DiscourseRole.ACTOR, DiscourseRole.PARTICIPANT}
        )
        if not (is_person or is_organization):
            continue
        if reference is not None and reference.status is not ReferenceStatus.RESOLVED:
            continue
        name = candidate.text
        identity = candidate.id
        if reference is not None:
            antecedents = [antecedent_by_id[x].text for x in reference.antecedent_span_ids]
            if len(antecedents) != 1:
                continue
            name = antecedents[0]
            identity = reference.antecedent_span_ids[0]
        values = grouped.setdefault(candidate.source_segment_id, [])
        values.append(
            _EligibleMention(
                label="",
                candidate=candidate,
                interpretation=interpretation,
                display_name=name,
                identity_key=identity,
                record_type="Actor" if is_person else "Organization",
            )
        )
    return {
        segment_id: tuple(
            item.__class__(
                f"c{index}",
                item.candidate,
                item.interpretation,
                item.display_name,
                item.identity_key,
                item.record_type,
            )
            for index, item in enumerate(
                sorted(values, key=lambda x: (x.candidate.start, x.candidate.end, x.candidate.id)),
                start=1,
            )
        )
        for segment_id, values in grouped.items()
    }


def _implicit_fact_draft_id(
    segment_id: str,
    subject_id: str,
    object_selector: str,
    proof: ImplicitOrganizationClassification | RoleAssignmentEvidence,
) -> str:
    return _id("sfd", segment_id, subject_id, object_selector, proof.model_dump_json())


def _source_only_drafts(
    context: _SourceContext,
    candidates: Mapping[str, tuple[_EligibleMention, ...]],
    syntax: Mapping[str, EventEntityLinguisticEvidence],
    *,
    policy_id: str | None = None,
) -> tuple[StandingFactDraft, ...]:
    """Bind existing source-only evidence through one literal/identity draft owner."""
    drafts: list[StandingFactDraft] = []
    effective_policy = policy_id or HYBRID_STANDING_FACT_POLICY_ID
    source_only = (
        _source_only_reference_mentions(context)
        if effective_policy in NATIVE_LITERAL_STANDING_FACT_POLICIES
        else {}
    )
    for segment_id, evidence in syntax.items():
        source = _segment_by_id(context, segment_id).exact_text
        copy = derive_source_copy_view(source)
        occurrences = source_occurrences(copy)
        roles = candidates.get(segment_id, ())
        organizations = {
            SourceRange(start=m.candidate.start, end=m.candidate.end, text=m.candidate.text): m
            for m in roles
            if m.record_type == "Organization"
            and m.interpretation.referentiality is Referentiality.SPECIFIC_ENTITY
        }
        receipts = tuple(
            r for r in context.native_role_candidates if r[1].source_segment_id == segment_id
        )
        if (
            segment_id in source_only
            and not roles
            and not admits_standing_fact_source_value_subject(source)
        ):
            draft = native_literal_status_draft(
                source=source,
                evidence=evidence,
                candidates=source_only[segment_id],
                receipts=receipts,
            )
            if draft is not None:
                drafts.append(draft)
        for named in roles:
            mention = named.candidate
            focus = SourceRange(start=mention.start, end=mention.end, text=mention.text)
            organization = None
            classification = None
            role_assignment = None
            if (
                named.record_type == "Organization"
                and named.interpretation.contextual_kind is ContextualKind.ORGANIZATION
                and named.interpretation.referentiality is Referentiality.SPECIFIC_ENTITY
            ):
                value = organization_class_range(source, evidence.tokens, focus)
                if value is None:
                    continue
                classification = ImplicitOrganizationClassification(
                    source_text_sha256=evidence.source_text_sha256,
                    linguistic_trace_id=evidence.trace_id,
                )
                proof: ImplicitOrganizationClassification | RoleAssignmentEvidence = classification
            elif named.record_type == "Actor" and receipts:
                role_assignment = source_role_assignment_candidate(
                    source,
                    evidence,
                    receipts,
                    focus,
                    tuple(organizations),
                    allow_leading_determiner=effective_policy
                    == DETERMINER_ROLE_STANDING_FACT_POLICY_ID,
                )
                if role_assignment is None:
                    continue
                proof = role_assignment
                value = role_assignment.target
                organization = (
                    organizations.get(role_assignment.organization)
                    if role_assignment.organization
                    else None
                )
            else:
                continue
            selector = (
                organization.label
                if organization
                else _exact_span_selector(copy, occurrences, value)
            )
            if selector is None:
                continue
            drafts.append(
                StandingFactDraft(
                    id=_implicit_fact_draft_id(segment_id, mention.id, selector, proof),
                    source_segment_id=segment_id,
                    subject_label=named.label,
                    subject_candidate_id=mention.id,
                    subject_text=focus.text,
                    subject_start=focus.start,
                    subject_end=focus.end,
                    relation_label=proof.kind,
                    relation_start=None,
                    relation_end=None,
                    implicit_classification=classification,
                    role_assignment=role_assignment,
                    object_kind=StandingFactObjectKind.ENTITY
                    if organization
                    else StandingFactObjectKind.LITERAL,
                    object_selector=selector,
                    object_mapping=StandingFactObjectMapping.EXACT_SELECTOR,
                    object_text=value.text,
                    object_start=value.start,
                    object_end=value.end,
                    object_candidate_id=organization.candidate.id if organization else None,
                    extraction_task_id=None,
                    model_run_id=None,
                )
            )
    return tuple(drafts)


def _source_only_reference_mentions(
    context: _SourceContext,
) -> dict[str, tuple[MentionCandidate, ...]]:
    selected = (
        context.selected_mention_ids & context.references.source_only_reference_candidate_ids()
    )
    groups: dict[str, list[MentionCandidate]] = defaultdict(list)
    for candidate in context.mentions.candidates:
        if candidate.id in selected:
            groups[candidate.source_segment_id].append(candidate)
    return {key: tuple(values) for key, values in groups.items()}


def native_literal_status_draft(
    *,
    source: str,
    evidence: EventEntityLinguisticEvidence,
    candidates: tuple[MentionCandidate, ...],
    receipts: tuple[PredicateArgumentCandidate, ...],
) -> StandingFactDraft | None:
    """Select one unique, complete copular frame with an exact source-only nominal subject."""
    digest = hashlib.sha256(source.encode()).hexdigest()
    if evidence.source_text_sha256 != digest:
        return None
    tokens = {token.token_id: token for token in evidence.tokens}
    copy = derive_source_copy_view(source)
    occurrences = source_occurrences(copy)
    matches: list[StandingFactDraft] = []
    for trace, receipt in receipts:
        if (
            receipt.source_segment_id != evidence.source_segment_id
            or receipt.source_text_sha256 != digest
            or receipt.linguistic_trace_id != evidence.trace_id
            or len(receipt.frames) != 1
        ):
            continue
        (frame,) = receipt.frames
        roles = {role.label: role for role in frame.roles}
        if (
            frame.status != "complete"
            or len(roles) != len(frame.roles)
            or set(roles) not in ({"ARG1", "PRED", "ARG2"}, {"ARG1", "PRED", "ARGM-NEG", "ARG2"})
        ):
            continue
        subject, predicate, value = (roles[name] for name in ("ARG1", "PRED", "ARG2"))
        if any(
            source[role.source_range.start : role.source_range.end] != role.source_range.text
            or any(token not in tokens for token in role.token_ids)
            for role in frame.roles
        ):
            continue
        if len(predicate.token_ids) != 1:
            continue
        cop = tokens[predicate.token_ids[0]]
        head = tokens.get(cop.head_token_id or "")
        if (
            cop.dependency_relation != "cop"
            or head is None
            or head.part_of_speech not in {"ADJ", "NOUN"}
            or head.token_id not in value.token_ids
        ):
            continue
        subjects = [
            tokens[token_id]
            for token_id in subject.token_ids
            if tokens[token_id].dependency_relation == "nsubj"
            and tokens[token_id].head_token_id == head.token_id
            and tokens[token_id].part_of_speech == "NOUN"
        ]
        if len(subjects) != 1:
            continue
        (nominal,) = subjects
        refs = [
            c
            for c in candidates
            if c.source_segment_id == evidence.source_segment_id
            and c.source_text_sha256 == digest
            and source[c.start : c.end] == c.text
            and subject.source_range.start <= c.start <= nominal.start
            and nominal.end <= c.end <= subject.source_range.end
        ]
        if len(refs) != 1:
            continue
        negative = roles.get("ARGM-NEG")
        relation_end = predicate.source_range.end
        if negative is not None:
            if (
                predicate.source_range.end > negative.source_range.start
                or source[predicate.source_range.end : negative.source_range.start].strip()
                or any(
                    tokens[token_id].head_token_id != head.token_id
                    for token_id in negative.token_ids
                )
            ):
                continue
            relation_end = negative.source_range.end
        relation_start = predicate.source_range.start
        if (
            subject.source_range.end > relation_start
            or relation_end > value.source_range.start
            or source[subject.source_range.end : relation_start].strip()
            or source[relation_end : value.source_range.start].strip()
        ):
            continue
        relation = SourceRange(
            start=relation_start, end=relation_end, text=source[relation_start:relation_end]
        )
        selectors = tuple(
            _exact_span_selector(copy, occurrences, span)
            for span in (subject.source_range, relation, value.source_range)
        )
        if not all(selectors):
            continue
        subject_selector, relation_selector, object_selector = selectors
        assert subject_selector and relation_selector and object_selector
        proof = NativeLiteralRoleBinding(
            reference_candidate_id=refs[0].id,
            source_text_sha256=digest,
            linguistic_trace_id=evidence.trace_id,
            predicate_argument_trace_id=trace.id,
        )
        draft = build_standing_fact_draft(
            source_segment_id=evidence.source_segment_id,
            source_text=source,
            occurrences=occurrences,
            candidates_by_label={},
            proposal=StandingFactProposal(
                subject_selector, relation_selector, StandingFactObjectKind.LITERAL, object_selector
            ),
            extraction_task_id=None,
            model_run_id=None,
            native_literal_role_binding=proof,
        )
        matches.append(draft)
    return matches[0] if len(matches) == 1 else None


def _exact_span_selector(
    copy: SourceCopyView,
    occurrences: tuple[SourceOccurrence, ...],
    value: SourceRange,
) -> str | None:
    mapped = [
        (item.occurrence_id, copy.authoritative_range(item.start, item.end)) for item in occurrences
    ]
    starts = [key for key, (start, _) in mapped if start == value.start]
    ends = [key for key, (_, end) in mapped if end == value.end]
    if len(starts) != 1 or len(ends) != 1:
        return None
    return starts[0] if starts == ends else f"{starts[0]}-{ends[0]}"


def _build_manifest(
    context: _SourceContext,
    profile: ContextModelProfile,
    prompt_bytes: bytes,
    schema: PinnedTaskSchema,
    ledger: HybridStandingFactLedger,
    tokenizer: ContextTokenizer,
    *,
    prompt_id: str,
    task_type: str,
) -> ContextManifest:
    unit = create_analysis_unit_from_retrieval_selection(
        RetrievalSelectionAnalysisUnitInput(
            representation_id=context.bundle.representation.id,
            focus_node_ids=(context.parent_plan.paragraph_node_id,),
            policy_id=HYBRID_STANDING_FACT_POLICY_ID,
            task_type=task_type,
        ),
        ledger,
    )
    planning = build_context_manifest(
        ContextManifestInput(
            analysis_unit=unit,
            model_profile=profile,
            prompt_id=prompt_id,
            prompt_bytes=prompt_bytes,
            schema_id=schema.schema_id,
            schema_bytes=schema.canonical_schema_bytes,
            renderer_version=(
                STANDING_FACT_PROPOSAL_CONTEXT_VERSION
                if task_type == "hybrid_standing_fact_proposal"
                else "hybrid_standing_fact_context_v3"
            ),
            evidence_selection_policy_id=HYBRID_MENTION_EVIDENCE_SELECTION_V1,
            source_segment_policy_id=PARAGRAPH_SEGMENT_V3,
        ),
        ledger,
        tokenizer,
    )
    if planning.manifest.status is not ContextManifestStatus.READY:
        raise ValueError(
            "HP-10 ContextManifest is not ready: "
            f"{planning.manifest.blocked_reason or planning.manifest.status.value}"
        )
    verify_context_manifest(
        planning.manifest.id,
        ledger,
        tokenizer,
        prompt_bytes,
        schema.canonical_schema_bytes,
    )
    return planning.manifest


def _execution_spec(
    manifest: ContextManifest,
    runtime: ModelTaskRuntime,
    generation: tuple[ExecutionSetting, ...],
    schema: PinnedTaskSchema,
    task_input: bytes,
) -> ModelExecutionSpec:
    rendered = render_bounded_extraction_input(manifest.rendered_input, task_input)
    return ModelExecutionSpec(
        model_profile_id=manifest.model_profile_id,
        model_identity=runtime.configured_identity,
        generation_parameters=generation,
        prompt_id=manifest.prompt_id,
        prompt_digest=manifest.prompt_digest,
        schema_id=schema.schema_id,
        schema_digest=schema.digest,
        context_manifest_id=manifest.id,
        context_manifest_digest=manifest.manifest_digest,
        rendered_input_digest=hashlib.sha256(rendered).hexdigest(),
        output_contract_version=schema.output_contract_version,
    )


def admits_standing_fact_source_value_subject(source_text: str) -> bool:
    """Admit a bounded copular-availability shape without an entity subject candidate."""
    occurrences = source_occurrences(derive_source_copy_view(source_text))
    words = tuple(item.text.casefold() for item in occurrences)
    return any(
        index > 0
        and index + 3 < len(words)
        and words[index] in {"is", "are", "was", "were"}
        and words[index + 1 : index + 3] == ("available", "at")
        for index in range(len(words) - 2)
    )


def _task_input(
    segment: SourceSegment,
    candidates: tuple[_EligibleMention, ...],
    occurrences: tuple[SourceOccurrence, ...],
) -> bytes:
    source_copy, _, _ = _validated_source_occurrence_catalog(segment.exact_text, occurrences)
    lines = [
        "task: propose_standing_facts",
        f"target_source_segment: {segment.label}",
    ]
    if source_copy_view(segment.exact_text) != segment.exact_text:
        lines.append(
            f"source_segment_text_json: {json.dumps(segment.exact_text, ensure_ascii=False)}"
        )
    lines.extend(
        (
            "candidate_catalog:",
            "label | occurrence | exact_source_text | resolved_name | kind | role",
        )
    )
    lines.extend(
        " | ".join(
            (
                item.label,
                _candidate_occurrence_selector(item.candidate, source_copy, occurrences),
                json.dumps(item.candidate.text, ensure_ascii=False),
                json.dumps(item.display_name, ensure_ascii=False),
                item.interpretation.contextual_kind.value,
                item.interpretation.discourse_role.value,
            )
        )
        for item in candidates
    )
    lines.append("word_catalog:")
    lines.extend(f"{item.occurrence_id} | {item.text}" for item in occurrences)
    return ("\n".join(lines) + "\n").encode()


def standing_fact_candidate_occurrence_selector(
    candidate: MentionCandidate,
    source_text: str,
    occurrences: tuple[SourceOccurrence, ...],
) -> str:
    """Locate one exact MentionCandidate in the model-visible occurrence catalog."""
    source_copy, _, _ = _validated_source_occurrence_catalog(source_text, occurrences)
    return _candidate_occurrence_selector(candidate, source_copy, occurrences)


def _candidate_occurrence_selector(
    candidate: MentionCandidate,
    source_copy: SourceCopyView,
    occurrences: tuple[SourceOccurrence, ...],
) -> str:
    overlapping = tuple(
        item
        for item in occurrences
        if _ranges_overlap(
            (candidate.start, candidate.end),
            source_copy.authoritative_range(item.start, item.end),
        )
    )
    if not overlapping:
        raise ValueError("standing_fact_candidate_has_no_source_occurrence")
    first = overlapping[0].occurrence_id
    last = overlapping[-1].occurrence_id
    return first if first == last else f"{first}-{last}"


def _ranges_overlap(left: tuple[int, int], right: tuple[int, int]) -> bool:
    return left[0] < right[1] and right[0] < left[1]


def _draft(
    observation: _TaskObservation,
    proposal: StandingFactProposal,
    linguistic_evidence: EventEntityLinguisticEvidence | None,
) -> StandingFactDraft:
    return build_standing_fact_draft(
        source_segment_id=observation.segment_id,
        source_text=observation.segment.exact_text,
        occurrences=observation.source_occurrences,
        candidates_by_label={item.label: item.candidate for item in observation.candidates},
        proposal=proposal,
        extraction_task_id=observation.extraction_task_id,
        model_run_id=observation.model_run_id,
        linguistic_evidence=linguistic_evidence,
    )


def build_standing_fact_draft(
    *,
    source_segment_id: str,
    source_text: str,
    occurrences: tuple[SourceOccurrence, ...],
    candidates_by_label: Mapping[str, MentionCandidate],
    proposal: StandingFactProposal,
    extraction_task_id: str | None,
    model_run_id: str | None,
    linguistic_evidence: EventEntityLinguisticEvidence | None = None,
    native_literal_role_binding: NativeLiteralRoleBinding | None = None,
) -> StandingFactDraft:
    """Map one fallible local-label proposal to exact authoritative source spans."""
    catalog = _validated_source_occurrence_catalog(source_text, occurrences)
    subject = candidates_by_label.get(proposal.subject_label)
    subject_span = (
        _resolve_standing_fact_source_span(
            source_text,
            catalog,
            proposal.subject_label,
        )
        if subject is None and proposal.subject_label.startswith("o")
        else None
    )
    object_candidate = (
        candidates_by_label.get(proposal.object_selector)
        if proposal.object_kind is StandingFactObjectKind.ENTITY
        else None
    )
    relation = _resolve_standing_fact_source_span(source_text, catalog, proposal.relation_selector)
    original_selector = None
    if (
        linguistic_evidence is not None
        and subject is not None
        and object_candidate is not None
        and subject.end
        <= relation.start
        < object_candidate.start
        < relation.end
        <= object_candidate.end
    ):
        if (
            linguistic_evidence.source_segment_id != source_segment_id
            or linguistic_evidence.source_text_sha256
            != hashlib.sha256(source_text.encode()).hexdigest()
        ):
            raise ValueError("Standing Fact linguistic evidence differs from its Source segment.")
        bound = appositive_relation_range(
            source_text,
            linguistic_evidence.tokens,
            SourceRange(start=subject.start, end=subject.end, text=subject.text),
            relation,
            SourceRange(
                start=object_candidate.start, end=object_candidate.end, text=object_candidate.text
            ),
        )
        if bound is not None and "-" in proposal.relation_selector:
            relation = bound
            original_selector = proposal.relation_selector
    object_span = None
    if proposal.object_kind is StandingFactObjectKind.LITERAL:
        selector = proposal.object_selector
        explicit_quote = selector.startswith('"') and selector.endswith('"')
        object_span = _resolve_standing_fact_source_span(
            source_text,
            catalog,
            selector[1:-1] if explicit_quote else selector,
        )
        if explicit_quote:
            start, end = object_span.start - 1, object_span.end + 1
            if not any(
                match.span() == (start, end) for match in _DOUBLE_QUOTATION.finditer(source_text)
            ):
                raise ValueError("unmatched_explicit_quotation_boundary")
            object_span = SourceRange(start=start, end=end, text=source_text[start:end])
            object_mapping = StandingFactObjectMapping.EXACT_SELECTOR
        else:
            object_span, object_mapping = _complete_post_relation_literal_object_span(
                source_text,
                relation,
                object_span,
            )
    else:
        object_mapping = StandingFactObjectMapping.EXACT_SELECTOR
    subject_text = (
        subject.text if subject is not None else subject_span.text if subject_span else None
    )
    subject_start = (
        subject.start if subject is not None else subject_span.start if subject_span else None
    )
    subject_end = subject.end if subject is not None else subject_span.end if subject_span else None
    object_text = (
        object_span.text
        if object_span is not None
        else object_candidate.text
        if object_candidate is not None
        else proposal.object_selector
    )
    object_start = (
        object_span.start
        if object_span is not None
        else object_candidate.start
        if object_candidate is not None
        else None
    )
    object_end = (
        object_span.end
        if object_span is not None
        else object_candidate.end
        if object_candidate is not None
        else None
    )
    identity_parts = (
        source_segment_id,
        proposal.subject_label,
        subject.id if subject else "",
        subject_text or "",
        str(subject_start) if subject_start is not None else "",
        str(subject_end) if subject_end is not None else "",
        relation.text,
        str(relation.start),
        str(relation.end),
        proposal.object_kind.value,
        proposal.object_selector,
        object_mapping.value,
        object_text,
        str(object_start) if object_start is not None else "",
        str(object_end) if object_end is not None else "",
        object_candidate.id if object_candidate else "",
        extraction_task_id or "",
        model_run_id or "",
        *((original_selector,) if original_selector else ()),
        *((native_literal_role_binding.model_dump_json(),) if native_literal_role_binding else ()),
    )
    return StandingFactDraft(
        id=_id("sfd", *identity_parts),
        source_segment_id=source_segment_id,
        subject_label=proposal.subject_label,
        subject_candidate_id=subject.id if subject else None,
        subject_text=subject_text,
        subject_start=subject_start,
        subject_end=subject_end,
        relation_label=relation.text,
        relation_start=relation.start,
        relation_end=relation.end,
        rebound_relation_selector=original_selector,
        native_literal_role_binding=native_literal_role_binding,
        object_kind=proposal.object_kind,
        object_selector=proposal.object_selector,
        object_mapping=object_mapping,
        object_text=object_text,
        object_start=object_start,
        object_end=object_end,
        object_candidate_id=object_candidate.id if object_candidate else None,
        extraction_task_id=extraction_task_id,
        model_run_id=model_run_id,
    )


def resolve_standing_fact_relation(
    source_text: str,
    occurrences: tuple[SourceOccurrence, ...],
    relation_selector: str,
) -> SourceRange:
    """Map one supplied occurrence selector back to exact authoritative characters."""
    return _resolve_standing_fact_source_span(
        source_text,
        _validated_source_occurrence_catalog(source_text, occurrences),
        relation_selector,
    )


def _validated_source_occurrence_catalog(
    source_text: str,
    occurrences: tuple[SourceOccurrence, ...],
) -> tuple[SourceCopyView, dict[str, SourceOccurrence], dict[str, int]]:
    """Validate one model-visible occurrence catalog for every Standing Fact selector."""
    source_copy = derive_source_copy_view(source_text)
    if occurrences != source_occurrences(source_copy):
        raise ValueError("source_occurrence_catalog_drift")
    occurrence_by_id = {item.occurrence_id: item for item in occurrences}
    if len(occurrence_by_id) != len(occurrences):
        raise ValueError("duplicate_source_occurrence")
    occurrence_order = {item.occurrence_id: ordinal for ordinal, item in enumerate(occurrences)}
    return source_copy, occurrence_by_id, occurrence_order


def _resolve_standing_fact_source_span(
    source_text: str,
    catalog: tuple[SourceCopyView, dict[str, SourceOccurrence], dict[str, int]],
    selector: str,
) -> SourceRange:
    source_copy, occurrence_by_id, occurrence_order = catalog
    start_id, separator, end_id = selector.partition("-")
    end_id = end_id if separator else start_id
    start_occurrence = occurrence_by_id.get(start_id)
    end_occurrence = occurrence_by_id.get(end_id)
    if start_occurrence is None or end_occurrence is None:
        raise ValueError("unknown_source_occurrence")
    if occurrence_order[start_id] > occurrence_order[end_id]:
        raise ValueError("reversed_source_occurrence_range")
    start, end = source_copy.authoritative_range(
        start_occurrence.start,
        end_occurrence.end,
    )
    return SourceRange(start=start, end=end, text=source_text[start:end])


def _complete_post_relation_literal_object_span(
    source_text: str,
    relation: SourceRange,
    selected_object: SourceRange,
) -> tuple[SourceRange, StandingFactObjectMapping]:
    """Complete a post-relation literal through its model-selected right boundary."""
    if selected_object.start <= relation.end:
        return selected_object, StandingFactObjectMapping.EXACT_SELECTOR
    start = relation.end
    while start < selected_object.start and source_text[start].isspace():
        start += 1
    omitted_prefix = source_text[start : selected_object.start]
    if not omitted_prefix or any(mark in omitted_prefix for mark in ';.!?"“”'):
        return selected_object, StandingFactObjectMapping.EXACT_SELECTOR
    return (
        SourceRange(
            start=start,
            end=selected_object.end,
            text=source_text[start : selected_object.end],
        ),
        StandingFactObjectMapping.COMPLETED_POST_RELATION,
    )


def build_standing_fact_proposition(
    draft: StandingFactDraft,
    source_text: str,
    evidence_target_id: str,
) -> CompleteProposition:
    """Render one complete proposition from ordered authoritative source components."""
    reasons = standing_fact_source_hold_reasons(draft, source_text)
    if reasons:
        raise ValueError(
            "Standing Fact proposition is not source-renderable: "
            + ",".join(reason.value for reason in reasons)
        )
    assert draft.subject_start is not None
    assert draft.object_end is not None
    if draft.role_assignment is not None:
        role = draft.role_assignment
        text = (
            f"The source describes {draft.subject_text} as holding the position of "
            f"{role.title.text}" + (f" with {role.organization.text}" if role.organization else "")
        )
    elif draft.implicit_classification is not None:
        text = f"The source describes {draft.subject_text} as {draft.object_text}"
    elif draft.rebound_relation_selector is not None:
        text = (
            f"The source describes {draft.subject_text} as "
            f"{draft.relation_label} {draft.object_text}"
        )
    else:
        text = source_text[draft.subject_start : draft.object_end].strip()
    if text[-1] not in ".?!":
        text += "."
    return build_complete_proposition(
        kind=PropositionKind.STANDING_ASSERTION,
        subject_record_id=draft.id,
        text=text,
        evidence_target_id=evidence_target_id,
    )


def build_standing_fact_candidate_proposition(
    draft: StandingFactDraft,
    source_text: str,
    candidate_kinds: Mapping[str, Literal["Actor", "Organization"]],
) -> StandingFactCandidateProposition:
    """Bind the existing draft selectors to their exact source text and role kinds."""
    if (
        draft.subject_start is None
        or draft.subject_end is None
        or draft.subject_text is None
        or draft.object_start is None
        or draft.object_end is None
    ):
        raise ValueError("Standing Fact candidate requires three exact source ranges.")
    subject_kind = (
        candidate_kinds.get(draft.subject_candidate_id)
        if draft.subject_candidate_id is not None
        else "literal"
    )
    object_kind = (
        candidate_kinds.get(draft.object_candidate_id)
        if draft.object_candidate_id is not None
        else "literal"
    )
    if subject_kind is None or object_kind is None:
        raise ValueError("Standing Fact candidate role lacks an eligible mention kind.")
    relation = draft.implicit_source_fact
    exact_relation = None
    if relation is None:
        assert draft.relation_start is not None and draft.relation_end is not None
        exact_relation = SourceRange(
            start=draft.relation_start, end=draft.relation_end, text=draft.relation_label
        )
    binding = relation if relation is not None else exact_relation
    assert binding is not None
    candidate = StandingFactCandidateProposition(
        draft_id=draft.id,
        source_segment_id=draft.source_segment_id,
        subject=SourceRange(
            start=draft.subject_start, end=draft.subject_end, text=draft.subject_text
        ),
        subject_kind=subject_kind,
        relation=binding,
        object=SourceRange(start=draft.object_start, end=draft.object_end, text=draft.object_text),
        object_kind=object_kind,
    )
    if any(
        source_text[span.start : span.end] != span.text
        for span in (
            candidate.subject,
            exact_relation,
            candidate.object,
            *(draft.role_assignment.source_spans if draft.role_assignment else ()),
        )
        if span is not None
    ):
        raise ValueError("Standing Fact candidate role differs from exact Source text.")
    return candidate


def _validate_qualification_bindings(
    plan: StandingFactPlan, context: _SourceContext, ledger: HybridStandingFactLedger
) -> None:
    # Retained v6 captures can omit execution rows. A new plan or available binding evidence
    # requires full closure, independently of any single trace's declared version.
    traces = tuple(trace for trace in plan.traces if trace.stage_id == _QUALIFICATION_TASK)
    requires_bound = plan.schema_version == _BOUND_STANDING_FACT_PLAN_VERSION or any(
        draft.rebound_relation_selector is not None or draft.source_derived for draft in plan.drafts
    )
    requires_rows = (
        requires_bound
        or any(trace.stage_version != "1" for trace in traces)
        or any("candidate_proposition_sha256" in trace.input for trace in plan.traces)
    )
    tasks: dict[str, ExtractionTask] = {}
    missing: set[str] = set()
    for task_id in plan.extraction_task_ids:
        task = ledger.get_extraction_task(task_id)
        if task is None:
            missing.add(task_id)
            continue
        if task.id != task_id:
            raise ValueError("Standing Fact Plan references a mismatched ExtractionTask.")
        if task.task_type == _QUALIFICATION_TASK:
            tasks[task_id] = task
            requires_rows |= "candidate_binding_sha256" in task.context_manifest_payload
    if missing and requires_rows:
        raise ValueError("Bound Standing Fact Plan references a missing ExtractionTask.")
    if any(len(trace.execution_record_ids) != 2 for trace in traces):
        raise ValueError("Standing Fact qualification requires one task and one ModelRun.")
    task_ids = {trace.execution_record_ids[0] for trace in traces}
    run_ids = {trace.execution_record_ids[1] for trace in traces}
    attempted_drafts = {
        decision.draft_id
        for decision in plan.decisions
        if decision.qualification_id is not None
        or StandingFactHoldReason.QUALIFICATION_MISSING in decision.reason_codes
    }
    if (
        task_ids != tasks.keys() | (missing & task_ids)
        or len(task_ids) != len(traces)
        or len(run_ids) != len(traces)
        or not run_ids.issubset(plan.model_run_ids)
        or len(plan.propositions) != len(traces)
        or {proposition.subject_record_id for proposition in plan.propositions} != attempted_drafts
        or any(
            qualification.extraction_task_id not in task_ids
            or qualification.model_run_id not in run_ids
            for qualification in plan.qualifications
        )
    ):
        raise ValueError("Standing Fact qualification receipts must cover the recorded attempts.")
    for trace in traces:
        task = tasks.get(trace.execution_record_ids[0])
        expected_version = (
            "2"
            if task is not None and "candidate_binding_sha256" in task.context_manifest_payload
            else "1"
        )
        if trace.stage_version != expected_version or (
            expected_version != "2"
            and (requires_bound or "candidate_proposition_sha256" in trace.input)
        ):
            raise ValueError(
                "Standing Fact qualification receipt version differs from its ExtractionTask."
            )

    bound = tuple(trace for trace in traces if trace.stage_version == "2")
    bound_task_ids = {trace.execution_record_ids[0] for trace in bound}
    runs: dict[str, ModelRun] = {}
    if requires_rows:
        for run_id in plan.model_run_ids:
            run = ledger.get_model_run(run_id)
            if run is None or run.id != run_id:
                raise ValueError("Standing Fact Plan references a missing or mismatched ModelRun.")
            if run.extraction_task_id in bound_task_ids:
                runs[run_id] = run
    if set(runs) != {trace.execution_record_ids[1] for trace in bound}:
        raise ValueError("Standing Fact qualification receipts must cover the bound ModelRuns.")
    if not bound:
        return
    manifest_id = plan.qualification_context_manifest_id
    if manifest_id is None:
        raise ValueError("Standing Fact qualification receipt requires its ContextManifest.")
    manifest = load_context_manifest(manifest_id, ledger, verified_bundle=context.bundle)
    if (
        manifest.prompt_id != HYBRID_STANDING_FACT_QUALIFICATION_PROMPT_ID
        or manifest.schema_id != HYBRID_STANDING_FACT_QUALIFICATION_SCHEMA_ID
        or manifest.representation_id != plan.representation_id
        or manifest.status is not ContextManifestStatus.READY
    ):
        raise ValueError("Standing Fact qualification ContextManifest differs from its Plan.")
    kinds: dict[str, Literal["Actor", "Organization"]] = {
        item.candidate.id: item.record_type
        for values in _eligible_candidates(context).values()
        for item in values
    }
    drafts = {draft.id: draft for draft in plan.drafts}
    propositions = {prop.subject_record_id: prop for prop in plan.propositions}
    qualifications = {item.model_run_id: item for item in plan.qualifications}
    if len(qualifications) != len(plan.qualifications):
        raise ValueError("Standing Fact qualification cannot have multiple outcomes per ModelRun.")

    seen: set[str] = set()
    target_ids: dict[str, str] = {}
    for trace in bound:
        task_id, run_id = trace.execution_record_ids
        task, run = tasks[task_id], runs[run_id]
        if len(task.input_candidate_ids) != 1:
            raise ValueError("Standing Fact qualification task must bind one draft.")
        (draft_id,) = task.input_candidate_ids
        draft, proposition = drafts.get(draft_id), propositions.get(draft_id)
        if (
            draft is None
            or proposition is None
            or draft_id in seen
            or trace.source_segment_id != draft.source_segment_id
        ):
            raise ValueError(
                "Standing Fact qualification binding has no unique matching draft and proposition."
            )
        seen.add(draft_id)
        source = _segment_by_id(context, draft.source_segment_id).exact_text
        if draft.source_segment_id not in target_ids:
            target = ledger.get_evidence_target(proposition.evidence_target_id)
            if target is None or target != _segment_evidence_target(
                context, draft.source_segment_id, target.created_at
            ):
                raise ValueError(
                    "Standing Fact qualification evidence differs from its Source segment."
                )
            target_ids[draft.source_segment_id] = target.id
        candidate = build_standing_fact_candidate_proposition(draft, source, kinds)
        expected_proposition = build_standing_fact_proposition(
            draft, source, target_ids[draft.source_segment_id]
        )
        digest = candidate.sha256
        receipt_candidate_digest = hashlib.sha256(
            _canonical_json(trace.input.get("candidate_proposition")).encode()
        ).hexdigest()
        if (
            trace.input.get("source_text") != source
            or trace.source_text_sha256 != hashlib.sha256(source.encode()).hexdigest()
            or trace.input_record_ids != tuple(sorted((draft.id, proposition.id)))
            or proposition != expected_proposition
            or trace.input.get("complete_proposition") != proposition.model_dump(mode="json")
            or receipt_candidate_digest != digest
            or trace.input.get("candidate_proposition_sha256") != digest
        ):
            raise ValueError(
                "Standing Fact qualification binding differs from its Source or draft."
            )

        task_input = _qualification_task_input(source, expected_proposition)
        rendered_digest = hashlib.sha256(
            render_bounded_extraction_input(manifest.rendered_input, task_input)
        ).hexdigest()
        spec = model_execution_spec_from_payload(
            {
                "model_profile_id": manifest.model_profile_id,
                "model_identity": run.model_identity,
                "generation_parameters": run.generation_parameters,
                "prompt_id": manifest.prompt_id,
                "prompt_digest": manifest.prompt_digest,
                "schema_id": manifest.schema_id,
                "schema_digest": manifest.schema_digest,
                "context_manifest_id": manifest.id,
                "context_manifest_digest": manifest.manifest_digest,
                "rendered_input_digest": rendered_digest,
                "output_contract_version": HYBRID_STANDING_FACT_QUALIFICATION_SCHEMA_ID,
            }
        )
        expected_task = build_bounded_extraction_task(
            _qualification_input(context, manifest, spec, task_input, draft.id, digest), manifest
        )
        if (
            task != expected_task
            or trace.input.get("rendered_task") != task_input.decode()
            or run.extraction_task_id != task.id
            or run.task_fingerprint != task.task_fingerprint
            or run.execution_spec_digest != task.execution_spec_digest
            or run.prompt_digest != manifest.prompt_digest
            or run.schema_digest != manifest.schema_digest
            or trace.configuration.get("prompt_sha256") != manifest.prompt_digest
            or trace.configuration.get("schema_sha256") != manifest.schema_digest
            or (
                run.input_admission is not None
                and run.input_admission.logical_input_digest != rendered_digest
            )
            or (
                run.execution_receipt is not None
                and run.execution_receipt.get("rendered_input_digest") != rendered_digest
            )
        ):
            raise ValueError(
                "Standing Fact qualification binding differs from its canonical ExtractionTask."
            )
        qualification = qualifications.get(run.id)
        status = (
            ExtractionStageStatus.COMPLETED
            if run.status is ModelRunStatus.SUCCEEDED
            else ExtractionStageStatus.FAILED
        )
        if (
            trace.status is not status
            or run.status.value != trace.output.get("model_run_status")
            or run.output_digest != trace.output.get("raw_output_sha256")
            or (qualification is not None) != (run.status is ModelRunStatus.SUCCEEDED)
            or trace.output.get("qualification")
            != (qualification.model_dump(mode="json") if qualification is not None else None)
            or (
                qualification is not None
                and (
                    qualification.draft_id != draft.id
                    or qualification.proposition_id != proposition.id
                    or qualification.extraction_task_id != task.id
                )
            )
        ):
            raise ValueError(
                "Standing Fact qualification receipt differs from its ModelRun outcome."
            )


def _validate_rebound_relations(plan: StandingFactPlan, context: _SourceContext) -> None:
    drafts = tuple(
        d for d in plan.drafts if d.rebound_relation_selector is not None or d.source_derived
    )
    current_native_policy = plan.policy_id in NATIVE_LITERAL_STANDING_FACT_POLICIES
    determiner_role_policy = plan.policy_id == DETERMINER_ROLE_STANDING_FACT_POLICY_ID
    if not drafts and not current_native_policy:
        return
    eligible = _eligible_candidates(context)
    syntax = _source_linguistic_evidence(
        context,
        {draft.source_segment_id for draft in drafts}
        | (set(_source_only_reference_mentions(context)) if current_native_policy else set[str]())
        | (set(eligible) if determiner_role_policy else set[str]()),
    )
    implicit_facts = {
        draft.id: draft
        for draft in _source_only_drafts(context, eligible, syntax, policy_id=plan.policy_id)
    }
    if current_native_policy and {
        d.id for d in implicit_facts.values() if d.native_literal_role_binding is not None
    } != {d.id for d in plan.drafts if d.native_literal_role_binding is not None}:
        raise ValueError("Standing Fact plan lacks its exact native literal role proof.")
    if determiner_role_policy and {
        d.id
        for d in implicit_facts.values()
        if d.role_assignment is not None and d.role_assignment.leading_determiner is not None
    } != {
        d.id
        for d in plan.drafts
        if d.role_assignment is not None and d.role_assignment.leading_determiner is not None
    }:
        raise ValueError("Standing Fact plan lacks its exact native role determiner proof.")
    decisions = {d.draft_id: d for d in plan.decisions}
    propositions = {p.subject_record_id: p for p in plan.propositions}
    semantic_decisions = {d.id: d for d in plan.proposition_decisions}
    nli_observations = {n.id: n for n in plan.nli_observations}
    changes = {c.id: c for c in plan.proposed_changes}
    for draft in drafts:
        text = _segment_by_id(context, draft.source_segment_id).exact_text
        source_digest = hashlib.sha256(text.encode()).hexdigest()
        roles = {m.label: m for m in eligible.get(draft.source_segment_id, ())}
        if draft.source_derived:
            if implicit_facts.get(draft.id) != draft:
                raise ValueError("Implicit standing fact differs from its source proof.")
        else:
            selector = draft.rebound_relation_selector
            assert selector is not None and draft.model_run_id and draft.extraction_task_id
            owners = [
                t
                for t in plan.traces
                if t.stage_id == "hybrid_standing_fact_proposal"
                and t.source_segment_id == draft.source_segment_id
                and t.source_text_sha256 == source_digest
                and t.execution_record_ids == (draft.extraction_task_id, draft.model_run_id)
            ]
            if len(owners) != 1:
                raise ValueError("Rebound Standing Fact lacks its exact source proposal.")
            proposals = owners[0].output.get("parsed_proposals")
            role_key = {
                "subject_label": draft.subject_label,
                "object_kind": draft.object_kind.value,
                "object_selector": draft.object_selector,
            }
            matching = (
                [
                    row
                    for row in proposals
                    if isinstance(row, dict) and all(row.get(k) == v for k, v in role_key.items())
                ]
                if isinstance(proposals, list)
                else []
            )
            if matching != [dict(role_key, relation_selector=selector)]:
                raise ValueError("Rebound Standing Fact proposal is missing or ambiguous.")
            replayed = build_standing_fact_draft(
                source_segment_id=draft.source_segment_id,
                source_text=text,
                occurrences=source_occurrences(derive_source_copy_view(text)),
                candidates_by_label={label: m.candidate for label, m in roles.items()},
                proposal=StandingFactProposal(
                    draft.subject_label, selector, draft.object_kind, draft.object_selector
                ),
                extraction_task_id=draft.extraction_task_id,
                model_run_id=draft.model_run_id,
                linguistic_evidence=syntax.get(draft.source_segment_id),
            )
            if replayed != draft:
                raise ValueError("Rebound Standing Fact differs from its source roles.")
        decision = decisions[draft.id]
        proposition = propositions.get(draft.id)
        semantic = semantic_decisions.get(decision.proposition_decision_id or "")
        nli = nli_observations.get(semantic.nli_observation_id or "") if semantic else None
        if nli is not None and (
            proposition is None
            or nli.proposition_id != proposition.id
            or nli.premise_sha256 != source_digest
            or nli.hypothesis_sha256 != hashlib.sha256(proposition.text.encode()).hexdigest()
        ):
            raise ValueError("Rebound Standing Fact NLI differs from the qualified proposition.")
        if decision.disposition is StandingFactDisposition.HELD:
            continue
        if proposition is None or semantic is None or nli is None:
            raise ValueError("Rebound Standing Fact pending Assertion lacks its judges.")
        if draft.source_derived:
            qualification = next(
                (q for q in plan.qualifications if q.id == decision.qualification_id), None
            )
            if qualification is None or semantic != build_proposition_decision(
                proposition_id=proposition.id,
                qwen_judgment_id=_qualification_judgment_id(qualification),
                nli_observation=nli,
                qwen_directly_supported=qualification.outcome
                is StandingFactQualificationOutcome.SUPPORTED_STANDING_FACT,
                entailment_threshold=HYBRID_STANDING_FACT_NLI_ENTAILMENT_THRESHOLD,
            ):
                raise ValueError(
                    "Implicit classification judges differ from their retained outcomes."
                )
        assertion = build_standing_fact_assertion(
            draft=draft,
            representation_id=plan.representation_id,
            subject_entity_id=_entity_id(plan.representation_id, roles[draft.subject_label])
            if draft.subject_candidate_id is not None
            else None,
            object_entity_id=_entity_id(plan.representation_id, roles[draft.object_selector])
            if draft.object_candidate_id is not None
            else None,
            source_id=context.source_id,
            evidence_target_id=proposition.evidence_target_id,
        )
        pending = [
            c.proposed_json
            for i in decision.proposed_change_ids
            if (c := changes[i]).proposed_json.get("record_type") == "Assertion"
        ]
        if (
            semantic.disposition is not PropositionDisposition.SUPPORTED
            or len(pending) != 1
            or pending[0].get("record") != assertion.model_dump(mode="json", exclude_none=True)
            or pending[0].get("hybrid_lineage")
            != _standing_fact_assertion_lineage(draft, context, proposition)
        ):
            raise ValueError("Rebound Standing Fact judges and pending Assertion disagree.")


def _qualification_input(
    context: _SourceContext,
    manifest: ContextManifest,
    execution_spec: ModelExecutionSpec,
    task_input: bytes,
    draft_id: str,
    candidate_sha256: str,
) -> BoundedExtractionInput:
    return BoundedExtractionInput(
        source_id=context.source_id,
        document_id=context.document_id,
        representation_id=context.bundle.representation.id,
        context_manifest_id=manifest.id,
        prompt_bytes=manifest.prompt_bytes,
        execution_spec=execution_spec,
        validator_version="standing_fact_qualification_output_v1",
        task_type=_QUALIFICATION_TASK,
        input_candidate_ids=(draft_id,),
        task_local_input=task_input,
        candidate_binding_sha256=candidate_sha256,
    )


def _qualification_task_input(source_text: str, proposition: CompleteProposition) -> bytes:
    return (
        "task: qualify_standing_fact\n"
        f"source_segment_text_json: {json.dumps(source_text, ensure_ascii=False)}\n"
        f"complete_proposition_json: {json.dumps(proposition.text, ensure_ascii=False)}\n"
    ).encode()


def _qualification_record(
    draft: StandingFactDraft,
    proposition: CompleteProposition,
    output: StandingFactQualificationOutput,
    extraction_task_id: str,
    model_run_id: str,
) -> StandingFactQualification:
    identifier = _id(
        "sfq",
        draft.id,
        proposition.id,
        output.outcome.value,
        output.reason,
        extraction_task_id,
        model_run_id,
    )
    return StandingFactQualification(
        id=identifier,
        draft_id=draft.id,
        proposition_id=proposition.id,
        outcome=output.outcome,
        reason=output.reason,
        extraction_task_id=extraction_task_id,
        model_run_id=model_run_id,
    )


def _qualification_judgment_id(qualification: StandingFactQualification) -> str:
    return _id("spj", "standing_fact_qualification", qualification.id)


def _semantic_hold_reasons(
    observation: _QualificationObservation | None,
) -> tuple[StandingFactHoldReason, ...]:
    if observation is None or observation.qualification is None:
        return (StandingFactHoldReason.QUALIFICATION_MISSING,)
    outcome = observation.qualification.outcome
    reasons: set[StandingFactHoldReason] = set()
    if outcome is StandingFactQualificationOutcome.EVENT_NOT_STANDING:
        reasons.add(StandingFactHoldReason.EVENT_ROUTE_REQUIRED)
    elif outcome is StandingFactQualificationOutcome.INCOMPLETE_OR_WRONG_ARGUMENTS:
        reasons.add(StandingFactHoldReason.INCOMPLETE_OR_WRONG_ARGUMENTS)
    elif outcome is StandingFactQualificationOutcome.UNSUPPORTED:
        reasons.add(StandingFactHoldReason.SEMANTICALLY_UNSUPPORTED)
    elif outcome is StandingFactQualificationOutcome.AMBIGUOUS:
        reasons.add(StandingFactHoldReason.QUALIFICATION_AMBIGUOUS)
    if outcome is StandingFactQualificationOutcome.SUPPORTED_STANDING_FACT and (
        observation.proposition_decision is None
        or observation.proposition_decision.disposition is not PropositionDisposition.SUPPORTED
    ):
        reasons.add(StandingFactHoldReason.COMPLETE_PROPOSITION_HELD)
    return tuple(sorted(reasons, key=lambda item: item.value))


def _draft_linguistic_evidence(
    context: _SourceContext, drafts: tuple[StandingFactDraft, ...]
) -> dict[str, EventEntityLinguisticEvidence]:
    return _source_linguistic_evidence(context, {draft.source_segment_id for draft in drafts})


def _source_linguistic_evidence(
    context: _SourceContext, segment_ids: set[str]
) -> dict[str, EventEntityLinguisticEvidence]:
    traces_by_segment: dict[str, list[ExtractionStageTrace]] = defaultdict(list)
    for trace in context.source_linguistic_traces:
        if trace.status is ExtractionStageStatus.COMPLETED:
            traces_by_segment[trace.source_segment_id].append(trace)
    return {
        segment_id: event_entity_linguistic_evidence_from_trace(
            traces[0], source_text=_segment_by_id(context, segment_id).exact_text
        )
        for segment_id in segment_ids
        if len(traces := traces_by_segment[segment_id]) == 1
    }


def _hold_reasons(
    draft: StandingFactDraft,
    context: _SourceContext,
    candidates_by_segment: dict[str, tuple[_EligibleMention, ...]],
    trigger_ids: tuple[str, ...],
    linguistic_evidence: EventEntityLinguisticEvidence | None = None,
) -> tuple[StandingFactHoldReason, ...]:
    if context.authored_quote_scope:
        # The quote-scope hold prevents publication, but cannot erase an
        # independently mapped Event route and its retained alternatives.
        return (
            StandingFactHoldReason.AUTHORED_QUOTE_ATTRIBUTION_REQUIRED,
            *((StandingFactHoldReason.EVENT_ROUTE_REQUIRED,) if trigger_ids else ()),
        )
    segment = _segment_by_id(context, draft.source_segment_id)
    if draft.source_derived and linguistic_evidence is None:
        return (StandingFactHoldReason.SOURCE_SPAN_MISMATCH,)
    return _standing_fact_source_hold_reasons(
        draft,
        segment.exact_text,
        trigger_ids=trigger_ids,
        linguistic_evidence=linguistic_evidence,
        mention_ranges=tuple(
            (item.candidate.start, item.candidate.end, item.candidate.id)
            for item in candidates_by_segment.get(draft.source_segment_id, ())
        ),
    )


def _draft_trigger_ids(
    draft: StandingFactDraft,
    context: _SourceContext,
    linguistic_evidence: EventEntityLinguisticEvidence | None = None,
) -> tuple[str, ...]:
    source = _segment_by_id(context, draft.source_segment_id).exact_text
    if not _source_span_matches(
        source, draft.relation_start, draft.relation_end, draft.relation_label
    ):
        return ()
    return _source_trigger_ids(
        draft,
        source,
        context.event_trigger_ranges.get(draft.source_segment_id, ()),
        linguistic_evidence,
    )


class StandingFactPublicationArchive(HybridStandingFactArchive, Protocol):
    def read_model_run_output(self, model_run_id: str) -> bytes: ...
    def read_document_entity_reconciliation_preview(self, preview_id: str) -> bytes: ...


if TYPE_CHECKING:
    from kotekomi_application.graph_patch_review import VerifiedAssertionPublication


def validate_assertion_publications(
    proposals: tuple[ProposedChange, ...],
    ledger: HybridStandingFactLedger,
    archive: StandingFactPublicationArchive,
    *,
    verified_publication: VerifiedAssertionPublication | None = None,
) -> None:
    """Verify exact Assertion members within the caller's single unchanged Ledger snapshot."""
    from kotekomi_application.document_entity_reconciliation import (
        validate_reconciled_assertion_parents,
    )

    bindings = validate_reconciled_assertion_parents(
        proposals, ledger, archive, verified_publication=verified_publication
    )
    for proposal in proposals:
        if proposal.proposed_json.get("record_type") == "Assertion":
            _validate_standing_fact_publication(
                proposal, ledger, archive, bindings.get(proposal.id)
            )


def _validate_standing_fact_publication(
    proposal: ProposedChange,
    ledger: HybridStandingFactLedger,
    archive: StandingFactPublicationArchive,
    parent: PlannedProposedChange | None,
) -> None:
    """Apply current exact-source routing without updating the historical proposal."""
    lineage = proposal.proposed_json.get("hybrid_lineage")
    if not isinstance(lineage, dict) or "hp10_standing_fact_draft_id" not in lineage:
        return

    from kotekomi_application.document_entity_reconciliation import (
        DOCUMENT_PROPOSAL_ACTIVITY_TYPE,
    )

    if is_source_derived_standing_fact_lineage(lineage):
        # HP9 validates the source-qualified parent and exact published pending payload.
        if parent is None:
            raise ValueError(
                "The implicit standing fact differs from its published exact Standing Fact binding."
            )
        return

    error = "The Standing Fact proposal no longer matches its exact retained binding."
    binding = proposal.proposed_json
    if "identity_reconciliation" in binding:
        # HP9 owns the canonical subject/object IDs. Validate its exact final
        # output and use the original qualified parent for literal source replay.
        if parent is None:
            raise ValueError(error)
        binding = parent.proposed_json
    else:
        activity = (
            ledger.get_provenance_activity(proposal.provenance_activity_id)
            if proposal.provenance_activity_id
            else None
        )
        if activity is not None and activity.activity_type == DOCUMENT_PROPOSAL_ACTIVITY_TYPE:
            raise ValueError(error)
    parent_id = lineage.get("hp7_plan_id")
    segment_id = lineage.get("source_segment_id")
    task_ids = lineage.get("extraction_task_ids")
    run_ids = lineage.get("model_run_ids")
    if (
        not isinstance(parent_id, str)
        or not isinstance(segment_id, str)
        or not isinstance(task_ids, list)
        or len(task_ids) != 1
        or not isinstance(task_ids[0], str)
        or not isinstance(run_ids, list)
        or len(run_ids) != 1
        or not isinstance(run_ids[0], str)
    ):
        raise ValueError(error)

    context = _source_context(replay_hybrid_proposal_plan(parent_id, ledger, archive))
    segment = _segment_by_id(context, segment_id)
    eligible = _eligible_candidates(context).get(segment_id, ())
    occurrences = source_occurrences(derive_source_copy_view(segment.exact_text))
    task = ledger.get_extraction_task(task_ids[0])
    run = ledger.get_model_run(run_ids[0])
    if (
        proposal.source_id != context.source_id
        or proposal.document_id != context.document_id
        or task is None
        or task.task_type != "hybrid_standing_fact_proposal"
        or task.input_candidate_ids != tuple(item.candidate.id for item in eligible)
        or task.context_manifest_payload.get("task_local_input_digest")
        != hashlib.sha256(_task_input(segment, eligible, occurrences)).hexdigest()
        or run is None
        or run.extraction_task_id != task.id
        or run.task_fingerprint != task.task_fingerprint
        or run.output_digest is None
    ):
        raise ValueError(error)

    raw = archive.read_model_run_output(run.id)
    if hashlib.sha256(raw).hexdigest() != run.output_digest:
        raise ValueError(error)
    batch = parse_standing_fact_output(raw)
    if not isinstance(batch, StandingFactProposalBatch):
        raise ValueError(error)
    syntax = _source_linguistic_evidence(context, {segment_id}).get(segment_id)
    observation = _TaskObservation(
        segment,
        segment_id,
        eligible,
        occurrences,
        task.id,
        run.id,
        run.status,
        run.output_digest,
        run.abstention_reason,
        batch,
    )
    matches: list[StandingFactDraft] = []
    for supplied in batch.proposals:
        try:
            draft = _draft(
                observation,
                supplied,
                syntax if "standing_fact_complete_proposition_id" in lineage else None,
            )
        except ValueError:
            continue
        if draft.id == lineage["hp10_standing_fact_draft_id"]:
            matches.append(draft)
    if len(matches) != 1:
        raise ValueError(error)
    (draft,) = matches

    if _draft_trigger_ids(draft, context, syntax):
        raise ValueError("This Standing Fact must be reviewed through its existing Event.")

    target = _segment_evidence_target(context, segment_id, proposal.created_at)
    proposition = build_standing_fact_proposition(draft, segment.exact_text, target.id)
    roles = {
        item.candidate.id: _entity_id(context.bundle.representation.id, item) for item in eligible
    }
    assertion = build_standing_fact_assertion(
        draft=draft,
        representation_id=context.bundle.representation.id,
        subject_entity_id=roles.get(draft.subject_candidate_id or ""),
        object_entity_id=roles.get(draft.object_candidate_id or ""),
        source_id=context.source_id,
        evidence_target_id=target.id,
    )
    if (
        lineage != _standing_fact_assertion_lineage(draft, context, proposition)
        or binding.get("stable_label") != assertion.id
        or binding.get("record") != assertion.model_dump(mode="json", exclude_none=True)
    ):
        raise ValueError(error)


def _existing_events(
    trigger_ids: tuple[str, ...],
    alternatives_by_trigger: Mapping[str, StandingFactEventAlternative],
) -> tuple[StandingFactEventAlternative, ...]:
    return tuple(
        sorted(
            (alternatives_by_trigger[key] for key in trigger_ids if key in alternatives_by_trigger),
            key=lambda item: item.event_id,
        )
    )


def _intersecting_trigger_ids(
    draft: StandingFactDraft, trigger_ranges: tuple[tuple[int, int, str], ...]
) -> tuple[str, ...]:
    if draft.relation_start is None or draft.relation_end is None:
        return ()
    return tuple(
        trigger_id
        for start, end, trigger_id in trigger_ranges
        if _ranges_overlap((draft.relation_start, draft.relation_end), (start, end))
    )


def _source_trigger_ids(
    draft: StandingFactDraft,
    source_text: str,
    trigger_ranges: tuple[tuple[int, int, str], ...],
    linguistic_evidence: EventEntityLinguisticEvidence | None,
) -> tuple[str, ...]:
    direct = _intersecting_trigger_ids(draft, trigger_ranges)
    if (
        direct
        or not trigger_ranges
        or linguistic_evidence is None
        or draft.object_kind is not StandingFactObjectKind.LITERAL
        or draft.object_start is None
        or draft.object_end is None
        or draft.relation_start is None
        or draft.relation_end is None
        or draft.relation_end > draft.object_start
        or not _source_span_matches(
            source_text, draft.relation_start, draft.relation_end, draft.relation_label
        )
        or not _source_span_matches(
            source_text, draft.object_start, draft.object_end, draft.object_text
        )
    ):
        return direct
    # A nominal subject cannot serve as the relation while its actual Event
    # predicate is mapped as the first token of a literal object.
    _validate_draft_linguistic_source(draft, source_text, linguistic_evidence)
    tokens = linguistic_evidence.tokens
    nominal = trigger_head_token(draft.relation_start, draft.relation_end, tokens)
    if (
        nominal is None
        or (nominal.start, nominal.end) != (draft.relation_start, draft.relation_end)
        or nominal.dependency_relation != "nsubj"
        or nominal.part_of_speech not in {"NOUN", "PROPN"}
    ):
        return ()
    predicate = next((token for token in tokens if token.token_id == nominal.head_token_id), None)
    if (
        predicate is None
        or predicate.part_of_speech != "VERB"
        or predicate.sentence_id != nominal.sentence_id
        or predicate.start != draft.object_start
        or predicate.end > draft.object_end
    ):
        return ()
    return tuple(
        trigger_id
        for start, end, trigger_id in trigger_ranges
        if (start, end) == (predicate.start, predicate.end)
    )


def _validate_draft_linguistic_source(
    draft: StandingFactDraft, source_text: str, evidence: EventEntityLinguisticEvidence
) -> None:
    if (
        evidence.source_segment_id != draft.source_segment_id
        or evidence.source_text_sha256 != hashlib.sha256(source_text.encode()).hexdigest()
    ):
        raise ValueError("Standing Fact linguistic evidence differs from its Source segment.")


def standing_fact_source_hold_reasons(
    draft: StandingFactDraft,
    source_text: str,
    *,
    event_trigger_ranges: tuple[tuple[int, int, str], ...] = (),
    mention_ranges: tuple[tuple[int, int, str], ...] = (),
    linguistic_evidence: EventEntityLinguisticEvidence | None = None,
) -> tuple[StandingFactHoldReason, ...]:
    """Apply only source and identity checks before independent semantic qualification."""
    return _standing_fact_source_hold_reasons(
        draft,
        source_text,
        trigger_ids=_source_trigger_ids(
            draft, source_text, event_trigger_ranges, linguistic_evidence
        ),
        mention_ranges=mention_ranges,
        linguistic_evidence=linguistic_evidence,
    )


def _standing_fact_source_hold_reasons(
    draft: StandingFactDraft,
    source_text: str,
    *,
    trigger_ids: tuple[str, ...],
    mention_ranges: tuple[tuple[int, int, str], ...],
    linguistic_evidence: EventEntityLinguisticEvidence | None = None,
) -> tuple[StandingFactHoldReason, ...]:
    if draft.role_assignment is not None:
        proof = draft.role_assignment
        if (
            draft.subject_start is None
            or draft.subject_end is None
            or draft.subject_text is None
            or not _source_span_matches(
                source_text, draft.subject_start, draft.subject_end, draft.subject_text
            )
            or proof.source_text_sha256 != hashlib.sha256(source_text.encode()).hexdigest()
            or not (
                draft.subject_end <= proof.description.start
                or proof.description.end <= draft.subject_start
            )
            or any(source_text[span.start : span.end] != span.text for span in proof.source_spans)
            or (
                linguistic_evidence is not None
                and (
                    proof.linguistic_trace_id != linguistic_evidence.trace_id
                    or proof.source_text_sha256 != linguistic_evidence.source_text_sha256
                )
            )
        ):
            return (StandingFactHoldReason.SOURCE_SPAN_MISMATCH,)
        return ()
    if draft.implicit_classification is not None:
        if (
            draft.subject_end is None
            or draft.object_start is None
            or draft.subject_end > draft.object_start
            or not _source_span_matches(
                source_text, draft.subject_start, draft.subject_end, draft.subject_text
            )
            or not _source_span_matches(
                source_text, draft.object_start, draft.object_end, draft.object_text
            )
            or draft.implicit_classification.source_text_sha256
            != hashlib.sha256(source_text.encode()).hexdigest()
        ):
            return (StandingFactHoldReason.SOURCE_SPAN_MISMATCH,)
        # Rendering is pure. The production admission and cold Plan replay own
        # the retained syntax proof, while a caller with syntax must match it.
        if linguistic_evidence is None:
            return ()
        if (
            draft.implicit_classification.linguistic_trace_id != linguistic_evidence.trace_id
            or linguistic_evidence.source_text_sha256
            != draft.implicit_classification.source_text_sha256
        ):
            return (StandingFactHoldReason.SOURCE_SPAN_MISMATCH,)
        assert draft.subject_start is not None and draft.subject_text is not None
        assert draft.subject_end is not None and draft.object_end is not None
        focus = SourceRange(
            start=draft.subject_start, end=draft.subject_end, text=draft.subject_text
        )
        value = organization_class_range(source_text, linguistic_evidence.tokens, focus)
        if value != SourceRange(
            start=draft.object_start, end=draft.object_end, text=draft.object_text
        ):
            return (StandingFactHoldReason.SOURCE_SPAN_MISMATCH,)
        return ()
    assert draft.relation_start is not None and draft.relation_end is not None
    reasons: set[StandingFactHoldReason] = set()
    if draft.subject_label.startswith("c") and draft.subject_candidate_id is None:
        reasons.add(StandingFactHoldReason.UNKNOWN_SUBJECT)
    elif not _source_span_matches(
        source_text,
        draft.subject_start,
        draft.subject_end,
        draft.subject_text,
    ):
        reasons.add(StandingFactHoldReason.SOURCE_SPAN_MISMATCH)
    if not _source_span_matches(
        source_text,
        draft.relation_start,
        draft.relation_end,
        draft.relation_label,
    ):
        reasons.add(StandingFactHoldReason.SOURCE_SPAN_MISMATCH)
    if draft.object_kind is StandingFactObjectKind.ENTITY:
        if draft.object_candidate_id is None:
            reasons.add(StandingFactHoldReason.UNKNOWN_ENTITY_OBJECT)
        elif draft.object_candidate_id == draft.subject_candidate_id:
            reasons.add(StandingFactHoldReason.SELF_RELATION)
        elif not _source_span_matches(
            source_text,
            draft.object_start,
            draft.object_end,
            draft.object_text,
        ):
            reasons.add(StandingFactHoldReason.SOURCE_SPAN_MISMATCH)
    else:
        if draft.object_text not in source_text:
            reasons.add(StandingFactHoldReason.LITERAL_NOT_IN_SOURCE)
        elif not _source_span_matches(
            source_text,
            draft.object_start,
            draft.object_end,
            draft.object_text,
        ):
            reasons.add(StandingFactHoldReason.SOURCE_SPAN_MISMATCH)
        elif _cuts_quotation_boundary(
            source_text, draft.object_start, draft.object_end, relation_start=draft.relation_start
        ):
            reasons.add(StandingFactHoldReason.PARTIAL_QUOTATION_BOUNDARY)
        elif (
            draft.object_selector.startswith('"')
            and draft.object_start is not None
            and source_text[draft.relation_end : draft.object_start].strip()
        ):
            reasons.add(StandingFactHoldReason.INCOMPLETE_OR_WRONG_ARGUMENTS)
    if (
        draft.subject_end is not None
        and draft.object_start is not None
        and not (
            draft.subject_end <= draft.relation_start and draft.relation_end <= draft.object_start
        )
    ):
        reasons.add(StandingFactHoldReason.PROPOSITION_NOT_SOURCE_ORDERED)
    if any(
        draft.relation_start < mention_end and mention_start < draft.relation_end
        for mention_start, mention_end, _ in mention_ranges
    ):
        reasons.add(StandingFactHoldReason.RELATION_OVERLAPS_MENTION)
    if trigger_ids:
        reasons.add(StandingFactHoldReason.EVENT_ROUTE_REQUIRED)
    if not reasons and linguistic_evidence is not None:
        _validate_draft_linguistic_source(draft, source_text, linguistic_evidence)
        assert draft.subject_start is not None and draft.subject_end is not None
        if selects_subject_possessor(
            linguistic_evidence.tokens,
            predicate_bounds=(draft.relation_start, draft.relation_end),
            selected_bounds=(draft.subject_start, draft.subject_end),
        ):
            reasons.add(StandingFactHoldReason.SUBJECT_IS_POSSESSIVE_MODIFIER)
    return tuple(sorted(reasons, key=lambda item: item.value))


def _cuts_quotation_boundary(
    source: str, start: int | None, end: int | None, *, relation_start: int
) -> bool:
    if start is None or end is None:
        return False
    for match in _DOUBLE_QUOTATION.finditer(source):
        left, right = match.span()
        if not _ranges_overlap((left, right), (start, end)):
            continue
        if start <= left and right <= end:
            continue
        # An object inside quotes that begin after the relation selects part of a quoted value.
        if relation_start <= left or start <= left + 1 or end >= right - 1:
            return True
    return source[max(0, start - 1) : start] in {'"', "“"} or source[end : end + 1] in {'"', "”"}


def _source_span_matches(
    source_text: str,
    start: int | None,
    end: int | None,
    expected_text: str | None,
) -> bool:
    return (
        start is not None
        and end is not None
        and expected_text is not None
        and 0 <= start < end <= len(source_text)
        and source_text[start:end] == expected_text
    )


def _rewrapped_parent_changes(
    parent: HybridProposalPlan,
    provenance_id: str,
) -> dict[str, PlannedProposedChange]:
    changes: dict[str, PlannedProposedChange] = {}
    for old in parent.proposed_changes:
        proposed_json = cast(dict[str, JsonValue], json.loads(_canonical_json(old.proposed_json)))
        record = proposed_json.get("record")
        if not isinstance(record, dict) or not isinstance(record.get("id"), str):
            raise ValueError("HP-10 parent proposal lacks a typed record identity.")
        record_id = cast(str, record["id"])
        change = _planned_change(
            provenance_id,
            old.source_id,
            old.document_id,
            proposed_json,
        )
        prior = changes.get(record_id)
        if prior is not None and prior.proposed_json != change.proposed_json:
            raise ValueError("HP-10 parent repeats one record with conflicting bodies.")
        changes[record_id] = change
    return changes


def build_standing_fact_assertion(
    *,
    draft: StandingFactDraft,
    representation_id: str,
    subject_entity_id: str | None,
    object_entity_id: str | None,
    source_id: str,
    evidence_target_id: str,
) -> ProposedAssertion:
    """Build one source-report Assertion from a source-valid Standing Fact decision."""
    literal_subject = draft.subject_label.startswith("o")
    if literal_subject:
        if subject_entity_id is not None or draft.subject_text is None:
            raise ValueError("A literal Standing Fact subject cannot resolve to an entity.")
    elif subject_entity_id is None:
        raise ValueError("An entity Standing Fact subject requires a resolved entity.")
    if draft.object_kind is StandingFactObjectKind.ENTITY:
        if object_entity_id is None:
            raise ValueError("An entity Standing Fact object requires a resolved entity.")
        object_value = None
    else:
        if object_entity_id is not None:
            raise ValueError("A literal Standing Fact object cannot resolve to an entity.")
        object_value = draft.object_text
    subject_key = subject_entity_id or draft.subject_text
    assert subject_key is not None
    return ProposedAssertion(
        id=_id(
            "ast",
            representation_id,
            subject_key,
            draft.relation_label,
            object_entity_id or draft.object_text,
            *((draft.role_assignment.title.text,) if draft.role_assignment else ()),
            evidence_target_id,
        ),
        assertion_type=AssertionType.SOURCE_CLAIM,
        epistemic_scope=EpistemicScope.SOURCE_REPORT,
        subject_entity_id=subject_entity_id,
        subject_value=draft.subject_text if literal_subject else None,
        relation_label=draft.relation_label,
        object_entity_id=object_entity_id,
        object_value=object_value,
        qualifiers={"role_title": draft.role_assignment.title.text}
        if draft.role_assignment
        else {},
        source_authority=SourceAuthority.UNKNOWN,
        attribution_basis=AttributionBasis.REPORTED_BY_SOURCE,
        source_ids=(source_id,),
        evidence_target_ids=(evidence_target_id,),
    )


def _standing_fact_changes(
    *,
    draft: StandingFactDraft,
    proposition: CompleteProposition,
    candidates_by_id: dict[str, _EligibleMention],
    evidence: tuple[EvidenceTarget, EvidenceValidationAttempt],
    context: _SourceContext,
    provenance_activity_id: str,
    existing_record_ids: set[str],
) -> dict[str, PlannedProposedChange]:
    subject = (
        candidates_by_id[draft.subject_candidate_id]
        if draft.subject_candidate_id is not None
        else None
    )
    subject_id = (
        _entity_id(context.bundle.representation.id, subject) if subject is not None else None
    )
    object_id: str | None = None
    object_candidate: _EligibleMention | None = None
    if draft.object_candidate_id is not None:
        object_candidate = candidates_by_id[draft.object_candidate_id]
        object_id = _entity_id(context.bundle.representation.id, object_candidate)
    target, attempt = evidence
    if proposition.subject_record_id != draft.id or proposition.evidence_target_id != target.id:
        raise ValueError("Standing Fact Assertion differs from the qualified proposition.")
    assertion = build_standing_fact_assertion(
        draft=draft,
        representation_id=context.bundle.representation.id,
        subject_entity_id=subject_id,
        object_entity_id=object_id,
        source_id=context.source_id,
        evidence_target_id=target.id,
    )
    additions: dict[str, PlannedProposedChange] = {}
    entity_candidates = tuple(
        candidate for candidate in (subject, object_candidate) if candidate is not None
    )
    for candidate in entity_candidates:
        record_id = _entity_id(context.bundle.representation.id, candidate)
        if record_id in existing_record_ids or record_id in additions:
            continue
        additions[record_id] = _entity_change(
            candidate,
            context,
            provenance_activity_id,
            draft,
        )
    assertion_json = cast(
        dict[str, JsonValue], assertion.model_dump(mode="json", exclude_none=True)
    )
    lineage = _standing_fact_assertion_lineage(draft, context, proposition)
    additions[assertion.id] = _planned_change(
        provenance_activity_id,
        context.source_id,
        context.document_id,
        {
            "record_type": "Assertion",
            "stable_label": assertion.id,
            "record": assertion_json,
            "evidence_links": [
                {
                    "evidence_target_id": target.id,
                    "validation_attempt_id": attempt.id,
                    "role": "direct_support",
                    "polarity": EvidencePolarity.SUPPORTS.value,
                    "necessity": EvidenceNecessity.REQUIRED.value,
                }
            ],
            "hybrid_lineage": lineage,
        },
    )
    return additions


def _entity_change(
    candidate: _EligibleMention,
    context: _SourceContext,
    provenance_id: str,
    draft: StandingFactDraft,
) -> PlannedProposedChange:
    record_id = _entity_id(context.bundle.representation.id, candidate)
    if candidate.record_type == "Actor":
        record = Actor(id=record_id, name=candidate.display_name)
    else:
        record = Organization(
            id=record_id,
            name=candidate.display_name,
            organization_type=candidate.interpretation.contextual_kind.value,
        )
    return _planned_change(
        provenance_id,
        context.source_id,
        context.document_id,
        {
            "record_type": candidate.record_type,
            "stable_label": record_id,
            "record": cast(
                dict[str, JsonValue],
                record.model_dump(mode="json", exclude={"created_at", "updated_at"}),
            ),
            "evidence": _candidate_evidence_json(candidate, context),
            "hybrid_lineage": {
                **_lineage_json(draft, context),
                "mention_candidate_id": candidate.candidate.id,
                "mention_interpretation_ids": [candidate.interpretation.id],
            },
        },
    )


def _segment_evidence_target(
    context: _SourceContext, segment_id: str, recorded_at: datetime
) -> EvidenceTarget:
    segment = _segment_by_id(context, segment_id)
    node = next(x for x in context.bundle.nodes if x.id == context.parent_plan.paragraph_node_id)
    view = next(x for x in context.bundle.text_views if x.id == node.text_view_id)
    start = node.start_char + segment.start_char
    end = node.start_char + segment.end_char
    return EvidenceTarget(
        id=_id(
            "etg",
            context.bundle.representation.id,
            view.id,
            segment_id,
            str(start),
            str(end),
            segment.exact_text,
        ),
        source_id=context.source_id,
        document_id=context.document_id,
        representation_id=context.bundle.representation.id,
        text_view_id=view.id,
        text_view_digest=view.content_digest,
        start_char=start,
        end_char=end,
        exact_text=segment.exact_text,
        normalization_policy=view.normalization_policy,
        prefix_text=view.text[max(0, start - 32) : start],
        suffix_text=view.text[end : min(len(view.text), end + 32)],
        node_ids=(node.id,),
        pdf_region_ids=node.source_region_ids,
        created_at=recorded_at,
    )


def _prepare_segment_evidence(
    context: _SourceContext,
    segment_id: str,
    recorded_at: datetime,
    ledger: HybridStandingFactLedger,
) -> tuple[EvidenceTarget, EvidenceValidationAttempt]:
    target = _segment_evidence_target(context, segment_id, recorded_at)
    existing = ledger.get_evidence_target(target.id)
    if existing is not None:
        if _without_time(existing) != _without_time(target):
            raise ValueError("HP-10 conflicts with an existing EvidenceTarget.")
        target = existing
    validate_evidence_target_record(target, ledger)
    attempt = EvidenceValidationAttempt(
        id=_id("eva", target.id, HYBRID_STANDING_FACT_EVIDENCE_VALIDATOR),
        evidence_target_id=target.id,
        target_digest=canonical_evidence_target_digest(target),
        validator_version=HYBRID_STANDING_FACT_EVIDENCE_VALIDATOR,
        status=EvidenceValidationAttemptStatus.SUCCEEDED,
        attempted_at=recorded_at,
    )
    existing_attempt = ledger.get_evidence_validation_attempt(attempt.id)
    if existing_attempt is not None:
        if _without_time(existing_attempt) != _without_time(attempt):
            raise ValueError("HP-10 conflicts with an EvidenceValidationAttempt.")
        attempt = existing_attempt
    if existing is None:
        ledger.save_evidence_target(target)
    if existing_attempt is None:
        ledger.save_evidence_validation_attempt(attempt)
    replay = verify_evidence_target(target, attempt, ledger)
    if not replay.valid:
        raise ValueError(f"HP-10 EvidenceTarget replay failed: {replay.error_message}")
    return target, attempt


def _trace(
    observation: _TaskObservation,
    drafts: tuple[StandingFactDraft, ...],
    decisions: tuple[StandingFactDecision, ...],
    mapping_rejections: tuple[_MappingRejection, ...],
    prompt_bytes: bytes,
    schema: PinnedTaskSchema,
) -> ExtractionStageTrace:
    selected_drafts = tuple(x for x in drafts if x.model_run_id == observation.model_run_id)
    selected_ids = {x.id for x in selected_drafts}
    selected_decisions = tuple(x for x in decisions if x.draft_id in selected_ids)
    batch = observation.batch
    status = (
        ExtractionStageStatus.COMPLETED
        if observation.model_status in {ModelRunStatus.SUCCEEDED, ModelRunStatus.ABSTAINED}
        else ExtractionStageStatus.FAILED
    )
    return build_extraction_stage_trace(
        trace_run_id=f"standing_fact:{observation.segment_id}",
        ordinal=0,
        stage_id="hybrid_standing_fact_proposal",
        stage_version=HYBRID_STANDING_FACT_POLICY_ID,
        producer_id="qwen2.5",
        source_segment_id=observation.segment_id,
        source_text_sha256=hashlib.sha256(observation.segment.exact_text.encode()).hexdigest(),
        input_record_ids=tuple(sorted(x.candidate.id for x in observation.candidates)),
        execution_record_ids=(observation.extraction_task_id, observation.model_run_id),
        configuration={
            "prompt_sha256": hashlib.sha256(prompt_bytes).hexdigest(),
            "schema_sha256": schema.digest,
        },
        input_payload={
            "rendered_task": _task_input(
                observation.segment,
                observation.candidates,
                observation.source_occurrences,
            ).decode(),
            "source_segment_text": observation.segment.exact_text,
            "candidate_catalog": [
                {
                    "label": x.label,
                    "candidate_id": x.candidate.id,
                    "occurrence_selector": standing_fact_candidate_occurrence_selector(
                        x.candidate,
                        observation.segment.exact_text,
                        observation.source_occurrences,
                    ),
                    "exact_text": x.candidate.text,
                    "display_name": x.display_name,
                    "contextual_kind": x.interpretation.contextual_kind.value,
                    "discourse_role": x.interpretation.discourse_role.value,
                }
                for x in observation.candidates
            ],
        },
        output_payload={
            "model_run_id": observation.model_run_id,
            "model_run_status": observation.model_status.value,
            "raw_output_sha256": observation.raw_output_sha256,
            "abstention_reason": observation.abstention_reason,
            "parsed_proposals": [
                {
                    "subject_label": x.subject_label,
                    "relation_selector": x.relation_selector,
                    "object_kind": x.object_kind.value,
                    "object_selector": x.object_selector,
                }
                for x in (batch.proposals if batch else ())
            ],
            "line_rejections": [
                {
                    "line_number": x.line_number,
                    "raw_line": x.raw_line,
                    "reason": x.reason,
                }
                for x in (batch.rejections if batch else ())
            ],
            "mapping_rejections": [
                {
                    "proposal": {
                        "subject_label": item.proposal.subject_label,
                        "relation_selector": item.proposal.relation_selector,
                        "object_kind": item.proposal.object_kind.value,
                        "object_selector": item.proposal.object_selector,
                    },
                    "reason": item.reason,
                }
                for item in mapping_rejections
            ],
            "mapped_drafts": [x.model_dump(mode="json") for x in selected_drafts],
            "decisions": [x.model_dump(mode="json") for x in selected_decisions],
        },
        status=status,
        diagnostics=(
            ()
            if status is ExtractionStageStatus.COMPLETED
            else (f"model_run_{observation.model_status.value}",)
        ),
    )


def _qualification_traces(
    observation: _QualificationObservation,
    prompt_bytes: bytes,
    schema: PinnedTaskSchema,
) -> tuple[ExtractionStageTrace, ExtractionStageTrace]:
    qualification = observation.qualification
    qwen_status = (
        ExtractionStageStatus.COMPLETED
        if qualification is not None and observation.model_status is ModelRunStatus.SUCCEEDED
        else ExtractionStageStatus.FAILED
    )
    qwen = build_extraction_stage_trace(
        trace_run_id=f"standing_fact_qualification:{observation.draft.id}",
        ordinal=0,
        stage_id=_QUALIFICATION_TASK,
        stage_version="2",
        producer_id="qwen2.5",
        source_segment_id=observation.draft.source_segment_id,
        source_text_sha256=hashlib.sha256(observation.source_text.encode()).hexdigest(),
        input_record_ids=tuple(sorted((observation.draft.id, observation.proposition.id))),
        execution_record_ids=(observation.extraction_task_id, observation.model_run_id),
        configuration={
            "prompt_sha256": hashlib.sha256(prompt_bytes).hexdigest(),
            "schema_sha256": schema.digest,
        },
        input_payload={
            "source_text": observation.source_text,
            "complete_proposition": observation.proposition.model_dump(mode="json"),
            "candidate_proposition": observation.candidate.model_dump(mode="json"),
            "candidate_proposition_sha256": observation.candidate_sha256,
            "rendered_task": observation.rendered_task.decode(),
        },
        output_payload={
            "model_run_status": observation.model_status.value,
            "raw_output_sha256": observation.raw_output_sha256,
            "qualification": qualification.model_dump(mode="json") if qualification else None,
        },
        status=qwen_status,
        diagnostics=(
            () if qwen_status is ExtractionStageStatus.COMPLETED else ("missing_qualification",)
        ),
    )
    nli = observation.nli_observation
    proposition_decision = observation.proposition_decision
    nli_status = (
        ExtractionStageStatus.COMPLETED
        if nli is not None and proposition_decision is not None
        else ExtractionStageStatus.FAILED
    )
    challenger = build_extraction_stage_trace(
        trace_run_id=f"standing_fact_qualification:{observation.draft.id}",
        ordinal=1,
        stage_id="standing_fact_nli_challenge",
        stage_version="1",
        producer_id=nli.model_id if nli is not None else "deberta-nli",
        source_segment_id=observation.draft.source_segment_id,
        source_text_sha256=hashlib.sha256(observation.source_text.encode()).hexdigest(),
        parent_trace_ids=(qwen.id,),
        input_record_ids=(observation.proposition.id,),
        configuration={
            "entailment_threshold": HYBRID_STANDING_FACT_NLI_ENTAILMENT_THRESHOLD,
        },
        input_payload={
            "premise": observation.source_text,
            "hypothesis": observation.proposition.text,
        },
        output_payload={
            "nli_observation": nli.model_dump(mode="json") if nli else None,
            "nli_error": observation.nli_error,
            "proposition_decision": (
                proposition_decision.model_dump(mode="json")
                if proposition_decision is not None
                else None
            ),
        },
        status=nli_status,
        diagnostics=() if nli_status is ExtractionStageStatus.COMPLETED else ("nli_unavailable",),
    )
    return qwen, challenger


def _build_plan(
    *,
    context: _SourceContext,
    manifest: ContextManifest | None,
    provenance_activity_id: str,
    drafts: tuple[StandingFactDraft, ...],
    propositions: tuple[CompleteProposition, ...],
    qualifications: tuple[StandingFactQualification, ...],
    nli_observations: tuple[NliObservation, ...],
    proposition_decisions: tuple[PropositionDecision, ...],
    decisions: tuple[StandingFactDecision, ...],
    observations: tuple[_TaskObservation, ...],
    qualification_observations: tuple[_QualificationObservation, ...],
    traces: tuple[ExtractionStageTrace, ...],
    proposed_changes: tuple[PlannedProposedChange, ...],
    diagnostics: tuple[str, ...],
    qualification_manifest: ContextManifest | None,
) -> StandingFactPlan:
    extraction_task_ids = tuple(
        sorted(
            (
                *(x.extraction_task_id for x in observations),
                *(x.extraction_task_id for x in qualification_observations),
            )
        )
    )
    model_run_ids = tuple(
        sorted(
            (
                *(x.model_run_id for x in observations),
                *(x.model_run_id for x in qualification_observations),
            )
        )
    )
    payload = cast(
        dict[str, JsonValue],
        {
            "schema_version": _BOUND_STANDING_FACT_PLAN_VERSION,
            "parent_plan_id": context.parent_plan.id,
            "parent_plan_sha256": hashlib.sha256(
                canonical_hybrid_proposal_plan_bytes(context.parent_plan)
            ).hexdigest(),
            "mention_preview_id": context.mentions.id,
            "mention_preview_sha256": context.mention_preview_sha256,
            "reference_preview_id": context.references.id,
            "reference_preview_sha256": context.reference_preview_sha256,
            "representation_id": context.bundle.representation.id,
            "paragraph_node_id": context.parent_plan.paragraph_node_id,
            "context_manifest_id": manifest.id if manifest else None,
            "qualification_context_manifest_id": (
                qualification_manifest.id if qualification_manifest else None
            ),
            "policy_id": HYBRID_STANDING_FACT_POLICY_ID,
            "provenance_activity_id": provenance_activity_id,
            "drafts": [cast(JsonValue, x.model_dump(mode="json")) for x in drafts],
            "propositions": [cast(JsonValue, x.model_dump(mode="json")) for x in propositions],
            "qualifications": [cast(JsonValue, x.model_dump(mode="json")) for x in qualifications],
            "nli_observations": [
                cast(JsonValue, x.model_dump(mode="json")) for x in nli_observations
            ],
            "proposition_decisions": [
                cast(JsonValue, x.model_dump(mode="json")) for x in proposition_decisions
            ],
            "decisions": [cast(JsonValue, x.model_dump(mode="json")) for x in decisions],
            "extraction_task_ids": list(extraction_task_ids),
            "model_run_ids": list(model_run_ids),
            "traces": [cast(JsonValue, x.model_dump(mode="json")) for x in traces],
            "proposed_changes": [
                cast(JsonValue, x.model_dump(mode="json")) for x in proposed_changes
            ],
            "terminal_status": (
                StandingFactPlanStatus.PARTIAL.value
                if diagnostics
                else StandingFactPlanStatus.COMPLETE.value
            ),
            "diagnostics": list(diagnostics),
        },
    )
    return StandingFactPlan.model_validate_json(
        _canonical_json({**payload, "id": _content_id("sfp", payload)})
    )


def _diagnostics(
    observations: list[_TaskObservation],
    decisions: list[StandingFactDecision],
) -> tuple[str, ...]:
    values = {
        f"standing_fact_task_failed:{x.segment_id}:{x.model_status.value}"
        for x in observations
        if x.model_status not in {ModelRunStatus.SUCCEEDED, ModelRunStatus.ABSTAINED}
    }
    values.update(
        f"standing_fact_line_rejected:{x.segment_id}:{rejection.line_number}:{rejection.reason}"
        for x in observations
        if x.batch is not None
        for rejection in x.batch.rejections
    )
    values.update(
        f"standing_fact_held:{x.draft_id}:{reason.value}"
        for x in decisions
        for reason in x.reason_codes
    )
    return tuple(sorted(values))


def _candidate_evidence_json(
    candidate: _EligibleMention,
    context: _SourceContext,
) -> dict[str, JsonValue]:
    segment = _segment_by_id(context, candidate.candidate.source_segment_id)
    node = next(x for x in context.bundle.nodes if x.id == context.parent_plan.paragraph_node_id)
    view = next(x for x in context.bundle.text_views if x.id == node.text_view_id)
    start = node.start_char + segment.start_char + candidate.candidate.start
    end = node.start_char + segment.start_char + candidate.candidate.end
    if view.text[start:end] != candidate.candidate.text:
        raise ValueError("HP-10 candidate evidence does not replay exact source characters.")
    return {
        "source_id": context.source_id,
        "document_id": context.document_id,
        "selector_type": "pinned_text",
        "exact_text": candidate.candidate.text,
        "prefix_text": view.text[max(0, start - 32) : start],
        "suffix_text": view.text[end : min(len(view.text), end + 32)],
        "location": {
            "representation_id": context.bundle.representation.id,
            "text_view_id": view.id,
            "start_char": start,
            "end_char": end,
            "node_ids": [node.id],
        },
    }


def is_source_derived_standing_fact_lineage(lineage: Mapping[str, JsonValue]) -> bool:
    return any(
        key in lineage
        for key in ("implicit_classification", "role_assignment", "native_literal_role_binding")
    )


def _standing_fact_proposition_lineage_required(draft: StandingFactDraft) -> bool:
    """Retain the existing source-derived/rebound assertion byte contract."""
    return draft.rebound_relation_selector is not None or draft.source_derived


def _standing_fact_assertion_lineage(
    draft: StandingFactDraft, context: _SourceContext, proposition: CompleteProposition
) -> dict[str, JsonValue]:
    lineage = _lineage_json(draft, context)
    if _standing_fact_proposition_lineage_required(draft):
        lineage["standing_fact_complete_proposition_id"] = proposition.id
    return lineage


def _lineage_json(
    draft: StandingFactDraft,
    context: _SourceContext,
) -> dict[str, JsonValue]:
    return {
        "hp1_preview_id": context.mentions.id,
        "hp2_preview_id": context.references.id,
        "hp7_plan_id": context.parent_plan.id,
        "hp10_standing_fact_draft_id": draft.id,
        "source_segment_id": draft.source_segment_id,
        "model_run_ids": [draft.model_run_id] if draft.model_run_id is not None else [],
        "extraction_task_ids": [draft.extraction_task_id]
        if draft.extraction_task_id is not None
        else [],
        **(
            {
                "role_assignment": cast(
                    JsonValue,
                    draft.role_assignment.model_dump(
                        mode="json", exclude={"linguistic_trace_id", "predicate_argument_trace_id"}
                    ),
                ),
                "source_trace_ids": cast(
                    JsonValue,
                    sorted(
                        (
                            draft.role_assignment.linguistic_trace_id,
                            draft.role_assignment.predicate_argument_trace_id,
                        )
                    ),
                ),
            }
            if draft.role_assignment
            else {}
        ),
        **(
            {
                "native_literal_role_binding": cast(
                    JsonValue, draft.native_literal_role_binding.model_dump(mode="json")
                ),
                "source_trace_ids": cast(
                    JsonValue,
                    sorted(
                        (
                            draft.native_literal_role_binding.linguistic_trace_id,
                            draft.native_literal_role_binding.predicate_argument_trace_id,
                        )
                    ),
                ),
            }
            if draft.native_literal_role_binding is not None
            else {}
        ),
        **(
            {
                "implicit_classification": cast(
                    JsonValue, draft.implicit_classification.model_dump(mode="json")
                )
            }
            if draft.implicit_classification is not None
            else {}
        ),
    }


def _entity_id(representation_id: str, candidate: _EligibleMention) -> str:
    return _id(
        "act" if candidate.record_type == "Actor" else "org",
        representation_id,
        candidate.identity_key,
    )


def _segment_by_id(context: _SourceContext, segment_id: str) -> SourceSegment:
    by_id = {context.segment_ids[x.label]: x for x in context.segments}
    try:
        return by_id[segment_id]
    except KeyError as error:
        raise ValueError("HP-10 references an unknown SourceSegment.") from error


def _planned_change(
    provenance_id: str,
    source_id: str,
    document_id: str,
    proposed_json: dict[str, JsonValue],
) -> PlannedProposedChange:
    return PlannedProposedChange(
        id=_id("pcg", provenance_id, _canonical_json(proposed_json)),
        proposed_json=proposed_json,
        source_id=source_id,
        document_id=document_id,
        provenance_activity_id=provenance_id,
    )


def _decision_id(
    draft_id: str,
    disposition: StandingFactDisposition,
    qualification_id: str | None,
    proposition_decision_id: str | None,
    reasons: tuple[StandingFactHoldReason, ...],
    proposal_ids: tuple[str, ...],
    event_alternatives: tuple[StandingFactEventAlternative, ...],
) -> str:
    return _id(
        "sfdc",
        draft_id,
        disposition.value,
        qualification_id or "",
        proposition_decision_id or "",
        *(x.value for x in reasons),
        *proposal_ids,
        *(_canonical_json(item.model_dump(mode="json")) for item in event_alternatives),
    )


def _without_time(
    record: EvidenceTarget | EvidenceValidationAttempt,
) -> dict[str, JsonValue]:
    return cast(
        dict[str, JsonValue],
        record.model_dump(mode="json", exclude={"created_at", "attempted_at"}),
    )


def _content_id(prefix: str, payload: JsonValue) -> str:
    return _id(prefix, _canonical_json(payload))


def _id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256("\x1f".join(parts).encode()).hexdigest()
    return f"{prefix}_{digest[:24]}"


def _canonical_json(value: JsonValue) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _ordered_distinct(label: str, values: tuple[str, ...]) -> None:
    if values != tuple(sorted(set(values))):
        raise ValueError(f"{label} must be ordered and distinct.")
