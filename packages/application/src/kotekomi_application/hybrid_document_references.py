"""Deterministic HP-2 document alias and reference evidence."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from enum import StrEnum
from typing import Annotated, Literal, Self, cast

from kotekomi_domain import DocumentNode, DocumentRepresentationBundle, ModelRunStatus, TextView
from kotekomi_domain.models import JsonValue
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.context_planning import (
    PARAGRAPH_SEGMENT_V2,
    PARAGRAPH_SEGMENT_V3,
    SourceSegment,
    paragraph_source_segments,
)
from kotekomi_application.document_aliases import parse_parenthetical_alias
from kotekomi_application.extraction_stage_trace import (
    ExtractionStageStatus,
    ExtractionStageTrace,
    build_extraction_stage_trace,
    validate_extraction_stage_trace_chain,
)
from kotekomi_application.hybrid_mention_boundary_adjudication import (
    effective_mention_candidate_ids,
)
from kotekomi_application.hybrid_mention_interpretation import (
    HybridExtractionPreview,
    HybridPreviewStatus,
    MentionInterpretation,
    Referentiality,
    hybrid_source_segment_id,
    validate_literal_uri_mention_decisions,
)
from kotekomi_application.semantic_reference_validation_model_output import (
    SemanticReferenceCandidateVerdict,
)
from kotekomi_application.semantic_references import (
    SEMANTIC_REFERENCE_MAX_INPUT_TOKENS,
    CoreferenceAntecedentInput,
    CoreferenceInput,
    CoreferenceObservation,
    CoreferenceProposerPort,
    CoreferenceSpan,
    CoreferenceTokenizer,
    SemanticReferenceChallengerPort,
    SemanticReferenceDecision,
    SemanticReferenceReason,
    SemanticReferenceResult,
    SemanticReferenceStatus,
    resolve_semantic_reference,
)
from kotekomi_application.source_ranges import SourceRange

HYBRID_REFERENCE_POLICY_ID = "hybrid_document_reference_v6"
ALIAS_DECLARATION_RULE_ID = "exact_parenthetical_initialism_v1"

_SHA256_PATTERN = r"^[a-f0-9]{64}$"
_ID_PATTERN = r"^[a-z]+_[a-f0-9]{24}$"
_ALIAS_MARKER = re.compile(r"\((?P<alias>[A-Za-z0-9.]{2,16})\)")
_NAME_TOKEN = re.compile(r"[^\W_](?:[\w.'’&/-]*[^\W_])?\.?", re.UNICODE)
_CLAUSE_BOUNDARY = re.compile(r"[!?;:\n,]")
_ALIAS_EXPRESSION = re.compile(r"[A-Z0-9.]{2,16}")
_LEADING_FUNCTION_WORDS = frozenset({"a", "an", "and", "at", "for", "in", "of", "on", "the", "to"})


class ReferenceKind(StrEnum):
    EXPLICIT_ALIAS = "explicit_alias"
    ANAPHORIC = "anaphoric"


class ReferenceStatus(StrEnum):
    RESOLVED = "resolved"
    AMBIGUOUS = "ambiguous"
    UNRESOLVED = "unresolved"


class ReferenceReason(StrEnum):
    UNIQUE_EXPLICIT_ALIAS = "unique_explicit_alias"
    CONFLICTING_EXPLICIT_ALIAS = "conflicting_explicit_alias"
    EXPLICIT_ALIAS_MISSING = "explicit_alias_missing"
    SEMANTIC_RESOLUTION_DEFERRED = "semantic_resolution_deferred"
    UNIQUE_SEMANTIC_ANTECEDENT = "unique_semantic_antecedent"
    MULTIPLE_SEMANTIC_ANTECEDENTS = "multiple_semantic_antecedents"
    SEMANTIC_ANTECEDENT_MISSING = "semantic_antecedent_missing"


class ReferenceSpan(BaseModel):
    """One exact absolute range in an authoritative TextView."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=r"^rsp_[a-f0-9]{24}$")]
    representation_id: Annotated[str, Field(min_length=1)]
    node_id: Annotated[str, Field(min_length=1)]
    text_view_id: Annotated[str, Field(min_length=1)]
    start_char: Annotated[int, Field(ge=0)]
    end_char: Annotated[int, Field(gt=0)]
    text: Annotated[str, Field(min_length=1)]
    text_sha256: Annotated[str, Field(pattern=_SHA256_PATTERN)]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if self.end_char <= self.start_char:
            raise ValueError("ReferenceSpan requires a valid half-open range.")
        if self.text_sha256 != hashlib.sha256(self.text.encode()).hexdigest():
            raise ValueError("ReferenceSpan digest does not match its text.")
        expected = _id(
            "rsp",
            self.representation_id,
            self.node_id,
            self.text_view_id,
            str(self.start_char),
            str(self.end_char),
            self.text_sha256,
        )
        if self.id != expected:
            raise ValueError("ReferenceSpan ID does not match its source range.")
        return self


LEGACY_NAMED_SOURCE_CONTEXT_POLICY_ID = "named_source_context_v1"
NAMED_SOURCE_CONTEXT_POLICY_ID = "named_source_context_v2"
NAMED_SOURCE_CONTEXT_PROMPT_ID = "named_source_context_validation_v2"
NamedSourceContextPolicyId = Literal["named_source_context_v1", "named_source_context_v2"]
MAX_NAMED_SOURCE_JUDGMENTS = 4


def named_source_prompt_id(policy_id: NamedSourceContextPolicyId) -> str:
    return (
        "named_source_context_validation_v1"
        if policy_id == LEGACY_NAMED_SOURCE_CONTEXT_POLICY_ID
        else NAMED_SOURCE_CONTEXT_PROMPT_ID
    )


NAMED_SOURCE_CONTEXT_TASK_TYPE = "named_source_context_validation"
LATE_NAMED_SOURCE_IDENTITY_POLICY_ID = "late_named_source_identity_v1"


