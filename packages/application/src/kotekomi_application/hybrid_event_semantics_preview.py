"""HP-6 bounded governed-event semantics and independent source-support orchestration."""

from __future__ import annotations

import hashlib
import json
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal, Protocol, cast, runtime_checkable

from kotekomi_domain import (
    HYBRID_EVENT_SEMANTICS_V4,
    AssignmentOrigin,
    DocumentNode,
    DocumentRepresentationBundle,
    EvidenceTarget,
    EvidenceValidationAttempt,
    EvidenceValidationAttemptStatus,
    ExtractionTask,
    ModelRun,
    ModelRunStatus,
    SemanticArgumentTargetKind,
    TemporalRelation,
    canonical_evidence_target_digest,
    hybrid_event_semantics_profile_sha256,
)
from kotekomi_domain.hybrid_event_ontology import EventFrameDefinition, FrameRoleDefinition
from kotekomi_domain.models import JsonValue

from kotekomi_application.context_planning import (
    HYBRID_MENTION_EVIDENCE_SELECTION_V1,
    PARAGRAPH_SEGMENT_V3,
    AnalysisUnit,
    ContextManifest,
    ContextManifestInput,
    ContextManifestStatus,
    ContextModelProfile,
    ContextPlanningLedger,
    ContextTokenizer,
    RetrievalSelectionAnalysisUnitInput,
    SourceCopyView,
    SourceSegment,
    SourceSegmentAnalysisUnitInput,
    authored_quote_predecessor,
    build_context_manifest,
    create_analysis_unit_from_retrieval_selection,
    create_analysis_unit_from_source_segment,
    derive_source_copy_view,
    load_context_manifest,
    paragraph_source_segments,
    verify_context_manifest,
)
from kotekomi_application.direct_source_event import (
    bind_complete_predicate_arguments,
    derive_direct_source_event,
    literal_source_coverage,
    native_auxiliary_presentation_policy,
)
from kotekomi_application.event_entity_connections import (
    EventEntityLinguisticToken,
    event_entity_linguistic_evidence_from_trace,
)
from kotekomi_application.evidence_targets import (
    EvidenceTargetReplayLedger,
    source_span_evidence_target,
    validate_evidence_target_record,
    verify_evidence_target,
)
from kotekomi_application.extraction_stage_trace import (
    ExtractionStageStatus,
    ExtractionStageTrace,
    build_extraction_stage_trace,
)
from kotekomi_application.hybrid_document_references import (
    HybridReferencePreview,
    ReferenceDecision,
    ReferenceSpan,
    ReferenceStatus,
)
from kotekomi_application.hybrid_event_semantics import (
    AUTHORED_QUOTE_ATTRIBUTION_POLICY_ID,
    EXPLICIT_EVENT_SEMANTICS_ROUTE_POLICIES,
    HYBRID_EVENT_FRAME_FIT_PROMPT_ID,
    HYBRID_EVENT_FRAME_FIT_SCHEMA_ID,
    HYBRID_EVENT_FRAME_SELECTION_PROMPT_ID,
    HYBRID_EVENT_FRAME_SELECTION_SCHEMA_ID,
    HYBRID_EVENT_NLI_ENTAILMENT_THRESHOLD,
    HYBRID_EVENT_PRESENTATION_PROMPT_ID,
    HYBRID_EVENT_PRESENTATION_SCHEMA_ID,
    HYBRID_EVENT_ROLE_SELECTION_PROMPT_ID,
    HYBRID_EVENT_ROLE_SELECTION_SCHEMA_ID,
    HYBRID_EVENT_SEMANTICS_POLICY_ID,
    HYBRID_SEMANTIC_SUPPORT_PROMPT_ID,
    HYBRID_SEMANTIC_SUPPORT_SCHEMA_ID,
    SOURCE_BOUND_TIME_PRESENTATION_POLICIES,
    SOURCE_LITERAL_SCOPE_POLICY_ID,
    SOURCE_LITERAL_SUBJECT_POLICY_ID,
    SOURCE_NESTED_SUBJECT_POLICY_ID,
    SOURCE_PREDICATE_CONTEXT_POLICY_ID,
    SOURCE_PURPOSE_POLICY_ID,
    AuthoredQuoteAttributionAssessment,
    AuthoredQuoteContextPacket,
    DirectEventAssessment,
    EventArgumentAssignmentDraft,
    EventArgumentTargetDraft,
    EventAttributionKind,
    EventSemanticDraft,
    EventSubjectDraft,
    EventTypeAssignment,
    EventTypeAssignmentStatus,
    HybridEventSemanticsPreview,
    HybridEventSemanticsStatus,
    SemanticCoverageGap,
    SemanticCoverageGapCode,
    SemanticQualifierDraft,
    SemanticStatement,
    SemanticStatementKind,
    SemanticSupportJudgment,
    SourceGroundedEventDraft,
    SupportOutcome,
    authored_quote_evidence_target,
    build_event_argument_assignment_draft,
    build_event_argument_target_draft,
    build_event_semantic_draft,
    build_event_subject_draft,
    build_event_type_assignment,
    build_hybrid_event_semantics_preview,
    build_semantic_coverage_gap,
    build_semantic_qualifier_draft,
    build_semantic_statement,
    build_semantic_support_judgment,
    build_source_grounded_event_draft,
    canonical_hybrid_event_semantics_preview_bytes,
    event_subject_draft_id,
    hybrid_event_semantics_preview_sha256,
    native_literal_binding_matches_route,
    resolve_unique_source_literal,
)
from kotekomi_application.hybrid_event_semantics_model_output import (
    EventFrameFitDecision,
    EventFrameSelection,
    EventPresentationSelection,
    EventSemanticArgumentProposal,
    EventSemanticLineRejection,
    EventSemanticProposal,
    EventSemanticQualifierProposal,
    EventSemanticRoleTargetProposal,
    SemanticSupportModelJudgment,
    event_frame_fit_schema_bytes,
    event_frame_selection_schema_bytes,
    event_presentation_schema_bytes,
    event_semantic_role_target_schema_bytes,
    parse_event_frame_fit_output,
    parse_event_frame_selection_output,
    parse_event_presentation_output,
    parse_event_semantic_role_target_output,
    parse_semantic_support_output,
    semantic_support_schema_bytes,
)
from kotekomi_application.hybrid_event_trigger_preview import (
    HybridEventTriggerArchive,
    HybridEventTriggerLedger,
    ReplayedHybridEventTriggerLineage,
    replay_hybrid_event_trigger_lineage,
    source_occurrences,
)
from kotekomi_application.hybrid_event_triggers import (
    EventTriggerDraft,
    HybridEventTriggerPreview,
    HybridEventTriggerStatus,
    canonical_hybrid_event_trigger_preview_bytes,
    event_trigger_grounding_error,
)
from kotekomi_application.hybrid_mention_boundary_adjudication import (
    effective_mention_candidate_ids,
)
from kotekomi_application.hybrid_mention_interpretation import (
    ContextualKind,
    HybridExtractionPreview,
    MentionCandidate,
    MentionInterpretation,
    Referentiality,
    hybrid_source_segment_id,
)
from kotekomi_application.ports import ArchivePutOutcome
from kotekomi_application.predicate_argument_receipt import (
    PREDICATE_ARGUMENT_OBSERVATION_STAGE,
    PREDICATE_ARGUMENT_STAGE,
    PredicateArgumentCandidate,
    PredicateArgumentReceipt,
    predicate_argument_trace,
    receipts_from_predicate_argument_observations,
    replay_predicate_argument_stage_evidence,
)
from kotekomi_application.quoted_reporting import has_quotation_delimiter
from kotekomi_application.semantic_proposition import (
    NATIVE_AUXILIARY_ROLE_POLICIES,
    NATIVE_LITERAL_ROLE_POLICIES,
    NATIVE_LITERAL_ROLE_POLICY_ID,
    NATIVE_LITERAL_SCOPE_ROLE_POLICY_ID,
    NATIVE_LITERAL_SUBJECT_ROLE_POLICY_ID,
    NATIVE_NESTED_SUBJECT_ROLE_POLICY_ID,
    NATIVE_PREDICATE_CONTEXT_ROLE_POLICIES,
    NATIVE_PURPOSE_ROLE_POLICY_ID,
    CompleteProposition,
    DirectSourceEvent,
    NativeAuxiliaryPresentationPolicy,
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
from kotekomi_application.source_grounded_events import (
    build_source_grounded_event,
    derive_event_scope_prerequisite,
    replay_event_scope_prerequisite,
    validate_source_grounded_event,
)
from kotekomi_application.source_name_admission import (
    InterpretedSourceMention,
    evaluate_source_name_admission,
    interpreted_source_mentions,
)
from kotekomi_application.source_occurrences import SourceOccurrence
from kotekomi_application.source_ranges import (
    SourceCitationMarker,
    SourceRange,
    citation_markers_for_evidence,
)
from kotekomi_application.source_token_windows import (
    ProjectedSourceRole,
    RoleReferenceBinding,
    bind_role_references,
)
from kotekomi_application.staged_model_extraction import (
    BoundedExtractionInput,
    BoundedExtractionOutcome,
    ExecutionSetting,
    ModelExecutionSpec,
    ModelRunIdFactory,
    ModelTaskRuntime,
    PinnedTaskSchema,
    StagedExtractionLedger,
    TaskSchemaRegistry,
    run_bounded_extraction,
)

if TYPE_CHECKING:
    from kotekomi_application.hybrid_document_orchestration import (
        HybridPipelinePolicyManifest,
        ValidatedHybridParagraphReceipt,
    )

HYBRID_EVENT_SEMANTICS_EVIDENCE_VALIDATOR = "hybrid_event_semantics_evidence_v1"
HYBRID_EVENT_SEMANTICS_SOURCE_ALIGNMENT = "exact_then_whitespace_equivalent_unique_v1"


class HybridEventSemanticsLedger(HybridEventTriggerLedger, StagedExtractionLedger, Protocol):
    pass


class HybridEventSemanticsArchive(HybridEventTriggerArchive, Protocol):
    def put_model_run_output(
        self, model_run_id: str, payload: bytes, expected_digest: str
    ) -> object: ...

    def put_hybrid_event_semantics_preview(
        self,
        preview: HybridEventSemanticsPreview,
        payload: bytes,
        expected_sha256: str,
    ) -> ArchivePutOutcome: ...

    def read_hybrid_event_semantics_preview(
        self, preview_id: str
    ) -> tuple[bytes, HybridEventSemanticsPreview]:
        """Return the exact Archive bytes and their canonically validated Preview."""
        ...


@runtime_checkable
class DirectSupportReplayLedger(Protocol):
    def get_extraction_task(self, record_id: str) -> ExtractionTask | None: ...
    def get_model_run(self, record_id: str) -> ModelRun | None: ...


@runtime_checkable
class DirectSupportReplayArchive(Protocol):
    def read_model_run_output(self, model_run_id: str) -> bytes: ...


@dataclass(frozen=True)
class HybridEventSemanticsCommand:
    parent_preview_id: str
    model_profile: ContextModelProfile
    generation_parameters: tuple[ExecutionSetting, ...]
    governed_enrichment_requested: bool = True
    direct_source_assertions_requested: bool = False
    predicate_argument_receipts: tuple[PredicateArgumentReceipt, ...] = ()
    authored_quote_context: AuthoredQuoteContextPacket | None = None
    authored_quote_attribution_requested: bool = False
    verified_quote_predecessor: tuple[ValidatedHybridParagraphReceipt, str] | None = None


@dataclass(frozen=True)
class HybridEventSemanticsResult:
    preview: HybridEventSemanticsPreview
    sha256: str


@dataclass(frozen=True)
class VerifiedAuthoredQuoteCarrier:
    event: SourceGroundedEventDraft
    trigger: EventTriggerDraft
    carrier: EvidenceTarget
    quote: EvidenceTarget
    prior_plan_id: str
    policy: HybridPipelinePolicyManifest
    scope_closed: bool
    citation_reference_ids: tuple[str, ...]


@dataclass(frozen=True)
class VerifiedNativeDirectSource:
    """Exact typed Source evidence carried from one supported HP6 replay."""

    complete_proposition_id: str
    source_grounded_event_id: str
    receipt_trace_id: str
    linguistic_trace_id: str
    receipt: PredicateArgumentReceipt
    tokens: tuple[EventEntityLinguisticToken, ...]


@dataclass(frozen=True)
class VerifiedNativeRoleSource:
    """Already replayed native receipt and its exact segment, not a qualification."""

    candidate: PredicateArgumentCandidate
    support_target: EvidenceTarget
    citation_markers: tuple[SourceCitationMarker, ...]


@dataclass(frozen=True)
class ReplayedHybridEventSemantics:
    preview: HybridEventSemanticsPreview
    trigger_lineage: ReplayedHybridEventTriggerLineage
    quote_carrier: VerifiedAuthoredQuoteCarrier | None = None
    native_role_candidates: tuple[PredicateArgumentCandidate, ...] = ()
    native_direct_sources: tuple[VerifiedNativeDirectSource, ...] = ()
    native_role_sources: tuple[VerifiedNativeRoleSource, ...] = ()

    @property
    def trigger(self) -> HybridEventTriggerPreview:
        return self.trigger_lineage.preview


@dataclass(frozen=True)
class _SegmentContext:
    segment: SourceSegment
    segment_id: str
    support_target: EvidenceTarget
    support_attempt: EvidenceValidationAttempt
    source_citations: tuple[SourceCitationMarker, ...] = ()


@dataclass(frozen=True)
class _SourceContext:
    parent: HybridEventTriggerPreview
    bundle: DocumentRepresentationBundle
    mentions: HybridExtractionPreview
    references: HybridReferencePreview
    triggers: dict[str, EventTriggerDraft]
    candidates: dict[str, MentionCandidate]
    segments: dict[str, _SegmentContext]
    source_id: str
    document_id: str


@dataclass(frozen=True)
class _LocalInputs:
    candidates: dict[str, MentionCandidate]
    reference_metadata: dict[str, tuple[ReferenceDecision, tuple[ReferenceSpan, ...]]]
    source_text: str
    source_copy: SourceCopyView
    occurrences: dict[str, SourceOccurrence]


@dataclass(frozen=True)
class _ConstructedEvent:
    event: EventSemanticDraft | None
    targets: tuple[EventArgumentTargetDraft, ...]
    assignments: tuple[EventArgumentAssignmentDraft, ...]
    qualifiers: tuple[SemanticQualifierDraft, ...]
    gaps: tuple[SemanticCoverageGap, ...]
    statements: tuple[SemanticStatement, ...]
    proposition: CompleteProposition
    evidence_targets: tuple[EvidenceTarget, ...]
    evidence_attempts: tuple[EvidenceValidationAttempt, ...]


class _SemanticSchemaRegistry:
    def resolve(self, schema_id: str) -> PinnedTaskSchema:
        if schema_id == HYBRID_EVENT_FRAME_SELECTION_SCHEMA_ID:
            return PinnedTaskSchema(
                schema_id,
                event_frame_selection_schema_bytes(),
                schema_id,
                parse_event_frame_selection_output,
            )
        if schema_id == HYBRID_EVENT_FRAME_FIT_SCHEMA_ID:
            return PinnedTaskSchema(
                schema_id,
                event_frame_fit_schema_bytes(),
                schema_id,
                parse_event_frame_fit_output,
            )
        if schema_id == HYBRID_EVENT_ROLE_SELECTION_SCHEMA_ID:
            return PinnedTaskSchema(
                schema_id,
                event_semantic_role_target_schema_bytes(),
                schema_id,
                parse_event_semantic_role_target_output,
            )
        if schema_id == HYBRID_EVENT_PRESENTATION_SCHEMA_ID:
            return PinnedTaskSchema(
                schema_id,
                event_presentation_schema_bytes(),
                schema_id,
                parse_event_presentation_output,
            )
        if schema_id == HYBRID_SEMANTIC_SUPPORT_SCHEMA_ID:
            return PinnedTaskSchema(
                schema_id,
                semantic_support_schema_bytes(),
                schema_id,
                parse_semantic_support_output,
            )
        raise ValueError(f"Unsupported HP-6 task schema: {schema_id}")


def run_hybrid_event_semantics_preview(
    *,
    command: HybridEventSemanticsCommand,
    ledger: HybridEventSemanticsLedger,
    archive: HybridEventSemanticsArchive,
    model_runtime: ModelTaskRuntime,
    model_run_id_factory: ModelRunIdFactory,
    tokenizer: ContextTokenizer,
    frame_selection_prompt_bytes: bytes,
    frame_fit_prompt_bytes: bytes,
    role_selection_prompt_bytes: bytes,
    presentation_prompt_bytes: bytes,
    support_prompt_bytes: bytes,
    nli_runtime: NaturalLanguageInferencePort,
) -> HybridEventSemanticsResult:
    """Build governed semantic drafts and independently verify every statement."""
    context = _load_context(
        replay_hybrid_event_trigger_lineage(command.parent_preview_id, archive), ledger
    )
    registry: TaskSchemaRegistry = _SemanticSchemaRegistry()
    frame_selection_schema = registry.resolve(HYBRID_EVENT_FRAME_SELECTION_SCHEMA_ID)
    frame_fit_schema = registry.resolve(HYBRID_EVENT_FRAME_FIT_SCHEMA_ID)
    role_selection_schema = registry.resolve(HYBRID_EVENT_ROLE_SELECTION_SCHEMA_ID)
    presentation_schema = registry.resolve(HYBRID_EVENT_PRESENTATION_SCHEMA_ID)
    support_schema = registry.resolve(HYBRID_SEMANTIC_SUPPORT_SCHEMA_ID)
    parent_sha256 = hashlib.sha256(
        canonical_hybrid_event_trigger_preview_bytes(context.parent)
    ).hexdigest()
    if command.authored_quote_context is not None and command.governed_enrichment_requested:
        raise ValueError("Authored quote context requires the ordinary direct source route.")
    common = _preview_common(
        context,
        parent_sha256,
        frame_selection_prompt_bytes,
        frame_selection_schema,
        frame_fit_prompt_bytes,
        frame_fit_schema,
        role_selection_prompt_bytes,
        role_selection_schema,
        presentation_prompt_bytes,
        presentation_schema,
        support_prompt_bytes,
        support_schema,
    )
    if (
        command.predicate_argument_receipts
        and context.parent.terminal_status is HybridEventTriggerStatus.BLOCKED
    ):
        raise ValueError("Predicate argument receipts require retained HP-4 Source evidence.")
    if context.parent.terminal_status is HybridEventTriggerStatus.BLOCKED:
        preview = build_hybrid_event_semantics_preview(
            **common,
            governed_enrichment_requested=command.governed_enrichment_requested,
            terminal_status=HybridEventSemanticsStatus.BLOCKED,
            diagnostics=("hp4_status:blocked",),
        )
        return _result(preview)

    events: list[EventSemanticDraft] = []
    targets: list[EventArgumentTargetDraft] = []
    assignments: list[EventArgumentAssignmentDraft] = []
    qualifiers: list[SemanticQualifierDraft] = []
    gaps: list[SemanticCoverageGap] = []
    statements: list[SemanticStatement] = []
    judgments: list[SemanticSupportJudgment] = []
    propositions: list[CompleteProposition] = []
    nli_observations: list[NliObservation] = []
    proposition_decisions: list[PropositionDecision] = []
    evidence_targets: dict[str, EvidenceTarget] = {}
    evidence_attempts: dict[str, EvidenceValidationAttempt] = {}
    task_ids: list[str] = []
    run_ids: list[str] = []
    observations = receipts_from_predicate_argument_observations(
        context.parent,
        {key: segment.support_target.exact_text for key, segment in context.segments.items()},
    )
    if observations and command.predicate_argument_receipts:
        raise ValueError("HP-6 must have one specialist candidate source.")
    receipts = observations or command.predicate_argument_receipts
    verified_candidates = _predicate_argument_candidates(receipts, context)
    traces = [trace for trace, _ in verified_candidates]
    diagnostics: list[str] = []
    event_type_assignments: list[EventTypeAssignment] = []
    manifest_cache: dict[
        str,
        tuple[
            ContextManifest,
            ContextManifest,
            ContextManifest,
            ContextManifest,
            ContextManifest,
        ],
    ] = {}

    subjects = tuple(
        build_event_subject_draft(parent_preview_id=context.parent.id, trigger_id=item.id)
        for item in context.parent.triggers
    )
    (
        source_grounded_events,
        source_evidence_targets,
        source_evidence_attempts,
        source_grounding_diagnostics,
    ) = _build_source_grounded_events(context, subjects, ledger)
    diagnostics.extend(source_grounding_diagnostics)
    evidence_targets.update({item.id: item for item in source_evidence_targets})
    evidence_attempts.update({item.id: item for item in source_evidence_attempts})
    _persist_evidence_records(source_evidence_targets, source_evidence_attempts, ledger)
    grounded_subject_ids = {item.event_subject_id for item in source_grounded_events}
    subjects = tuple(item for item in subjects if item.id in grounded_subject_ids)
    source_event_by_subject = {item.event_subject_id: item for item in source_grounded_events}

    if not command.governed_enrichment_requested:
        quote_packet = command.authored_quote_context
        quote_attribution = None
        quote_support_context_id = None
        if quote_packet is not None:
            quote_targets, quote_attempts = _authored_quote_evidence(
                quote_packet,
                context.bundle,
                context.parent.paragraph_node_id,
                context.source_id,
                ledger,
            )
            _persist_evidence_records(quote_targets, quote_attempts, ledger)
            evidence_targets.update({target.id: target for target in quote_targets})
            evidence_attempts.update({attempt.id: attempt for attempt in quote_attempts})
            if command.authored_quote_attribution_requested:
                carrier = _verified_authored_quote_carrier(
                    quote_packet,
                    context.bundle,
                    ledger,
                    archive,
                    command.verified_quote_predecessor,
                )
                if carrier is None or not carrier.scope_closed:
                    diagnostics.append("authored_quote_carrier_scope_held")
                else:
                    unit = create_analysis_unit_from_retrieval_selection(
                        RetrievalSelectionAnalysisUnitInput(
                            representation_id=context.parent.representation_id,
                            focus_node_ids=(context.parent.paragraph_node_id,),
                            policy_id=HYBRID_EVENT_SEMANTICS_POLICY_ID,
                            task_type="hybrid_event_semantics_preview",
                        ),
                        ledger,
                    )
                    support_manifest = _build_manifest(
                        unit=unit,
                        profile=command.model_profile,
                        prompt_id=HYBRID_SEMANTIC_SUPPORT_PROMPT_ID,
                        prompt_bytes=support_prompt_bytes,
                        schema=support_schema,
                        ledger=ledger,
                        tokenizer=tokenizer,
                        allow_unready=True,
                    )
                    quote_support_context_id = support_manifest.id
                    if _quote_support_context_ready(support_manifest, quote_packet):
                        proposition, premise = _quote_proposition(quote_packet, carrier)
                        task_input, outcome = _execute_source_support(
                            statement=proposition,
                            context=context,
                            evidence_target=carrier.carrier,
                            authored_quote=carrier.quote,
                            manifest=support_manifest,
                            command=command,
                            ledger=ledger,
                            archive=archive,
                            model_runtime=model_runtime,
                            model_run_id_factory=model_run_id_factory,
                            tokenizer=tokenizer,
                            registry=registry,
                            support_prompt_bytes=support_prompt_bytes,
                            support_schema=support_schema,
                        )
                        task_id, run_id = outcome.extraction_task.id, outcome.model_run.id
                        task_ids.append(task_id)
                        run_ids.append(run_id)
                        judgment = _support_judgment(
                            proposition,
                            outcome.semantic_support_judgment,
                            task_id,
                            run_id,
                            outcome.model_run.status,
                        )
                        observation, decision, error = _challenge_proposition(
                            proposition, premise, judgment, nli_runtime
                        )
                        trace = _support_trace(
                            statement=proposition,
                            source_segment_id=carrier.event.source_segment_id,
                            evidence_target=carrier.carrier,
                            authored_quote=carrier.quote,
                            task_input=task_input,
                            prompt_bytes=support_prompt_bytes,
                            schema=support_schema,
                            task_id=task_id,
                            model_run_id=run_id,
                            model_status=outcome.model_run.status,
                            raw_output_sha256=outcome.model_run.output_digest,
                            judgment=judgment,
                        )
                        traces.extend(
                            (
                                trace,
                                _nli_trace(
                                    proposition=proposition,
                                    premise=premise,
                                    source_segment_id=carrier.event.source_segment_id,
                                    observation=observation,
                                    decision=decision,
                                    error=error,
                                    parent_trace_id=trace.id,
                                ),
                            )
                        )
                        quote_attribution = AuthoredQuoteAttributionAssessment(
                            context_sha256=quote_packet.semantic_sha256,
                            premise_sha256=hashlib.sha256(premise.encode()).hexdigest(),
                            proposition=proposition,
                            extraction_task_id=task_id,
                            model_run_id=run_id,
                            support_judgment=judgment,
                            nli_observation=observation,
                            decision=decision,
                        )
                        if decision.disposition is not PropositionDisposition.SUPPORTED:
                            diagnostics.append("authored_quote_attribution_held")
                    else:
                        diagnostics.append("authored_quote_support_context_unavailable")
            else:
                diagnostics.append(
                    "authored_quote_carrier_held"
                    if quote_packet.candidate is None
                    else "authored_quote_attribution_not_qualified"
                )
        direct_assessments: list[DirectEventAssessment] = []
        if command.direct_source_assertions_requested and not (
            quote_packet is not None and command.authored_quote_attribution_requested
        ):
            for source_event in source_grounded_events:
                trigger = context.triggers[source_event.trigger_id]
                segment = context.segments[trigger.source_segment_id]
                binding_policy = NATIVE_LITERAL_ROLE_POLICY_ID if observations else None
                # Already complete source binding owns its exact proposition;
                # optional specialist geometry cannot displace it or re-ask known roles.
                direct: tuple[DirectSourceEvent, str | None, str] | None = _direct_source_candidate(
                    context, source_event, trigger, segment
                )
                receipt_trace: ExtractionStageTrace | None = None
                presentation_trace = None
                literal_selection_trace = None
                missing_object = False
                auxiliary_policy: NativeAuxiliaryPresentationPolicy | None = None
                reference_ids: tuple[str, ...] = ()
                literal_role_bindings: tuple[RoleReferenceBinding, ...] | None = None
                if direct is None:
                    specialist = _specialist_literal_candidate(
                        context,
                        source_event,
                        trigger,
                        segment,
                        verified_candidates,
                        binding_policy=binding_policy,
                        route_policy_id=HYBRID_EVENT_SEMANTICS_POLICY_ID,
                    )
                    if specialist is None and binding_policy:
                        specialist = _specialist_literal_candidate(
                            context,
                            source_event,
                            trigger,
                            segment,
                            verified_candidates,
                            binding_policy=binding_policy,
                            missing_object_candidate=True,
                            route_policy_id=HYBRID_EVENT_SEMANTICS_POLICY_ID,
                        )
                        missing_object = specialist is not None
                    if specialist is None:
                        continue
                    direct = specialist.direct
                    receipt_trace = specialist.trace
                    reference_ids = specialist.reference_ids
                    literal_role_bindings = specialist.literal_role_bindings
                    auxiliary_policy = specialist.auxiliary_policy
                bound, candidate_id, linguistic_trace_id = direct
                if bound.predicate_auxiliaries and auxiliary_policy is None:
                    # Preserve unqualified auxiliary geometry; do not infer actuality
                    # from parser tags or the literal NLI hypothesis.
                    diagnostics.append(f"direct_auxiliary_actuality_held:{source_event.id}")
                    continue
                unit = create_analysis_unit_from_source_segment(
                    SourceSegmentAnalysisUnitInput(
                        representation_id=context.parent.representation_id,
                        paragraph_node_id=context.parent.paragraph_node_id,
                        source_segment_label=segment.segment.label,
                        policy_id=HYBRID_EVENT_SEMANTICS_POLICY_ID,
                        task_type="hybrid_event_semantics_preview",
                    ),
                    ledger,
                )
                local = _local_inputs(context, segment) if receipt_trace is not None else None
                subject = next(x for x in subjects if x.id == source_event.event_subject_id)
                if missing_object and receipt_trace is not None:
                    assert local is not None
                    role_manifest = _build_manifest(
                        unit=unit,
                        profile=command.model_profile,
                        prompt_id=HYBRID_EVENT_ROLE_SELECTION_PROMPT_ID,
                        prompt_bytes=role_selection_prompt_bytes,
                        schema=role_selection_schema,
                        ledger=ledger,
                        tokenizer=tokenizer,
                    )
                    if role_manifest.status is not ContextManifestStatus.READY:
                        diagnostics.append(f"direct_object_context_unavailable:{source_event.id}")
                        continue
                    role_input = _literal_object_selection_input(trigger, segment, local, bound)
                    role_outcome = _execute_event_judgment(
                        task_type="hybrid_event_role_selection",
                        subject_id=subject.id,
                        context=context,
                        manifest=role_manifest,
                        task_input=role_input,
                        command=command,
                        ledger=ledger,
                        archive=archive,
                        model_runtime=model_runtime,
                        model_run_id_factory=model_run_id_factory,
                        tokenizer=tokenizer,
                        registry=registry,
                        prompt_bytes=role_selection_prompt_bytes,
                        schema=role_selection_schema,
                    )
                    task_ids.append(role_outcome.extraction_task.id)
                    run_ids.append(role_outcome.model_run.id)
                    selection = role_outcome.event_semantic_role_target_proposal
                    literal_selection_trace = _role_selection_trace(
                        subject=subject,
                        frame=None,
                        role=None,
                        trigger=trigger,
                        segment=segment,
                        task_input=role_input,
                        prompt_bytes=role_selection_prompt_bytes,
                        schema=role_selection_schema,
                        task_id=role_outcome.extraction_task.id,
                        model_run_id=role_outcome.model_run.id,
                        model_status=role_outcome.model_run.status,
                        raw_output_sha256=role_outcome.model_run.output_digest,
                        proposal=selection,
                        parent_trace_id=receipt_trace.id,
                        literal=bound,
                    )
                    traces.append(literal_selection_trace)
                    if (
                        role_outcome.model_run.status is not ModelRunStatus.SUCCEEDED
                        or not _literal_object_selected(
                            selection,
                            bound,
                            local,
                            context.parent.traces,
                            direct[2],
                            policy_id=HYBRID_EVENT_SEMANTICS_POLICY_ID,
                        )
                    ):
                        diagnostics.append(f"direct_object_held:{source_event.id}")
                        continue
                proposition = build_complete_proposition(
                    kind=PropositionKind.EVENT,
                    subject_record_id=source_event.id,
                    text=bound.statement.text,
                    evidence_target_id=segment.support_target.id,
                )
                if receipt_trace is not None:
                    assert local is not None
                    presentation_manifest = _build_manifest(
                        unit=unit,
                        profile=command.model_profile,
                        prompt_id=HYBRID_EVENT_PRESENTATION_PROMPT_ID,
                        prompt_bytes=presentation_prompt_bytes,
                        schema=presentation_schema,
                        ledger=ledger,
                        tokenizer=tokenizer,
                    )
                    if presentation_manifest.status is not ContextManifestStatus.READY:
                        diagnostics.append(
                            f"direct_presentation_context_unavailable:{source_event.id}"
                        )
                        continue
                    presentation_input = _literal_presentation_input(
                        trigger,
                        segment,
                        local,
                        bound,
                        route_policy_id=HYBRID_EVENT_SEMANTICS_POLICY_ID,
                    )
                    presentation_outcome = _execute_event_judgment(
                        task_type="hybrid_event_presentation",
                        subject_id=subject.id,
                        context=context,
                        manifest=presentation_manifest,
                        task_input=presentation_input,
                        command=command,
                        ledger=ledger,
                        archive=archive,
                        model_runtime=model_runtime,
                        model_run_id_factory=model_run_id_factory,
                        tokenizer=tokenizer,
                        registry=registry,
                        prompt_bytes=presentation_prompt_bytes,
                        schema=presentation_schema,
                    )
                    task_ids.append(presentation_outcome.extraction_task.id)
                    run_ids.append(presentation_outcome.model_run.id)
                    presentation = presentation_outcome.event_presentation_selection
                    presentation_trace = _event_presentation_trace(
                        subject=subject,
                        frame=None,
                        trigger=trigger,
                        segment=segment,
                        task_input=presentation_input,
                        prompt_bytes=presentation_prompt_bytes,
                        schema=presentation_schema,
                        task_id=presentation_outcome.extraction_task.id,
                        model_run_id=presentation_outcome.model_run.id,
                        model_status=presentation_outcome.model_run.status,
                        raw_output_sha256=presentation_outcome.model_run.output_digest,
                        selection=presentation,
                        rejections=presentation_outcome.event_presentation_line_rejections,
                        parent_trace_ids=tuple(
                            sorted(
                                (
                                    receipt_trace.id,
                                    *(
                                        (literal_selection_trace.id,)
                                        if literal_selection_trace
                                        else ()
                                    ),
                                )
                            )
                        ),
                    )
                    traces.append(presentation_trace)
                    if (
                        presentation_outcome.model_run.status is not ModelRunStatus.SUCCEEDED
                        or presentation_outcome.event_presentation_line_rejections
                        or not _literal_presentation_supported(
                            presentation,
                            bound,
                            local,
                            route_policy_id=HYBRID_EVENT_SEMANTICS_POLICY_ID,
                        )
                    ):
                        diagnostics.append(f"direct_presentation_held:{source_event.id}")
                        continue
                support_manifest = _build_manifest(
                    unit=unit,
                    profile=command.model_profile,
                    prompt_id=HYBRID_SEMANTIC_SUPPORT_PROMPT_ID,
                    prompt_bytes=support_prompt_bytes,
                    schema=support_schema,
                    ledger=ledger,
                    tokenizer=tokenizer,
                )
                if support_manifest.status is not ContextManifestStatus.READY:
                    diagnostics.append(
                        f"direct_source_support_context_unavailable:{source_event.id}"
                    )
                    continue
                task_input, outcome = _execute_source_support(
                    statement=proposition,
                    context=context,
                    evidence_target=segment.support_target,
                    manifest=support_manifest,
                    command=command,
                    ledger=ledger,
                    archive=archive,
                    model_runtime=model_runtime,
                    model_run_id_factory=model_run_id_factory,
                    tokenizer=tokenizer,
                    registry=registry,
                    support_prompt_bytes=support_prompt_bytes,
                    support_schema=support_schema,
                    literal_role_bindings=literal_role_bindings,
                    purpose=bound.purpose,
                )
                task_id, run_id = outcome.extraction_task.id, outcome.model_run.id
                task_ids.append(task_id)
                run_ids.append(run_id)
                judgment = _support_judgment(
                    proposition,
                    outcome.semantic_support_judgment,
                    task_id,
                    run_id,
                    outcome.model_run.status,
                )
                observation, decision, error = _challenge_proposition(
                    proposition,
                    segment.support_target.exact_text,
                    judgment,
                    nli_runtime,
                )
                support_trace = _support_trace(
                    statement=proposition,
                    source_segment_id=segment.segment_id,
                    evidence_target=segment.support_target,
                    task_input=task_input,
                    prompt_bytes=support_prompt_bytes,
                    schema=support_schema,
                    task_id=task_id,
                    model_run_id=run_id,
                    model_status=outcome.model_run.status,
                    raw_output_sha256=outcome.model_run.output_digest,
                    judgment=judgment,
                )
                traces.append(support_trace)
                traces.append(
                    _nli_trace(
                        proposition=proposition,
                        premise=segment.support_target.exact_text,
                        source_segment_id=segment.segment_id,
                        observation=observation,
                        decision=decision,
                        error=error,
                        parent_trace_id=support_trace.id,
                    )
                )
                direct_assessments.append(
                    DirectEventAssessment(
                        source_grounded_event_id=source_event.id,
                        subject_candidate_id=candidate_id,
                        linguistic_trace_id=linguistic_trace_id,
                        source_text_sha256=source_event.source_text_sha256,
                        bound=bound,
                        proposition=proposition,
                        extraction_task_id=task_id,
                        model_run_id=run_id,
                        support_judgment=judgment,
                        nli_observation=observation,
                        decision=decision,
                        predicate_argument_trace_id=receipt_trace.id
                        if receipt_trace is not None
                        else None,
                        presentation_trace_id=presentation_trace.id if presentation_trace else None,
                        role_reference_decision_ids=reference_ids,
                        literal_object_selection_trace_id=literal_selection_trace.id
                        if literal_selection_trace
                        else None,
                        auxiliary_presentation_policy=auxiliary_policy,
                        specialist_binding_policy=binding_policy
                        if receipt_trace is not None
                        else None,
                    )
                )
        if (
            quote_packet is not None
            and command.authored_quote_attribution_requested
            and source_grounded_events
        ):
            diagnostics.append("authored_quote_inner_event_scope_held")
        if context.parent.terminal_status is HybridEventTriggerStatus.PARTIAL:
            diagnostics.append("hp4_status:partial")
        preview = build_hybrid_event_semantics_preview(
            **common,
            source_grounded_events=source_grounded_events,
            governed_enrichment_requested=False,
            authored_quote_context=quote_packet,
            authored_quote_attribution=quote_attribution,
            authored_quote_attribution_policy=AUTHORED_QUOTE_ATTRIBUTION_POLICY_ID
            if quote_packet is not None and command.authored_quote_attribution_requested
            else None,
            authored_quote_support_context_id=quote_support_context_id,
            direct_assessments=tuple(
                sorted(direct_assessments, key=lambda record: record.source_grounded_event_id)
            ),
            extraction_task_ids=tuple(task_ids),
            model_run_ids=tuple(run_ids),
            traces=tuple(sorted(traces, key=lambda record: record.id)),
            evidence_target_ids=tuple(sorted(evidence_targets)),
            evidence_validation_attempt_ids=tuple(sorted(evidence_attempts)),
            terminal_status=(
                HybridEventSemanticsStatus.PARTIAL
                if diagnostics
                else HybridEventSemanticsStatus.COMPLETE
            ),
            diagnostics=tuple(sorted(set(diagnostics))),
        )
        return _result(preview)

    for subject in subjects:
        trigger = context.triggers[subject.trigger_id]
        segment = context.segments[trigger.source_segment_id]
        manifests = manifest_cache.get(segment.segment_id)
        if manifests is None:
            unit = create_analysis_unit_from_source_segment(
                SourceSegmentAnalysisUnitInput(
                    representation_id=context.parent.representation_id,
                    paragraph_node_id=context.parent.paragraph_node_id,
                    source_segment_label=segment.segment.label,
                    policy_id=HYBRID_EVENT_SEMANTICS_POLICY_ID,
                    task_type="hybrid_event_semantics_preview",
                ),
                ledger,
            )
            manifests = (
                _build_manifest(
                    unit=unit,
                    profile=command.model_profile,
                    prompt_id=HYBRID_EVENT_FRAME_SELECTION_PROMPT_ID,
                    prompt_bytes=frame_selection_prompt_bytes,
                    schema=frame_selection_schema,
                    ledger=ledger,
                    tokenizer=tokenizer,
                ),
                _build_manifest(
                    unit=unit,
                    profile=command.model_profile,
                    prompt_id=HYBRID_EVENT_FRAME_FIT_PROMPT_ID,
                    prompt_bytes=frame_fit_prompt_bytes,
                    schema=frame_fit_schema,
                    ledger=ledger,
                    tokenizer=tokenizer,
                ),
                _build_manifest(
                    unit=unit,
                    profile=command.model_profile,
                    prompt_id=HYBRID_EVENT_ROLE_SELECTION_PROMPT_ID,
                    prompt_bytes=role_selection_prompt_bytes,
                    schema=role_selection_schema,
                    ledger=ledger,
                    tokenizer=tokenizer,
                ),
                _build_manifest(
                    unit=unit,
                    profile=command.model_profile,
                    prompt_id=HYBRID_EVENT_PRESENTATION_PROMPT_ID,
                    prompt_bytes=presentation_prompt_bytes,
                    schema=presentation_schema,
                    ledger=ledger,
                    tokenizer=tokenizer,
                ),
                _build_manifest(
                    unit=unit,
                    profile=command.model_profile,
                    prompt_id=HYBRID_SEMANTIC_SUPPORT_PROMPT_ID,
                    prompt_bytes=support_prompt_bytes,
                    schema=support_schema,
                    ledger=ledger,
                    tokenizer=tokenizer,
                ),
            )
            manifest_cache[segment.segment_id] = manifests
        (
            frame_manifest,
            frame_fit_manifest,
            role_manifest,
            presentation_manifest,
            support_manifest,
        ) = manifests
        local_inputs = _local_inputs(context, segment)
        frame_input = _frame_selection_task_input(
            trigger=trigger,
            segment=segment,
        )
        frame_outcome = run_bounded_extraction(
            BoundedExtractionInput(
                source_id=context.source_id,
                document_id=context.document_id,
                representation_id=context.parent.representation_id,
                context_manifest_id=frame_manifest.id,
                prompt_bytes=frame_selection_prompt_bytes,
                execution_spec=_execution_spec(
                    frame_manifest,
                    model_runtime,
                    command.generation_parameters,
                    frame_selection_schema,
                    frame_input,
                ),
                validator_version="hybrid_event_frame_selection_validator_v1",
                task_type="hybrid_event_frame_selection",
                input_candidate_ids=(subject.id,),
                task_local_input=frame_input,
            ),
            ledger,
            archive,
            model_runtime,
            model_run_id_factory,
            tokenizer,
            registry,
        )
        task_ids.append(frame_outcome.extraction_task.id)
        run_ids.append(frame_outcome.model_run.id)
        frame_selection = frame_outcome.event_frame_selection
        frame_trace = _frame_selection_trace(
            subject=subject,
            trigger=trigger,
            segment=segment,
            task_input=frame_input,
            prompt_bytes=frame_selection_prompt_bytes,
            schema=frame_selection_schema,
            task_id=frame_outcome.extraction_task.id,
            model_run_id=frame_outcome.model_run.id,
            model_status=frame_outcome.model_run.status,
            raw_output_sha256=frame_outcome.model_run.output_digest,
            selection=frame_selection,
        )
        traces.append(frame_trace)
        if (
            frame_selection is None
            or frame_outcome.model_run.status is not ModelRunStatus.SUCCEEDED
        ):
            event_type_assignments.append(
                _type_assignment(
                    source_event_by_subject[subject.id],
                    EventTypeAssignmentStatus.PARTIAL,
                    task_ids=(frame_outcome.extraction_task.id,),
                    model_run_ids=(frame_outcome.model_run.id,),
                    diagnostic_code="frame_selection_failed",
                )
            )
            gaps.append(
                build_semantic_coverage_gap(
                    event_subject_id=subject.id,
                    code=SemanticCoverageGapCode.INVALID_REQUIRED_ENVELOPE,
                    field_value=frame_outcome.model_run.status.value,
                    detail="The frame-selection task did not return a valid decision.",
                )
            )
            diagnostics.append(
                f"frame_selection_failed:{subject.id}:{frame_outcome.model_run.status.value}"
            )
            continue
        if frame_selection.frame_id is None:
            event_type_assignments.append(
                _type_assignment(
                    source_event_by_subject[subject.id],
                    EventTypeAssignmentStatus.UNCLASSIFIED,
                    task_ids=(frame_outcome.extraction_task.id,),
                    model_run_ids=(frame_outcome.model_run.id,),
                    diagnostic_code="no_matching_governed_type",
                )
            )
            gaps.append(
                build_semantic_coverage_gap(
                    event_subject_id=subject.id,
                    code=SemanticCoverageGapCode.UNMAPPED_FRAME,
                    field_value=trigger.event_type_label,
                    detail="No governed frame accurately represented the source event.",
                )
            )
            diagnostics.append(f"unmapped_frame:{subject.id}")
            continue
        try:
            frame_definition = _frame_definition(frame_selection.frame_id)
        except ValueError as error:
            event_type_assignments.append(
                _type_assignment(
                    source_event_by_subject[subject.id],
                    EventTypeAssignmentStatus.PARTIAL,
                    task_ids=(frame_outcome.extraction_task.id,),
                    model_run_ids=(frame_outcome.model_run.id,),
                    diagnostic_code="unknown_governed_type",
                )
            )
            gaps.append(
                build_semantic_coverage_gap(
                    event_subject_id=subject.id,
                    code=SemanticCoverageGapCode.UNMAPPED_FRAME,
                    field_value=frame_selection.frame_id,
                    detail="The selected frame is not in the governed event profile.",
                )
            )
            diagnostics.append(f"frame_selection_mapping_failed:{subject.id}:{error}")
            continue
        frame_fit_input = _frame_fit_task_input(
            trigger=trigger,
            segment=segment,
            frame=frame_definition,
        )
        frame_fit_outcome = run_bounded_extraction(
            BoundedExtractionInput(
                source_id=context.source_id,
                document_id=context.document_id,
                representation_id=context.parent.representation_id,
                context_manifest_id=frame_fit_manifest.id,
                prompt_bytes=frame_fit_prompt_bytes,
                execution_spec=_execution_spec(
                    frame_fit_manifest,
                    model_runtime,
                    command.generation_parameters,
                    frame_fit_schema,
                    frame_fit_input,
                ),
                validator_version="hybrid_event_frame_fit_validator_v1",
                task_type="hybrid_event_frame_fit",
                input_candidate_ids=(subject.id,),
                task_local_input=frame_fit_input,
            ),
            ledger,
            archive,
            model_runtime,
            model_run_id_factory,
            tokenizer,
            registry,
        )
        task_ids.append(frame_fit_outcome.extraction_task.id)
        run_ids.append(frame_fit_outcome.model_run.id)
        frame_fit = frame_fit_outcome.event_frame_fit_decision
        frame_fit_trace = _frame_fit_trace(
            subject=subject,
            trigger=trigger,
            segment=segment,
            frame=frame_definition,
            task_input=frame_fit_input,
            prompt_bytes=frame_fit_prompt_bytes,
            schema=frame_fit_schema,
            task_id=frame_fit_outcome.extraction_task.id,
            model_run_id=frame_fit_outcome.model_run.id,
            model_status=frame_fit_outcome.model_run.status,
            raw_output_sha256=frame_fit_outcome.model_run.output_digest,
            decision=frame_fit,
            parent_trace_id=frame_trace.id,
        )
        traces.append(frame_fit_trace)
        if frame_fit is None or frame_fit_outcome.model_run.status is not ModelRunStatus.SUCCEEDED:
            event_type_assignments.append(
                _type_assignment(
                    source_event_by_subject[subject.id],
                    EventTypeAssignmentStatus.PARTIAL,
                    task_ids=(
                        frame_outcome.extraction_task.id,
                        frame_fit_outcome.extraction_task.id,
                    ),
                    model_run_ids=(
                        frame_outcome.model_run.id,
                        frame_fit_outcome.model_run.id,
                    ),
                    diagnostic_code="frame_fit_failed",
                )
            )
            gaps.append(
                build_semantic_coverage_gap(
                    event_subject_id=subject.id,
                    code=SemanticCoverageGapCode.INVALID_REQUIRED_ENVELOPE,
                    field_value=frame_fit_outcome.model_run.status.value,
                    detail="The frame-fit task did not return a valid decision.",
                )
            )
            diagnostics.append(
                f"frame_fit_failed:{subject.id}:{frame_fit_outcome.model_run.status.value}"
            )
            continue
        if not frame_fit.fits:
            event_type_assignments.append(
                _type_assignment(
                    source_event_by_subject[subject.id],
                    EventTypeAssignmentStatus.UNCLASSIFIED,
                    task_ids=(
                        frame_outcome.extraction_task.id,
                        frame_fit_outcome.extraction_task.id,
                    ),
                    model_run_ids=(
                        frame_outcome.model_run.id,
                        frame_fit_outcome.model_run.id,
                    ),
                    diagnostic_code="governed_type_rejected",
                )
            )
            gaps.append(
                build_semantic_coverage_gap(
                    event_subject_id=subject.id,
                    code=SemanticCoverageGapCode.UNMAPPED_FRAME,
                    field_value=frame_definition.id,
                    detail="The selected governed frame failed its independent fit challenge.",
                )
            )
            diagnostics.append(f"frame_fit_rejected:{subject.id}:{frame_definition.id}")
            continue
        event_type_assignments.append(
            _type_assignment(
                source_event_by_subject[subject.id],
                EventTypeAssignmentStatus.CLASSIFIED,
                task_ids=(
                    frame_outcome.extraction_task.id,
                    frame_fit_outcome.extraction_task.id,
                ),
                model_run_ids=(
                    frame_outcome.model_run.id,
                    frame_fit_outcome.model_run.id,
                ),
                type_id=frame_definition.id,
            )
        )
        semantic_traces = [frame_trace, frame_fit_trace]
        selected_arguments: dict[str, EventSemanticArgumentProposal] = {}
        assignment_origins: dict[str, AssignmentOrigin] = {}
        ordered_roles = tuple(item for item in frame_definition.roles if item.required) + tuple(
            item for item in frame_definition.roles if not item.required
        )
        for role in ordered_roles:
            completed_argument: EventSemanticArgumentProposal | None = None
            rejected_target: str | None = None
            role_outcome = None
            parent_trace_id = frame_fit_trace.id
            for attempt_ordinal in range(2):
                role_input = _role_selection_task_input(
                    trigger=trigger,
                    segment=segment,
                    local_inputs=local_inputs,
                    frame=frame_definition,
                    role=role,
                    selected_arguments=selected_arguments,
                    rejected_target=rejected_target,
                )
                role_outcome = _execute_event_judgment(
                    task_type="hybrid_event_role_selection",
                    subject_id=subject.id,
                    context=context,
                    manifest=role_manifest,
                    task_input=role_input,
                    command=command,
                    ledger=ledger,
                    archive=archive,
                    model_runtime=model_runtime,
                    model_run_id_factory=model_run_id_factory,
                    tokenizer=tokenizer,
                    registry=registry,
                    prompt_bytes=role_selection_prompt_bytes,
                    schema=role_selection_schema,
                )
                task_ids.append(role_outcome.extraction_task.id)
                run_ids.append(role_outcome.model_run.id)
                role_proposal = role_outcome.event_semantic_role_target_proposal
                role_trace = _role_selection_trace(
                    subject=subject,
                    frame=frame_definition,
                    role=role,
                    trigger=trigger,
                    segment=segment,
                    task_input=role_input,
                    prompt_bytes=role_selection_prompt_bytes,
                    schema=role_selection_schema,
                    task_id=role_outcome.extraction_task.id,
                    model_run_id=role_outcome.model_run.id,
                    model_status=role_outcome.model_run.status,
                    raw_output_sha256=role_outcome.model_run.output_digest,
                    proposal=role_proposal,
                    parent_trace_id=parent_trace_id,
                )
                traces.append(role_trace)
                semantic_traces.append(role_trace)
                parent_trace_id = role_trace.id
                if role_proposal is None:
                    if (
                        attempt_ordinal == 0
                        and role_outcome.model_run.status is ModelRunStatus.INVALID_OUTPUT
                    ):
                        rejected_target = "invalid_model_output"
                        continue
                    break
                if role_proposal.target_selector is None:
                    break
                try:
                    completed_argument = _completed_role_argument(
                        role_proposal,
                        role,
                        context,
                        segment,
                        local_inputs,
                        ledger,
                    )
                except ValueError as error:
                    if attempt_ordinal == 0:
                        rejected_target = f"{error}:{role_proposal.target_selector}"
                        continue
                break
            assert role_outcome is not None
            if completed_argument is None:
                if role_outcome.model_run.status is not ModelRunStatus.SUCCEEDED or role.required:
                    diagnostics.append(
                        f"role_selection_unresolved:{subject.id}:{role.id}:"
                        f"{role_outcome.model_run.status.value}"
                    )
            else:
                selected_arguments[role.id] = completed_argument
                assignment_origins[role.id] = AssignmentOrigin.ROLE_SELECTION

        presentation_input = _event_presentation_task_input(
            trigger=trigger,
            segment=segment,
            local_inputs=local_inputs,
            frame=frame_definition,
            selected_arguments=selected_arguments,
        )
        presentation_outcome = _execute_event_judgment(
            task_type="hybrid_event_presentation",
            subject_id=subject.id,
            context=context,
            manifest=presentation_manifest,
            task_input=presentation_input,
            command=command,
            ledger=ledger,
            archive=archive,
            model_runtime=model_runtime,
            model_run_id_factory=model_run_id_factory,
            tokenizer=tokenizer,
            registry=registry,
            prompt_bytes=presentation_prompt_bytes,
            schema=presentation_schema,
        )
        task_ids.append(presentation_outcome.extraction_task.id)
        run_ids.append(presentation_outcome.model_run.id)
        presentation = presentation_outcome.event_presentation_selection
        presentation_trace = _event_presentation_trace(
            subject=subject,
            frame=frame_definition,
            trigger=trigger,
            segment=segment,
            task_input=presentation_input,
            prompt_bytes=presentation_prompt_bytes,
            schema=presentation_schema,
            task_id=presentation_outcome.extraction_task.id,
            model_run_id=presentation_outcome.model_run.id,
            model_status=presentation_outcome.model_run.status,
            raw_output_sha256=presentation_outcome.model_run.output_digest,
            selection=presentation,
            rejections=presentation_outcome.event_presentation_line_rejections,
            parent_trace_ids=tuple(item.id for item in semantic_traces),
        )
        traces.append(presentation_trace)
        semantic_traces.append(presentation_trace)
        for rejection in presentation_outcome.event_presentation_line_rejections:
            gaps.append(
                build_semantic_coverage_gap(
                    event_subject_id=subject.id,
                    code=SemanticCoverageGapCode.INVALID_OPTIONAL_LINE,
                    field_value=f"line:{rejection.line_number}",
                    detail=f"{rejection.code}: {rejection.line}",
                )
            )
        if (
            presentation is None
            or presentation_outcome.model_run.status is not ModelRunStatus.SUCCEEDED
        ):
            gaps.append(
                build_semantic_coverage_gap(
                    event_subject_id=subject.id,
                    code=SemanticCoverageGapCode.INVALID_REQUIRED_ENVELOPE,
                    field_value=presentation_outcome.model_run.status.value,
                    detail="The event-presentation task did not return a valid decision.",
                )
            )
            diagnostics.append(
                f"presentation_task_failed:{subject.id}:"
                f"{presentation_outcome.model_run.status.value}"
            )
            continue

        try:
            attribution_value = _resolve_model_selector(
                presentation.attribution_selector,
                local_inputs,
                allow_reserved=True,
            )
            resolved_qualifiers = tuple(
                EventSemanticQualifierProposal(
                    item.kind,
                    _resolve_source_selector(item.source_selector, local_inputs),
                    item.temporal_relation,
                )
                for item in presentation.qualifiers
            )
        except ValueError as error:
            gaps.append(
                build_semantic_coverage_gap(
                    event_subject_id=subject.id,
                    code=SemanticCoverageGapCode.INVALID_REQUIRED_ENVELOPE,
                    field_value=presentation.attribution_selector,
                    detail=f"Event presentation used an invalid source selector: {error}",
                )
            )
            diagnostics.append(f"presentation_mapping_failed:{subject.id}:{error}")
            continue

        proposal = EventSemanticProposal(
            frame_definition.id,
            presentation.polarity,
            presentation.modality,
            attribution_value,
            tuple(
                selected_arguments[item.id]
                for item in frame_definition.roles
                if item.id in selected_arguments
            ),
            resolved_qualifiers,
            f"{frame_selection.reason} {frame_fit.reason} {presentation.reason}",
        )
        try:
            constructed = _construct_event(
                context=context,
                subject=subject,
                trigger=trigger,
                segment=segment,
                local_inputs=local_inputs,
                proposal=proposal,
                assignment_origins=assignment_origins,
                task_id=frame_outcome.extraction_task.id,
                model_run_id=frame_outcome.model_run.id,
                selection_traces=tuple(semantic_traces),
                ledger=ledger,
            )
        except ValueError as error:
            diagnostics.append(f"semantic_construction_failed:{subject.id}:{error}")
            continue
        events.append(cast(EventSemanticDraft, constructed.event))
        targets.extend(constructed.targets)
        assignments.extend(constructed.assignments)
        qualifiers.extend(constructed.qualifiers)
        gaps.extend(constructed.gaps)
        statements.extend(constructed.statements)
        propositions.append(constructed.proposition)
        for target in constructed.evidence_targets:
            evidence_targets[target.id] = target
        for attempt in constructed.evidence_attempts:
            evidence_attempts[attempt.id] = attempt
        _persist_evidence(constructed, ledger)
        traces.append(
            _construction_trace(
                subject=subject,
                segment=segment,
                proposal=proposal,
                selection_traces=tuple(semantic_traces),
                constructed=constructed,
            )
        )

        complete_statement = next(
            item
            for item in constructed.statements
            if item.kind is SemanticStatementKind.COMPLETE_PROPOSITION
        )
        for statement in (complete_statement,):
            support_input, support_outcome = _execute_source_support(
                statement=statement,
                context=context,
                evidence_target=segment.support_target,
                manifest=support_manifest,
                command=command,
                ledger=ledger,
                archive=archive,
                model_runtime=model_runtime,
                model_run_id_factory=model_run_id_factory,
                tokenizer=tokenizer,
                registry=registry,
                support_prompt_bytes=support_prompt_bytes,
                support_schema=support_schema,
            )
            task_ids.append(support_outcome.extraction_task.id)
            run_ids.append(support_outcome.model_run.id)
            parsed_support = support_outcome.semantic_support_judgment
            judgment = _support_judgment(
                statement,
                parsed_support,
                support_outcome.extraction_task.id,
                support_outcome.model_run.id,
                support_outcome.model_run.status,
            )
            if judgment is None:
                diagnostics.append(
                    f"support_task_failed:{statement.id}:{support_outcome.model_run.status.value}"
                )
            else:
                judgments.append(judgment)
            traces.append(
                _support_trace(
                    statement=statement,
                    source_segment_id=segment.segment_id,
                    evidence_target=segment.support_target,
                    task_input=support_input,
                    prompt_bytes=support_prompt_bytes,
                    schema=support_schema,
                    task_id=support_outcome.extraction_task.id,
                    model_run_id=support_outcome.model_run.id,
                    model_status=support_outcome.model_run.status,
                    raw_output_sha256=support_outcome.model_run.output_digest,
                    judgment=judgment,
                )
            )
            if statement.kind is SemanticStatementKind.COMPLETE_PROPOSITION:
                proposition = constructed.proposition
                observation, decision, nli_error = _challenge_proposition(
                    proposition,
                    segment.support_target.exact_text,
                    judgment,
                    nli_runtime,
                )
                if observation is not None:
                    nli_observations.append(observation)
                if nli_error is not None:
                    diagnostics.append(
                        f"nli_task_failed:{proposition.id}:{nli_error.split(':', 1)[0]}"
                    )
                proposition_decisions.append(decision)
                if decision.disposition is not PropositionDisposition.SUPPORTED:
                    assert decision.hold_reason is not None
                    diagnostics.append(
                        f"complete_proposition_held:{proposition.id}:{decision.hold_reason.value}"
                    )
                traces.append(
                    _nli_trace(
                        proposition=proposition,
                        premise=segment.support_target.exact_text,
                        source_segment_id=segment.segment_id,
                        observation=observation,
                        decision=decision,
                        error=nli_error,
                        parent_trace_id=traces[-1].id,
                    )
                )

    if context.parent.terminal_status is HybridEventTriggerStatus.PARTIAL:
        diagnostics.append("hp4_status:partial")
    status = HybridEventSemanticsStatus.COMPLETE
    if (
        len(events) != len(context.parent.triggers)
        or gaps
        or len(judgments) != len(propositions)
        or any(
            item.disposition is not PropositionDisposition.SUPPORTED
            for item in proposition_decisions
        )
        or context.parent.terminal_status is HybridEventTriggerStatus.PARTIAL
    ):
        status = HybridEventSemanticsStatus.PARTIAL
    preview = build_hybrid_event_semantics_preview(
        **common,
        source_grounded_events=source_grounded_events,
        governed_enrichment_requested=True,
        event_type_assignments=tuple(
            sorted(event_type_assignments, key=lambda item: item.source_grounded_event_id)
        ),
        semantic_events=tuple(sorted(events, key=lambda item: item.event_subject_id)),
        targets=tuple(
            sorted({item.id: item for item in targets}.values(), key=lambda item: item.id)
        ),
        assignments=tuple(sorted(assignments, key=lambda item: item.id)),
        qualifiers=tuple(sorted(qualifiers, key=lambda item: item.id)),
        gaps=tuple(sorted(gaps, key=lambda item: item.id)),
        statements=tuple(sorted(statements, key=lambda item: item.id)),
        judgments=tuple(sorted(judgments, key=lambda item: item.id)),
        propositions=tuple(sorted(propositions, key=lambda item: item.id)),
        nli_observations=tuple(sorted(nli_observations, key=lambda item: item.id)),
        proposition_decisions=tuple(sorted(proposition_decisions, key=lambda item: item.id)),
        evidence_target_ids=tuple(sorted(evidence_targets)),
        evidence_validation_attempt_ids=tuple(sorted(evidence_attempts)),
        extraction_task_ids=tuple(task_ids),
        model_run_ids=tuple(run_ids),
        traces=tuple(sorted(traces, key=lambda item: item.id)),
        terminal_status=status,
        diagnostics=tuple(sorted(set(diagnostics))),
    )
    return _result(preview)


def publish_hybrid_event_semantics_preview(
    result: HybridEventSemanticsResult,
    archive: HybridEventSemanticsArchive,
) -> str:
    """Publish the checked Preview bytes and return their Archive path."""
    payload = canonical_hybrid_event_semantics_preview_bytes(result.preview)
    if hashlib.sha256(payload).hexdigest() != result.sha256:
        raise ValueError("HP-6 result digest changed before Archive publication.")
    stored = archive.put_hybrid_event_semantics_preview(result.preview, payload, result.sha256)
    return stored.object.relative_path


def load_hybrid_event_semantics_preview(
    preview_id: str,
    ledger: EvidenceTargetReplayLedger,
    archive: HybridEventSemanticsArchive,
) -> HybridEventSemanticsPreview:
    """Reload canonical HP-6 evidence and replay every source selector."""
    return load_hybrid_event_semantics_with_trigger(preview_id, ledger, archive).preview


def load_hybrid_event_semantics_with_trigger(
    preview_id: str,
    ledger: EvidenceTargetReplayLedger,
    archive: HybridEventSemanticsArchive,
    *,
    verified_quote_predecessor: tuple[ValidatedHybridParagraphReceipt, str] | None = None,
) -> ReplayedHybridEventSemantics:
    """Replay HP-6 and carry its exact already verified current and prior carrier proof."""
    _, preview = archive.read_hybrid_event_semantics_preview(preview_id)
    if preview.id != preview_id:
        raise ValueError("HP-6 Preview identity does not match its path.")
    # The actual originating role/presentation trace owns its policy even when
    # the decision held and no DirectEventAssessment was emitted.
    for trace in preview.traces:
        literal_object = (
            trace.stage_id == "hybrid_event_role_selection"
            and trace.input.get("target_role") == "literal.object"
        )
        literal_presentation = (
            trace.stage_id == "hybrid_event_presentation"
            and trace.input.get("selected_frame") is None
        )
        if not (literal_object or literal_presentation):
            continue
        trace_policy = trace.configuration.get("policy_id")
        if (preview.route_policy_id is not None and trace_policy != preview.route_policy_id) or (
            preview.route_policy_id is None
            and trace_policy in EXPLICIT_EVENT_SEMANTICS_ROUTE_POLICIES
        ):
            route = "literal object" if literal_object else "literal presentation"
            raise ValueError(f"Specialist {route} route policy differs from retained trace.")
    if any(
        item.specialist_binding_policy is not None
        and not native_literal_binding_matches_route(
            item.specialist_binding_policy, preview.route_policy_id
        )
        for item in preview.direct_assessments
    ):
        raise ValueError("Native predicate-context binding and Event route policy disagree.")
    parent_lineage = replay_hybrid_event_trigger_lineage(preview.parent_preview_id, archive)
    parent = parent_lineage.preview
    if (
        hashlib.sha256(canonical_hybrid_event_trigger_preview_bytes(parent)).hexdigest()
        != preview.parent_preview_sha256
        or parent.representation_id != preview.representation_id
        or parent.paragraph_node_id != preview.paragraph_node_id
        or preview.ontology_profile_sha256 != hybrid_event_semantics_profile_sha256()
    ):
        raise ValueError(
            "HP-6 trigger parent or ontology lineage does not match pinned identities."
        )
    attempts = {
        item.evidence_target_id: item
        for attempt_id in preview.evidence_validation_attempt_ids
        if (item := ledger.get_evidence_validation_attempt(attempt_id)) is not None
    }
    evidence_by_id: dict[str, EvidenceTarget] = {}
    for target_id in preview.evidence_target_ids:
        target = ledger.get_evidence_target(target_id)
        attempt = attempts.get(target_id)
        if target is None or attempt is None:
            raise ValueError("HP-6 evidence records are missing.")
        replay = verify_evidence_target(target, attempt, ledger)
        if not replay.valid:
            raise ValueError(f"HP-6 EvidenceTarget replay failed: {replay.error_message}")
        evidence_by_id[target.id] = target
    if (quote := preview.authored_quote_context) is not None:
        bundle = ledger.get_document_representation_bundle(preview.representation_id)
        if bundle is None:
            raise ValueError("HP-6 authored quote context lacks its exact Source bundle.")
        document = ledger.get_document(bundle.representation.document_id)
        if document is None:
            raise ValueError("HP-6 authored quote context lacks its exact Source Document.")
        quote_targets, quote_attempts = _authored_quote_evidence(
            quote, bundle, preview.paragraph_node_id, document.source_id, ledger
        )
        if any(evidence_by_id.get(target.id) != target for target in quote_targets) or any(
            attempts.get(attempt.evidence_target_id) != attempt for attempt in quote_attempts
        ):
            raise ValueError("HP-6 authored quote context lacks exact retained EvidenceTargets.")
    quote_carrier = None
    if preview.authored_quote_attribution_policy is not None:
        quote_packet = preview.authored_quote_context
        assert quote_packet is not None
        quote_bundle = ledger.get_document_representation_bundle(preview.representation_id)
        if quote_bundle is None:
            raise ValueError("Authored quote attribution lacks exact source bundle.")
        quote_carrier = _verified_authored_quote_carrier(
            quote_packet, quote_bundle, ledger, archive, verified_quote_predecessor
        )
        _verify_authored_quote_attribution(
            preview, quote_packet, quote_carrier, quote_bundle, ledger, archive
        )
    receipt_traces = tuple(t for t in preview.traces if t.stage_id == PREDICATE_ARGUMENT_STAGE)
    has_observations = any(
        t.stage_id == PREDICATE_ARGUMENT_OBSERVATION_STAGE for t in parent.traces
    )
    context: _SourceContext | None = None
    verified_candidates: list[PredicateArgumentCandidate] = []
    if receipt_traces or has_observations:
        context = _load_context(parent_lineage, ledger)
        for item in replay_predicate_argument_stage_evidence(
            parent,
            {key: segment.support_target.exact_text for key, segment in context.segments.items()},
            derived_traces=receipt_traces,
        ):
            assert item.derived is not None
            verified_candidates.append((item.derived, item.receipt))
    trigger_by_id = {item.id: item for item in parent.triggers}
    for source_event in preview.source_grounded_events:
        trigger = trigger_by_id.get(source_event.trigger_id)
        if (
            trigger is None
            or source_event.event_subject_id
            != event_subject_draft_id(parent.id, source_event.trigger_id)
            or source_event.source_segment_id != trigger.source_segment_id
            or source_event.source_text_sha256 != trigger.source_text_sha256
            or source_event.expression_text != trigger.text
            or source_event.head_text != trigger.head_text
        ):
            raise ValueError("Source-grounded Event no longer matches its trigger evidence.")
        validate_source_grounded_event(
            build_source_grounded_event(source_event),
            evidence_by_id,
        )
        replay_event_scope_prerequisite(
            source_event,
            trigger,
            evidence_by_id[source_event.mention.support_evidence_target_id].exact_text,
            parent.traces,
        )
    source_events_by_id = {item.id: item for item in preview.source_grounded_events}
    native_direct_sources: list[VerifiedNativeDirectSource] = []
    for assessment in preview.direct_assessments:
        native_source: VerifiedNativeDirectSource | None = None
        literal_role_bindings: tuple[RoleReferenceBinding, ...] | None = None
        source_event = source_events_by_id[assessment.source_grounded_event_id]
        trigger = trigger_by_id[source_event.trigger_id]
        text = evidence_by_id[assessment.proposition.evidence_target_id].exact_text
        if assessment.predicate_argument_trace_id is not None:
            if context is None:
                raise ValueError("Specialist direct assessment lacks its source receipt context.")
            segment = context.segments[trigger.source_segment_id]
            specialist = _specialist_literal_candidate(
                context,
                source_event,
                trigger,
                segment,
                tuple(verified_candidates),
                binding_policy=assessment.specialist_binding_policy,
                route_policy_id=preview.route_policy_id,
                missing_object_candidate=assessment.literal_object_selection_trace_id is not None,
            )
            if specialist is None:
                raise ValueError("Specialist direct assessment has no retained source candidate.")
            direct = specialist.direct
            receipt_trace = specialist.trace
            reference_ids = specialist.reference_ids
            literal_role_bindings = specialist.literal_role_bindings
            auxiliary_policy = specialist.auxiliary_policy
            if (
                direct
                != (
                    assessment.bound,
                    assessment.subject_candidate_id,
                    assessment.linguistic_trace_id,
                )
                or receipt_trace.id != assessment.predicate_argument_trace_id
                or reference_ids != assessment.role_reference_decision_ids
                or auxiliary_policy != assessment.auxiliary_presentation_policy
            ):
                raise ValueError("Specialist direct assessment differs from retained source roles.")
            local = _local_inputs(context, segment)
            if assessment.literal_object_selection_trace_id is not None:
                _verify_literal_object_selection(
                    assessment,
                    receipt_trace,
                    context,
                    trigger,
                    segment,
                    local,
                    preview,
                    ledger,
                    archive,
                )
            _verify_literal_presentation(
                assessment,
                receipt_trace,
                context,
                trigger,
                segment,
                local,
                preview,
                ledger,
                archive,
            )
            replayed = (direct[0], direct[2])
            native_source = VerifiedNativeDirectSource(
                complete_proposition_id=assessment.proposition.id,
                source_grounded_event_id=assessment.source_grounded_event_id,
                receipt_trace_id=receipt_trace.id,
                linguistic_trace_id=direct[2],
                receipt=specialist.receipt,
                tokens=specialist.tokens,
            )
        else:
            replayed = _replay_direct_arguments(source_event, trigger, text, parent.traces)
        if replayed != (assessment.bound, assessment.linguistic_trace_id):
            raise ValueError(
                "Direct Event assessment differs from retained source argument evidence."
            )
        target = evidence_by_id[assessment.proposition.evidence_target_id]
        attempt_id = hybrid_event_evidence_attempt_id(target.id)
        attempt = ledger.get_evidence_validation_attempt(attempt_id)
        if (
            attempt_id not in preview.evidence_validation_attempt_ids
            or attempt is None
            or not verify_evidence_target(target, attempt, ledger).valid
        ):
            raise ValueError("Direct Event requires its exact HP-6 evidence validation attempt.")
        _verify_direct_support_execution(
            assessment,
            target,
            preview,
            ledger,
            archive,
            literal_role_bindings=literal_role_bindings,
        )
        if (
            native_source is not None
            and assessment.decision.disposition is PropositionDisposition.SUPPORTED
        ):
            native_direct_sources.append(native_source)
    return ReplayedHybridEventSemantics(
        preview,
        parent_lineage,
        quote_carrier,
        tuple(verified_candidates),
        tuple(native_direct_sources),
        tuple(
            VerifiedNativeRoleSource(
                candidate,
                context.segments[candidate[1].source_segment_id].support_target,
                context.segments[candidate[1].source_segment_id].source_citations,
            )
            for candidate in verified_candidates
        )
        if context is not None
        else (),
    )


def _verify_direct_support_execution(
    assessment: DirectEventAssessment,
    target: EvidenceTarget,
    preview: HybridEventSemanticsPreview,
    ledger: EvidenceTargetReplayLedger,
    archive: HybridEventSemanticsArchive,
    *,
    literal_role_bindings: tuple[RoleReferenceBinding, ...] | None = None,
) -> None:
    """Reopen the actual admission/runtime receipt before a positive direct claim can publish."""
    if assessment.decision.disposition is not PropositionDisposition.SUPPORTED:
        return
    _verify_semantic_support_execution(
        assessment,
        _support_task_input(
            target.exact_text,
            assessment.proposition,
            support_target=target,
            literal_role_bindings=literal_role_bindings,
            purpose=assessment.bound.purpose,
        ),
        preview,
        ledger,
        archive,
        error="Direct Event support differs from its retained exact execution.",
    )


def _verify_semantic_support_execution(
    assessment: DirectEventAssessment | AuthoredQuoteAttributionAssessment,
    task_input: bytes,
    preview: HybridEventSemanticsPreview,
    ledger: EvidenceTargetReplayLedger,
    archive: HybridEventSemanticsArchive,
    *,
    error: str,
    support_context: ContextManifest | None = None,
    quote_carrier: VerifiedAuthoredQuoteCarrier | None = None,
    premise: str | None = None,
) -> None:
    proposition = assessment.proposition
    judgment = assessment.support_judgment
    if judgment is not None:
        task, run, raw = _replay_exact_task_output(
            ledger,
            archive,
            task_id=assessment.extraction_task_id,
            run_id=assessment.model_run_id,
            task_type="hybrid_semantic_source_support",
            input_id=proposition.id,
            task_input=task_input,
            error=error,
        )
        parsed = parse_semantic_support_output(raw)
        if _support_judgment(proposition, parsed, task.id, run.id, run.status) != judgment:
            raise ValueError(error)
    else:
        if not isinstance(ledger, DirectSupportReplayLedger) or not isinstance(
            archive, DirectSupportReplayArchive
        ):
            raise ValueError(error)
        task = ledger.get_extraction_task(assessment.extraction_task_id)
        run = ledger.get_model_run(assessment.model_run_id)
        if (
            task is None
            or run is None
            or task.task_type != "hybrid_semantic_source_support"
            or task.input_candidate_ids != (proposition.id,)
            or task.context_manifest_payload.get("task_local_input_digest")
            != hashlib.sha256(task_input).hexdigest()
            or run.extraction_task_id != task.id
            or run.task_fingerprint != task.task_fingerprint
            or run.status is ModelRunStatus.SUCCEEDED
        ):
            raise ValueError(error)
        if (
            run.output_digest is not None
            and hashlib.sha256(archive.read_model_run_output(run.id)).hexdigest()
            != run.output_digest
        ):
            raise ValueError(error)
    support = tuple(
        trace
        for trace in preview.traces
        if trace.stage_id == "hybrid_semantic_source_support"
        and trace.execution_record_ids == (task.id, run.id)
    )
    nli = tuple(
        trace
        for trace in preview.traces
        if trace.stage_id == "complete_proposition_nli_challenge"
        and trace.input_record_ids == (proposition.id,)
    )
    if (
        len(support) != 1
        or len(nli) != 1
        or support[0].input.get("model_visible_task") != task_input.decode()
        or support[0].output.get("raw_output_sha256") != run.output_digest
        or support[0].output.get("support_judgment")
        != (judgment.model_dump(mode="json") if judgment else None)
        or nli[0].parent_trace_ids != (support[0].id,)
        or nli[0].output.get("decision") != assessment.decision.model_dump(mode="json")
        or nli[0].output.get("observation")
        != (
            assessment.nli_observation.model_dump(mode="json")
            if assessment.nli_observation
            else None
        )
    ):
        raise ValueError(error)
    if quote_carrier is not None and (
        support_context is None
        or premise is None
        or task.context_manifest_id != support_context.id
        or task.context_manifest_digest != support_context.manifest_digest
        or run.prompt_digest != support_context.prompt_digest
        or run.schema_digest != support_context.schema_digest
        or any(
            run.model_identity.get(key) != quote_carrier.policy.model_identity.get(key)
            for key in ("name", "weights_digest", "runtime", "tokenizer_id")
        )
        or run.generation_parameters != quote_carrier.policy.generation_parameters
        or (
            run.status is ModelRunStatus.SUCCEEDED
            and (
                run.execution_receipt is None
                or run.execution_receipt.get("rendered_input_digest")
                != hashlib.sha256(
                    support_context.rendered_input + b"\n\n[task]\n" + task_input
                ).hexdigest()
            )
        )
        or support[0].input.get("evidence_target") != quote_carrier.carrier.model_dump(mode="json")
        or support[0].input.get("authored_quote_evidence_target")
        != quote_carrier.quote.model_dump(mode="json")
        or support[0].input_record_ids
        != tuple(sorted((proposition.id, quote_carrier.carrier.id, quote_carrier.quote.id)))
        or support[0].source_segment_id != quote_carrier.event.source_segment_id
        or support[0].output.get("model_run_status") != run.status.value
        or nli[0].input.get("premise") != premise
        or nli[0].input.get("hypothesis") != proposition.text
        or nli[0].source_text_sha256 != hashlib.sha256(premise.encode()).hexdigest()
    ):
        raise ValueError(error)


def _verify_authored_quote_attribution(
    preview: HybridEventSemanticsPreview,
    packet: AuthoredQuoteContextPacket,
    carrier: VerifiedAuthoredQuoteCarrier | None,
    bundle: DocumentRepresentationBundle,
    ledger: EvidenceTargetReplayLedger,
    archive: HybridEventSemanticsArchive,
) -> None:
    assessment = preview.authored_quote_attribution
    context_id = preview.authored_quote_support_context_id
    if carrier is None or not carrier.scope_closed:
        if assessment is not None or context_id is not None:
            raise ValueError("Authored quote attribution lacks complete carrier scope.")
        return
    pins = {(pin.kind, pin.identity): pin.sha256 for pin in carrier.policy.pins}
    if (
        pins.get(("prompt", HYBRID_SEMANTIC_SUPPORT_PROMPT_ID)) != preview.support_prompt_sha256
        or pins.get(("schema", HYBRID_SEMANTIC_SUPPORT_SCHEMA_ID)) != preview.support_schema_sha256
    ):
        raise ValueError("Authored quote support differs from its exact pinned prompt or schema.")
    if context_id is None:
        raise ValueError("Authored quote attribution omits its exact support context.")
    manifest = load_context_manifest(
        context_id, cast(ContextPlanningLedger, ledger), verified_bundle=bundle
    )
    if (
        manifest.representation_id != packet.representation_id
        or manifest.analysis_unit_payload.get("focus_node_ids") != [packet.quote_node_id]
        or manifest.prompt_id != HYBRID_SEMANTIC_SUPPORT_PROMPT_ID
        or manifest.schema_id != HYBRID_SEMANTIC_SUPPORT_SCHEMA_ID
        or manifest.prompt_digest != preview.support_prompt_sha256
        or manifest.schema_digest != preview.support_schema_sha256
    ):
        raise ValueError(
            "Authored quote attribution support context belongs to another source or policy."
        )
    if not _quote_support_context_ready(manifest, packet):
        if assessment is not None:
            raise ValueError("Authored quote attribution cannot use held source context.")
        return
    proposition, premise = _quote_proposition(packet, carrier)
    if (
        assessment is None
        or assessment.proposition != proposition
        or assessment.premise_sha256 != hashlib.sha256(premise.encode()).hexdigest()
    ):
        raise ValueError(
            "Authored quote attribution omits or changes its exact complete proposition."
        )
    _verify_semantic_support_execution(
        assessment,
        _support_task_input(carrier.carrier.exact_text, proposition, carrier.quote.exact_text),
        preview,
        ledger,
        archive,
        error="Authored quote support differs from its exact retained execution.",
        support_context=manifest,
        quote_carrier=carrier,
        premise=premise,
    )


def _replay_exact_task_output(
    ledger: EvidenceTargetReplayLedger,
    archive: HybridEventSemanticsArchive,
    *,
    task_id: str,
    run_id: str,
    task_type: str,
    input_id: str,
    task_input: bytes,
    error: str,
) -> tuple[ExtractionTask, ModelRun, bytes]:
    if not isinstance(ledger, DirectSupportReplayLedger) or not isinstance(
        archive, DirectSupportReplayArchive
    ):
        raise ValueError(error)
    task, run = ledger.get_extraction_task(task_id), ledger.get_model_run(run_id)
    if (
        task is None
        or run is None
        or task.task_type != task_type
        or task.input_candidate_ids != (input_id,)
        or task.context_manifest_payload.get("task_local_input_digest")
        != hashlib.sha256(task_input).hexdigest()
        or run.extraction_task_id != task.id
        or run.task_fingerprint != task.task_fingerprint
        or run.status is not ModelRunStatus.SUCCEEDED
        or run.output_digest is None
    ):
        raise ValueError(error)
    raw = archive.read_model_run_output(run.id)
    if hashlib.sha256(raw).hexdigest() != run.output_digest:
        raise ValueError(error)
    return task, run, raw


def _require_distinct_predicate_windows(receipts: tuple[PredicateArgumentReceipt, ...]) -> None:
    keys = tuple((receipt.source_segment_id, receipt.sentence_id) for receipt in receipts)
    if len(keys) != len(set(keys)):
        raise ValueError("Predicate argument receipts repeat a Source sentence window.")


def _predicate_argument_candidates(
    receipts: tuple[PredicateArgumentReceipt, ...],
    context: _SourceContext,
) -> tuple[PredicateArgumentCandidate, ...]:
    _require_distinct_predicate_windows(receipts)
    candidates: list[PredicateArgumentCandidate] = []
    for receipt in receipts:
        segment = context.segments.get(receipt.source_segment_id)
        if segment is None:
            raise ValueError("Predicate argument receipt references a foreign Source segment.")
        candidates.append(
            (
                predicate_argument_trace(
                    receipt, context.parent, segment.support_target.exact_text
                ),
                receipt,
            )
        )
    return tuple(candidates)


def _load_context(
    lineage: ReplayedHybridEventTriggerLineage,
    ledger: EvidenceTargetReplayLedger,
) -> _SourceContext:
    parent, mentions, references = lineage.preview, lineage.mentions, lineage.references
    bundle = ledger.get_document_representation_bundle(parent.representation_id)
    if bundle is None:
        raise ValueError("HP-6 DocumentRepresentationBundle is missing.")
    document = ledger.get_document(bundle.representation.document_id)
    if document is None:
        raise ValueError("HP-6 source Document is missing.")
    node = next((item for item in bundle.nodes if item.id == parent.paragraph_node_id), None)
    if node is None or node.node_type != "paragraph":
        raise ValueError("HP-6 paragraph node is missing or invalid.")
    text_view = next((item for item in bundle.text_views if item.id == node.text_view_id), None)
    if text_view is None:
        raise ValueError("HP-6 paragraph TextView is missing.")
    segments = paragraph_source_segments(
        text_view.text[node.start_char : node.end_char], PARAGRAPH_SEGMENT_V3
    )
    source_segments = {
        hybrid_source_segment_id(parent.representation_id, parent.paragraph_node_id, item): item
        for item in segments
    }
    segment_contexts: dict[str, _SegmentContext] = {}
    for segment_id, segment in source_segments.items():
        target, attempt = _build_segment_evidence(
            bundle=bundle,
            node=node,
            segment=segment,
            segment_id=segment_id,
            source_id=document.source_id,
            ledger=ledger,
        )
        segment_contexts[segment_id] = _SegmentContext(
            segment, segment_id, target, attempt, citation_markers_for_evidence(bundle, target)
        )
    triggers = {item.id: item for item in parent.triggers}
    candidates = {item.id: item for item in mentions.candidates}
    if any(item.source_segment_id not in segment_contexts for item in parent.triggers):
        raise ValueError("HP-6 lacks support evidence for one event subject.")
    return _SourceContext(
        parent,
        bundle,
        mentions,
        references,
        triggers,
        candidates,
        segment_contexts,
        document.source_id,
        document.id,
    )


def _local_inputs(
    context: _SourceContext,
    segment: _SegmentContext,
) -> _LocalInputs:
    selected_candidate_ids = set(
        effective_mention_candidate_ids(
            context.mentions.boundary_decisions,
            context.mentions.boundary_adjudications,
        )
    )
    interpretations = {item.candidate_id: item for item in context.mentions.interpretations}
    decisions = {item.candidate_id: item for item in context.references.reference_decisions}
    candidates = {
        f"c{ordinal}": item
        for ordinal, item in enumerate(
            sorted(
                (
                    candidate
                    for candidate in context.candidates.values()
                    if candidate.source_segment_id == segment.segment_id
                    and candidate.id in selected_candidate_ids
                    and _candidate_is_role_eligible(
                        candidate,
                        interpretations,
                        decisions,
                    )
                ),
                key=lambda item: (item.start, item.end, item.id),
            ),
            start=1,
        )
    }
    spans = context.references.antecedent_spans_by_id()
    reference_metadata = {
        label: (
            decision,
            tuple(spans[item] for item in decision.antecedent_span_ids if item in spans),
        )
        for label, candidate in candidates.items()
        if (decision := decisions.get(candidate.id)) is not None
    }
    source_copy = derive_source_copy_view(segment.segment.exact_text)
    occurrences = {item.occurrence_id: item for item in source_occurrences(source_copy)}
    return _LocalInputs(
        candidates,
        reference_metadata,
        segment.segment.exact_text,
        source_copy,
        occurrences,
    )


def _build_source_grounded_events(
    context: _SourceContext,
    subjects: tuple[EventSubjectDraft, ...],
    ledger: HybridEventSemanticsLedger,
) -> tuple[
    tuple[SourceGroundedEventDraft, ...],
    tuple[EvidenceTarget, ...],
    tuple[EvidenceValidationAttempt, ...],
    tuple[str, ...],
]:
    events: list[SourceGroundedEventDraft] = []
    targets: dict[str, EvidenceTarget] = {}
    attempts: dict[str, EvidenceValidationAttempt] = {}
    diagnostics: list[str] = []
    for subject in subjects:
        trigger = context.triggers[subject.trigger_id]
        segment = context.segments[trigger.source_segment_id]
        grounding_error = event_trigger_grounding_error(trigger, segment.segment.exact_text)
        if grounding_error is not None:
            diagnostics.append(f"source_grounding_failed:{trigger.id}:{grounding_error}")
            continue
        expression_target, expression_attempt = _build_exact_span_evidence(
            context,
            segment,
            trigger.start,
            trigger.end,
            trigger.text,
            ledger,
        )
        head_target, head_attempt = _build_exact_span_evidence(
            context,
            segment,
            trigger.head_start,
            trigger.head_end,
            trigger.head_text,
            ledger,
        )
        for target, attempt in (
            (segment.support_target, segment.support_attempt),
            (expression_target, expression_attempt),
            (head_target, head_attempt),
        ):
            targets[target.id] = target
            attempts[attempt.id] = attempt
        events.append(
            build_source_grounded_event_draft(
                event_subject_id=subject.id,
                trigger_id=trigger.id,
                source_segment_id=trigger.source_segment_id,
                source_text_sha256=trigger.source_text_sha256,
                expression_text=trigger.text,
                head_text=trigger.head_text,
                head_evidence_target_id=head_target.id,
                expression_evidence_target_id=expression_target.id,
                support_evidence_target_id=segment.support_target.id,
                scope_prerequisite=derive_event_scope_prerequisite(
                    trigger, segment.segment.exact_text, context.parent.traces
                ),
            )
        )
    return (
        tuple(sorted(events, key=lambda item: item.event_subject_id)),
        tuple(sorted(targets.values(), key=lambda item: item.id)),
        tuple(sorted(attempts.values(), key=lambda item: item.id)),
        tuple(sorted(diagnostics)),
    )


def _type_assignment(
    source_event: SourceGroundedEventDraft,
    status: EventTypeAssignmentStatus,
    *,
    task_ids: tuple[str, ...],
    model_run_ids: tuple[str, ...],
    type_id: str | None = None,
    diagnostic_code: str | None = None,
) -> EventTypeAssignment:
    return build_event_type_assignment(
        source_grounded_event_id=source_event.id,
        vocabulary_id=HYBRID_EVENT_SEMANTICS_V4.id,
        vocabulary_sha256=hybrid_event_semantics_profile_sha256(),
        status=status,
        type_id=type_id,
        extraction_task_ids=tuple(sorted(task_ids)),
        model_run_ids=tuple(sorted(model_run_ids)),
        diagnostic_code=diagnostic_code,
    )


def _candidate_is_role_eligible(
    candidate: MentionCandidate,
    interpretations: dict[str, MentionInterpretation],
    decisions: dict[str, ReferenceDecision],
) -> bool:
    interpretation = interpretations.get(candidate.id)
    if interpretation is None:
        return False
    referentiality = interpretation.referentiality
    if referentiality is Referentiality.SPECIFIC_ENTITY:
        return True
    decision = decisions.get(candidate.id)
    return (
        referentiality is Referentiality.ANAPHORIC
        and decision is not None
        and decision.status is ReferenceStatus.RESOLVED
    )


def _build_segment_evidence(
    *,
    bundle: DocumentRepresentationBundle,
    node: DocumentNode,
    segment: SourceSegment,
    segment_id: str,
    source_id: str,
    ledger: EvidenceTargetReplayLedger,
) -> tuple[EvidenceTarget, EvidenceValidationAttempt]:
    text_view = next(item for item in bundle.text_views if item.id == node.text_view_id)
    start = node.start_char + segment.start_char
    end = node.start_char + segment.end_char
    target = source_span_evidence_target(
        target_id=_id(
            "etg",
            bundle.representation.id,
            text_view.id,
            segment_id,
            str(start),
            str(end),
            segment.exact_text,
        ),
        bundle=bundle,
        node=node,
        source_id=source_id,
        start=start,
        end=end,
        created_at=datetime.now(UTC),
    )
    if target.exact_text != segment.exact_text:
        raise ValueError("HP-6 SourceSegment does not match its exact source span.")
    return _validate_evidence_records(
        target,
        ledger,
        target_conflict="HP-6 conflicts with an existing SourceSegment EvidenceTarget.",
        attempt_conflict="HP-6 conflicts with an existing evidence validation attempt.",
    )


def _verified_authored_quote_carrier(
    packet: AuthoredQuoteContextPacket,
    bundle: DocumentRepresentationBundle,
    ledger: EvidenceTargetReplayLedger,
    archive: HybridEventSemanticsArchive,
    previous: tuple[ValidatedHybridParagraphReceipt, str] | None = None,
) -> VerifiedAuthoredQuoteCarrier | None:
    # Reuse the existing receipt authority; import at the actual cross-stage
    # boundary to avoid constructing a duplicate HP8 reader.
    from kotekomi_application.hybrid_document_orchestration import (
        HybridDocumentArchive,
        HybridDocumentLedger,
        HybridStageId,
        verify_archived_authored_quote_predecessor,
    )

    if not isinstance(ledger, HybridDocumentLedger) or not isinstance(
        archive, HybridDocumentArchive
    ):
        raise ValueError("Authored quote attribution requires exact prior receipt replay ports.")
    prior, policy = verify_archived_authored_quote_predecessor(
        packet, bundle, ledger, archive, previous
    )
    candidate = packet.candidate
    if candidate is None:
        return None
    hp4 = prior.stage_outputs.get(HybridStageId.HP4_EVENT_TRIGGERS)
    hp6 = prior.stage_outputs.get(HybridStageId.HP6_EVENT_SEMANTICS)
    if not isinstance(hp4, HybridEventTriggerPreview) or not isinstance(
        hp6, HybridEventSemanticsPreview
    ):
        raise ValueError("Authored quote attribution lacks its exact earlier Event.")
    event = next(
        item for item in hp6.source_grounded_events if item.id == candidate.source_grounded_event_id
    )
    trigger = next(item for item in hp4.triggers if item.id == event.trigger_id)
    trace = next(t for t in hp4.traces if t.id == candidate.linguistic_trace_id)
    carrier = ledger.get_evidence_target(candidate.carrier_evidence_target_id)
    quote = ledger.get_evidence_target(packet.quote_evidence_target_id)
    if carrier is None or quote is None:
        raise ValueError("Authored quote attribution is missing either exact EvidenceTarget.")
    linguistic = event_entity_linguistic_evidence_from_trace(trace, source_text=carrier.exact_text)
    uncovered, citations = literal_source_coverage(
        carrier.exact_text,
        linguistic.tokens,
        (candidate.subject, candidate.predicate),
        citation_markers_for_evidence(bundle, carrier),
    )
    closed = (
        candidate.subject.end <= candidate.predicate.start
        and not uncovered
        and not has_quotation_delimiter(carrier.exact_text)
        and "?" not in carrier.exact_text
    )
    prior_plan_id = next(
        stage.output_id
        for stage in prior.receipt.stages
        if stage.stage_id is HybridStageId.HP10_STANDING_FACTS
    )
    if prior_plan_id is None:
        raise ValueError("Authored quote prior subject requires its exact prior HP10 plan.")
    return VerifiedAuthoredQuoteCarrier(
        event,
        trigger,
        carrier,
        quote,
        prior_plan_id,
        policy,
        closed,
        tuple(
            sorted(
                {
                    marker.reference_id
                    for marker in (*citations, *citation_markers_for_evidence(bundle, quote))
                }
            )
        ),
    )


def _quote_proposition(
    packet: AuthoredQuoteContextPacket, proof: VerifiedAuthoredQuoteCarrier
) -> tuple[CompleteProposition, str]:
    candidate = packet.candidate
    if candidate is None or not proof.scope_closed:
        raise ValueError("Authored quote carrier does not close its exact source words.")
    # Only the exact named speaker and native surface predicate are rendered;
    # the entire quoted node is literal content, not an additional narrator claim.
    text = f"{candidate.subject.text} {candidate.predicate.text}: {proof.quote.exact_text}"
    return (
        build_complete_proposition(
            kind=PropositionKind.EVENT,
            subject_record_id=proof.event.id,
            text=text,
            evidence_target_id=proof.carrier.id,
            authored_quote_evidence_target_id=proof.quote.id,
        ),
        proof.carrier.exact_text + "\n\n" + proof.quote.exact_text,
    )


def _quote_support_context_ready(
    manifest: ContextManifest,
    packet: AuthoredQuoteContextPacket,
) -> bool:
    return manifest.status is ContextManifestStatus.READY and any(
        item.node_id == packet.prior_node_id and item.reason_code == "authored_quote_predecessor_v1"
        for item in manifest.selected_candidates
    )


def _authored_quote_evidence(
    packet: AuthoredQuoteContextPacket,
    bundle: DocumentRepresentationBundle,
    node_id: str,
    source_id: str,
    ledger: EvidenceTargetReplayLedger,
) -> tuple[tuple[EvidenceTarget, ...], tuple[EvidenceValidationAttempt, ...]]:
    node = next((item for item in bundle.nodes if item.id == node_id), None)
    if node is None or packet.representation_id != bundle.representation.id:
        raise ValueError("HP-6 authored quote evidence belongs to another Source.")
    structural = authored_quote_predecessor(node, bundle)
    if structural is None or structural[1] != (
        packet.quote_node_id,
        packet.quote_edge_id,
        packet.reading_order_edge_id,
        packet.prior_node_id,
    ):
        raise ValueError("HP-6 authored quote context differs from exact structural Source.")
    quote = authored_quote_evidence_target(bundle, node, source_id)
    if (quote.id, canonical_evidence_target_digest(quote)) != (
        packet.quote_evidence_target_id,
        packet.quote_evidence_sha256,
    ):
        raise ValueError("HP-6 authored quote EvidenceTarget differs from exact Source.")
    quote, attempt = _validate_evidence_records(
        quote,
        ledger,
        target_conflict="HP-6 authored quote target conflicts with retained Source.",
        attempt_conflict="HP-6 authored quote attempt conflicts with retained Source.",
    )
    candidate = packet.candidate
    if candidate is None:
        return (quote,), (attempt,)
    carrier = ledger.get_evidence_target(candidate.carrier_evidence_target_id)
    support = ledger.get_evidence_validation_attempt(candidate.carrier_validation_attempt_id)
    if (
        carrier is None
        or support is None
        or carrier.node_ids != (packet.prior_node_id,)
        or (carrier.source_id, carrier.document_id, carrier.representation_id, carrier.text_view_id)
        != (quote.source_id, quote.document_id, quote.representation_id, quote.text_view_id)
        or carrier.end_char > quote.start_char
        or canonical_evidence_target_digest(carrier) != candidate.carrier_evidence_sha256
        or support.id != hybrid_event_evidence_attempt_id(carrier.id)
        or not verify_evidence_target(carrier, support, ledger).valid
        or any(
            carrier.exact_text[span.start : span.end] != span.text
            for span in (candidate.subject, candidate.predicate)
        )
    ):
        raise ValueError("HP-6 authored quote carrier differs from retained exact evidence.")
    return (carrier, quote), (support, attempt)


def _construct_event(
    *,
    context: _SourceContext,
    subject: EventSubjectDraft,
    trigger: EventTriggerDraft,
    segment: _SegmentContext,
    local_inputs: _LocalInputs,
    proposal: EventSemanticProposal,
    assignment_origins: dict[str, AssignmentOrigin],
    task_id: str,
    model_run_id: str,
    selection_traces: tuple[ExtractionStageTrace, ...],
    ledger: HybridEventSemanticsLedger,
) -> _ConstructedEvent:
    frame_definition = _frame_definition(cast(str, proposal.frame_id))
    role_by_id = {item.id: item for item in frame_definition.roles}
    seen_roles: set[str] = set()
    seen_targets: set[tuple[SemanticArgumentTargetKind, str]] = set()
    target_records: dict[str, EventArgumentTargetDraft] = {}
    evidence_records: dict[str, tuple[EvidenceTarget, EvidenceValidationAttempt]] = {
        segment.support_target.id: (segment.support_target, segment.support_attempt)
    }
    assignments: list[EventArgumentAssignmentDraft] = []
    frame_selection_trace = selection_traces[0]
    parent_trace_ids = tuple(
        sorted(
            {
                *(item.id for item in selection_traces),
                trigger.trace_id,
            }
        )
    )
    for argument in proposal.arguments:
        role = role_by_id.get(argument.frame_role_id)
        if role is None:
            raise ValueError("unknown_frame_role")
        if argument.frame_role_id in seen_roles:
            raise ValueError("repeated_frame_role")
        target, evidence, attempt = _resolve_target(
            context=context,
            segment=segment,
            local_inputs=local_inputs,
            value=argument.target_value,
            allowed_target_kinds=role.allowed_target_kinds,
            ledger=ledger,
        )
        target_key = (target.kind, target.reference_id or target.text)
        if target_key in seen_targets:
            raise ValueError("repeated_argument_target")
        seen_roles.add(argument.frame_role_id)
        seen_targets.add(target_key)
        target_records[target.id] = target
        evidence_records[evidence.id] = (evidence, attempt)
        assignments.append(
            build_event_argument_assignment_draft(
                event_subject_id=subject.id,
                frame_id=frame_definition.id,
                target_id=target.id,
                frame_role_id=role.id,
                upper_role=role.upper_role,
                assignment_origin=assignment_origins[role.id],
                proposed_role_labels=(),
                support_evidence_target_id=segment.support_target.id,
                source_trace_ids=parent_trace_ids,
            )
        )

    gaps: list[SemanticCoverageGap] = []
    qualifier_records: list[SemanticQualifierDraft] = []
    for qualifier in proposal.qualifiers:
        try:
            target, evidence, attempt = _source_span_target(
                context, segment, qualifier.literal_text, ledger
            )
        except ValueError:
            gaps.append(
                build_semantic_coverage_gap(
                    event_subject_id=subject.id,
                    code=SemanticCoverageGapCode.UNSUPPORTED_QUALIFIER_PROPOSAL,
                    field_value=qualifier.literal_text,
                    detail="The qualifier does not resolve to one exact source span.",
                )
            )
            continue
        evidence_records[evidence.id] = (evidence, attempt)
        qualifier_records.append(
            build_semantic_qualifier_draft(
                event_subject_id=subject.id,
                kind=qualifier.kind,
                temporal_relation=qualifier.temporal_relation,
                source_segment_id=segment.segment_id,
                text=target.text,
                start=target.start,
                end=target.end,
                evidence_target_id=evidence.id,
                evidence_validation_attempt_id=attempt.id,
            )
        )

    attribution_target: EventArgumentTargetDraft | None = None
    attribution_kind = EventAttributionKind.SOURCE_NARRATOR
    if proposal.attribution_value == "unresolved":
        attribution_kind = EventAttributionKind.UNRESOLVED
        gaps.append(
            build_semantic_coverage_gap(
                event_subject_id=subject.id,
                code=SemanticCoverageGapCode.MISSING_GOVERNED_ATTRIBUTION,
                field_value="unresolved",
                detail="The event-presentation task could not resolve attribution.",
            )
        )
    elif proposal.attribution_value != "source_narrator":
        try:
            attribution_target, evidence, attempt = _resolve_target(
                context=context,
                segment=segment,
                local_inputs=local_inputs,
                value=proposal.attribution_value,
                allowed_target_kinds=tuple(SemanticArgumentTargetKind),
                ledger=ledger,
            )
        except ValueError:
            attribution_kind = EventAttributionKind.UNRESOLVED
            gaps.append(
                build_semantic_coverage_gap(
                    event_subject_id=subject.id,
                    code=SemanticCoverageGapCode.MISSING_GOVERNED_ATTRIBUTION,
                    field_value=proposal.attribution_value,
                    detail="The selected attribution does not resolve to source evidence.",
                )
            )
        else:
            attribution_kind = EventAttributionKind(attribution_target.kind.value)
            target_records[attribution_target.id] = attribution_target
            evidence_records[evidence.id] = (evidence, attempt)

    for role in frame_definition.roles:
        if role.required and role.id not in seen_roles:
            gaps.append(
                build_semantic_coverage_gap(
                    event_subject_id=subject.id,
                    code=SemanticCoverageGapCode.MISSING_REQUIRED_ROLE,
                    field_value=role.id,
                    detail=f"Required frame role {role.id} has no source-backed target.",
                )
            )
        if not role.required and role.id not in seen_roles:
            gaps.append(
                build_semantic_coverage_gap(
                    event_subject_id=subject.id,
                    code=SemanticCoverageGapCode.MISSING_OPTIONAL_ROLE,
                    field_value=role.id,
                    detail=f"Optional frame role {role.id} has no source-backed target.",
                )
            )
    ordered_assignments = tuple(sorted(assignments, key=lambda item: item.id))
    ordered_qualifiers = tuple(sorted(qualifier_records, key=lambda item: item.id))
    event = build_event_semantic_draft(
        event_subject_id=subject.id,
        trigger_id=trigger.id,
        trigger_text=trigger.text,
        frame_id=frame_definition.id,
        proposed_event_label=trigger.event_type_label,
        argument_assignment_ids=tuple(item.id for item in ordered_assignments),
        qualifier_ids=tuple(item.id for item in ordered_qualifiers),
        polarity=cast(Literal["affirmed", "negated"], proposal.polarity),
        modality=cast(
            Literal[
                "actual",
                "planned",
                "possible",
                "uncertain",
                "recommended",
                "hypothetical",
            ],
            proposal.modality,
        ),
        attribution_kind=attribution_kind,
        attribution_target_id=(attribution_target.id if attribution_target is not None else None),
        support_evidence_target_id=segment.support_target.id,
        frame_selection_task_id=task_id,
        frame_selection_model_run_id=model_run_id,
        frame_selection_trace_id=frame_selection_trace.id,
    )
    proposition = build_complete_proposition(
        kind=PropositionKind.EVENT,
        subject_record_id=event.id,
        text=_render_complete_event_proposition(
            event,
            frame_definition,
            ordered_assignments,
            target_records,
            ordered_qualifiers,
        ),
        evidence_target_id=event.support_evidence_target_id,
    )
    statements = (
        *_statements(
            event,
            frame_definition,
            ordered_assignments,
            target_records,
            ordered_qualifiers,
            attribution_target,
        ),
        build_semantic_statement(
            event_semantic_id=event.id,
            kind=SemanticStatementKind.COMPLETE_PROPOSITION,
            subject_record_id=event.id,
            text=proposition.text,
            governed_definition=(
                "The complete proposition preserves the event frame, roles, qualifiers, "
                "polarity, modality, and attribution as one meaning."
            ),
            evidence_target_id=event.support_evidence_target_id,
        ),
    )
    return _ConstructedEvent(
        event,
        tuple(sorted(target_records.values(), key=lambda item: item.id)),
        ordered_assignments,
        ordered_qualifiers,
        tuple(sorted(gaps, key=lambda item: item.id)),
        tuple(sorted(statements, key=lambda item: item.id)),
        proposition,
        tuple(sorted((item[0] for item in evidence_records.values()), key=lambda item: item.id)),
        tuple(sorted((item[1] for item in evidence_records.values()), key=lambda item: item.id)),
    )


def _resolve_target(
    *,
    context: _SourceContext,
    segment: _SegmentContext,
    local_inputs: _LocalInputs,
    value: str,
    allowed_target_kinds: tuple[SemanticArgumentTargetKind, ...],
    ledger: HybridEventSemanticsLedger,
) -> tuple[EventArgumentTargetDraft, EvidenceTarget, EvidenceValidationAttempt]:
    candidate_label = _candidate_label(value, local_inputs.candidates)
    if candidate_label is not None:
        candidate = local_inputs.candidates[candidate_label]
        if SemanticArgumentTargetKind.MENTION_CANDIDATE in allowed_target_kinds:
            return _referenced_target(
                context,
                segment,
                SemanticArgumentTargetKind.MENTION_CANDIDATE,
                candidate.id,
                candidate.text,
                candidate.start,
                candidate.end,
                ledger,
            )
        if SemanticArgumentTargetKind.SOURCE_SPAN in allowed_target_kinds:
            return _source_span_target(context, segment, candidate.text, ledger)
        raise ValueError("target_kind_not_allowed")
    if SemanticArgumentTargetKind.SOURCE_SPAN not in allowed_target_kinds:
        raise ValueError("target_kind_not_allowed")
    return _source_span_target(context, segment, value, ledger)


def _unique_candidate_label(
    proposed_literal: str, candidates: dict[str, MentionCandidate]
) -> str | None:
    normalized = " ".join(proposed_literal.split())
    matches = [
        label
        for label, candidate in candidates.items()
        if " ".join(candidate.text.split()) == normalized
    ]
    return matches[0] if len(matches) == 1 else None


def _candidate_label(proposed_value: str, candidates: dict[str, MentionCandidate]) -> str | None:
    if proposed_value in candidates:
        return proposed_value
    return _unique_candidate_label(proposed_value, candidates)


def _source_span_target(
    context: _SourceContext,
    segment: _SegmentContext,
    literal: str,
    ledger: HybridEventSemanticsLedger,
) -> tuple[EventArgumentTargetDraft, EvidenceTarget, EvidenceValidationAttempt]:
    exact_text, start = resolve_unique_source_literal(segment.segment.exact_text, literal)
    return _referenced_target(
        context,
        segment,
        SemanticArgumentTargetKind.SOURCE_SPAN,
        None,
        exact_text,
        start,
        start + len(exact_text),
        ledger,
    )


def _referenced_target(
    context: _SourceContext,
    segment: _SegmentContext,
    kind: SemanticArgumentTargetKind,
    reference_id: str | None,
    text: str,
    local_start: int,
    local_end: int,
    ledger: HybridEventSemanticsLedger,
) -> tuple[EventArgumentTargetDraft, EvidenceTarget, EvidenceValidationAttempt]:
    target, attempt = _build_exact_span_evidence(
        context,
        segment,
        local_start,
        local_end,
        text,
        ledger,
    )
    draft = build_event_argument_target_draft(
        kind=kind,
        reference_id=reference_id,
        source_segment_id=segment.segment_id,
        text=text,
        start=local_start,
        end=local_end,
        evidence_target_id=target.id,
        evidence_validation_attempt_id=attempt.id,
        embedded_candidate_ids=(
            _embedded_entity_candidate_ids(context, segment, local_start, local_end)
            if kind is SemanticArgumentTargetKind.SOURCE_SPAN
            else ()
        ),
    )
    return draft, target, attempt


def _build_exact_span_evidence(
    context: _SourceContext,
    segment: _SegmentContext,
    local_start: int,
    local_end: int,
    text: str,
    ledger: HybridEventSemanticsLedger,
) -> tuple[EvidenceTarget, EvidenceValidationAttempt]:
    if segment.segment.exact_text[local_start:local_end] != text:
        raise ValueError("target_range_text_mismatch")
    support = segment.support_target
    text_view = next(item for item in context.bundle.text_views if item.id == support.text_view_id)
    start = support.start_char + local_start
    end = support.start_char + local_end
    target = EvidenceTarget(
        id=_id(
            "etg",
            context.parent.representation_id,
            text_view.id,
            segment.segment_id,
            str(start),
            str(end),
            text,
        ),
        source_id=support.source_id,
        document_id=support.document_id,
        representation_id=support.representation_id,
        text_view_id=support.text_view_id,
        text_view_digest=support.text_view_digest,
        start_char=start,
        end_char=end,
        exact_text=text,
        normalization_policy=support.normalization_policy,
        prefix_text=text_view.text[max(0, start - 32) : start],
        suffix_text=text_view.text[end : min(len(text_view.text), end + 32)],
        node_ids=support.node_ids,
        pdf_region_ids=support.pdf_region_ids,
        dom_selector=support.dom_selector,
        table_selector=support.table_selector,
        created_at=support.created_at,
    )
    return _validate_evidence_records(
        target,
        ledger,
        target_conflict="evidence_target_identity_conflict",
        attempt_conflict="evidence_attempt_identity_conflict",
    )


def hybrid_event_evidence_attempt_id(target_id: str) -> str:
    """The exact HP-6 Source EvidenceTarget validation identity."""
    return _id("eva", target_id, HYBRID_EVENT_SEMANTICS_EVIDENCE_VALIDATOR)


def _validate_evidence_records(
    target: EvidenceTarget,
    ledger: EvidenceTargetReplayLedger,
    *,
    target_conflict: str,
    attempt_conflict: str,
) -> tuple[EvidenceTarget, EvidenceValidationAttempt]:
    """Check one HP-6 target and reuse only matching saved evidence."""
    # Keep the caller's attempt time when reusing a target's older creation time.
    attempted_at = target.created_at
    existing = ledger.get_evidence_target(target.id)
    if existing is not None:
        if _without_time(existing) != _without_time(target):
            raise ValueError(target_conflict)
        target = existing
    validate_evidence_target_record(target, ledger)
    attempt = EvidenceValidationAttempt(
        id=hybrid_event_evidence_attempt_id(target.id),
        evidence_target_id=target.id,
        target_digest=canonical_evidence_target_digest(target),
        validator_version=HYBRID_EVENT_SEMANTICS_EVIDENCE_VALIDATOR,
        status=EvidenceValidationAttemptStatus.SUCCEEDED,
        attempted_at=attempted_at,
    )
    existing_attempt = ledger.get_evidence_validation_attempt(attempt.id)
    if existing_attempt is not None:
        if _without_time(existing_attempt) != _without_time(attempt):
            raise ValueError(attempt_conflict)
        attempt = existing_attempt
    return target, attempt


def _embedded_entity_candidate_ids(
    context: _SourceContext,
    segment: _SegmentContext,
    start: int,
    end: int,
) -> tuple[str, ...]:
    selected = set(
        effective_mention_candidate_ids(
            context.mentions.boundary_decisions,
            context.mentions.boundary_adjudications,
        )
    )
    typed = {
        item.candidate_id
        for item in context.mentions.interpretations
        if item.contextual_kind
        in {
            ContextualKind.PERSON,
            ContextualKind.GOVERNMENT,
            ContextualKind.ORGANIZATION,
        }
    }
    return tuple(
        sorted(
            item.id
            for item in context.candidates.values()
            if item.id in selected
            and item.id in typed
            and item.source_segment_id == segment.segment_id
            and start <= item.start
            and item.end <= end
        )
    )


def _persist_evidence(
    constructed: _ConstructedEvent,
    ledger: HybridEventSemanticsLedger,
) -> None:
    _persist_evidence_records(
        constructed.evidence_targets,
        constructed.evidence_attempts,
        ledger,
    )


def _persist_evidence_records(
    targets: tuple[EvidenceTarget, ...],
    evidence_attempts: tuple[EvidenceValidationAttempt, ...],
    ledger: HybridEventSemanticsLedger,
) -> None:
    attempts = {item.evidence_target_id: item for item in evidence_attempts}
    if set(attempts) != {item.id for item in targets}:
        raise ValueError("Source-grounded evidence requires one attempt per EvidenceTarget.")
    for target in targets:
        if ledger.get_evidence_target(target.id) is None:
            ledger.save_evidence_target(target)
        attempt = attempts[target.id]
        if ledger.get_evidence_validation_attempt(attempt.id) is None:
            ledger.save_evidence_validation_attempt(attempt)
        replay = verify_evidence_target(target, attempt, ledger)
        if not replay.valid:
            raise ValueError(f"HP-6 EvidenceTarget failed replay: {replay.error_message}")


def _statements(
    event: EventSemanticDraft,
    frame: EventFrameDefinition,
    assignments: tuple[EventArgumentAssignmentDraft, ...],
    targets: dict[str, EventArgumentTargetDraft],
    qualifiers: tuple[SemanticQualifierDraft, ...],
    attribution_target: EventArgumentTargetDraft | None,
) -> tuple[SemanticStatement, ...]:
    frame_label = frame.label.replace("_", " ")
    article = "an" if frame_label[0].lower() in "aeiou" else "a"
    statements = [
        build_semantic_statement(
            event_semantic_id=event.id,
            kind=SemanticStatementKind.FRAME,
            subject_record_id=event.id,
            text=(
                f"The event expressed by {json.dumps(event.trigger_text)} is {article} "
                f"{frame_label} event."
            ),
            governed_definition=frame.definition,
            evidence_target_id=event.support_evidence_target_id,
        )
    ]
    roles = {item.id: item for item in frame.roles}
    for assignment in assignments:
        role = roles[assignment.frame_role_id]
        target = targets[assignment.target_id]
        statements.append(
            build_semantic_statement(
                event_semantic_id=event.id,
                kind=SemanticStatementKind.ARGUMENT,
                subject_record_id=assignment.id,
                text=(
                    f"In the {frame.label.replace('_', ' ')} event expressed by "
                    f"{json.dumps(event.trigger_text)}, {json.dumps(target.text)} is the "
                    f"{role.label.replace('_', ' ')}."
                ),
                governed_definition=role.definition,
                evidence_target_id=event.support_evidence_target_id,
            )
        )
    statements.extend(
        (
            build_semantic_statement(
                event_semantic_id=event.id,
                kind=SemanticStatementKind.POLARITY,
                subject_record_id=event.id,
                text=(
                    f"The event expressed by {json.dumps(event.trigger_text)} has "
                    f"polarity {event.polarity}."
                ),
                governed_definition=(
                    "Polarity records whether the source affirms or negates an event."
                ),
                evidence_target_id=event.support_evidence_target_id,
            ),
            build_semantic_statement(
                event_semantic_id=event.id,
                kind=SemanticStatementKind.MODALITY,
                subject_record_id=event.id,
                text=(
                    f"The event expressed by {json.dumps(event.trigger_text)} has "
                    f"modality {event.modality}."
                ),
                governed_definition=(
                    "Modality records how the source presents the event's realization."
                ),
                evidence_target_id=event.support_evidence_target_id,
            ),
        )
    )
    for qualifier in qualifiers:
        statements.append(
            build_semantic_statement(
                event_semantic_id=event.id,
                kind=SemanticStatementKind.QUALIFIER,
                subject_record_id=qualifier.id,
                text=(
                    f"The event expressed by {json.dumps(event.trigger_text)} has "
                    f"{qualifier.kind} {json.dumps(qualifier.text)}."
                ),
                governed_definition=f"A {qualifier.kind} qualifier copied exactly from the source.",
                evidence_target_id=event.support_evidence_target_id,
            )
        )
    if event.attribution_kind is EventAttributionKind.UNRESOLVED:
        return tuple(sorted(statements, key=lambda item: item.id))
    if attribution_target is None:
        attribution_text = (
            "The document source directly supplies the event claim expressed by "
            f"{json.dumps(event.trigger_text)}."
        )
    else:
        attribution_text = (
            f"{json.dumps(attribution_target.text)} supplies the reported content "
            f"expressed by {json.dumps(event.trigger_text)}."
        )
    statements.append(
        build_semantic_statement(
            event_semantic_id=event.id,
            kind=SemanticStatementKind.ATTRIBUTION,
            subject_record_id=event.id,
            text=attribution_text,
            governed_definition=(
                "Attribution distinguishes a claim made directly by the document source from "
                "reported content supplied by an explicitly named speaker or reporter."
            ),
            evidence_target_id=event.support_evidence_target_id,
        )
    )
    return tuple(sorted(statements, key=lambda item: item.id))


def _render_complete_event_proposition(
    event: EventSemanticDraft,
    frame: EventFrameDefinition,
    assignments: tuple[EventArgumentAssignmentDraft, ...],
    targets: dict[str, EventArgumentTargetDraft],
    qualifiers: tuple[SemanticQualifierDraft, ...],
) -> str:
    """Render one complete proposition through explicit governed-frame dispatch."""
    values = {
        assignment.frame_role_id.split(".", maxsplit=1)[1]: targets[assignment.target_id].text
        for assignment in assignments
    }
    if frame.id == "agreement":
        clause = _frame_clause(values, "agreeing_party", "counterparty", verb="agreed with")
        if content := values.get("agreement_content"):
            clause += f" concerning {content}"
    elif frame.id == "authorization":
        clause = _frame_clause(values, "authorizer", "authorized_party", "permitted_action")
        if resource := values.get("authorized_resource"):
            clause += f" using {resource}"
    elif frame.id == "causation":
        clause = _frame_clause(values, "cause", "effect", verb="caused")
    elif frame.id == "communication":
        clause = _frame_clause(values, "communicator", "counterparty", verb="communicated with")
        if topic := values.get("topic"):
            clause += f" about {topic}"
    elif frame.id == "change_in_intensity":
        clause = (
            f"{values.get('affected_process', '[missing affected process]')} {event.trigger_text}"
        )
    elif frame.id == "characterization":
        clause = (
            f"{values.get('evaluator', '[missing evaluator]')} characterized "
            f"{values.get('evaluated_subject', '[missing evaluated subject]')} as "
            f"{values.get('characterization', '[missing characterization]')}"
        )
    elif frame.id == "classification":
        clause = (
            f"{values.get('classifier', '[missing classifier]')} classified "
            f"{values.get('classified_entity', '[missing classified entity]')} as "
            f"{values.get('assigned_classification', '[missing classification]')}"
        )
        if reason := values.get("stated_reason"):
            clause += f" because {reason}"
    elif frame.id == "criticism":
        clause = (
            f"{values.get('critic', '[missing critic]')} criticized "
            f"{values.get('target', '[missing target]')}"
        )
        if assessment := values.get("assessment"):
            clause += f" as {assessment}"
        if topic := values.get("topic"):
            clause += f" about {topic}"
        if reason := values.get("reason"):
            clause += f" because {reason}"
    elif frame.id == "investment_abandonment":
        abandoned_asset = values.get("abandoned_asset", "[missing abandoned asset]")
        clause = f"{values.get('disinvestor', '[missing disinvestor]')} abandoned {abandoned_asset}"
        if investee := values.get("investee"):
            normalized_asset = f" {' '.join(abandoned_asset.casefold().split())} "
            normalized_investee = f" {' '.join(investee.casefold().split())} "
            if normalized_investee not in normalized_asset:
                clause += f" in {investee}"
    elif frame.id == "legal_ruling":
        clause = (
            f"{values.get('deciding_authority', '[missing deciding authority]')} issued "
            f"{values.get('ruling', '[missing ruling]')} concerning "
            f"{values.get('matter', '[missing matter]')}"
        )
        if affected_party := values.get("affected_party"):
            clause += f", affecting {affected_party}"
    elif frame.id == "policy_change":
        clause = (
            f"{values.get('policy_actor', '[missing policy actor]')} made "
            f"{values.get('change', '[missing change]')} to "
            f"{values.get('policy', '[missing policy]')}"
        )
    elif frame.id == "publication":
        clause = (
            f"{values.get('publisher', '[missing publisher]')} published "
            f"{values.get('published_work', '[missing published work]')}"
        )
        if topic := values.get("topic"):
            clause += f" about {topic}"
        if outlet := values.get("outlet"):
            clause += f" in {outlet}"
        if audience := values.get("audience"):
            clause += f" for {audience}"
    elif frame.id == "rebuttal":
        clause = (
            f"{values.get('rebutter', '[missing rebutter]')} rebutted "
            f"{values.get('challenged_claim', '[missing challenged claim]')}"
        )
        if source := values.get("claim_source"):
            clause += f" from {source}"
        if medium := values.get("medium"):
            clause += f" in {medium}"
    elif frame.id == "recommendation":
        clause = (
            f"{values.get('recommender', '[missing recommender]')} recommended "
            f"{values.get('recommended_action', '[missing recommended action]')}"
        )
        if subject := values.get("recommendation_subject"):
            clause += f" concerning {subject}"
    elif frame.id == "refusal":
        clause = _frame_clause(values, "refuser", "refused_action", verb="refused")
    elif frame.id == "threat":
        clause = _frame_clause(values, "threatener", "threatened_action", verb="threatened")
        if target := values.get("target"):
            clause += f" against {target}"
    else:
        raise ValueError(f"Unsupported governed frame renderer: {frame.id}")
    if event.polarity == "negated":
        clause = f"It is not the case that {clause}"
    if event.modality != "actual":
        clause = f"The source presents as {event.modality} that {clause}"
    for qualifier in sorted(qualifiers, key=lambda item: (item.kind, item.start, item.id)):
        preposition = (
            "at"
            if qualifier.kind == "place"
            else cast(TemporalRelation, qualifier.temporal_relation).value
        )
        clause += f" {preposition} {qualifier.text}"
    return f"{clause}."


def _frame_clause(
    values: dict[str, str],
    first: str,
    second: str,
    third: str | None = None,
    *,
    verb: str = "authorized",
) -> str:
    first_value = values.get(first, f"[missing {first}]")
    second_value = values.get(second, f"[missing {second}]")
    clause = f"{first_value} {verb} {second_value}"
    if third is not None:
        clause += f" to {values.get(third, f'[missing {third}]')}"
    return clause


def _frame_selection_task_input(
    *,
    trigger: EventTriggerDraft,
    segment: _SegmentContext,
) -> bytes:
    lines = [
        "task: select_one_event_frame",
        f"target_trigger_expression: {trigger.text}",
        f"target_trigger_head: {trigger.head_text}",
        f"open_event_label_proposal: {trigger.event_type_label}",
        f"source_segment: {segment.segment.exact_text}",
        f"source_before_target_trigger: {segment.segment.exact_text[: trigger.start]}",
        f"source_after_target_trigger: {segment.segment.exact_text[trigger.end :]}",
        "governed_frame_catalog:",
    ]
    for profile_frame in HYBRID_EVENT_SEMANTICS_V4.frames:
        lines.append(f"frame | {profile_frame.id} | {profile_frame.definition}")
    lines.append(f"classify_only_target_trigger_expression: {trigger.text}")
    return "\n".join(lines).encode()


def _frame_fit_task_input(
    *,
    trigger: EventTriggerDraft,
    segment: _SegmentContext,
    frame: EventFrameDefinition,
) -> bytes:
    return "\n".join(
        (
            "task: challenge_one_event_frame_fit",
            f"target_trigger_expression: {trigger.text}",
            f"target_trigger_head: {trigger.head_text}",
            f"selected_frame: {frame.id} | {frame.definition}",
            f"source_segment: {segment.segment.exact_text}",
            "judge_only_whether_selected_frame_fits: yes",
        )
    ).encode()


def _role_selection_task_input(
    *,
    trigger: EventTriggerDraft,
    segment: _SegmentContext,
    local_inputs: _LocalInputs,
    frame: EventFrameDefinition | None,
    role: FrameRoleDefinition | None,
    selected_arguments: dict[str, EventSemanticArgumentProposal],
    rejected_target: str | None,
    literal: DirectSourceEvent | None = None,
) -> bytes:
    lines = [
        "task: select_one_frame_role",
        f"target_trigger_expression: {trigger.text}",
        f"target_trigger_head: {trigger.head_text}",
        f"selected_frame: {frame.id} | {frame.definition}"
        if frame is not None
        else "selected_frame: none | fixed source-literal outer event",
        "sibling_role_catalog:",
    ]
    siblings = frame.roles if frame is not None else ()
    lines.extend(
        " | ".join(
            (
                sibling.id,
                "required" if sibling.required else "optional",
                ",".join(item.value for item in sibling.allowed_target_kinds),
                sibling.upper_role.value,
                sibling.definition,
            )
        )
        for sibling in siblings
    )
    lines.append("selected_sibling_targets:")
    lines.extend(
        f"{sibling.id} | {selected_arguments[sibling.id].target_value}"
        for sibling in siblings
        if sibling.id in selected_arguments
    )
    if literal is not None:
        lines.extend((f"subject | {literal.subject.text}", f"predicate | {literal.predicate.text}"))
        if literal.time:
            lines.append(f"time | {literal.time.text}")
        if literal.manner:
            lines.append(f"manner | {literal.manner.text}")
    lines.extend(
        [
            "target_role: "
            + " | ".join(
                (
                    role.id,
                    "required" if role.required else "optional",
                    ",".join(item.value for item in role.allowed_target_kinds),
                    role.upper_role.value,
                    role.definition,
                )
            )
            if role is not None
            else "target_role: literal.object | required | source_span | "
            "complete literal object/content of the supplied outer predicate",
            f"source_segment: {segment.segment.exact_text}",
            f"source_before_target_trigger: {segment.segment.exact_text[: trigger.start]}",
            f"source_after_target_trigger: {segment.segment.exact_text[trigger.end :]}",
        ]
    )
    lines.extend(
        _role_source_catalog(
            local_inputs,
            include_mentions=role is not None
            and SemanticArgumentTargetKind.MENTION_CANDIDATE in role.allowed_target_kinds,
        )
    )
    if rejected_target is not None:
        lines.append(f"rejected_previous_target: {rejected_target}")
    lines.append(f"select_only_frame_role: {role.id if role is not None else 'literal.object'}")
    return "\n".join(lines).encode()


def _role_source_catalog(local_inputs: _LocalInputs, *, include_mentions: bool) -> list[str]:
    """One existing compact source-target catalog for both bounded judgments."""
    lines = ["mention_candidate_catalog:"]
    if include_mentions:
        lines.extend(
            f"{label} | {candidate.text}" for label, candidate in local_inputs.candidates.items()
        )
    lines.append("reference_metadata:")
    lines.extend(
        " | ".join(
            (
                label,
                decision.status.value,
                ", ".join(span.text for span in antecedents) or "none",
            )
        )
        for label, (decision, antecedents) in local_inputs.reference_metadata.items()
    )
    lines.append("source_occurrence_catalog:")
    lines.extend(
        f"{item.occurrence_id} | {item.text}" for item in local_inputs.occurrences.values()
    )
    return lines


def _event_presentation_task_input(
    *,
    trigger: EventTriggerDraft,
    segment: _SegmentContext,
    local_inputs: _LocalInputs,
    frame: EventFrameDefinition | None,
    selected_arguments: dict[str, EventSemanticArgumentProposal],
    literal: DirectSourceEvent | None = None,
    fixed_time: bool = False,
) -> bytes:
    lines = [
        "task: classify_one_event_presentation",
        f"target_trigger_expression: {trigger.text}",
        f"target_trigger_head: {trigger.head_text}",
        (
            f"selected_frame: {frame.id} | {frame.definition}"
            if frame
            else "selected_frame: none | fixed source-literal outer event, no governed type"
        ),
        f"source_segment: {segment.segment.exact_text}",
        "selected_role_targets:",
    ]
    if frame is not None:
        lines.extend(
            f"{role.id} | {selected_arguments[role.id].target_value}"
            for role in frame.roles
            if role.id in selected_arguments
        )
    elif literal is not None:
        lines.extend((f"subject | {literal.subject.text}", f"object | {literal.object.text}"))
        if literal.predicate_auxiliaries:
            lines.append(f"predicate_expression | {literal.predicate_expression.text}")
        if literal.time is not None:
            if fixed_time:
                lines.append(f"fixed outer-event time | {literal.time.text}")
                lines.append(
                    "The exact outer-event time is already source-bound. "
                    "Do not select or output a qualifier for it again; "
                    "classify the event presentation only."
                )
            else:
                lines.append(f"time | {literal.time.text}")
        if literal.manner is not None:
            lines.append(f"manner | {literal.manner.text}")
        if literal.purpose is not None:
            lines.append(f"fixed source purpose | {literal.purpose.text}")
            lines.append("Classify the outer event only; purpose is not a completed outcome.")
    else:
        raise ValueError("Event presentation requires fixed source-bound roles.")
    lines.extend(_role_source_catalog(local_inputs, include_mentions=True))
    lines.append(f"classify_only_presentation_for: {trigger.text}")
    return "\n".join(lines).encode()


def _literal_object_selection_input(
    trigger: EventTriggerDraft,
    segment: _SegmentContext,
    local: _LocalInputs,
    literal: DirectSourceEvent,
) -> bytes:
    return _role_selection_task_input(
        trigger=trigger,
        segment=segment,
        local_inputs=local,
        frame=None,
        role=None,
        selected_arguments={},
        rejected_target=None,
        literal=literal,
    )


def _literal_object_selected(
    proposal: EventSemanticRoleTargetProposal | None,
    literal: DirectSourceEvent,
    local: _LocalInputs,
    traces: tuple[ExtractionStageTrace, ...],
    linguistic_trace_id: str,
    *,
    policy_id: str | None,
) -> bool:
    if proposal is None or proposal.target_selector is None:
        return False
    try:
        selected = _source_selector_range(proposal.target_selector, local)
    except ValueError:
        return False
    if selected == literal.object:
        return True
    target = literal.object
    if (
        policy_id not in EXPLICIT_EVENT_SEMANTICS_ROUTE_POLICIES
        or selected.start != target.start
        or not selected.end < target.end
        or target.text != local.source_text[target.start : target.end]
    ):
        return False
    # The catalog omits punctuation; only accept a complete native token's
    # terminal non-occurrence punctuation, never a distinct detached token.
    # The original bound object (including those characters) stays authoritative.
    ranges = tuple(
        local.source_copy.authoritative_range(occurrence.start, occurrence.end)
        for occurrence in local.occurrences.values()
    )
    if any(
        start < target.end
        and target.start < end
        and not selected.start <= start < end <= selected.end
        for start, end in ranges
    ):
        return False
    trace = next((t for t in traces if t.id == linguistic_trace_id), None)
    if trace is None:
        return False
    tokens = event_entity_linguistic_evidence_from_trace(
        trace, source_text=local.source_text
    ).tokens
    members = tuple(t for t in tokens if t.start < target.end and target.start < t.end)
    return (
        bool(members)
        and members[0].start == target.start
        and members[-1].start < selected.end < members[-1].end == target.end
        and all(
            unicodedata.category(c) == "Po" and c not in ('"', "'")
            for c in local.source_text[selected.end : target.end]
        )
    )


def _source_bound_time_is_fixed(bound: DirectSourceEvent, route_policy_id: str | None) -> bool:
    return (
        route_policy_id in SOURCE_BOUND_TIME_PRESENTATION_POLICIES
        and bound.time is not None
        and bound.time_attachment_token_id is not None
    )


def _literal_presentation_input(
    trigger: EventTriggerDraft,
    segment: _SegmentContext,
    local: _LocalInputs,
    bound: DirectSourceEvent,
    *,
    route_policy_id: str | None,
) -> bytes:
    return _event_presentation_task_input(
        trigger=trigger,
        segment=segment,
        local_inputs=local,
        frame=None,
        selected_arguments={},
        literal=bound,
        fixed_time=_source_bound_time_is_fixed(bound, route_policy_id),
    )


def _literal_presentation_supported(
    presentation: EventPresentationSelection | None,
    bound: DirectSourceEvent,
    local: _LocalInputs,
    *,
    route_policy_id: str | None,
) -> bool:
    if presentation is None or (
        presentation.polarity,
        presentation.modality,
        presentation.attribution_selector,
    ) != ("affirmed", "actual", "source_narrator"):
        return False
    if bound.time is None:
        return not presentation.qualifiers
    if _source_bound_time_is_fixed(bound, route_policy_id) and not presentation.qualifiers:
        return True
    # A redundant qualifier is never authoritative; if returned, require the
    # original exact correspondence. A swapped or partial range still holds.
    if len(presentation.qualifiers) != 1:
        return False
    qualifier = presentation.qualifiers[0]
    if qualifier.kind != "time":
        return False
    try:
        return _source_selector_range(qualifier.source_selector, local) == bound.time
    except ValueError:
        return False


@dataclass(frozen=True)
class _SpecialistLiteralBinding:
    direct: tuple[DirectSourceEvent, str | None, str]
    trace: ExtractionStageTrace
    reference_ids: tuple[str, ...]
    auxiliary_policy: NativeAuxiliaryPresentationPolicy | None
    receipt: PredicateArgumentReceipt
    tokens: tuple[EventEntityLinguisticToken, ...]
    literal_role_bindings: tuple[RoleReferenceBinding, ...] | None = None


def _specialist_literal_candidate(
    context: _SourceContext,
    source_event: SourceGroundedEventDraft,
    trigger: EventTriggerDraft,
    segment: _SegmentContext,
    candidates: tuple[PredicateArgumentCandidate, ...],
    *,
    binding_policy: str | None = None,
    missing_object_candidate: bool = False,
    route_policy_id: str | None = None,
) -> _SpecialistLiteralBinding | None:
    if source_event.scope_prerequisite is not None:
        return None
    text = segment.support_target.exact_text
    if binding_policy is not None and binding_policy not in NATIVE_LITERAL_ROLE_POLICIES:
        raise ValueError("Unknown specialist direct binding policy.")
    names = _direct_name_candidates(context, source_event, trigger) if binding_policy else None
    named_subjects = (
        tuple(SourceRange(start=c.start, end=c.end, text=c.text) for c, _ in names)
        if names is not None
        else None
    )
    compatible_nested_names = (
        _compatible_native_subject_names(context, trigger, segment, names)
        if names is not None
        and (binding_policy, route_policy_id)
        in (
            (NATIVE_NESTED_SUBJECT_ROLE_POLICY_ID, SOURCE_NESTED_SUBJECT_POLICY_ID),
            (NATIVE_LITERAL_SUBJECT_ROLE_POLICY_ID, SOURCE_LITERAL_SUBJECT_POLICY_ID),
            (NATIVE_LITERAL_SCOPE_ROLE_POLICY_ID, SOURCE_LITERAL_SCOPE_POLICY_ID),
            (NATIVE_PURPOSE_ROLE_POLICY_ID, SOURCE_PURPOSE_POLICY_ID),
        )
        else ()
    )
    matches: list[_SpecialistLiteralBinding] = []
    for trace, receipt in candidates:
        if receipt.source_segment_id != segment.segment_id:
            continue
        (linguistic_trace,) = [
            t for t in context.parent.traces if t.id == receipt.linguistic_trace_id
        ]
        linguistic = event_entity_linguistic_evidence_from_trace(linguistic_trace, source_text=text)
        tokens = linguistic.tokens
        bound = bind_complete_predicate_arguments(
            receipt=receipt,
            source_text=text,
            tokens=tokens,
            trigger_span=(trigger.head_start, trigger.head_end),
            named_subjects=named_subjects,
            compatible_nested_names=compatible_nested_names,
            missing_object_candidate=missing_object_candidate,
            carry_source_context=binding_policy
            in ("native_literal_roles_v3", *NATIVE_AUXILIARY_ROLE_POLICIES),
            carry_source_bound_time=route_policy_id in SOURCE_BOUND_TIME_PRESENTATION_POLICIES,
            carry_predicate_context=binding_policy in NATIVE_PREDICATE_CONTEXT_ROLE_POLICIES
            and route_policy_id
            in (
                SOURCE_PREDICATE_CONTEXT_POLICY_ID,
                SOURCE_NESTED_SUBJECT_POLICY_ID,
                SOURCE_LITERAL_SUBJECT_POLICY_ID,
                SOURCE_LITERAL_SCOPE_POLICY_ID,
                SOURCE_PURPOSE_POLICY_ID,
            ),
            review_literal_subject=(
                (binding_policy, route_policy_id)
                in (
                    (NATIVE_LITERAL_SUBJECT_ROLE_POLICY_ID, SOURCE_LITERAL_SUBJECT_POLICY_ID),
                    (NATIVE_LITERAL_SCOPE_ROLE_POLICY_ID, SOURCE_LITERAL_SCOPE_POLICY_ID),
                    (NATIVE_PURPOSE_ROLE_POLICY_ID, SOURCE_PURPOSE_POLICY_ID),
                )
                and not missing_object_candidate
            ),
            carry_source_purpose=(binding_policy, route_policy_id)
            == (NATIVE_PURPOSE_ROLE_POLICY_ID, SOURCE_PURPOSE_POLICY_ID),
            citation_markers=segment.source_citations
            if binding_policy in NATIVE_AUXILIARY_ROLE_POLICIES
            else (),
        )
        if bound is None:
            continue
        # A complete nominal literal need not impersonate a MentionID. The
        # native source-only geometry permits no unasserted prefix or inferred
        # extension; the ordinary presentation and support tasks still decide.
        direct: tuple[DirectSourceEvent, str | None, str] | None
        if bound.subject_name is None:
            if not bound.complete_native_literal_subject:
                continue
            direct = (bound, None, linguistic_trace.id)
        else:
            direct = _admit_direct_source_candidate(
                context,
                source_event,
                trigger,
                text,
                bound,
                linguistic_trace.id,
                name_candidates=names,
            )
        if direct is None:
            continue
        references: list[str] = []
        bindings: list[RoleReferenceBinding] = []
        literal_scope = bound.subject_name is None and (binding_policy, route_policy_id) in (
            (NATIVE_LITERAL_SCOPE_ROLE_POLICY_ID, SOURCE_LITERAL_SCOPE_POLICY_ID),
            (NATIVE_PURPOSE_ROLE_POLICY_ID, SOURCE_PURPOSE_POLICY_ID),
        )
        try:
            roles = (("subject", bound.subject), ("object", bound.object))
            if bound.time is not None:
                roles += (("time", bound.time),)
            if bound.manner is not None:
                roles += (("manner", bound.manner),)
            if bound.purpose is not None:
                roles += (("purpose", bound.purpose),)
            roles += tuple(
                ("predicate_context", role.source_range) for role in bound.predicate_context_roles
            )
            for label, span in roles:
                role = ProjectedSourceRole(
                    label=label,
                    source_range=span,
                    token_ids=tuple(
                        t.token_id for t in tokens if span.start <= t.start < t.end <= span.end
                    ),
                    sentence_id=receipt.sentence_id,
                    source_text_sha256=receipt.source_text_sha256,
                )
                binding = bind_role_references(
                    role,
                    segment.support_target,
                    context.references,
                    support_target_id=segment.support_target.id,
                    reference_preview_id=context.parent.reference_preview_id,
                )
                if (
                    bound.subject_name is None
                    and not literal_scope
                    and any(
                        decision.status is not ReferenceStatus.RESOLVED
                        for decision in binding.decisions
                    )
                ):
                    raise ValueError(
                        "Literal source claim contains an unresolved source reference."
                    )
                references.extend(d.id for d in binding.decisions)
                if literal_scope:
                    bindings.append(binding)
        except ValueError:
            continue
        auxiliary_policy = (
            native_auxiliary_presentation_policy(bound, linguistic)
            if binding_policy in NATIVE_AUXILIARY_ROLE_POLICIES and not missing_object_candidate
            else None
        )
        matches.append(
            _SpecialistLiteralBinding(
                direct,
                trace,
                tuple(sorted(set(references))),
                auxiliary_policy,
                receipt,
                tokens,
                tuple(bindings) if literal_scope else None,
            )
        )
    return matches[0] if len(matches) == 1 else None


def _execute_event_judgment(
    *,
    task_type: Literal["hybrid_event_role_selection", "hybrid_event_presentation"],
    subject_id: str,
    context: _SourceContext,
    manifest: ContextManifest,
    task_input: bytes,
    command: HybridEventSemanticsCommand,
    ledger: HybridEventSemanticsLedger,
    archive: HybridEventSemanticsArchive,
    model_runtime: ModelTaskRuntime,
    model_run_id_factory: ModelRunIdFactory,
    tokenizer: ContextTokenizer,
    registry: TaskSchemaRegistry,
    prompt_bytes: bytes,
    schema: PinnedTaskSchema,
) -> BoundedExtractionOutcome:
    return run_bounded_extraction(
        BoundedExtractionInput(
            source_id=context.source_id,
            document_id=context.document_id,
            representation_id=context.parent.representation_id,
            context_manifest_id=manifest.id,
            prompt_bytes=prompt_bytes,
            execution_spec=_execution_spec(
                manifest, model_runtime, command.generation_parameters, schema, task_input
            ),
            validator_version=f"{task_type}_validator_v1",
            task_type=task_type,
            input_candidate_ids=(subject_id,),
            task_local_input=task_input,
        ),
        ledger,
        archive,
        model_runtime,
        model_run_id_factory,
        tokenizer,
        registry,
    )


def _replay_literal_judgment(
    *,
    trace_id: str | None,
    task_type: str,
    prompt_sha256: str,
    schema_sha256: str,
    parent_trace_ids: tuple[str, ...],
    context: _SourceContext,
    trigger: EventTriggerDraft,
    expected: bytes,
    preview: HybridEventSemanticsPreview,
    ledger: EvidenceTargetReplayLedger,
    archive: HybridEventSemanticsArchive,
    error: str,
) -> tuple[ExtractionStageTrace, bytes]:
    matches = [trace for trace in preview.traces if trace.id == trace_id]
    if len(matches) != 1:
        raise ValueError(error)
    (trace,) = matches
    if len(trace.execution_record_ids) != 2 or trace.stage_id != task_type:
        raise ValueError(error)
    task_id, run_id = trace.execution_record_ids
    _, run, raw = _replay_exact_task_output(
        ledger,
        archive,
        task_id=task_id,
        run_id=run_id,
        task_type=task_type,
        input_id=event_subject_draft_id(context.parent.id, trigger.id),
        task_input=expected,
        error=error,
    )
    if (
        task_id not in preview.extraction_task_ids
        or run_id not in preview.model_run_ids
        or run.prompt_digest != prompt_sha256
        or run.schema_digest != schema_sha256
        or trace.parent_trace_ids != parent_trace_ids
        or trace.status is not ExtractionStageStatus.COMPLETED
        or trace.input.get("model_visible_task") != expected.decode()
        or trace.input.get("selected_frame") is not None
        or trace.configuration.get("prompt_sha256") != prompt_sha256
        or trace.configuration.get("schema_sha256") != schema_sha256
        or trace.output.get("raw_output_sha256") != run.output_digest
    ):
        raise ValueError(error)
    return trace, raw


def _verify_literal_object_selection(
    assessment: DirectEventAssessment,
    receipt_trace: ExtractionStageTrace,
    context: _SourceContext,
    trigger: EventTriggerDraft,
    segment: _SegmentContext,
    local: _LocalInputs,
    preview: HybridEventSemanticsPreview,
    ledger: EvidenceTargetReplayLedger,
    archive: HybridEventSemanticsArchive,
) -> None:
    error = "Specialist literal object differs from retained exact selection."
    trace, raw = _replay_literal_judgment(
        trace_id=assessment.literal_object_selection_trace_id,
        task_type="hybrid_event_role_selection",
        prompt_sha256=preview.role_selection_prompt_sha256,
        schema_sha256=preview.role_selection_schema_sha256,
        parent_trace_ids=(receipt_trace.id,),
        context=context,
        trigger=trigger,
        expected=_literal_object_selection_input(trigger, segment, local, assessment.bound),
        preview=preview,
        ledger=ledger,
        archive=archive,
        error=error,
    )
    parsed = parse_event_semantic_role_target_output(raw)
    if (
        trace.input.get("target_role") != "literal.object"
        or trace.input.get("literal_candidate") != assessment.bound.model_dump(mode="json")
        or trace.output.get("parsed_target_proposal") != _model_payload(parsed)
        or not _literal_object_selected(
            parsed,
            assessment.bound,
            local,
            context.parent.traces,
            assessment.linguistic_trace_id,
            policy_id=preview.route_policy_id,
        )
    ):
        raise ValueError(error)


def _verify_literal_presentation(
    assessment: DirectEventAssessment,
    receipt_trace: ExtractionStageTrace,
    context: _SourceContext,
    trigger: EventTriggerDraft,
    segment: _SegmentContext,
    local: _LocalInputs,
    preview: HybridEventSemanticsPreview,
    ledger: EvidenceTargetReplayLedger,
    archive: HybridEventSemanticsArchive,
) -> None:
    error = "Specialist Event presentation differs from retained exact execution."
    trace, raw = _replay_literal_judgment(
        trace_id=assessment.presentation_trace_id,
        task_type="hybrid_event_presentation",
        prompt_sha256=preview.presentation_prompt_sha256,
        schema_sha256=preview.presentation_schema_sha256,
        parent_trace_ids=tuple(
            sorted(
                (
                    receipt_trace.id,
                    *(
                        (assessment.literal_object_selection_trace_id,)
                        if assessment.literal_object_selection_trace_id
                        else ()
                    ),
                )
            )
        ),
        context=context,
        trigger=trigger,
        expected=_literal_presentation_input(
            trigger, segment, local, assessment.bound, route_policy_id=preview.route_policy_id
        ),
        preview=preview,
        ledger=ledger,
        archive=archive,
        error=error,
    )
    parsed = parse_event_presentation_output(raw)
    if (
        parsed.rejections
        or trace.output.get("parsed_selection") != _model_payload(parsed.selection)
        or not _literal_presentation_supported(
            parsed.selection, assessment.bound, local, route_policy_id=preview.route_policy_id
        )
    ):
        raise ValueError(error)


def _completed_role_argument(
    proposal: EventSemanticRoleTargetProposal | None,
    role: FrameRoleDefinition,
    context: _SourceContext,
    segment: _SegmentContext,
    local_inputs: _LocalInputs,
    ledger: HybridEventSemanticsLedger,
) -> EventSemanticArgumentProposal | None:
    if proposal is None or proposal.target_selector is None:
        return None
    target_value = _resolve_model_selector(proposal.target_selector, local_inputs)
    if (
        target_value in local_inputs.candidates
        and SemanticArgumentTargetKind.MENTION_CANDIDATE not in role.allowed_target_kinds
    ):
        raise ValueError("target_kind_not_allowed")
    _resolve_target(
        context=context,
        segment=segment,
        local_inputs=local_inputs,
        value=target_value,
        allowed_target_kinds=role.allowed_target_kinds,
        ledger=ledger,
    )
    return EventSemanticArgumentProposal(role.id, target_value)


def _resolve_model_selector(
    selector: str,
    local_inputs: _LocalInputs,
    *,
    allow_reserved: bool = False,
) -> str:
    if allow_reserved and selector in {"source_narrator", "unresolved"}:
        return selector
    if selector in local_inputs.candidates:
        return selector
    return _resolve_source_selector(selector, local_inputs)


def _resolve_source_selector(selector: str, local_inputs: _LocalInputs) -> str:
    return _source_selector_range(selector, local_inputs).text


def _source_selector_range(selector: str, local_inputs: _LocalInputs) -> SourceRange:
    endpoints = selector.split("-", maxsplit=1)
    first = local_inputs.occurrences.get(endpoints[0])
    last = local_inputs.occurrences.get(endpoints[-1])
    if first is None or last is None or first.start > last.start:
        raise ValueError("unknown_or_reversed_source_selector")
    start, end = local_inputs.source_copy.authoritative_range(first.start, last.end)
    return SourceRange(start=start, end=end, text=local_inputs.source_text[start:end])


def _execute_source_support(
    *,
    statement: SemanticStatement | CompleteProposition,
    context: _SourceContext,
    evidence_target: EvidenceTarget,
    authored_quote: EvidenceTarget | None = None,
    manifest: ContextManifest,
    command: HybridEventSemanticsCommand,
    ledger: HybridEventSemanticsLedger,
    archive: HybridEventSemanticsArchive,
    model_runtime: ModelTaskRuntime,
    model_run_id_factory: ModelRunIdFactory,
    tokenizer: ContextTokenizer,
    registry: TaskSchemaRegistry,
    support_prompt_bytes: bytes,
    support_schema: PinnedTaskSchema,
    literal_role_bindings: tuple[RoleReferenceBinding, ...] | None = None,
    purpose: SourceRange | None = None,
) -> tuple[bytes, BoundedExtractionOutcome]:
    task_input = _support_task_input(
        evidence_target.exact_text,
        statement,
        authored_quote.exact_text if authored_quote else None,
        support_target=evidence_target,
        literal_role_bindings=literal_role_bindings,
        purpose=purpose,
    )
    outcome = run_bounded_extraction(
        BoundedExtractionInput(
            source_id=context.source_id,
            document_id=context.document_id,
            representation_id=context.parent.representation_id,
            context_manifest_id=manifest.id,
            prompt_bytes=support_prompt_bytes,
            execution_spec=_execution_spec(
                manifest, model_runtime, command.generation_parameters, support_schema, task_input
            ),
            validator_version="hybrid_semantic_support_validator_v1",
            task_type="hybrid_semantic_source_support",
            input_candidate_ids=(statement.id,),
            task_local_input=task_input,
        ),
        ledger,
        archive,
        model_runtime,
        model_run_id_factory,
        tokenizer,
        registry,
    )
    return task_input, outcome


def _challenge_proposition(
    proposition: CompleteProposition,
    premise: str,
    judgment: SemanticSupportJudgment | None,
    nli_runtime: NaturalLanguageInferencePort,
) -> tuple[NliObservation | None, PropositionDecision, str | None]:
    observation = None
    error = None
    try:
        execution = nli_runtime.classify(
            NaturalLanguageInferenceInput(premise=premise, hypothesis=proposition.text)
        )
        observation = build_nli_observation(
            proposition_id=proposition.id,
            premise=premise,
            hypothesis=proposition.text,
            execution=execution,
        )
    except (OSError, RuntimeError, ValueError) as failure:
        error = f"{type(failure).__name__}: {failure}"
    return (
        observation,
        build_proposition_decision(
            proposition_id=proposition.id,
            qwen_judgment_id=judgment.id if judgment else None,
            nli_observation=observation,
            qwen_directly_supported=judgment.outcome is SupportOutcome.DIRECTLY_SUPPORTED
            if judgment
            else None,
            entailment_threshold=HYBRID_EVENT_NLI_ENTAILMENT_THRESHOLD,
        ),
        error,
    )


def _direct_source_candidate(
    context: _SourceContext,
    source_event: SourceGroundedEventDraft,
    trigger: EventTriggerDraft,
    segment: _SegmentContext,
) -> tuple[DirectSourceEvent, str, str] | None:
    if source_event.scope_prerequisite is not None:
        return None
    text = segment.support_target.exact_text
    bound_and_trace = _replay_direct_arguments(source_event, trigger, text, context.parent.traces)
    if bound_and_trace is None:
        return None
    bound, trace_id = bound_and_trace
    return _admit_direct_source_candidate(context, source_event, trigger, text, bound, trace_id)


def _direct_name_candidates(
    context: _SourceContext,
    source_event: SourceGroundedEventDraft,
    trigger: EventTriggerDraft,
) -> tuple[tuple[MentionCandidate, ContextualKind], ...]:
    interpretations = {record.candidate_id: record for record in context.mentions.interpretations}
    selected = set(
        effective_mention_candidate_ids(
            context.mentions.boundary_decisions, context.mentions.boundary_adjudications
        )
    )
    return tuple(
        (candidate, kind.contextual_kind)
        for candidate in context.mentions.candidates
        if candidate.id in selected
        and candidate.source_segment_id == trigger.source_segment_id
        and candidate.source_text_sha256 == source_event.source_text_sha256
        and (kind := interpretations.get(candidate.id)) is not None
        and kind.contextual_kind
        in {ContextualKind.PERSON, ContextualKind.ORGANIZATION, ContextualKind.GOVERNMENT}
        and kind.referentiality is Referentiality.SPECIFIC_ENTITY
    )


def _interpreted_direct_names(
    context: _SourceContext,
    trigger: EventTriggerDraft,
) -> tuple[InterpretedSourceMention, ...]:
    return tuple(
        item
        for item in interpreted_source_mentions(
            context.mentions.candidates, context.mentions.interpretations
        )
        if item.source_segment_id == trigger.source_segment_id
    )


def _direct_source_name_admitted(
    text: str,
    candidate: MentionCandidate,
    kind: ContextualKind,
    names: tuple[InterpretedSourceMention, ...],
    *,
    allow_unclear_geometry_competitor: bool = False,
) -> bool:
    named_kinds = {ContextualKind.PERSON, ContextualKind.ORGANIZATION, ContextualKind.GOVERNMENT}
    hints = set(candidate.type_hints) & named_kinds
    if allow_unclear_geometry_competitor:
        if not set(candidate.type_hints) <= {kind, ContextualKind.UNCLEAR}:
            return False
    elif hints != {kind}:
        return False
    named = next((item for item in names if item.candidate_id == candidate.id), None)
    return (
        named is not None
        and evaluate_source_name_admission(
            source_text=text, candidate=named, mentions=names
        ).admitted
    )


def _compatible_native_subject_names(
    context: _SourceContext,
    trigger: EventTriggerDraft,
    segment: _SegmentContext,
    names: tuple[tuple[MentionCandidate, ContextualKind], ...],
) -> tuple[tuple[SourceRange, ...], ...]:
    """Only unadjudicated, same-kind, source-exact geometry competitors.

    An unclear proposer hint is not named identity authority; selecting a
    candidate still requires the unchanged strict direct-name admission.
    Existing HP2 reference/alias/context authorities must not be overridden by
    a choice of surface geometry. Keep those cases held instead of choosing
    between current identity judgments.
    """
    overlapping = tuple(
        (candidate, kind)
        for candidate, kind in names
        if any(
            other.id != candidate.id and candidate.start < other.end and other.start < candidate.end
            for other, _ in names
        )
    )
    if not overlapping:
        return ()
    interpreted = _interpreted_direct_names(context, trigger)
    references = context.references
    support = segment.support_target
    packet = references.named_source_context
    adjudicated = (
        {record.candidate_id for record in references.reference_decisions}
        | {decision.target_mention_id for decision in references.named_source_decisions}
        | set(references.named_source_overflow_mention_ids)
    )
    if packet is not None:
        adjudicated.update(
            target.mention_id
            for target in packet.targets
            if target.status != "empty" or target.candidate_count != 0
        )
    by_kind: dict[ContextualKind, list[SourceRange]] = {}
    for candidate, kind in overlapping:
        if not _direct_source_name_admitted(
            support.exact_text, candidate, kind, interpreted, allow_unclear_geometry_competitor=True
        ):
            continue
        if candidate.id in adjudicated:
            continue
        start = support.start_char + candidate.start
        end = support.start_char + candidate.end

        def overlaps(span: ReferenceSpan, start: int = start, end: int = end) -> bool:
            return (
                span.representation_id == support.representation_id
                and span.node_id in support.node_ids
                and span.text_view_id == support.text_view_id
                and start < span.end_char
                and span.start_char < end
            )

        if any(
            overlaps(span)
            for alias in references.alias_declarations
            for span in (alias.expanded_span, alias.alias_span)
        ):
            continue
        by_kind.setdefault(kind, []).append(
            SourceRange(start=candidate.start, end=candidate.end, text=candidate.text)
        )
    return tuple(tuple(group) for group in by_kind.values() if len(group) > 1)


def _admit_direct_source_candidate(
    context: _SourceContext,
    source_event: SourceGroundedEventDraft,
    trigger: EventTriggerDraft,
    text: str,
    bound: DirectSourceEvent,
    trace_id: str,
    *,
    name_candidates: tuple[tuple[MentionCandidate, ContextualKind], ...] | None = None,
) -> tuple[DirectSourceEvent, str, str] | None:
    if bound.subject_name is None or "\n" in bound.statement.text or "\r" in bound.statement.text:
        return None
    supplied = (
        _direct_name_candidates(context, source_event, trigger)
        if name_candidates is None
        else name_candidates
    )
    matches = tuple(
        (candidate, kind)
        for candidate, kind in supplied
        if (candidate.start, candidate.end, candidate.text)
        == (bound.subject_name.start, bound.subject_name.end, bound.subject_name.text)
    )
    if len(matches) != 1:
        return None
    candidate, kind = matches[0]
    if not _direct_source_name_admitted(
        text, candidate, kind, _interpreted_direct_names(context, trigger)
    ):
        return None
    return bound, candidate.id, trace_id


def _replay_direct_arguments(
    source_event: SourceGroundedEventDraft,
    trigger: EventTriggerDraft,
    text: str,
    traces: tuple[ExtractionStageTrace, ...],
) -> tuple[DirectSourceEvent, str] | None:
    matches = tuple(
        trace
        for trace in traces
        if trace.stage_id == "linguistic_analysis"
        and trace.source_segment_id == trigger.source_segment_id
    )
    if len(matches) != 1:
        return None
    trace = matches[0]
    linguistic = event_entity_linguistic_evidence_from_trace(trace, source_text=text)
    bound = derive_direct_source_event(
        event_id=source_event.id,
        source_text=text,
        tokens=linguistic.tokens,
        trigger_span=(trigger.head_start, trigger.head_end),
    )
    return (bound, trace.id) if bound is not None else None


def _support_task_input(
    evidence_text: str,
    statement: SemanticStatement | CompleteProposition,
    authored_quote_text: str | None = None,
    *,
    support_target: EvidenceTarget | None = None,
    literal_role_bindings: tuple[RoleReferenceBinding, ...] | None = None,
    purpose: SourceRange | None = None,
) -> bytes:
    composite = (
        isinstance(statement, CompleteProposition)
        and statement.authored_quote_evidence_target_id is not None
    )
    if composite != (authored_quote_text is not None):
        raise ValueError("Semantic support requires both exact authored quote evidence roles.")
    definition = (
        statement.governed_definition
        if isinstance(statement, SemanticStatement)
        else (
            "The evidence_target has two separately source-bound roles: the reporting carrier and "
            "the complete authored quotation. Judge whether the source actually attributes this "
            "entire quotation to this exact reporting participant and action. Do not treat "
            "the quoted content as narrator fact; do not infer a speaker from adjacency alone."
            if composite
            else "A realized direct Event with its exact subject, predicate, object "
            "and explicit time; judge the Source report, not external truth."
        )
    )
    packet: dict[str, JsonValue] = {
        "task": "judge_one_semantic_statement",
        "evidence_target": {
            "reporting_carrier": evidence_text,
            "authored_quote": authored_quote_text,
        }
        if composite
        else evidence_text,
        "semantic_statement": statement.text,
        "governed_definition": definition,
    }
    if literal_role_bindings is not None:
        if (
            not isinstance(statement, CompleteProposition)
            or composite
            or support_target is None
            or support_target.id != statement.evidence_target_id
            or support_target.exact_text != evidence_text
            or tuple(b.role.label for b in literal_role_bindings) != ("subject", "object")
            or any(b.support_target_id != support_target.id for b in literal_role_bindings)
        ):
            raise ValueError("Literal support scope requires its exact two bound source roles.")
        packet["governed_definition"] = (
            "An exact source-worded literal proposition, not an assertion of entity identity. "
            "Choose directly_supported only when the complete subject, predicate and object "
            "meaning "
            "is independently intelligible from this EvidenceTarget without selecting or inventing "
            "an essential unresolved referent. The source-local role and reference intervals below "
            "refer to this evidence text, with exact reference wording. Preserving nested wording "
            "does not require resolving "
            "every annotation when no identity assertion is needed for the meaning. If a required "
            "referent or the scope is uncertain, choose ambiguous or partially_supported, even "
            "when the words are copied. Judge what the source reports, not external truth."
        )
        packet["literal_source_scope"] = cast(
            JsonValue,
            {
                "roles": [
                    {
                        "role": b.role.label,
                        "start": b.role.source_range.start,
                        "end": b.role.source_range.end,
                    }
                    for b in literal_role_bindings
                ],
                "references": [
                    {
                        "role": b.role.label,
                        "decision_id": d.id,
                        "status": d.status.value,
                        "kind": d.reference_kind.value,
                        "text": d.reference_span.text,
                        "start": d.reference_span.start_char - support_target.start_char,
                        "end": d.reference_span.end_char - support_target.start_char,
                    }
                    for b in literal_role_bindings
                    for d in b.decisions
                ],
            },
        )
    if purpose is not None:
        if (
            not isinstance(statement, CompleteProposition)
            or composite
            or literal_role_bindings is not None
            or support_target is None
            or support_target.id != statement.evidence_target_id
            or support_target.exact_text != evidence_text
            or evidence_text[purpose.start : purpose.end] != purpose.text
            or purpose.text not in statement.text
        ):
            raise ValueError("Source purpose differs from retained direct support.")
        packet["source_purpose"] = {"start": purpose.start, "end": purpose.end}
        packet["governed_definition"] = (
            f"{definition} The exact purpose interval expresses the stated aim of the outer "
            "action, not a separate realized action or completed outcome. Judge whether the "
            "source supports both the outer event and this stated purpose."
        )
    return _canonical_json(packet).encode()


def _frame_selection_trace(
    *,
    subject: EventSubjectDraft,
    trigger: EventTriggerDraft,
    segment: _SegmentContext,
    task_input: bytes,
    prompt_bytes: bytes,
    schema: PinnedTaskSchema,
    task_id: str,
    model_run_id: str,
    model_status: ModelRunStatus,
    raw_output_sha256: str | None,
    selection: EventFrameSelection | None,
) -> ExtractionStageTrace:
    completed = selection is not None and model_status is ModelRunStatus.SUCCEEDED
    return build_extraction_stage_trace(
        trace_run_id=f"hp6:frame:{subject.id}:{model_run_id}",
        ordinal=0,
        stage_id="hybrid_event_frame_selection",
        stage_version="1",
        producer_id="qwen2.5",
        source_segment_id=segment.segment_id,
        source_text_sha256=hashlib.sha256(segment.segment.exact_text.encode()).hexdigest(),
        configuration={
            "policy_id": HYBRID_EVENT_SEMANTICS_POLICY_ID,
            "ontology_sha256": hybrid_event_semantics_profile_sha256(),
            "prompt_sha256": hashlib.sha256(prompt_bytes).hexdigest(),
            "schema_sha256": schema.digest,
        },
        input_payload=cast(
            dict[str, JsonValue],
            {
                "event_subject": subject.model_dump(mode="json"),
                "trigger": trigger.model_dump(mode="json"),
                "model_visible_task": task_input.decode(),
            },
        ),
        output_payload={
            "model_run_status": model_status.value,
            "raw_output_sha256": raw_output_sha256,
            "parsed_selection": _model_payload(selection),
        },
        status=ExtractionStageStatus.COMPLETED if completed else ExtractionStageStatus.FAILED,
        diagnostics=() if completed else (f"model_run_status:{model_status.value}",),
        input_record_ids=tuple(sorted({subject.id, trigger.id})),
        execution_record_ids=(task_id, model_run_id),
    )


def _role_selection_trace(
    *,
    subject: EventSubjectDraft,
    frame: EventFrameDefinition | None,
    role: FrameRoleDefinition | None,
    trigger: EventTriggerDraft,
    segment: _SegmentContext,
    task_input: bytes,
    prompt_bytes: bytes,
    schema: PinnedTaskSchema,
    task_id: str,
    model_run_id: str,
    model_status: ModelRunStatus,
    raw_output_sha256: str | None,
    proposal: EventSemanticRoleTargetProposal | None,
    parent_trace_id: str,
    literal: DirectSourceEvent | None = None,
) -> ExtractionStageTrace:
    completed = proposal is not None and model_status is ModelRunStatus.SUCCEEDED
    role_id = role.id if role else "literal.object"
    return build_extraction_stage_trace(
        trace_run_id=f"hp6:select-role:{subject.id}:{role_id}:{model_run_id}",
        ordinal=0,
        stage_id="hybrid_event_role_selection",
        stage_version="1",
        producer_id="qwen2.5",
        source_segment_id=segment.segment_id,
        source_text_sha256=hashlib.sha256(segment.segment.exact_text.encode()).hexdigest(),
        parent_trace_ids=(parent_trace_id,),
        configuration={
            "policy_id": HYBRID_EVENT_SEMANTICS_POLICY_ID,
            "ontology_sha256": hybrid_event_semantics_profile_sha256(),
            "prompt_sha256": hashlib.sha256(prompt_bytes).hexdigest(),
            "schema_sha256": schema.digest,
        },
        input_payload=cast(
            dict[str, JsonValue],
            {
                "event_subject": subject.model_dump(mode="json"),
                "selected_frame": frame.model_dump(mode="json") if frame else None,
                "target_role": role.model_dump(mode="json") if role else "literal.object",
                **({"literal_candidate": literal.model_dump(mode="json")} if literal else {}),
                "trigger": trigger.model_dump(mode="json"),
                "model_visible_task": task_input.decode(),
            },
        ),
        output_payload={
            "model_run_status": model_status.value,
            "raw_output_sha256": raw_output_sha256,
            "parsed_target_proposal": _model_payload(proposal),
        },
        status=ExtractionStageStatus.COMPLETED if completed else ExtractionStageStatus.FAILED,
        diagnostics=() if completed else (f"model_run_status:{model_status.value}",),
        input_record_ids=tuple(sorted({subject.id, trigger.id})),
        execution_record_ids=(task_id, model_run_id),
    )


def _frame_fit_trace(
    *,
    subject: EventSubjectDraft,
    trigger: EventTriggerDraft,
    segment: _SegmentContext,
    frame: EventFrameDefinition,
    task_input: bytes,
    prompt_bytes: bytes,
    schema: PinnedTaskSchema,
    task_id: str,
    model_run_id: str,
    model_status: ModelRunStatus,
    raw_output_sha256: str | None,
    decision: EventFrameFitDecision | None,
    parent_trace_id: str,
) -> ExtractionStageTrace:
    completed = decision is not None and model_status is ModelRunStatus.SUCCEEDED
    return build_extraction_stage_trace(
        trace_run_id=f"hp6:frame-fit:{subject.id}:{model_run_id}",
        ordinal=0,
        stage_id="hybrid_event_frame_fit",
        stage_version="1",
        producer_id="qwen2.5",
        source_segment_id=segment.segment_id,
        source_text_sha256=hashlib.sha256(segment.segment.exact_text.encode()).hexdigest(),
        parent_trace_ids=(parent_trace_id,),
        configuration={
            "policy_id": HYBRID_EVENT_SEMANTICS_POLICY_ID,
            "ontology_sha256": hybrid_event_semantics_profile_sha256(),
            "prompt_sha256": hashlib.sha256(prompt_bytes).hexdigest(),
            "schema_sha256": schema.digest,
        },
        input_payload=cast(
            dict[str, JsonValue],
            {
                "event_subject": subject.model_dump(mode="json"),
                "trigger": trigger.model_dump(mode="json"),
                "selected_frame": frame.model_dump(mode="json"),
                "model_visible_task": task_input.decode(),
            },
        ),
        output_payload={
            "model_run_status": model_status.value,
            "raw_output_sha256": raw_output_sha256,
            "parsed_decision": _model_payload(decision),
        },
        status=ExtractionStageStatus.COMPLETED if completed else ExtractionStageStatus.FAILED,
        diagnostics=() if completed else (f"model_run_status:{model_status.value}",),
        input_record_ids=tuple(sorted({subject.id, trigger.id})),
        execution_record_ids=(task_id, model_run_id),
    )


def _event_presentation_trace(
    *,
    subject: EventSubjectDraft,
    frame: EventFrameDefinition | None,
    trigger: EventTriggerDraft,
    segment: _SegmentContext,
    task_input: bytes,
    prompt_bytes: bytes,
    schema: PinnedTaskSchema,
    task_id: str,
    model_run_id: str,
    model_status: ModelRunStatus,
    raw_output_sha256: str | None,
    selection: EventPresentationSelection | None,
    rejections: tuple[EventSemanticLineRejection, ...],
    parent_trace_ids: tuple[str, ...],
) -> ExtractionStageTrace:
    completed = selection is not None and model_status is ModelRunStatus.SUCCEEDED
    return build_extraction_stage_trace(
        trace_run_id=f"hp6:presentation:{subject.id}:{model_run_id}",
        ordinal=0,
        stage_id="hybrid_event_presentation",
        stage_version="1",
        producer_id="qwen2.5",
        source_segment_id=segment.segment_id,
        source_text_sha256=hashlib.sha256(segment.segment.exact_text.encode()).hexdigest(),
        parent_trace_ids=tuple(sorted(parent_trace_ids)),
        configuration={
            "policy_id": HYBRID_EVENT_SEMANTICS_POLICY_ID,
            "prompt_sha256": hashlib.sha256(prompt_bytes).hexdigest(),
            "schema_sha256": schema.digest,
        },
        input_payload={
            "event_subject": subject.model_dump(mode="json"),
            "selected_frame": frame.model_dump(mode="json") if frame is not None else None,
            "trigger": trigger.model_dump(mode="json"),
            "model_visible_task": task_input.decode(),
        },
        output_payload={
            "model_run_status": model_status.value,
            "raw_output_sha256": raw_output_sha256,
            "parsed_selection": _model_payload(selection),
            "line_rejections": [_model_payload(item) for item in rejections],
        },
        status=ExtractionStageStatus.COMPLETED if completed else ExtractionStageStatus.FAILED,
        diagnostics=() if completed else (f"model_run_status:{model_status.value}",),
        input_record_ids=tuple(sorted({subject.id, trigger.id})),
        execution_record_ids=(task_id, model_run_id),
    )


def _construction_trace(
    *,
    subject: EventSubjectDraft,
    segment: _SegmentContext,
    proposal: EventSemanticProposal,
    selection_traces: tuple[ExtractionStageTrace, ...],
    constructed: _ConstructedEvent,
) -> ExtractionStageTrace:
    return build_extraction_stage_trace(
        trace_run_id=selection_traces[0].trace_run_id,
        ordinal=1,
        stage_id="hybrid_event_semantic_construction",
        stage_version="1",
        producer_id="kotekomi",
        source_segment_id=segment.segment_id,
        source_text_sha256=hashlib.sha256(segment.segment.exact_text.encode()).hexdigest(),
        parent_trace_ids=tuple(sorted(item.id for item in selection_traces)),
        configuration={
            "policy_id": HYBRID_EVENT_SEMANTICS_POLICY_ID,
            "evidence_validator": HYBRID_EVENT_SEMANTICS_EVIDENCE_VALIDATOR,
            "source_alignment": HYBRID_EVENT_SEMANTICS_SOURCE_ALIGNMENT,
        },
        input_payload={
            "event_subject_id": subject.id,
            "parsed_proposal": _model_payload(proposal),
        },
        output_payload=cast(
            dict[str, JsonValue],
            {
                "event": constructed.event.model_dump(mode="json") if constructed.event else None,
                "targets": [item.model_dump(mode="json") for item in constructed.targets],
                "assignments": [item.model_dump(mode="json") for item in constructed.assignments],
                "qualifiers": [item.model_dump(mode="json") for item in constructed.qualifiers],
                "gaps": [item.model_dump(mode="json") for item in constructed.gaps],
                "statements": [item.model_dump(mode="json") for item in constructed.statements],
            },
        ),
        status=ExtractionStageStatus.COMPLETED,
        input_record_ids=(subject.id,),
    )


def _support_trace(
    *,
    statement: SemanticStatement | CompleteProposition,
    source_segment_id: str,
    evidence_target: EvidenceTarget,
    authored_quote: EvidenceTarget | None = None,
    task_input: bytes,
    prompt_bytes: bytes,
    schema: PinnedTaskSchema,
    task_id: str,
    model_run_id: str,
    model_status: ModelRunStatus,
    raw_output_sha256: str | None,
    judgment: SemanticSupportJudgment | None,
) -> ExtractionStageTrace:
    completed = judgment is not None and model_status is ModelRunStatus.SUCCEEDED
    return build_extraction_stage_trace(
        trace_run_id=f"hp6:support:{statement.id}:{model_run_id}",
        ordinal=0,
        stage_id="hybrid_semantic_source_support",
        stage_version="2" if authored_quote is not None else "1",
        producer_id="qwen2.5",
        source_segment_id=source_segment_id,
        source_text_sha256=hashlib.sha256(evidence_target.exact_text.encode()).hexdigest(),
        configuration={
            "prompt_sha256": hashlib.sha256(prompt_bytes).hexdigest(),
            "schema_sha256": schema.digest,
        },
        input_payload=cast(
            dict[str, JsonValue],
            {
                "semantic_statement": statement.model_dump(mode="json"),
                "evidence_target": evidence_target.model_dump(mode="json"),
                **(
                    {"authored_quote_evidence_target": authored_quote.model_dump(mode="json")}
                    if authored_quote is not None
                    else {}
                ),
                "model_visible_task": task_input.decode(),
            },
        ),
        output_payload=cast(
            dict[str, JsonValue],
            {
                "model_run_status": model_status.value,
                "raw_output_sha256": raw_output_sha256,
                "support_judgment": judgment.model_dump(mode="json") if judgment else None,
            },
        ),
        status=ExtractionStageStatus.COMPLETED if completed else ExtractionStageStatus.FAILED,
        diagnostics=() if completed else (f"model_run_status:{model_status.value}",),
        input_record_ids=tuple(
            sorted(
                (
                    statement.id,
                    evidence_target.id,
                    *((authored_quote.id,) if authored_quote is not None else ()),
                )
            )
        ),
        execution_record_ids=(task_id, model_run_id),
    )


def _nli_trace(
    *,
    proposition: CompleteProposition,
    premise: str,
    source_segment_id: str,
    observation: NliObservation | None,
    decision: PropositionDecision,
    error: str | None,
    parent_trace_id: str,
) -> ExtractionStageTrace:
    return build_extraction_stage_trace(
        trace_run_id=f"hsq3:nli:{proposition.id}",
        ordinal=0,
        stage_id="complete_proposition_nli_challenge",
        stage_version="1",
        producer_id="deberta-nli",
        source_segment_id=source_segment_id,
        source_text_sha256=hashlib.sha256(premise.encode()).hexdigest(),
        parent_trace_ids=(parent_trace_id,),
        configuration={
            "entailment_threshold": HYBRID_EVENT_NLI_ENTAILMENT_THRESHOLD,
        },
        input_payload={
            "premise": premise,
            "hypothesis": proposition.text,
            "proposition_id": proposition.id,
        },
        output_payload={
            "observation": observation.model_dump(mode="json") if observation else None,
            "decision": decision.model_dump(mode="json"),
        },
        status=(
            ExtractionStageStatus.COMPLETED
            if observation is not None
            else ExtractionStageStatus.FAILED
        ),
        diagnostics=(f"nli_error:{error}",) if error else (),
        input_record_ids=(proposition.id,),
    )


def _support_judgment(
    statement: SemanticStatement | CompleteProposition,
    parsed: SemanticSupportModelJudgment | None,
    task_id: str,
    model_run_id: str,
    model_status: ModelRunStatus,
) -> SemanticSupportJudgment | None:
    if parsed is None or model_status is not ModelRunStatus.SUCCEEDED:
        return None
    return build_semantic_support_judgment(
        statement_id=statement.id,
        evidence_target_id=statement.evidence_target_id,
        outcome=parsed.outcome,
        reason=parsed.reason,
        extraction_task_id=task_id,
        model_run_id=model_run_id,
        authored_quote_evidence_target_id=statement.authored_quote_evidence_target_id
        if isinstance(statement, CompleteProposition)
        else None,
    )


def _frame_definition(frame_id: str) -> EventFrameDefinition:
    frame = next((item for item in HYBRID_EVENT_SEMANTICS_V4.frames if item.id == frame_id), None)
    if frame is None:
        raise ValueError("unknown_event_frame")
    return frame


def _build_manifest(
    *,
    unit: AnalysisUnit,
    profile: ContextModelProfile,
    prompt_id: str,
    prompt_bytes: bytes,
    schema: PinnedTaskSchema,
    ledger: HybridEventSemanticsLedger,
    tokenizer: ContextTokenizer,
    allow_unready: bool = False,
) -> ContextManifest:
    planning = build_context_manifest(
        ContextManifestInput(
            analysis_unit=unit,
            model_profile=profile,
            prompt_id=prompt_id,
            prompt_bytes=prompt_bytes,
            schema_id=schema.schema_id,
            schema_bytes=schema.canonical_schema_bytes,
            renderer_version="hybrid_event_semantics_context_v1",
            evidence_selection_policy_id=HYBRID_MENTION_EVIDENCE_SELECTION_V1,
            source_segment_policy_id=PARAGRAPH_SEGMENT_V3,
        ),
        ledger,
        tokenizer,
    )
    if planning.manifest.status is not ContextManifestStatus.READY:
        if allow_unready:
            return planning.manifest
        raise ValueError(
            "HP-6 ContextManifest is not ready: "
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
    rendered = manifest.rendered_input + b"\n\n[task]\n" + task_input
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


def _preview_common(
    context: _SourceContext,
    parent_sha256: str,
    frame_selection_prompt: bytes,
    frame_selection_schema: PinnedTaskSchema,
    frame_fit_prompt: bytes,
    frame_fit_schema: PinnedTaskSchema,
    role_selection_prompt: bytes,
    role_selection_schema: PinnedTaskSchema,
    presentation_prompt: bytes,
    presentation_schema: PinnedTaskSchema,
    support_prompt: bytes,
    support_schema: PinnedTaskSchema,
) -> dict[str, object]:
    return {
        "parent_preview_id": context.parent.id,
        "parent_preview_sha256": parent_sha256,
        "route_policy_id": HYBRID_EVENT_SEMANTICS_POLICY_ID,
        "representation_id": context.parent.representation_id,
        "paragraph_node_id": context.parent.paragraph_node_id,
        "ontology_profile_id": HYBRID_EVENT_SEMANTICS_V4.id,
        "ontology_profile_sha256": hybrid_event_semantics_profile_sha256(),
        "frame_selection_prompt_sha256": hashlib.sha256(frame_selection_prompt).hexdigest(),
        "frame_selection_schema_sha256": frame_selection_schema.digest,
        "frame_fit_prompt_sha256": hashlib.sha256(frame_fit_prompt).hexdigest(),
        "frame_fit_schema_sha256": frame_fit_schema.digest,
        "role_selection_prompt_sha256": hashlib.sha256(role_selection_prompt).hexdigest(),
        "role_selection_schema_sha256": role_selection_schema.digest,
        "presentation_prompt_sha256": hashlib.sha256(presentation_prompt).hexdigest(),
        "presentation_schema_sha256": presentation_schema.digest,
        "support_prompt_sha256": hashlib.sha256(support_prompt).hexdigest(),
        "support_schema_sha256": support_schema.digest,
    }


def _result(preview: HybridEventSemanticsPreview) -> HybridEventSemanticsResult:
    return HybridEventSemanticsResult(preview, hybrid_event_semantics_preview_sha256(preview))


def _model_payload(value: object) -> JsonValue:
    return cast(JsonValue, json.loads(json.dumps(value, default=lambda item: item.__dict__)))


def _without_time(value: object) -> dict[str, object]:
    payload = cast(dict[str, object], value.model_dump(mode="python"))  # type: ignore[attr-defined]
    payload.pop("created_at", None)
    payload.pop("attempted_at", None)
    return payload


def _id(prefix: str, *parts: str) -> str:
    return f"{prefix}_{hashlib.sha256(chr(31).join(parts).encode()).hexdigest()[:24]}"


def _canonical_json(value: JsonValue) -> str:
    return json.dumps(
        value, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