class QualifiedNamedRoleWitness(BaseModel):
    """Exact already qualified HP10 role evidence; never inferred employment."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    plan_id: str
    draft_id: str
    qualification_id: str
    proposition_decision_id: str
    assertion_proposal_id: str
    source_segment_id: str
    source_text_sha256: str
    title: SourceRange
    organization: SourceRange | None
    description: SourceRange
    linguistic_trace_id: str
    predicate_argument_trace_id: str


class NamedSourceContextCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    mention_id: str
    provisional_entity_id: str
    current_entity_id: str
    record_type: Literal["Actor", "Organization"]
    authority: str
    authority_reference_ids: tuple[str, ...] = ()
    paragraph_ordinal: int
    span: ReferenceSpan
    qualified_roles: tuple[QualifiedNamedRoleWitness, ...] = ()


class NamedSourceContextTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    mention_id: str
    span: ReferenceSpan
    source_segment_id: str
    source_text_sha256: str
    status: Literal[
        "empty", "unique_role_candidate", "unsupported", "ambiguous", "incompatible", "overflow"
    ]
    candidate_count: Annotated[int, Field(ge=0)]
    candidate_digest: Annotated[str, Field(pattern=_SHA256_PATTERN)]
    candidates: tuple[NamedSourceContextCandidate, ...] = ()
    selected_prior_mention_id: str | None = None
    hold_reason: str | None = Field(default=None, exclude_if=lambda v: v is None)


class LateNamedSourceScope(BaseModel):
    """Current exact terminal receipt and pre-judgment committed graph authority."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    receipt_id: str
    receipt_sha256: Annotated[str, Field(pattern=_SHA256_PATTERN)]
    pre_identity_sha256: Annotated[str, Field(pattern=_SHA256_PATTERN)]
    accepted_base_sha256: Annotated[str, Field(pattern=_SHA256_PATTERN)]
    previous_delta_sha256: Annotated[str, Field(pattern=_SHA256_PATTERN)] | None
    remaining_judgments: Annotated[int, Field(ge=0, le=MAX_NAMED_SOURCE_JUDGMENTS)]


class NamedSourceContextPacket(BaseModel):
    """Bounded earlier source context, explicitly a hypothesis not a reference decision."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    policy_id: NamedSourceContextPolicyId = LEGACY_NAMED_SOURCE_CONTEXT_POLICY_ID
    hp1_preview_id: str
    hp1_preview_sha256: Annotated[str, Field(pattern=_SHA256_PATTERN)]
    paragraph_ordinal: Annotated[int, Field(ge=0)]
    targets: tuple[NamedSourceContextTarget, ...]
    late_scope: LateNamedSourceScope | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def validate_late_scope(self) -> Self:
        if self.late_scope is not None and self.policy_id != NAMED_SOURCE_CONTEXT_POLICY_ID:
            raise ValueError(
                "Late named-source context requires the current existing judgment policy."
            )
        if self.late_scope is None and any(t.hold_reason is not None for t in self.targets):
            raise ValueError("Late named-source target holds require the exact late scope.")
        return self

    @property
    def semantic_packet_sha256(self) -> str:
        return hashlib.sha256(_canonical_json(self.model_dump(mode="json")).encode()).hexdigest()


class NamedSourceContextDecision(BaseModel):
    """Actual bounded same-referent judgment, not accepted identity authority."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    target_mention_id: str
    prior_mention_id: str
    extraction_task_id: str
    model_run_id: str
    model_status: ModelRunStatus
    verdict: SemanticReferenceCandidateVerdict | None
    reason: str | None
    raw_output_sha256: str | None
    trace_id: str


class NamedSourceJudgmentEvidence(BaseModel):
    """One exact packet and all retained outcomes, including held/failed judgments."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    packet: NamedSourceContextPacket
    decisions: tuple[NamedSourceContextDecision, ...]
    traces: tuple[ExtractionStageTrace, ...]
    overflow_mention_ids: tuple[str, ...]


def named_source_judgment_targets(
    packet: NamedSourceContextPacket | None,
    reference_decisions: tuple[ReferenceDecision, ...],
) -> tuple[tuple[NamedSourceContextTarget, ...], tuple[str, ...]]:
    """One exact dispatch and overflow owner, after existing HP2 reference exclusions."""
    if packet is None:
        return (), ()
    existing = {ref.candidate_id for ref in reference_decisions}
    eligible = tuple(
        target
        for target in packet.targets
        if target.status == "unique_role_candidate" and target.mention_id not in existing
    )
    if packet.policy_id == LEGACY_NAMED_SOURCE_CONTEXT_POLICY_ID:
        return eligible, ()  # legacy packet already applied its original all-or-none cap
    ordered = tuple(
        sorted(
            eligible,
            key=lambda target: (target.span.start_char, target.span.end_char, target.mention_id),
        )
    )
    remaining = (
        packet.late_scope.remaining_judgments
        if packet.late_scope is not None
        else MAX_NAMED_SOURCE_JUDGMENTS
    )
    return (ordered[:remaining], tuple(target.mention_id for target in ordered[remaining:]))


def exact_earlier_named_role_segment(
    prior: NamedSourceContextCandidate,
    target_span: ReferenceSpan,
    target_segment: SourceSegment,
    node: DocumentNode,
    view: TextView,
    segments: tuple[SourceSegment, ...],
    v3_segments: tuple[SourceSegment, ...],
) -> SourceSegment | None:
    """One earlier distinct exact role/source owner for admission and retained task input."""
    earlier = tuple(
        s
        for s in segments
        if node.start_char + s.start_char
        <= prior.span.start_char
        < prior.span.end_char
        <= node.start_char + s.end_char
    )
    if (
        len(earlier) != 1
        or prior.span.node_id != node.id
        or prior.span.representation_id != target_span.representation_id
        or prior.span.text_view_id != node.text_view_id
        or prior.span.end_char >= target_span.start_char
        or earlier[0].end_char > target_segment.start_char
        or earlier[0] not in v3_segments
        or target_segment not in v3_segments
        or view.text[prior.span.start_char : prior.span.end_char] != prior.span.text
    ):
        return None
    segment = earlier[0]
    if not any(
        role.source_segment_id
        == hybrid_source_segment_id(target_span.representation_id, node.id, segment)
        and role.source_text_sha256 == hashlib.sha256(segment.exact_text.encode()).hexdigest()
        for role in prior.qualified_roles
    ):
        return None
    return segment


def named_source_context_task_input(
    target: NamedSourceContextTarget,
    prior: NamedSourceContextCandidate,
    *,
    policy_id: NamedSourceContextPolicyId,
    bundle: DocumentRepresentationBundle,
    late_scope: LateNamedSourceScope | None = None,
) -> bytes:
    """Give the existing judge a visibly marked exact occurrence, never ask for selectors."""
    payload: dict[str, JsonValue] = {
        "target_mention_id": target.mention_id,
        "current_named_actor": target.span.text,
        "prior_mention_id": prior.mention_id,
        "prior_named_actor": prior.span.text,
        "prior_qualified_roles": [
            {
                "title": role.title.text,
                "organization": role.organization.text if role.organization else None,
                "source_description": role.description.text,
            }
            for role in prior.qualified_roles
        ],
    }
    if policy_id == NAMED_SOURCE_CONTEXT_POLICY_ID:
        node = _node(bundle, target.span.node_id)
        view = _text_view(bundle, node.text_view_id)
        paragraph = view.text[node.start_char : node.end_char]
        segments = paragraph_source_segments(paragraph, PARAGRAPH_SEGMENT_V2)
        located = next(
            (
                (ordinal, segment)
                for ordinal, segment in enumerate(segments)
                if hybrid_source_segment_id(bundle.representation.id, node.id, segment)
                == target.source_segment_id
            ),
            None,
        )
        if located is None:
            raise ValueError("Named source target lacks its exact SourceSegment.")
        ordinal, segment = located
        source = segment.exact_text
        start = target.span.start_char - node.start_char - segment.start_char
        end = target.span.end_char - node.start_char - segment.start_char
        if (
            target.span.representation_id != bundle.representation.id
            or target.span.text_view_id != node.text_view_id
            or not 0 <= start < end <= len(source)
            or source[start:end] != target.span.text
            or hashlib.sha256(source.encode()).hexdigest() != target.source_text_sha256
        ):
            raise ValueError("Named source target does not match its exact source occurrence.")
        payload.update(
            {
                "source_segment_ordinal": ordinal,
                "source_context_before_target": source[:start],
                "target_reference": source[start:end],
                "source_context_after_target": source[end:],
            }
        )
        if late_scope is not None:
            v3_segments = paragraph_source_segments(paragraph, PARAGRAPH_SEGMENT_V3)
            earlier = exact_earlier_named_role_segment(
                prior, target.span, segment, node, view, segments, v3_segments
            )
            if earlier is None:
                raise ValueError(
                    "Late named source judgment lacks its earlier exact qualified role segment."
                )
            payload["prior_exact_source_segment"] = earlier.exact_text
            # Bind the actual task execution to this exact pre-judgment authority.
            payload["late_source_scope_sha256"] = hashlib.sha256(
                _canonical_json(late_scope.model_dump(mode="json")).encode()
            ).hexdigest()
    return _canonical_json(payload).encode()


class AliasDeclaration(BaseModel):
    """One source-valid expanded-name and initialism declaration."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=r"^ald_[a-f0-9]{24}$")]
    expanded_span: ReferenceSpan
    alias_span: ReferenceSpan
    rule_id: Literal["exact_parenthetical_initialism_v1"] = ALIAS_DECLARATION_RULE_ID
    trace_id: Annotated[str, Field(pattern=r"^xst_[a-f0-9]{24}$")]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if (
            self.expanded_span.representation_id,
            self.expanded_span.node_id,
            self.expanded_span.text_view_id,
        ) != (
            self.alias_span.representation_id,
            self.alias_span.node_id,
            self.alias_span.text_view_id,
        ):
            raise ValueError("AliasDeclaration spans must share one source node.")
        if self.expanded_span.end_char >= self.alias_span.start_char:
            raise ValueError("AliasDeclaration expanded text must precede its alias.")
        parsed = parse_parenthetical_alias(f"{self.expanded_span.text} ({self.alias_span.text})")
        if parsed is None or not parsed[2]:
            raise ValueError("AliasDeclaration text does not form a valid initialism.")
        expected = _id("ald", self.expanded_span.id, self.alias_span.id, self.rule_id)
        if self.id != expected:
            raise ValueError("AliasDeclaration ID does not match its source spans.")
        return self


class ReferenceDecision(BaseModel):
    """One terminal HP-2 decision for one selected MentionCandidate."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=r"^rfd_[a-f0-9]{24}$")]
    candidate_id: Annotated[str, Field(pattern=_ID_PATTERN)]
    reference_span: ReferenceSpan
    reference_kind: ReferenceKind
    status: ReferenceStatus
    declaration_ids: tuple[Annotated[str, Field(pattern=r"^ald_[a-f0-9]{24}$")], ...] = ()
    antecedent_span_ids: tuple[Annotated[str, Field(pattern=r"^rsp_[a-f0-9]{24}$")], ...] = ()
    semantic_reference_decision_id: Annotated[str, Field(pattern=r"^srd_[a-f0-9]{24}$")] | None = (
        None
    )
    reason: ReferenceReason
    trace_id: Annotated[str, Field(pattern=r"^xst_[a-f0-9]{24}$")]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        _require_ordered_distinct("declaration IDs", self.declaration_ids)
        _require_ordered_distinct("antecedent span IDs", self.antecedent_span_ids)
        if self.status is ReferenceStatus.RESOLVED:
            explicit = (
                self.reference_kind is ReferenceKind.EXPLICIT_ALIAS
                and self.reason is ReferenceReason.UNIQUE_EXPLICIT_ALIAS
                and bool(self.declaration_ids)
                and bool(self.antecedent_span_ids)
                and self.semantic_reference_decision_id is None
            )
            semantic = (
                self.reference_kind is ReferenceKind.ANAPHORIC
                and self.reason is ReferenceReason.UNIQUE_SEMANTIC_ANTECEDENT
                and not self.declaration_ids
                and len(self.antecedent_span_ids) == 1
                and self.semantic_reference_decision_id is not None
            )
            if not (explicit or semantic):
                raise ValueError("Resolved ReferenceDecision requires unique reference evidence.")
        elif self.status is ReferenceStatus.AMBIGUOUS:
            explicit = (
                self.reference_kind is ReferenceKind.EXPLICIT_ALIAS
                and self.reason is ReferenceReason.CONFLICTING_EXPLICIT_ALIAS
                and len(self.declaration_ids) >= 2
                and len(self.antecedent_span_ids) >= 2
                and self.semantic_reference_decision_id is None
            )
            semantic = (
                self.reference_kind is ReferenceKind.ANAPHORIC
                and self.reason is ReferenceReason.MULTIPLE_SEMANTIC_ANTECEDENTS
                and not self.declaration_ids
                and len(self.antecedent_span_ids) >= 2
                and self.semantic_reference_decision_id is not None
            )
            if not (explicit or semantic):
                raise ValueError("Ambiguous ReferenceDecision requires conflicting evidence.")
        elif self.declaration_ids or self.antecedent_span_ids:
            raise ValueError("Unresolved ReferenceDecision cannot name an antecedent.")
        if self.status is ReferenceStatus.UNRESOLVED and self.reason not in {
            ReferenceReason.EXPLICIT_ALIAS_MISSING,
            ReferenceReason.SEMANTIC_RESOLUTION_DEFERRED,
            ReferenceReason.SEMANTIC_ANTECEDENT_MISSING,
        }:
            raise ValueError("Unresolved ReferenceDecision requires an unresolved reason.")
        if (
            self.reason is ReferenceReason.SEMANTIC_RESOLUTION_DEFERRED
            and self.reference_kind is not ReferenceKind.ANAPHORIC
        ):
            raise ValueError("Deferred semantic resolution requires an anaphoric reference.")
        expected = _id(
            "rfd",
            self.candidate_id,
            self.reference_span.id,
            self.reference_kind.value,
            self.status.value,
            self.reason.value,
            self.semantic_reference_decision_id or "",
            *self.declaration_ids,
            *self.antecedent_span_ids,
        )
        if self.id != expected:
            raise ValueError("ReferenceDecision ID does not match its evidence.")
        return self


class HybridReferencePreview(BaseModel):
    """Immutable derived evidence for one complete HP-2 replay."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["hybrid_reference_preview_v4"] = "hybrid_reference_preview_v4"
    id: Annotated[str, Field(pattern=r"^hrp_[a-f0-9]{24}$")]
    parent_preview_id: Annotated[str, Field(pattern=r"^hxp_[a-f0-9]{24}$")]
    parent_preview_sha256: Annotated[str, Field(pattern=_SHA256_PATTERN)]
    representation_id: Annotated[str, Field(min_length=1)]
    policy_id: Literal["hybrid_document_reference_v5", "hybrid_document_reference_v6"] = (
        HYBRID_REFERENCE_POLICY_ID
    )
    named_source_context: NamedSourceContextPacket | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    named_source_decisions: tuple[NamedSourceContextDecision, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    named_source_overflow_mention_ids: tuple[str, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    alias_declarations: tuple[AliasDeclaration, ...] = ()
    reference_decisions: tuple[ReferenceDecision, ...] = ()
    semantic_antecedent_spans: tuple[ReferenceSpan, ...] = ()
    coreference_observations: tuple[CoreferenceObservation, ...] = ()
    semantic_reference_decisions: tuple[SemanticReferenceDecision, ...] = ()
    traces: tuple[ExtractionStageTrace, ...] = ()
    terminal_status: Literal["complete"] = "complete"
    diagnostics: tuple[Annotated[str, Field(min_length=1)], ...] = ()

    @property
    def model_run_ids(self) -> tuple[str, ...]:
        return tuple(item.model_run_id for item in self.named_source_decisions)

    def antecedent_spans_by_id(self) -> dict[str, ReferenceSpan]:
        """Return the exact source spans that reference decisions can cite as antecedents."""
        spans = {item.expanded_span.id: item.expanded_span for item in self.alias_declarations}
        spans.update({span.id: span for span in self.semantic_antecedent_spans})
        return spans

    def source_only_reference_candidate_ids(self) -> frozenset[str]:
        """Resolved HP2 source spans without upstream named-mention authority."""
        if not self.semantic_reference_decisions:
            return frozenset()
        source_only = {
            (observation.id, antecedent.span.id)
            for observation in self.coreference_observations
            for antecedent in observation.antecedent_candidates
            if antecedent.source_candidate_id is None
        }
        source_decisions = {
            decision.id
            for decision in self.semantic_reference_decisions
            if decision.status is SemanticReferenceStatus.RESOLVED
            and any(
                (decision.observation_id, span_id) in source_only
                for span_id in decision.antecedent_span_ids
            )
        }
        return frozenset(
            decision.candidate_id
            for decision in self.reference_decisions
            if decision.status is ReferenceStatus.RESOLVED
            and decision.semantic_reference_decision_id in source_decisions
        )

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        _require_ordered_distinct("diagnostics", self.diagnostics)
        if tuple(sorted(self.alias_declarations, key=_declaration_key)) != self.alias_declarations:
            raise ValueError("HybridReferencePreview declarations must use source order.")
        if tuple(sorted(self.reference_decisions, key=_decision_key)) != self.reference_decisions:
            raise ValueError("HybridReferencePreview decisions must use source order.")
        if tuple(sorted(self.semantic_antecedent_spans, key=_span_key)) != (
            self.semantic_antecedent_spans
        ):
            raise ValueError("HybridReferencePreview semantic spans must use source order.")
        if tuple(sorted(self.traces, key=reference_trace_key)) != self.traces:
            raise ValueError("HybridReferencePreview traces must be ordered.")
        declaration_by_id = {item.id: item for item in self.alias_declarations}
        if len(declaration_by_id) != len(self.alias_declarations):
            raise ValueError("HybridReferencePreview repeats an AliasDeclaration.")
        decision_ids = {item.id for item in self.reference_decisions}
        if len(decision_ids) != len(self.reference_decisions):
            raise ValueError("HybridReferencePreview repeats a ReferenceDecision.")
        semantic_span_by_id = {item.id: item for item in self.semantic_antecedent_spans}
        if len(semantic_span_by_id) != len(self.semantic_antecedent_spans):
            raise ValueError("HybridReferencePreview repeats a semantic antecedent span.")
        observation_by_id = {item.id: item for item in self.coreference_observations}
        if len(observation_by_id) != len(self.coreference_observations):
            raise ValueError("HybridReferencePreview repeats a CoreferenceObservation.")
        semantic_decision_by_id = {item.id: item for item in self.semantic_reference_decisions}
        if len(semantic_decision_by_id) != len(self.semantic_reference_decisions):
            raise ValueError("HybridReferencePreview repeats a SemanticReferenceDecision.")
        if any(
            item.observation_id not in observation_by_id
            for item in self.semantic_reference_decisions
        ):
            raise ValueError("SemanticReferenceDecision observation is missing.")
        trace_ids = {item.id for item in self.traces}
        if len(trace_ids) != len(self.traces):
            raise ValueError("HybridReferencePreview repeats an ExtractionStageTrace.")
        if any(item.trace_id not in trace_ids for item in self.alias_declarations):
            raise ValueError("HybridReferencePreview declaration trace is missing.")
        if any(item.trace_id not in trace_ids for item in self.reference_decisions):
            raise ValueError("HybridReferencePreview decision trace is missing.")
        for decision in self.reference_decisions:
            if not set(decision.declaration_ids).issubset(declaration_by_id):
                raise ValueError("ReferenceDecision references an unknown declaration.")
            if decision.semantic_reference_decision_id is None:
                expected_spans = {
                    declaration_by_id[item].expanded_span.id for item in decision.declaration_ids
                }
            else:
                semantic = semantic_decision_by_id.get(decision.semantic_reference_decision_id)
                if semantic is None:
                    raise ValueError("ReferenceDecision semantic evidence is missing.")
                expected_spans = set(decision.antecedent_span_ids)
                if not expected_spans.issubset(semantic_span_by_id):
                    raise ValueError("ReferenceDecision semantic spans are missing.")
                if len(expected_spans) != len(semantic.antecedent_span_ids):
                    raise ValueError("ReferenceDecision semantic span count drifted.")
            if set(decision.antecedent_span_ids) != expected_spans:
                raise ValueError("ReferenceDecision antecedent spans do not match declarations.")
        traces_by_run: dict[str, list[ExtractionStageTrace]] = defaultdict(list)
        for trace in self.traces:
            traces_by_run[trace.trace_run_id].append(trace)
        for trace_run in traces_by_run.values():
            validate_extraction_stage_trace_chain(tuple(trace_run))
        if self.named_source_context is not None and (
            self.named_source_context.late_scope is not None
            or self.named_source_context.hp1_preview_id != self.parent_preview_id
            or self.named_source_context.hp1_preview_sha256 != self.parent_preview_sha256
            or any(
                target.span.representation_id != self.representation_id
                for target in self.named_source_context.targets
            )
        ):
            raise ValueError("Named source context differs from its exact parent HP1 and Source.")
        targets = (
            {item.mention_id: item for item in self.named_source_context.targets}
            if self.named_source_context is not None
            else {}
        )
        if len({item.target_mention_id for item in self.named_source_decisions}) != len(
            self.named_source_decisions
        ):
            raise ValueError("Named source context repeats a target judgment.")
        for decision in self.named_source_decisions:
            target = targets.get(decision.target_mention_id)
            if (
                target is None
                or target.status != "unique_role_candidate"
                or target.selected_prior_mention_id != decision.prior_mention_id
                or not any(
                    entry.mention_id == decision.prior_mention_id for entry in target.candidates
                )
                or decision.trace_id not in trace_ids
                or (decision.verdict is not None)
                != (decision.model_status is ModelRunStatus.SUCCEEDED)
            ):
                raise ValueError(
                    "Named source judgment differs from its exact candidate and trace."
                )
        if self.id != _preview_id(self.model_dump(mode="json", exclude={"id"})):
            raise ValueError("HybridReferencePreview ID does not match its contents.")
        return self


def build_hybrid_reference_preview(
    *,
    parent_preview: HybridExtractionPreview,
    parent_preview_sha256: str,
    bundle: DocumentRepresentationBundle,
    coreference_proposer: CoreferenceProposerPort | None = None,
    coreference_tokenizer: CoreferenceTokenizer | None = None,
    semantic_reference_challenger: SemanticReferenceChallengerPort | None = None,
    named_source_context: NamedSourceContextPacket | None = None,
) -> HybridReferencePreview:
    """Resolve deterministic document aliases from one verified HP-1 Preview."""
    if parent_preview.terminal_status is HybridPreviewStatus.BLOCKED:
        raise ValueError("HP-2 cannot consume a blocked HybridExtractionPreview.")
    if bundle.representation.id != parent_preview.representation_id:
        raise ValueError("HP-2 representation does not match its parent Preview.")
    validate_literal_uri_mention_decisions(parent_preview, bundle)
    paragraph_node = _node(bundle, parent_preview.paragraph_node_id)
    if paragraph_node.node_type != "paragraph":
        raise ValueError("HP-2 parent Preview node is not a paragraph.")
    declarations, declaration_traces = find_alias_declarations(bundle)
    paragraph_text = _text_view(bundle, paragraph_node.text_view_id).text[
        paragraph_node.start_char : paragraph_node.end_char
    ]
    paragraph_segments = paragraph_source_segments(paragraph_text, PARAGRAPH_SEGMENT_V2)
    segment_sources = _parent_segment_sources(bundle, paragraph_node, paragraph_segments)
    selected_ids = set(
        effective_mention_candidate_ids(
            parent_preview.boundary_decisions,
            parent_preview.boundary_adjudications,
        )
    )
    interpretation_by_candidate = {
        interpretation.candidate_id: interpretation
        for interpretation in parent_preview.interpretations
    }
    observation_by_id = {item.id: item for item in parent_preview.observations}
    reference_marker_candidate_ids = {
        candidate.id
        for candidate in parent_preview.candidates
        if any(
            observation_by_id[observation_id].producer_id == "kotekomi_reference_marker_v1"
            for observation_id in candidate.observation_ids
        )
    }
    declarations_by_alias: dict[str, list[AliasDeclaration]] = defaultdict(list)
    for declaration in declarations:
        declarations_by_alias[declaration.alias_span.text].append(declaration)
    decisions: list[ReferenceDecision] = []
    decision_traces: list[ExtractionStageTrace] = []
    semantic_spans: list[ReferenceSpan] = []
    coreference_observations: list[CoreferenceObservation] = []
    semantic_decisions: list[SemanticReferenceDecision] = []
    diagnostics: list[str] = []
    for candidate in parent_preview.candidates:
        if candidate.id not in selected_ids:
            continue
        segment = segment_sources.get(candidate.source_segment_id)
        if segment is None:
            raise ValueError("HP-2 cannot reconstruct a parent Preview SourceSegment.")
        source_text, segment_start = segment.exact_text, segment.start_char
        if hashlib.sha256(source_text.encode()).hexdigest() != candidate.source_text_sha256:
            raise ValueError("HP-2 MentionCandidate source digest drifted.")
        if (
            candidate.end > len(source_text)
            or source_text[candidate.start : candidate.end] != candidate.text
        ):
            raise ValueError("HP-2 MentionCandidate does not match source characters.")
        reference_span = build_reference_span(
            bundle.representation.id,
            paragraph_node,
            _text_view(bundle, paragraph_node.text_view_id),
            paragraph_node.start_char + segment_start + candidate.start,
            paragraph_node.start_char + segment_start + candidate.end,
        )
        matching = tuple(
            sorted(declarations_by_alias.get(candidate.text, ()), key=_declaration_key)
        )
        if matching:
            expanded_literals = {item.expanded_span.text for item in matching}
            if len(expanded_literals) == 1:
                kind = ReferenceKind.EXPLICIT_ALIAS
                status = ReferenceStatus.RESOLVED
                reason = ReferenceReason.UNIQUE_EXPLICIT_ALIAS
            else:
                kind = ReferenceKind.EXPLICIT_ALIAS
                status = ReferenceStatus.AMBIGUOUS
                reason = ReferenceReason.CONFLICTING_EXPLICIT_ALIAS
        elif _is_alias_expression(candidate.text):
            kind = ReferenceKind.EXPLICIT_ALIAS
            status = ReferenceStatus.UNRESOLVED
            reason = ReferenceReason.EXPLICIT_ALIAS_MISSING
        elif candidate.id in reference_marker_candidate_ids or (
            candidate.id in interpretation_by_candidate
            and interpretation_by_candidate[candidate.id].referentiality is Referentiality.ANAPHORIC
        ):
            kind = ReferenceKind.ANAPHORIC
            status = ReferenceStatus.UNRESOLVED
            reason = ReferenceReason.SEMANTIC_RESOLUTION_DEFERRED
        else:
            continue
        declaration_ids = tuple(sorted(item.id for item in matching))
        antecedent_span_ids = tuple(sorted({item.expanded_span.id for item in matching}))
        semantic_decision_id: str | None = None
        semantic_trace: ExtractionStageTrace | None = None
        if kind is ReferenceKind.ANAPHORIC and coreference_proposer is not None:
            if coreference_tokenizer is None:
                raise ValueError("A coreference proposer requires its selected tokenizer.")
            if semantic_reference_challenger is None:
                raise ValueError(
                    "A coreference proposer requires a bounded semantic-reference challenger."
                )
            try:
                coreference_input, context_start = _bounded_coreference_input(
                    bundle=bundle,
                    paragraph_node=paragraph_node,
                    paragraph_text=paragraph_text,
                    paragraph_segments=paragraph_segments,
                    target_segment=segment,
                    candidate_start=candidate.start,
                    candidate_end=candidate.end,
                    tokenizer=coreference_tokenizer,
                )
                coreference_input = CoreferenceInput(
                    source_segment_id=coreference_input.source_segment_id,
                    source_text=coreference_input.source_text,
                    target_start=coreference_input.target_start,
                    target_end=coreference_input.target_end,
                    antecedent_candidates=_semantic_antecedent_inputs(
                        parent_preview=parent_preview,
                        selected_ids=selected_ids,
                        interpretation_by_candidate=interpretation_by_candidate,
                        segment_sources=segment_sources,
                        context_start=context_start,
                        target_start=segment.start_char + candidate.start,
                    ),
                )
                semantic_result = resolve_semantic_reference(
                    coreference_input,
                    coreference_proposer,
                    coreference_tokenizer,
                    semantic_reference_challenger,
                )
            except (OSError, RuntimeError, ValueError) as error:
                diagnostics.append(
                    f"semantic_reference_failed:{candidate.id}:{type(error).__name__}"
                )
            else:
                mapped_spans = tuple(
                    _semantic_reference_span(
                        bundle=bundle,
                        paragraph_node=paragraph_node,
                        context_start=context_start,
                        span=span,
                    )
                    for span in _selected_semantic_spans(semantic_result)
                )
                semantic_spans.extend(mapped_spans)
                coreference_observations.append(semantic_result.observation)
                semantic_decisions.append(semantic_result.decision)
                semantic_decision_id = semantic_result.decision.id
                semantic_trace = semantic_result.trace
                antecedent_span_ids = tuple(sorted(item.id for item in mapped_spans))
                status, reason = _semantic_reference_outcome(semantic_result.decision)
        decision_id = _decision_id(
            candidate.id,
            reference_span.id,
            kind,
            status,
            reason,
            declaration_ids,
            antecedent_span_ids,
            semantic_decision_id,
        )
        trace = semantic_trace or build_extraction_stage_trace(
            trace_run_id=_id("hrr", parent_preview.id, candidate.id),
            ordinal=0,
            stage_id="document_reference_resolution",
            stage_version=HYBRID_REFERENCE_POLICY_ID,
            producer_id="kotekomi_application",
            source_segment_id=candidate.source_segment_id,
            source_text_sha256=candidate.source_text_sha256,
            input_record_ids=tuple(sorted((parent_preview.id, candidate.id, *declaration_ids))),
            configuration={"policy_id": HYBRID_REFERENCE_POLICY_ID},
            input_payload={
                "candidate_id": candidate.id,
                "candidate_text": candidate.text,
                "declaration_ids": list(declaration_ids),
                "source_text": source_text,
            },
            output_payload={
                "decision_id": decision_id,
                "reference_kind": kind.value,
                "status": status.value,
                "reason": reason.value,
                "antecedent_span_ids": list(antecedent_span_ids),
                "semantic_reference_decision_id": semantic_decision_id,
            },
            status=ExtractionStageStatus.COMPLETED,
        )
        decisions.append(
            ReferenceDecision(
                id=decision_id,
                candidate_id=candidate.id,
                reference_span=reference_span,
                reference_kind=kind,
                status=status,
                declaration_ids=declaration_ids,
                antecedent_span_ids=antecedent_span_ids,
                semantic_reference_decision_id=semantic_decision_id,
                reason=reason,
                trace_id=trace.id,
            )
        )
        decision_traces.append(trace)
    return build_hybrid_reference_preview_record(
        **(
            {"named_source_context": named_source_context.model_dump(mode="json")}
            if named_source_context is not None
            else {}
        ),
        parent_preview_id=parent_preview.id,
        parent_preview_sha256=parent_preview_sha256,
        representation_id=bundle.representation.id,
        policy_id=HYBRID_REFERENCE_POLICY_ID,
        alias_declarations=declarations,
        reference_decisions=tuple(sorted(decisions, key=_decision_key)),
        semantic_antecedent_spans=tuple(
            sorted({item.id: item for item in semantic_spans}.values(), key=_span_key)
        ),
        coreference_observations=tuple(coreference_observations),
        semantic_reference_decisions=tuple(semantic_decisions),
        traces=tuple(sorted((*declaration_traces, *decision_traces), key=reference_trace_key)),
        diagnostics=tuple(sorted(set(diagnostics))),
    )


def find_alias_declarations(
    bundle: DocumentRepresentationBundle,
) -> tuple[tuple[AliasDeclaration, ...], tuple[ExtractionStageTrace, ...]]:
    """Find every valid explicit initialism declaration in paragraph source text."""
    declarations: list[AliasDeclaration] = []
    traces: list[ExtractionStageTrace] = []
    for node in sorted(bundle.nodes, key=lambda item: (item.order_index, item.id)):
        if node.node_type != "paragraph":
            continue
        view = _text_view(bundle, node.text_view_id)
        source_text = view.text[node.start_char : node.end_char]
        found = _declaration_ranges(source_text)
        for ordinal, (expanded_start, expanded_end, alias_start, alias_end) in enumerate(found):
            expanded_span = build_reference_span(
                bundle.representation.id,
                node,
                view,
                node.start_char + expanded_start,
                node.start_char + expanded_end,
            )
            alias_span = build_reference_span(
                bundle.representation.id,
                node,
                view,
                node.start_char + alias_start,
                node.start_char + alias_end,
            )
            declaration_id = _id("ald", expanded_span.id, alias_span.id, ALIAS_DECLARATION_RULE_ID)
            trace = build_extraction_stage_trace(
                trace_run_id=_id("hrr", bundle.representation.id, node.id, "aliases"),
                ordinal=ordinal,
                stage_id="alias_declaration",
                stage_version=ALIAS_DECLARATION_RULE_ID,
                producer_id="kotekomi_application",
                source_segment_id=node.id,
                source_text_sha256=hashlib.sha256(source_text.encode()).hexdigest(),
                configuration={"rule_id": ALIAS_DECLARATION_RULE_ID},
                input_payload={"source_text": source_text},
                output_payload={
                    "declaration_id": declaration_id,
                    "expanded_span_id": expanded_span.id,
                    "alias_span_id": alias_span.id,
                },
                status=ExtractionStageStatus.COMPLETED,
            )
            declarations.append(
                AliasDeclaration(
                    id=declaration_id,
                    expanded_span=expanded_span,
                    alias_span=alias_span,
                    trace_id=trace.id,
                )
            )
            traces.append(trace)
    return tuple(sorted(declarations, key=_declaration_key)), tuple(
        sorted(traces, key=reference_trace_key)
    )


def canonical_hybrid_reference_preview_bytes(preview: HybridReferencePreview) -> bytes:
    return _canonical_json(preview.model_dump(mode="json")).encode()


def hybrid_reference_preview_sha256(preview: HybridReferencePreview) -> str:
    return hashlib.sha256(canonical_hybrid_reference_preview_bytes(preview)).hexdigest()


def hybrid_reference_preview_from_bytes(payload: bytes) -> HybridReferencePreview:
    return HybridReferencePreview.model_validate_json(payload)


def _declaration_ranges(source_text: str) -> tuple[tuple[int, int, int, int], ...]:
    values: list[tuple[int, int, int, int]] = []
    for marker in _ALIAS_MARKER.finditer(source_text):
        alias = marker.group("alias")
        clause_start = 0
        boundaries = tuple(_CLAUSE_BOUNDARY.finditer(source_text, 0, marker.start()))
        if boundaries:
            clause_start = boundaries[-1].end()
        tokens = tuple(_NAME_TOKEN.finditer(source_text, clause_start, marker.start()))[-16:]
        valid: list[tuple[int, int, int, int]] = []
        for token in tokens:
            expanded = source_text[token.start() : marker.start()].rstrip()
            if not expanded or source_text[token.start() : marker.start()].rstrip() != expanded:
                continue
            if token.group().casefold() in _LEADING_FUNCTION_WORDS:
                continue
            if source_text[token.start() + len(expanded) : marker.start()].strip():
                continue
            parsed = parse_parenthetical_alias(f"{expanded} ({alias})")
            if parsed is not None and parsed[2]:
                valid.append(
                    (
                        token.start(),
                        token.start() + len(expanded),
                        marker.start("alias"),
                        marker.end("alias"),
                    )
                )
        if valid:
            values.append(min(valid, key=lambda item: item[0]))
    return tuple(values)


def _parent_segment_sources(
    bundle: DocumentRepresentationBundle,
    node: DocumentNode,
    segments: tuple[SourceSegment, ...],
) -> dict[str, SourceSegment]:
    return {
        hybrid_source_segment_id(bundle.representation.id, node.id, segment): segment
        for segment in segments
    }


def _bounded_coreference_input(
    *,
    bundle: DocumentRepresentationBundle,
    paragraph_node: DocumentNode,
    paragraph_text: str,
    paragraph_segments: tuple[SourceSegment, ...],
    target_segment: SourceSegment,
    candidate_start: int,
    candidate_end: int,
    tokenizer: CoreferenceTokenizer,
) -> tuple[CoreferenceInput, int]:
    """Include the nearest preceding same-paragraph sentences within the model limit."""
    try:
        target_ordinal = paragraph_segments.index(target_segment)
    except ValueError as error:
        raise ValueError("Coreference target segment is not in its paragraph.") from error
    context_start = target_segment.start_char
    context_end = target_segment.end_char
    for preceding in reversed(paragraph_segments[:target_ordinal]):
        proposed = paragraph_text[preceding.start_char : context_end]
        if tokenizer.count_tokens(proposed.encode()) > SEMANTIC_REFERENCE_MAX_INPUT_TOKENS:
            break
        context_start = preceding.start_char
    context = paragraph_text[context_start:context_end]
    segment_id = hybrid_source_segment_id(
        bundle.representation.id,
        paragraph_node.id,
        target_segment,
    )
    return (
        CoreferenceInput(
            source_segment_id=segment_id,
            source_text=context,
            target_start=target_segment.start_char - context_start + candidate_start,
            target_end=target_segment.start_char - context_start + candidate_end,
        ),
        context_start,
    )


def _semantic_antecedent_inputs(
    *,
    parent_preview: HybridExtractionPreview,
    selected_ids: set[str],
    interpretation_by_candidate: dict[str, MentionInterpretation],
    segment_sources: dict[str, SourceSegment],
    context_start: int,
    target_start: int,
) -> tuple[CoreferenceAntecedentInput, ...]:
    """Project source-valid, specific-entity mentions into one coreference window."""
    values: list[CoreferenceAntecedentInput] = []
    for candidate in parent_preview.candidates:
        interpretation = interpretation_by_candidate.get(candidate.id)
        if (
            candidate.id not in selected_ids
            or interpretation is None
            or interpretation.referentiality is not Referentiality.SPECIFIC_ENTITY
        ):
            continue
        segment = segment_sources.get(candidate.source_segment_id)
        if segment is None:
            raise ValueError("HP-2 cannot reconstruct an antecedent SourceSegment.")
        if hashlib.sha256(segment.exact_text.encode()).hexdigest() != candidate.source_text_sha256:
            raise ValueError("HP-2 antecedent MentionCandidate source digest drifted.")
        if (
            candidate.end > len(segment.exact_text)
            or segment.exact_text[candidate.start : candidate.end] != candidate.text
        ):
            raise ValueError("HP-2 antecedent MentionCandidate does not match source characters.")
        paragraph_start = segment.start_char + candidate.start
        paragraph_end = segment.start_char + candidate.end
        if paragraph_start < context_start or paragraph_end > target_start:
            continue
        values.append(
            CoreferenceAntecedentInput(
                source_candidate_id=candidate.id,
                start=paragraph_start - context_start,
                end=paragraph_end - context_start,
            )
        )
    return tuple(sorted(values, key=lambda item: (item.start, item.end, item.source_candidate_id)))


def build_reference_span(
    representation_id: str,
    node: DocumentNode,
    view: TextView,
    start_char: int,
    end_char: int,
) -> ReferenceSpan:
    if node.representation_id != representation_id or view.representation_id != representation_id:
        raise ValueError("ReferenceSpan source belongs to another representation.")
    if start_char < node.start_char or end_char > node.end_char or end_char <= start_char:
        raise ValueError("ReferenceSpan lies outside its DocumentNode.")
    text = view.text[start_char:end_char]
    digest = hashlib.sha256(text.encode()).hexdigest()
    return ReferenceSpan(
        id=_id(
            "rsp",
            representation_id,
            node.id,
            view.id,
            str(start_char),
            str(end_char),
            digest,
        ),
        representation_id=representation_id,
        node_id=node.id,
        text_view_id=view.id,
        start_char=start_char,
        end_char=end_char,
        text=text,
        text_sha256=digest,
    )


def _node(bundle: DocumentRepresentationBundle, node_id: str) -> DocumentNode:
    try:
        return next(item for item in bundle.nodes if item.id == node_id)
    except StopIteration as error:
        raise ValueError("HP-2 parent Preview references a missing DocumentNode.") from error


def _text_view(bundle: DocumentRepresentationBundle, text_view_id: str) -> TextView:
    try:
        return next(item for item in bundle.text_views if item.id == text_view_id)
    except StopIteration as error:
        raise ValueError("HP-2 source node references a missing TextView.") from error


def _is_alias_expression(text: str) -> bool:
    return bool(_ALIAS_EXPRESSION.fullmatch(text)) and any(
        character.isalpha() for character in text
    )


def _decision_id(
    candidate_id: str,
    reference_span_id: str,
    kind: ReferenceKind,
    status: ReferenceStatus,
    reason: ReferenceReason,
    declaration_ids: tuple[str, ...],
    antecedent_span_ids: tuple[str, ...],
    semantic_reference_decision_id: str | None = None,
) -> str:
    return _id(
        "rfd",
        candidate_id,
        reference_span_id,
        kind.value,
        status.value,
        reason.value,
        semantic_reference_decision_id or "",
        *declaration_ids,
        *antecedent_span_ids,
    )


def build_hybrid_reference_preview_record(**values: object) -> HybridReferencePreview:
    """Construct one strictly validated HybridReferencePreview DTO."""
    payload = dict(values)
    payload.setdefault("schema_version", "hybrid_reference_preview_v4")
    payload.setdefault("policy_id", "hybrid_document_reference_v5")
    payload.setdefault("terminal_status", "complete")
    payload.setdefault("diagnostics", ())
    payload.setdefault("semantic_antecedent_spans", ())
    payload.setdefault("coreference_observations", ())
    payload.setdefault("semantic_reference_decisions", ())
    json_payload = cast(dict[str, JsonValue], _json_copy(payload))
    json_payload["id"] = _preview_id(json_payload)
    return HybridReferencePreview.model_validate_json(_canonical_json(json_payload))


def _preview_id(payload: dict[str, JsonValue]) -> str:
    return f"hrp_{hashlib.sha256(_canonical_json(payload).encode()).hexdigest()[:24]}"


def _canonical_json(value: JsonValue) -> str:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _json_copy(value: object) -> JsonValue:
    return cast(JsonValue, json.loads(json.dumps(value, default=_json_default)))


def _json_default(value: object) -> object:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, tuple):
        return list(cast(tuple[object, ...], value))
    raise TypeError(f"Unsupported HybridReferencePreview value: {type(value).__name__}")


def _id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256(chr(31).join(parts).encode()).hexdigest()
    return f"{prefix}_{digest[:24]}"


def _require_ordered_distinct(label: str, values: tuple[str, ...]) -> None:
    if tuple(sorted(set(values))) != values:
        raise ValueError(f"Hybrid reference {label} must be ordered and distinct.")


def _declaration_key(item: AliasDeclaration) -> tuple[int, int, str]:
    return item.expanded_span.start_char, item.alias_span.end_char, item.id


def _decision_key(item: ReferenceDecision) -> tuple[int, int, str]:
    return item.reference_span.start_char, item.reference_span.end_char, item.id


def _span_key(item: ReferenceSpan) -> tuple[int, int, str]:
    return item.start_char, item.end_char, item.id


def _selected_semantic_spans(result: SemanticReferenceResult) -> tuple[CoreferenceSpan, ...]:
    by_id = {item.span.id: item.span for item in result.observation.antecedent_candidates}
    try:
        return tuple(by_id[item] for item in result.decision.antecedent_span_ids)
    except KeyError as error:
        raise ValueError("SemanticReferenceDecision names a missing source span.") from error


def _semantic_reference_span(
    *,
    bundle: DocumentRepresentationBundle,
    paragraph_node: DocumentNode,
    context_start: int,
    span: CoreferenceSpan,
) -> ReferenceSpan:
    return build_reference_span(
        bundle.representation.id,
        paragraph_node,
        _text_view(bundle, paragraph_node.text_view_id),
        paragraph_node.start_char + context_start + span.start,
        paragraph_node.start_char + context_start + span.end,
    )


def _semantic_reference_outcome(
    decision: SemanticReferenceDecision,
) -> tuple[ReferenceStatus, ReferenceReason]:
    if decision.status is SemanticReferenceStatus.RESOLVED:
        if decision.reason not in {
            SemanticReferenceReason.CHALLENGE_SELECTED_ANTECEDENT,
            SemanticReferenceReason.SPECIALIST_VALIDATION_SUPPORTED,
            SemanticReferenceReason.SPECIALIST_CONTRASTIVE_CONFIRMATION,
            SemanticReferenceReason.SPECIALIST_REJECTED_CONTRASTIVE_SELECTION,
        }:
            raise ValueError("Resolved semantic reference reason drifted.")
        return ReferenceStatus.RESOLVED, ReferenceReason.UNIQUE_SEMANTIC_ANTECEDENT
    if decision.status is SemanticReferenceStatus.AMBIGUOUS:
        if decision.reason not in {
            SemanticReferenceReason.CHALLENGE_AMBIGUOUS,
            SemanticReferenceReason.SPECIALIST_CHALLENGE_DISAGREEMENT,
        }:
            raise ValueError("Ambiguous semantic reference reason drifted.")
        return ReferenceStatus.AMBIGUOUS, ReferenceReason.MULTIPLE_SEMANTIC_ANTECEDENTS
    return ReferenceStatus.UNRESOLVED, ReferenceReason.SEMANTIC_ANTECEDENT_MISSING


def reference_trace_key(item: ExtractionStageTrace) -> tuple[str, int, str]:
    return item.trace_run_id, item.ordinal, item.id
