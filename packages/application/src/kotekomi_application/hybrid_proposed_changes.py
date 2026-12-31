"""HP-7 deterministic proposal planning over immutable HP-6 evidence."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Literal, Protocol, Self, cast

from kotekomi_domain import (
    Actor,
    AssertionType,
    AttributionBasis,
    Document,
    DocumentNode,
    DocumentRepresentationBundle,
    EpistemicScope,
    Event,
    EvidenceNecessity,
    EvidencePolarity,
    EvidenceTarget,
    EvidenceValidationAttempt,
    Organization,
    ProposedAssertion,
    ProposedChange,
    ProvenanceActivity,
    ReviewStatus,
    Source,
    SourceAuthority,
    TextView,
)
from kotekomi_domain.models import JsonValue
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.context_planning import (
    PARAGRAPH_SEGMENT_V2,
    SourceSegment,
    paragraph_source_segments,
)
from kotekomi_application.event_participants import matches_reviewed_event
from kotekomi_application.extraction_stage_trace import (
    ExtractionStageStatus,
    ExtractionStageTrace,
    build_extraction_stage_trace,
    validate_extraction_stage_trace_chain,
)
from kotekomi_application.hybrid_document_references import (
    HybridReferencePreview,
    ReferenceStatus,
    canonical_hybrid_reference_preview_bytes,
    hybrid_reference_preview_from_bytes,
)
from kotekomi_application.hybrid_event_semantics import (
    DirectEventAssessment,
    HybridEventSemanticsPreview,
    SourceGroundedEventDraft,
    canonical_hybrid_event_semantics_preview_bytes,
)
from kotekomi_application.hybrid_event_semantics_preview import (
    DirectSupportReplayLedger,
    HybridEventSemanticsArchive,
    VerifiedAuthoredQuoteCarrier,
    VerifiedNativeDirectSource,
    VerifiedNativeRoleSource,
    hybrid_event_evidence_attempt_id,
    load_hybrid_event_semantics_with_trigger,
)
from kotekomi_application.hybrid_event_triggers import HybridEventTriggerPreview
from kotekomi_application.hybrid_mention_boundary_adjudication import (
    effective_mention_candidate_ids,
)
from kotekomi_application.hybrid_mention_interpretation import (
    ContextualKind,
    DiscourseRole,
    HybridExtractionPreview,
    MentionCandidate,
    Referentiality,
    canonical_hybrid_extraction_preview_bytes,
    hybrid_extraction_preview_from_bytes,
    hybrid_source_segment_id,
)
from kotekomi_application.ports import ArchivePutOutcome
from kotekomi_application.predicate_argument_receipt import (
    PREDICATE_ARGUMENT_OBSERVATION_STAGE,
    PredicateArgumentCandidate,
)
from kotekomi_application.proposed_change_review import PendingProposalSupersession
from kotekomi_application.semantic_proposition import PropositionDisposition
from kotekomi_application.source_grounded_events import (
    build_source_grounded_event,
    load_event_mention_evidence,
    validate_source_grounded_event,
)
from kotekomi_application.source_name_admission import (
    InterpretedSourceMention,
    evaluate_source_name_admission,
    interpreted_source_mentions,
)

if TYPE_CHECKING:
    from kotekomi_application.hybrid_document_orchestration import ValidatedHybridParagraphReceipt

HYBRID_PROPOSAL_POLICY_ID = "hybrid_proposed_change_v2"
HYBRID_PROPOSAL_ACTIVITY_TYPE = "hybrid_proposal_batch_submitted"
HYBRID_PROPOSAL_AGENT = "kotekomi_application"
_SHA256 = r"^[a-f0-9]{64}$"


class PlannedProposedChange(BaseModel):
    """One deterministic ProposedChange body before operational timestamps."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=r"^pcg_[a-f0-9]{24}$")]
    proposed_json: dict[str, JsonValue]
    source_id: Annotated[str, Field(min_length=1)]
    document_id: Annotated[str, Field(min_length=1)]
    provenance_activity_id: Annotated[str, Field(pattern=r"^prv_[a-f0-9]{24}$")]

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        expected = _id(
            "pcg",
            self.provenance_activity_id,
            _canonical_json(self.proposed_json),
        )
        if self.id != expected:
            raise ValueError("PlannedProposedChange ID does not match its body.")
        return self


class ProposalAdmissionDecision(BaseModel):
    """One deterministic proposal decision for one source-grounded Event."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=r"^pad_[a-f0-9]{24}$")]
    source_grounded_event_id: Annotated[str, Field(pattern=r"^sge_[a-f0-9]{24}$")]
    disposition: Literal["proposed"] = "proposed"
    advisory_gap_ids: tuple[Annotated[str, Field(pattern=r"^scg_[a-f0-9]{24}$")], ...] = ()
    model_run_ids: tuple[Annotated[str, Field(min_length=1)], ...] = ()
    source_trace_ids: tuple[Annotated[str, Field(pattern=r"^xst_[a-f0-9]{24}$")], ...] = ()
    proposed_change_ids: tuple[Annotated[str, Field(pattern=r"^pcg_[a-f0-9]{24}$")], ...] = ()

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        for label, values in (
            ("advisory gap IDs", self.advisory_gap_ids),
            ("model run IDs", self.model_run_ids),
            ("source trace IDs", self.source_trace_ids),
            ("ProposedChange IDs", self.proposed_change_ids),
        ):
            _ordered_distinct(label, values)
        if not self.proposed_change_ids:
            raise ValueError("A source-grounded Event proposal requires a change.")
        expected = _id(
            "pad",
            self.source_grounded_event_id,
            self.disposition,
            *self.advisory_gap_ids,
            *self.model_run_ids,
            *self.source_trace_ids,
            *self.proposed_change_ids,
        )
        if self.id != expected:
            raise ValueError("ProposalAdmissionDecision ID does not match its contents.")
        return self


class HybridProposalPlan(BaseModel):
    """Immutable derived HP-7 data-in/data-out plan."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["hybrid_proposal_plan_v2"] = "hybrid_proposal_plan_v2"
    id: Annotated[str, Field(pattern=r"^hpp_[a-f0-9]{24}$")]
    parent_preview_id: Annotated[str, Field(pattern=r"^hsp_[a-f0-9]{24}$")]
    parent_preview_sha256: Annotated[str, Field(pattern=_SHA256)]
    representation_id: Annotated[str, Field(min_length=1)]
    paragraph_node_id: Annotated[str, Field(min_length=1)]
    policy_id: Literal["hybrid_proposed_change_v2"] = HYBRID_PROPOSAL_POLICY_ID
    provenance_activity_id: Annotated[str, Field(pattern=r"^prv_[a-f0-9]{24}$")]
    decisions: tuple[ProposalAdmissionDecision, ...]
    proposed_changes: tuple[PlannedProposedChange, ...] = ()
    traces: tuple[ExtractionStageTrace, ...]
    diagnostics: tuple[Annotated[str, Field(min_length=1)], ...] = ()

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        _distinct("decision IDs", tuple(item.id for item in self.decisions))
        _ordered_distinct(
            "planned ProposedChange IDs",
            tuple(item.id for item in self.proposed_changes),
        )
        record_ids: list[str] = []
        for item in self.proposed_changes:
            record = item.proposed_json.get("record")
            if not isinstance(record, dict) or not isinstance(record.get("id"), str):
                raise ValueError("HP-7 planned change lacks a typed record identity.")
            record_ids.append(cast(str, record["id"]))
        _distinct("planned record identities", tuple(record_ids))
        _ordered_distinct("diagnostics", self.diagnostics)
        if len(self.decisions) != len(self.traces):
            raise ValueError("Every HP-7 admission decision requires one stage trace.")
        planned_ids = {item.id for item in self.proposed_changes}
        decision_ids = {
            item_id for decision in self.decisions for item_id in decision.proposed_change_ids
        }
        if planned_ids != decision_ids:
            raise ValueError("HP-7 decisions and planned ProposedChanges disagree.")
        if any(
            item.provenance_activity_id != self.provenance_activity_id
            for item in self.proposed_changes
        ):
            raise ValueError("HP-7 planned changes must share one provenance activity.")
        for trace in self.traces:
            validate_extraction_stage_trace_chain((trace,))
        if self.id != _plan_id(self.model_dump(mode="json", exclude={"id"})):
            raise ValueError("HybridProposalPlan ID does not match its contents.")
        return self


class HybridProposalLedger(Protocol):
    def get_source(self, record_id: str) -> Source | None: ...

    def get_document(self, record_id: str) -> Document | None: ...

    def get_document_representation_bundle(
        self, record_id: str
    ) -> DocumentRepresentationBundle | None: ...

    def get_evidence_target(self, record_id: str) -> EvidenceTarget | None: ...

    def get_evidence_validation_attempt(
        self, record_id: str
    ) -> EvidenceValidationAttempt | None: ...

    def get_actor(self, record_id: str) -> Actor | None: ...

    def get_organization(self, record_id: str) -> Organization | None: ...

    def get_event(self, record_id: str) -> Event | None: ...

    def get_proposed_change(self, record_id: str) -> ProposedChange | None: ...

    def get_provenance_activity(self, record_id: str) -> ProvenanceActivity | None: ...

    def commit_hybrid_proposal_batch(
        self,
        *,
        provenance_activity: ProvenanceActivity,
        proposed_changes: tuple[ProposedChange, ...],
        supersessions: tuple[PendingProposalSupersession, ...] = (),
    ) -> None: ...


class HybridProposalArchive(HybridEventSemanticsArchive, Protocol):
    def put_hybrid_proposal_plan(
        self,
        plan: HybridProposalPlan,
        payload: bytes,
        expected_sha256: str,
    ) -> ArchivePutOutcome: ...

    def read_hybrid_proposal_plan(self, plan_id: str) -> bytes: ...


@dataclass(frozen=True)
class HybridProposalResult:
    plan: HybridProposalPlan
    sha256: str
    archive_path: str
    publication_disposition: str


@dataclass(frozen=True)
class AuthoredQuoteSubjectDependency:
    """One verified prior planned subject for one exact authored quote Assertion."""

    assertion_id: str
    subject_id: str
    record_type: Literal["Actor", "Organization"]
    proposition_id: str
    prior_receipt_id: str


@dataclass(frozen=True)
class ReplayedHybridProposalPlan:
    plan: HybridProposalPlan
    trigger_preview: HybridEventTriggerPreview
    mention_preview: HybridExtractionPreview
    reference_preview: HybridReferencePreview
    bundle: DocumentRepresentationBundle
    source_id: str
    document_id: str
    source_grounded_events: tuple[SourceGroundedEventDraft, ...]
    evidence_by_id: Mapping[str, EvidenceTarget]
    native_role_candidates: tuple[PredicateArgumentCandidate, ...] = ()
    native_direct_sources: tuple[VerifiedNativeDirectSource, ...] = ()
    native_role_sources: tuple[VerifiedNativeRoleSource, ...] = ()
    quote_subject_dependency: AuthoredQuoteSubjectDependency | None = None
    authored_quote_scope: bool = False


@dataclass(frozen=True)
class _Lineage:
    preview: HybridEventSemanticsPreview
    triggers: HybridEventTriggerPreview
    mentions: HybridExtractionPreview
    references: HybridReferencePreview
    bundle: DocumentRepresentationBundle
    source_id: str
    document_id: str
    evidence_by_id: dict[str, EvidenceTarget]
    attempts_by_id: dict[str, EvidenceValidationAttempt]
    specialist_proof_by_event: dict[str, str]
    native_role_candidates: tuple[PredicateArgumentCandidate, ...]
    native_direct_sources: tuple[VerifiedNativeDirectSource, ...]
    native_role_sources: tuple[VerifiedNativeRoleSource, ...]
    quote_carrier: VerifiedAuthoredQuoteCarrier | None = None


@dataclass(frozen=True)
class _TypedTarget:
    record_type: Literal["Actor", "Organization"]
    record_id: str
    record_json: dict[str, JsonValue]
    matches_canonical_spelling: bool


@dataclass(frozen=True)
class _SourceNameContext:
    paragraph: DocumentNode
    text_view: TextView
    candidates_by_id: dict[str, MentionCandidate]
    source_segments_by_id: dict[str, SourceSegment]
    support_by_segment_id: dict[str, EvidenceTarget]
    mentions_by_candidate_id: dict[str, InterpretedSourceMention]
    mentions_by_segment_id: dict[str, tuple[InterpretedSourceMention, ...]]


def build_hybrid_proposal_plan_record(
    *,
    parent_preview_id: str,
    parent_preview_sha256: str,
    representation_id: str,
    paragraph_node_id: str,
    provenance_activity_id: str,
    decisions: tuple[ProposalAdmissionDecision, ...] = (),
    proposed_changes: tuple[PlannedProposedChange, ...] = (),
    traces: tuple[ExtractionStageTrace, ...] = (),
    diagnostics: tuple[str, ...] = (),
) -> HybridProposalPlan:
    """Construct one content-addressed Plan from already validated components."""
    identity_payload: dict[str, JsonValue] = {
        "schema_version": "hybrid_proposal_plan_v2",
        "parent_preview_id": parent_preview_id,
        "parent_preview_sha256": parent_preview_sha256,
        "representation_id": representation_id,
        "paragraph_node_id": paragraph_node_id,
        "policy_id": HYBRID_PROPOSAL_POLICY_ID,
        "provenance_activity_id": provenance_activity_id,
        "decisions": [cast(JsonValue, item.model_dump(mode="json")) for item in decisions],
        "proposed_changes": [
            cast(JsonValue, item.model_dump(mode="json")) for item in proposed_changes
        ],
        "traces": [cast(JsonValue, item.model_dump(mode="json")) for item in traces],
        "diagnostics": list(diagnostics),
    }
    return HybridProposalPlan.model_validate(
        {
            **identity_payload,
            "id": _plan_id(identity_payload),
            "decisions": decisions,
            "proposed_changes": proposed_changes,
            "traces": traces,
            "diagnostics": diagnostics,
        }
    )


def build_hybrid_proposal_plan(
    preview_id: str,
    ledger: HybridProposalLedger,
    archive: HybridProposalArchive,
    *,
    verified_quote_predecessor: tuple[ValidatedHybridParagraphReceipt, str] | None = None,
) -> HybridProposalPlan:
    """Build one deterministic plan without changing proposal or accepted state."""
    return _build_plan_from_lineage(
        _load_lineage(
            preview_id, ledger, archive, verified_quote_predecessor=verified_quote_predecessor
        )
    )


def _build_plan_from_lineage(lineage: _Lineage) -> HybridProposalPlan:
    preview = lineage.preview
    provenance_id = _id("prv", HYBRID_PROPOSAL_ACTIVITY_TYPE, preview.parent_preview_id)
    planned_by_id: dict[str, PlannedProposedChange] = {}
    decisions: list[ProposalAdmissionDecision] = []
    traces: list[ExtractionStageTrace] = []
    trigger_by_id = {item.id: item for item in lineage.triggers.triggers}
    direct_by_event = {item.source_grounded_event_id: item for item in preview.direct_assessments}
    source_names = _source_name_context(lineage)
    selected_candidate_ids = set(
        effective_mention_candidate_ids(
            lineage.mentions.boundary_decisions,
            lineage.mentions.boundary_adjudications,
        )
    )
    typed_candidates = {
        candidate.id: _typed_candidate(lineage, candidate.id, source_names)
        for candidate in lineage.mentions.candidates
    }
    entity_changes_by_segment: dict[str, tuple[PlannedProposedChange, ...]] = {}
    for source_event in preview.source_grounded_events:
        trigger = trigger_by_id[source_event.trigger_id]
        segment_id = source_event.source_segment_id
        entity_changes = entity_changes_by_segment.get(segment_id)
        if entity_changes is None:
            entity_changes = _build_source_named_entity_changes(
                lineage=lineage,
                source_segment_id=segment_id,
                provenance_activity_id=provenance_id,
                source_names=source_names,
                selected_candidate_ids=selected_candidate_ids,
                typed_candidates=typed_candidates,
            )
            entity_changes_by_segment[segment_id] = entity_changes
            for entity_change in entity_changes:
                planned_by_id[entity_change.id] = entity_change
        event_change = _build_source_grounded_event_change(
            lineage=lineage,
            source_event=source_event,
            provenance_activity_id=provenance_id,
        )
        existing = planned_by_id.get(event_change.id)
        if existing is not None and existing != event_change:
            raise ValueError("HP-7 produced conflicting bodies for one proposal identity.")
        planned_by_id[event_change.id] = event_change
        advisory_ids = tuple(
            sorted(
                item.id
                for item in preview.gaps
                if item.event_subject_id == source_event.event_subject_id
            )
        )
        additional: tuple[PlannedProposedChange, ...] = ()
        direct = direct_by_event.get(source_event.id)
        source_trace_ids = (trigger.trace_id,)
        model_run_ids = trigger.model_run_ids
        if direct is not None:
            assertion_change = _direct_event_assertion_change(
                lineage=lineage,
                assessment=direct,
                source_names=source_names,
                selected_candidate_ids=selected_candidate_ids,
                typed_candidates=typed_candidates,
                entity_changes=entity_changes,
                provenance_activity_id=provenance_id,
            )
            if assertion_change is not None:
                additional = (assertion_change,)
                planned_by_id[assertion_change.id] = assertion_change
                source_trace_ids = tuple(
                    sorted(
                        {
                            trigger.trace_id,
                            direct.linguistic_trace_id,
                            *(
                                x
                                for x in (
                                    direct.predicate_argument_trace_id,
                                    *direct.specialist_judgment_trace_ids,
                                )
                                if x is not None
                            ),
                        }
                    )
                )
                specialist_runs = {
                    t.execution_record_ids[1]
                    for t in preview.traces
                    if t.id in direct.specialist_judgment_trace_ids
                }
                model_run_ids = tuple(
                    sorted({*trigger.model_run_ids, direct.model_run_id, *specialist_runs})
                )
        proposal_ids = tuple(
            sorted((event_change.id, *(item.id for item in (*entity_changes, *additional))))
        )
        decision = ProposalAdmissionDecision(
            id=_decision_id(
                source_event=source_event,
                advisory_gap_ids=advisory_ids,
                model_run_ids=model_run_ids,
                source_trace_ids=source_trace_ids,
                proposal_ids=proposal_ids,
            ),
            source_grounded_event_id=source_event.id,
            advisory_gap_ids=advisory_ids,
            model_run_ids=model_run_ids,
            source_trace_ids=source_trace_ids,
            proposed_change_ids=proposal_ids,
        )
        decisions.append(decision)
        support_target = lineage.evidence_by_id[source_event.mention.support_evidence_target_id]
        traces.append(
            build_extraction_stage_trace(
                trace_run_id=f"hp7:{source_event.id}",
                ordinal=0,
                stage_id="source_grounded_event_proposal",
                stage_version=HYBRID_PROPOSAL_POLICY_ID,
                producer_id="kotekomi_application",
                source_segment_id=source_event.source_segment_id,
                source_text_sha256=hashlib.sha256(support_target.exact_text.encode()).hexdigest(),
                configuration=cast(
                    dict[str, JsonValue],
                    {
                        "classification_required": False,
                        "event_name_source": "expression_evidence_target",
                    },
                ),
                input_payload={
                    "source_grounded_event": cast(JsonValue, source_event.model_dump(mode="json")),
                },
                output_payload={
                    "decision": cast(JsonValue, decision.model_dump(mode="json")),
                    "proposed_changes": [
                        cast(JsonValue, item.model_dump(mode="json"))
                        for item in (event_change, *entity_changes, *additional)
                    ],
                },
                status=ExtractionStageStatus.COMPLETED,
                input_record_ids=(source_event.id,),
                execution_record_ids=model_run_ids,
                diagnostics=(),
            )
        )
    if (quote_change := _authored_quote_assertion_change(lineage, provenance_id)) is not None:
        carrier = lineage.quote_carrier
        attribution = preview.authored_quote_attribution
        packet = preview.authored_quote_context
        assert (
            carrier is not None
            and attribution is not None
            and packet is not None
            and packet.candidate is not None
        )
        planned_by_id[quote_change.id] = quote_change
        source_trace_ids = tuple(
            sorted(
                {
                    carrier.trigger.trace_id,
                    packet.candidate.linguistic_trace_id,
                    packet.candidate.predicate_argument_trace_id,
                    *(
                        trace.id
                        for trace in preview.traces
                        if attribution.proposition.id in trace.input_record_ids
                    ),
                }
            )
        )
        run_ids = tuple(sorted({*carrier.trigger.model_run_ids, attribution.model_run_id}))
        proposal_ids = (quote_change.id,)
        decision = ProposalAdmissionDecision(
            id=_decision_id(
                source_event=carrier.event,
                advisory_gap_ids=(),
                model_run_ids=run_ids,
                source_trace_ids=source_trace_ids,
                proposal_ids=proposal_ids,
            ),
            source_grounded_event_id=carrier.event.id,
            model_run_ids=run_ids,
            source_trace_ids=source_trace_ids,
            proposed_change_ids=proposal_ids,
        )
        decisions.append(decision)
        traces.append(
            build_extraction_stage_trace(
                trace_run_id=f"hp7:authored-quote:{attribution.proposition.id}",
                ordinal=0,
                stage_id="source_grounded_event_proposal",
                stage_version=HYBRID_PROPOSAL_POLICY_ID,
                producer_id="kotekomi_application",
                source_segment_id=carrier.event.source_segment_id,
                source_text_sha256=hashlib.sha256(carrier.carrier.exact_text.encode()).hexdigest(),
                configuration={"authored_quote_attribution": True},
                input_payload={
                    "source_grounded_event": cast(JsonValue, carrier.event.model_dump(mode="json")),
                    "authored_quote_attribution": cast(
                        JsonValue, attribution.model_dump(mode="json")
                    ),
                },
                output_payload={
                    "decision": cast(JsonValue, decision.model_dump(mode="json")),
                    "proposed_changes": [cast(JsonValue, quote_change.model_dump(mode="json"))],
                },
                status=ExtractionStageStatus.COMPLETED,
                input_record_ids=tuple(sorted((carrier.event.id, attribution.proposition.id))),
                execution_record_ids=run_ids,
                diagnostics=(),
            )
        )
    proposed_changes = tuple(sorted(planned_by_id.values(), key=lambda item: item.id))
    decisions_tuple = tuple(decisions)
    traces_tuple = tuple(traces)
    return build_hybrid_proposal_plan_record(
        parent_preview_id=preview.id,
        parent_preview_sha256=hashlib.sha256(
            canonical_hybrid_event_semantics_preview_bytes(preview)
        ).hexdigest(),
        representation_id=preview.representation_id,
        paragraph_node_id=preview.paragraph_node_id,
        provenance_activity_id=provenance_id,
        decisions=decisions_tuple,
        proposed_changes=proposed_changes,
        traces=traces_tuple,
        diagnostics=(),
    )


def publish_hybrid_proposal_plan(
    plan: HybridProposalPlan,
    archive: HybridProposalArchive,
) -> tuple[str, str]:
    payload = canonical_hybrid_proposal_plan_bytes(plan)
    digest = hashlib.sha256(payload).hexdigest()
    stored = archive.put_hybrid_proposal_plan(plan, payload, digest)
    return digest, stored.object.relative_path


def submit_hybrid_proposal_plan(
    plan: HybridProposalPlan,
    *,
    submitted_at: datetime,
    ledger: HybridProposalLedger,
) -> str:
    """Atomically publish a new pending batch or prove exact prior publication."""
    if any(
        change.proposed_json.get("record_type") == "Assertion"
        and isinstance(lineage := change.proposed_json.get("hybrid_lineage"), dict)
        and "authored_quote_complete_proposition_id" in lineage
        for change in plan.proposed_changes
    ):
        # Only HP-9 verifies both committed paragraph parents.
        raise ValueError("Authored quote Assertion requires ordinary HP9 reconciliation.")
    return submit_planned_proposal_batch(
        proposed_changes=plan.proposed_changes,
        provenance_activity_id=plan.provenance_activity_id,
        activity_type=HYBRID_PROPOSAL_ACTIVITY_TYPE,
        input_ids=(plan.parent_preview_id,),
        submitted_at=submitted_at,
        ledger=ledger,
        error_label="HP-7",
    )


def submit_planned_proposal_batch(
    *,
    proposed_changes: tuple[PlannedProposedChange, ...],
    provenance_activity_id: str,
    activity_type: str,
    input_ids: tuple[str, ...],
    submitted_at: datetime,
    ledger: HybridProposalLedger,
    error_label: str,
    supersession_policy: Callable[
        [tuple[ProposedChange, ...]], tuple[PendingProposalSupersession, ...]
    ]
    | None = None,
) -> str:
    """Atomically publish a validated proposal batch or prove exact prior publication."""
    validate_planned_proposed_changes(proposed_changes, ledger, error_label=error_label)
    existing_activity = ledger.get_provenance_activity(provenance_activity_id)
    existing_changes = tuple(
        item
        for planned in proposed_changes
        if (item := ledger.get_proposed_change(planned.id)) is not None
    )
    if existing_activity is not None or existing_changes:
        if existing_activity is None or len(existing_changes) != len(proposed_changes):
            raise ValueError(f"{error_label} found a partially published proposal batch.")
        _validate_existing_publication(
            ledger=ledger,
            proposed_changes=proposed_changes,
            provenance_activity_id=provenance_activity_id,
            activity_type=activity_type,
            input_ids=input_ids,
            activity=existing_activity,
            changes=existing_changes,
            error_label=error_label,
        )
        return "reused"
    activity = ProvenanceActivity(
        id=provenance_activity_id,
        activity_type=activity_type,
        agent=HYBRID_PROPOSAL_AGENT,
        input_ids=input_ids,
        output_ids=tuple(item.id for item in proposed_changes),
        occurred_at=submitted_at,
    )
    changes = tuple(
        ProposedChange(
            id=item.id,
            review_status=ReviewStatus.PENDING,
            proposed_json=item.proposed_json,
            source_id=item.source_id,
            document_id=item.document_id,
            provenance_activity_id=item.provenance_activity_id,
            created_at=submitted_at,
            updated_at=submitted_at,
        )
        for item in proposed_changes
    )
    ledger.commit_hybrid_proposal_batch(
        provenance_activity=activity,
        proposed_changes=changes,
        supersessions=supersession_policy(changes) if supersession_policy is not None else (),
    )
    return "created"


def validate_planned_proposed_changes(
    proposed_changes: tuple[PlannedProposedChange, ...],
    ledger: HybridProposalLedger,
    *,
    error_label: str = "Proposal batch",
    quote_subject_dependency: AuthoredQuoteSubjectDependency | None = None,
) -> None:
    """Validate typed bodies and exact planned, prior quote or accepted references."""
    planned_records: dict[str, str] = {}
    for change in proposed_changes:
        record_type = change.proposed_json.get("record_type")
        record = change.proposed_json.get("record")
        if not isinstance(record_type, str) or not isinstance(record, dict):
            raise ValueError(f"{error_label} proposal is missing its typed record body.")
        record_id = record.get("id")
        if not isinstance(record_id, str) or not record_id:
            raise ValueError(f"{error_label} proposal record is missing its identity.")
        if record_id in planned_records:
            raise ValueError(f"{error_label} repeats one record identity.")
        planned_records[record_id] = record_type
    dependency_used = False
    for change in proposed_changes:
        record_type = cast(str, change.proposed_json["record_type"])
        record = cast(dict[str, JsonValue], change.proposed_json["record"])
        if record_type == "Actor":
            Actor.model_validate_json(_canonical_json(record))
        elif record_type == "Organization":
            Organization.model_validate_json(_canonical_json(record))
        elif record_type == "Event":
            event = Event.model_validate_json(_canonical_json(record))
            if event.mentions:
                mention_evidence = load_event_mention_evidence(
                    event,
                    ledger.get_evidence_target,
                )
                validate_source_grounded_event(event, mention_evidence)
            for actor_id in event.participant_actor_ids:
                _require_planned_or_accepted(
                    actor_id,
                    "Actor",
                    planned_records,
                    ledger.get_actor,
                    error_label,
                )
            for organization_id in event.participant_organization_ids:
                _require_planned_or_accepted(
                    organization_id,
                    "Organization",
                    planned_records,
                    ledger.get_organization,
                    error_label,
                )
        elif record_type == "Assertion":
            assertion = ProposedAssertion.model_validate_json(_canonical_json(record))
            if (
                quote_subject_dependency is not None
                and assertion.id == quote_subject_dependency.assertion_id
            ):
                quote_lineage = change.proposed_json.get("hybrid_lineage")
                if (
                    assertion.subject_entity_id is None
                    or assertion.subject_entity_id != quote_subject_dependency.subject_id
                    or not isinstance(quote_lineage, dict)
                    or quote_lineage.get("authored_quote_complete_proposition_id")
                    != quote_subject_dependency.proposition_id
                    or not assertion.subject_entity_id.startswith(
                        "act_" if quote_subject_dependency.record_type == "Actor" else "org_"
                    )
                    or planned_records.get(
                        assertion.subject_entity_id, quote_subject_dependency.record_type
                    )
                    != quote_subject_dependency.record_type
                ):
                    raise ValueError(
                        f"{error_label} authored quote differs from its verified prior subject."
                    )
                dependency_used = True
            elif assertion.subject_entity_id is not None:
                _require_entity_reference(
                    assertion.subject_entity_id,
                    planned_records,
                    ledger,
                    error_label,
                )
            if assertion.object_entity_id is not None:
                _require_entity_reference(
                    assertion.object_entity_id,
                    planned_records,
                    ledger,
                    error_label,
                )
            if any(
                ledger.get_evidence_target(item) is None for item in assertion.evidence_target_ids
            ):
                raise ValueError(f"{error_label} Assertion references missing source evidence.")
        else:
            raise ValueError(f"{error_label} does not support record type: {record_type}")

    if quote_subject_dependency is not None and not dependency_used:
        raise ValueError(f"{error_label} omits its exact verified authored quote Assertion.")


def _require_entity_reference(
    record_id: str,
    planned_records: dict[str, str],
    ledger: HybridProposalLedger,
    error_label: str,
) -> None:
    if record_id.startswith("act_"):
        _require_planned_or_accepted(
            record_id,
            "Actor",
            planned_records,
            ledger.get_actor,
            error_label,
        )
    elif record_id.startswith("org_"):
        _require_planned_or_accepted(
            record_id,
            "Organization",
            planned_records,
            ledger.get_organization,
            error_label,
        )
    elif record_id.startswith("evt_"):
        _require_planned_or_accepted(
            record_id,
            "Event",
            planned_records,
            ledger.get_event,
            error_label,
        )
    else:
        raise ValueError(
            f"{error_label} Assertion uses an unsupported entity identity: {record_id}"
        )


def _require_planned_or_accepted(
    record_id: str,
    expected_type: str,
    planned_records: dict[str, str],
    accepted_lookup: Callable[[str], object | None],
    error_label: str,
) -> None:
    planned_type = planned_records.get(record_id)
    if planned_type is not None:
        if planned_type != expected_type:
            raise ValueError(f"{error_label} reference has the wrong record type.")
        return
    if accepted_lookup(record_id) is None:
        raise ValueError(f"{error_label} references missing {expected_type}: {record_id}")


def run_hybrid_proposal_submission(
    *,
    preview_id: str,
    submitted_at: datetime,
    ledger: HybridProposalLedger,
    archive: HybridProposalArchive,
) -> HybridProposalResult:
    plan = build_hybrid_proposal_plan(preview_id, ledger, archive)
    digest, archive_path = publish_hybrid_proposal_plan(plan, archive)
    disposition = submit_hybrid_proposal_plan(plan, submitted_at=submitted_at, ledger=ledger)
    return HybridProposalResult(plan, digest, archive_path, disposition)


def canonical_hybrid_proposal_plan_bytes(plan: HybridProposalPlan) -> bytes:
    return (_canonical_json(plan.model_dump(mode="json")) + "\n").encode()


def hybrid_proposal_plan_from_bytes(payload: bytes) -> HybridProposalPlan:
    try:
        plan = HybridProposalPlan.model_validate_json(payload)
    except (ValueError, json.JSONDecodeError) as error:
        raise ValueError("HybridProposalPlan is not valid JSON.") from error
    if canonical_hybrid_proposal_plan_bytes(plan) != payload:
        raise ValueError("HybridProposalPlan does not use canonical encoding.")
    return plan


def load_hybrid_proposal_plan(
    plan_id: str,
    ledger: HybridProposalLedger,
    archive: HybridProposalArchive,
) -> HybridProposalPlan:
    """Reload a canonical Plan and replay the parent and source evidence it records."""
    return replay_hybrid_proposal_plan(plan_id, ledger, archive).plan


def replay_hybrid_proposal_plan(
    plan_id: str,
    ledger: HybridProposalLedger,
    archive: HybridProposalArchive,
    *,
    source_bundle: DocumentRepresentationBundle | None = None,
    verified_quote_predecessor: tuple[ValidatedHybridParagraphReceipt, str] | None = None,
) -> ReplayedHybridProposalPlan:
    """Reload a Plan, optionally using a source bundle from the same Ledger snapshot."""
    payload = archive.read_hybrid_proposal_plan(plan_id)
    plan = hybrid_proposal_plan_from_bytes(payload)
    if plan.id != plan_id:
        raise ValueError("HP-7 Plan identity does not match its path.")
    lineage = _load_lineage(
        plan.parent_preview_id,
        ledger,
        archive,
        source_bundle=source_bundle,
        verified_quote_predecessor=verified_quote_predecessor,
    )
    rebuilt = _build_plan_from_lineage(lineage)
    if rebuilt != plan:
        raise ValueError("HP-7 Plan no longer matches its pinned parent evidence.")
    return ReplayedHybridProposalPlan(
        plan=plan,
        trigger_preview=lineage.triggers,
        mention_preview=lineage.mentions,
        reference_preview=lineage.references,
        bundle=lineage.bundle,
        source_id=lineage.source_id,
        document_id=lineage.document_id,
        source_grounded_events=lineage.preview.source_grounded_events,
        evidence_by_id=lineage.evidence_by_id,
        quote_subject_dependency=_authored_quote_subject_dependency(lineage, plan),
        authored_quote_scope=lineage.preview.authored_quote_attribution_policy is not None,
        native_role_candidates=lineage.native_role_candidates
        if any(t.stage_id == PREDICATE_ARGUMENT_OBSERVATION_STAGE for t in lineage.triggers.traces)
        else (),
        native_direct_sources=lineage.native_direct_sources,
        native_role_sources=lineage.native_role_sources
        if any(t.stage_id == PREDICATE_ARGUMENT_OBSERVATION_STAGE for t in lineage.triggers.traces)
        else (),
    )


def _load_lineage(
    preview_id: str,
    ledger: HybridProposalLedger,
    archive: HybridProposalArchive,
    *,
    source_bundle: DocumentRepresentationBundle | None = None,
    verified_quote_predecessor: tuple[ValidatedHybridParagraphReceipt, str] | None = None,
) -> _Lineage:
    replayed = load_hybrid_event_semantics_with_trigger(
        preview_id, ledger, archive, verified_quote_predecessor=verified_quote_predecessor
    )
    preview, hp4 = replayed.preview, replayed.trigger
    mention_payload = archive.read_hybrid_extraction_preview(hp4.mention_preview_id)
    mentions = hybrid_extraction_preview_from_bytes(mention_payload)
    if (
        mentions.id != hp4.mention_preview_id
        or canonical_hybrid_extraction_preview_bytes(mentions) != mention_payload
        or hashlib.sha256(mention_payload).hexdigest() != hp4.mention_preview_sha256
    ):
        raise ValueError("HP-7 HP-1 lineage does not match its pinned identity.")
    reference_payload = archive.read_hybrid_reference_preview(hp4.reference_preview_id)
    references = hybrid_reference_preview_from_bytes(reference_payload)
    if (
        references.id != hp4.reference_preview_id
        or canonical_hybrid_reference_preview_bytes(references) != reference_payload
        or hashlib.sha256(reference_payload).hexdigest() != hp4.reference_preview_sha256
    ):
        raise ValueError("HP-7 HP-2 lineage does not match its pinned identity.")
    bundle = (
        source_bundle
        if source_bundle is not None
        else ledger.get_document_representation_bundle(preview.representation_id)
    )
    if bundle is None:
        raise ValueError("HP-7 authoritative DocumentRepresentationBundle is missing.")
    if bundle.representation.id != preview.representation_id:
        raise ValueError("HP-7 authoritative representation identity does not match HP-6.")
    document = ledger.get_document(bundle.representation.document_id)
    if document is None:
        raise ValueError("HP-7 authoritative Document is missing.")
    source = ledger.get_source(document.source_id)
    if source is None:
        raise ValueError("HP-7 authoritative Source is missing.")
    evidence_by_id: dict[str, EvidenceTarget] = {}
    for target_id in preview.evidence_target_ids:
        target = ledger.get_evidence_target(target_id)
        if target is None:
            raise ValueError("HP-7 evidence target is missing.")
        evidence_by_id[target.id] = target
    attempts_by_id: dict[str, EvidenceValidationAttempt] = {}
    for attempt_id in preview.evidence_validation_attempt_ids:
        attempt = ledger.get_evidence_validation_attempt(attempt_id)
        if attempt is None:
            raise ValueError("HP-7 evidence validation attempt is missing.")
        attempts_by_id[attempt.id] = attempt
    if not {item.evidence_target_id for item in attempts_by_id.values()}.issuperset(evidence_by_id):
        raise ValueError("HP-7 evidence validation coverage is incomplete.")
    native_by_event = {
        proof.source_grounded_event_id: proof for proof in replayed.native_direct_sources
    }
    return _Lineage(
        preview=preview,
        triggers=hp4,
        mentions=mentions,
        references=references,
        bundle=bundle,
        source_id=source.id,
        document_id=document.id,
        evidence_by_id=evidence_by_id,
        attempts_by_id=attempts_by_id,
        quote_carrier=replayed.quote_carrier,
        native_role_candidates=replayed.native_role_candidates,
        native_direct_sources=replayed.native_direct_sources,
        native_role_sources=replayed.native_role_sources,
        specialist_proof_by_event={
            assessment.source_grounded_event_id: specialist_semantic_proof_sha256(
                assessment, preview, ledger, native_by_event[assessment.source_grounded_event_id]
            )
            for assessment in preview.direct_assessments
            if assessment.predicate_argument_trace_id is not None
            and assessment.decision.disposition is PropositionDisposition.SUPPORTED
        },
    )


def specialist_semantic_proof_sha256(
    assessment: DirectEventAssessment,
    preview: HybridEventSemanticsPreview,
    ledger: HybridProposalLedger,
    source: VerifiedNativeDirectSource,
) -> str:
    """Digest semantic evidence from the already cold-verified specialist assessment.

    Only execution wrappers are omitted. Geometry, source, the exact model input/output,
    pinned resources, reference decisions and semantic support remain significant.
    The immutable source/model/trace records remain the evidence owner.
    """
    if not isinstance(ledger, DirectSupportReplayLedger):
        raise ValueError("Specialist proof requires its verified execution ledger.")
    traces = {trace.id: trace for trace in preview.traces}
    receipt_trace = traces.get(assessment.predicate_argument_trace_id or "")
    presentation = traces.get(assessment.presentation_trace_id or "")
    if receipt_trace is None or presentation is None or len(presentation.execution_record_ids) != 2:
        raise ValueError("Specialist proof requires its role and presentation traces.")
    if (
        source.complete_proposition_id != assessment.proposition.id
        or source.source_grounded_event_id != assessment.source_grounded_event_id
        or source.receipt_trace_id != receipt_trace.id
        or source.linguistic_trace_id != assessment.linguistic_trace_id
    ):
        raise ValueError("Specialist proof requires its exact verified native Source.")
    receipt = source.receipt

    def execution(task_id: str, run_id: str) -> dict[str, JsonValue]:
        task, run = ledger.get_extraction_task(task_id), ledger.get_model_run(run_id)
        if task is None or run is None or run.extraction_task_id != task.id:
            raise ValueError("Specialist proof execution records are missing.")
        return {
            "local_input": task.context_manifest_payload.get("task_local_input_digest"),
            "rendered_input": task.context_manifest_payload.get("rendered_input_digest"),
            "formatted_input": run.input_admission.formatted_input_digest
            if run.input_admission
            else None,
            "model_identity": run.model_identity,
            "runtime_identity": run.runtime_identity,
            "tokenizer_id": run.tokenizer_id,
            "prompt_digest": run.prompt_digest,
            "schema_digest": run.schema_digest,
            "execution_spec_digest": run.execution_spec_digest,
            "generation_parameters": run.generation_parameters,
            "output_digest": run.output_digest,
        }

    selection = traces.get(assessment.literal_object_selection_trace_id or "")
    if assessment.literal_object_selection_trace_id is not None and (
        selection is None or len(selection.execution_record_ids) != 2
    ):
        raise ValueError("Specialist proof requires exact literal object selection.")
    nli = assessment.nli_observation
    if nli is None:
        raise ValueError("Specialist proof requires its independent NLI observation.")
    value: dict[str, JsonValue] = {
        "schema_version": "specialist_direct_semantic_proof_v1",
        "receipt": receipt.model_dump(
            mode="json",
            exclude={"parent_preview_id", "parent_preview_sha256", "linguistic_trace_id"},
        ),
        "bound": assessment.bound.model_dump(mode="json"),
        **(
            {"binding_policy": assessment.specialist_binding_policy}
            if assessment.specialist_binding_policy
            else {}
        ),
        "role_reference_decision_ids": list(assessment.role_reference_decision_ids),
        **(
            {"auxiliary_presentation_policy": assessment.auxiliary_presentation_policy}
            if assessment.auxiliary_presentation_policy is not None
            else {}
        ),
        "presentation": execution(*presentation.execution_record_ids),
        **(
            {"literal_object_selection": execution(*selection.execution_record_ids)}
            if selection
            else {}
        ),
        "support": execution(assessment.extraction_task_id, assessment.model_run_id),
        "nli": nli.model_dump(
            mode="json", exclude={"id", "proposition_id", "elapsed_milliseconds"}
        ),
    }
    return hashlib.sha256(_canonical_json(value).encode()).hexdigest()


def _build_source_grounded_event_change(
    *,
    lineage: _Lineage,
    source_event: SourceGroundedEventDraft,
    provenance_activity_id: str,
) -> PlannedProposedChange:
    event = build_source_grounded_event(source_event)
    evidence = {
        target_id: lineage.evidence_by_id[target_id]
        for target_id in (
            source_event.mention.head_evidence_target_id,
            source_event.mention.expression_evidence_target_id,
            source_event.mention.support_evidence_target_id,
        )
    }
    validate_source_grounded_event(event, evidence)
    support = evidence[source_event.mention.support_evidence_target_id]
    trigger = next(item for item in lineage.triggers.triggers if item.id == source_event.trigger_id)
    event_record = event.model_dump(mode="json", exclude={"created_at", "updated_at"})
    return _planned_change(
        provenance_activity_id=provenance_activity_id,
        source_id=lineage.source_id,
        document_id=lineage.document_id,
        proposed_json={
            "record_type": "Event",
            "stable_label": event.id,
            "record": cast(dict[str, JsonValue], event_record),
            "evidence": pinned_text_evidence_selector(support),
            "event_mention_evidence": {
                "head": pinned_text_evidence_selector(
                    evidence[source_event.mention.head_evidence_target_id]
                ),
                "expression": pinned_text_evidence_selector(
                    evidence[source_event.mention.expression_evidence_target_id]
                ),
                "support": pinned_text_evidence_selector(support),
            },
            "hybrid_lineage": {
                "hp1_preview_id": lineage.mentions.id,
                "hp2_preview_id": lineage.references.id,
                "hp3_preview_id": lineage.triggers.parent_preview_id,
                "hp4_preview_id": lineage.triggers.id,
                "source_grounded_event_id": source_event.id,
                "event_trigger_id": trigger.id,
                **(
                    {
                        "hp6_preview_id": lineage.preview.id,
                        "scope_prerequisite_id": source_event.scope_prerequisite.id,
                    }
                    if source_event.scope_prerequisite is not None
                    else {}
                ),
                "model_run_ids": list(trigger.model_run_ids),
                "source_trace_ids": [trigger.trace_id],
            },
        },
    )


def _direct_event_assertion_change(
    *,
    lineage: _Lineage,
    assessment: DirectEventAssessment,
    source_names: _SourceNameContext,
    selected_candidate_ids: set[str],
    typed_candidates: dict[str, _TypedTarget | None],
    entity_changes: tuple[PlannedProposedChange, ...],
    provenance_activity_id: str,
) -> PlannedProposedChange | None:
    """Admit a supported direct proposition against the same planned named identity."""
    if assessment.decision.disposition is not PropositionDisposition.SUPPORTED:
        return None
    candidate_id = assessment.subject_candidate_id
    candidate = source_names.candidates_by_id.get(candidate_id)
    bound = assessment.bound
    event = next(
        item
        for item in lineage.preview.source_grounded_events
        if item.id == assessment.source_grounded_event_id
    )
    if (
        candidate is None
        or candidate_id not in selected_candidate_ids
        or candidate.source_segment_id != event.source_segment_id
        or candidate.source_text_sha256 != assessment.source_text_sha256
        or (candidate.start, candidate.end, candidate.text)
        != (bound.subject_name.start, bound.subject_name.end, bound.subject_name.text)
    ):
        raise ValueError("Direct Event subject does not match its retained named occurrence.")
    subject = typed_candidates[candidate_id]
    if subject is None or not subject.matches_canonical_spelling:
        return None
    if not any(
        change.proposed_json.get("stable_label") == subject.record_id for change in entity_changes
    ):
        return None
    target = lineage.evidence_by_id[assessment.proposition.evidence_target_id]
    qualifiers: dict[str, JsonValue] = {"polarity": "affirmed", "modality": "actual"}
    if assessment.auxiliary_presentation_policy is not None:
        qualifiers["predicate_expression"] = bound.predicate_expression.text
    if bound.time is not None:
        qualifiers["time"] = bound.time.text
    if bound.manner is not None:
        qualifiers["manner"] = bound.manner.text
    selection_trace_id = assessment.literal_object_selection_trace_id
    role_execution = tuple(
        trace.execution_record_ids
        for trace in lineage.preview.traces
        if trace.id in assessment.specialist_judgment_trace_ids
    )
    return _source_report_assertion_change(
        lineage=lineage,
        subject_id=subject.record_id,
        relation_label=bound.predicate_label,
        object_text=bound.object.text,
        qualifiers=qualifiers,
        targets=(target,),
        provenance_activity_id=provenance_activity_id,
        hybrid_lineage={
            "hp6_preview_id": lineage.preview.id,
            "source_grounded_event_id": event.id,
            "direct_event_complete_proposition_id": assessment.proposition.id,
            "linguistic_trace_id": assessment.linguistic_trace_id,
            "source_segment_id": event.source_segment_id,
            "subject_candidate_id": candidate_id,
            "model_run_ids": [
                assessment.model_run_id,
                *(ids[1] for ids in role_execution),
            ],
            "extraction_task_ids": [
                assessment.extraction_task_id,
                *(ids[0] for ids in role_execution),
            ],
            **(
                {
                    "predicate_argument_trace_id": assessment.predicate_argument_trace_id,
                    "presentation_trace_id": assessment.presentation_trace_id,
                    **(
                        {"literal_object_selection_trace_id": selection_trace_id}
                        if assessment.literal_object_selection_trace_id
                        else {}
                    ),
                    "specialist_semantic_proof_sha256": lineage.specialist_proof_by_event[
                        assessment.source_grounded_event_id
                    ],
                    "role_reference_decision_ids": list(assessment.role_reference_decision_ids),
                    **(
                        {
                            "source_citation_reference_ids": [
                                marker.reference_id for marker in bound.citation_markers
                            ]
                        }
                        if bound.citation_markers
                        else {}
                    ),
                }
                if assessment.predicate_argument_trace_id is not None
                else {}
            ),
        },
    )


def _source_report_assertion_change(
    *,
    lineage: _Lineage,
    subject_id: str,
    relation_label: str,
    object_text: str,
    qualifiers: dict[str, JsonValue],
    targets: tuple[EvidenceTarget, ...],
    provenance_activity_id: str,
    hybrid_lineage: dict[str, JsonValue],
) -> PlannedProposedChange:
    target_ids = tuple(target.id for target in targets)
    assertion = ProposedAssertion(
        id=_id(
            "ast",
            lineage.preview.representation_id,
            subject_id,
            relation_label,
            object_text,
            _canonical_json(qualifiers),
            *target_ids,
        ),
        assertion_type=AssertionType.SOURCE_CLAIM,
        epistemic_scope=EpistemicScope.SOURCE_REPORT,
        subject_entity_id=subject_id,
        relation_label=relation_label,
        object_value=object_text,
        source_authority=SourceAuthority.UNKNOWN,
        attribution_basis=AttributionBasis.REPORTED_BY_SOURCE,
        qualifiers=qualifiers,
        source_ids=(lineage.source_id,),
        evidence_target_ids=target_ids,
    )
    return _planned_change(
        provenance_activity_id=provenance_activity_id,
        source_id=lineage.source_id,
        document_id=lineage.document_id,
        proposed_json={
            "record_type": "Assertion",
            "stable_label": assertion.id,
            "record": cast(
                dict[str, JsonValue], assertion.model_dump(mode="json", exclude_none=True)
            ),
            "evidence_links": [
                {
                    "evidence_target_id": target.id,
                    "validation_attempt_id": lineage.attempts_by_id[
                        hybrid_event_evidence_attempt_id(target.id)
                    ].id,
                    "role": "direct_support",
                    "polarity": EvidencePolarity.SUPPORTS.value,
                    "necessity": EvidenceNecessity.REQUIRED.value,
                }
                for target in targets
            ],
            "hybrid_lineage": hybrid_lineage,
        },
    )


def _authored_quote_assertion_change(
    lineage: _Lineage, provenance_activity_id: str
) -> PlannedProposedChange | None:
    attribution = lineage.preview.authored_quote_attribution
    if (
        attribution is None
        or attribution.decision.disposition is not PropositionDisposition.SUPPORTED
    ):
        return None
    carrier = lineage.quote_carrier
    packet = lineage.preview.authored_quote_context
    if carrier is None or packet is None or packet.candidate is None or not carrier.scope_closed:
        raise ValueError("Authored quote assertion lacks verified prior source subject and report.")
    candidate = packet.candidate
    # Exact source roles survive execution-only receipt changes.
    semantic_proof = hashlib.sha256(
        _canonical_json(
            {
                "source_representation": packet.representation_id,
                "quote_edge": packet.quote_edge_id,
                "reading_order_edge": packet.reading_order_edge_id,
                "subject_candidate_id": candidate.subject_candidate_id,
                "subject": cast(JsonValue, candidate.subject.model_dump(mode="json")),
                "predicate": cast(JsonValue, candidate.predicate.model_dump(mode="json")),
                "lemma": candidate.predicate_lemma,
                "carrier_target_sha256": candidate.carrier_evidence_sha256,
                "quote_target_sha256": packet.quote_evidence_sha256,
            }
        ).encode()
    ).hexdigest()
    return _source_report_assertion_change(
        lineage=lineage,
        subject_id=candidate.subject_record_id,
        relation_label=candidate.predicate_lemma.casefold(),
        object_text=carrier.quote.exact_text,
        qualifiers={
            "polarity": "affirmed",
            "modality": "actual",
            "predicate_expression": candidate.predicate.text,
            "reported_content": "authored_quote",
        },
        targets=(carrier.carrier, carrier.quote),
        provenance_activity_id=provenance_activity_id,
        hybrid_lineage={
            "hp6_preview_id": lineage.preview.id,
            "source_grounded_event_id": carrier.event.id,
            "authored_quote_complete_proposition_id": attribution.proposition.id,
            "authored_quote_context_sha256": packet.semantic_sha256,
            "authored_quote_semantic_proof_sha256": semantic_proof,
            "authored_quote_prior_plan_id": carrier.prior_plan_id,
            "authored_quote_prior_subject_proposal_id": candidate.subject_proposal_id,
            "authored_quote_prior_event_proposal_id": candidate.event_proposal_id,
            "authored_quote_prior_node_id": packet.prior_node_id,
            "linguistic_trace_id": candidate.linguistic_trace_id,
            "source_segment_id": carrier.event.source_segment_id,
            "subject_candidate_id": candidate.subject_candidate_id,
            "source_citation_reference_ids": list(carrier.citation_reference_ids),
            "model_run_ids": [attribution.model_run_id],
            "extraction_task_ids": [attribution.extraction_task_id],
        },
    )


def _authored_quote_subject_dependency(
    lineage: _Lineage,
    plan: HybridProposalPlan,
) -> AuthoredQuoteSubjectDependency | None:
    attribution = lineage.preview.authored_quote_attribution
    if (
        attribution is None
        or attribution.decision.disposition is not PropositionDisposition.SUPPORTED
    ):
        return None
    packet = lineage.preview.authored_quote_context
    assert packet is not None and packet.candidate is not None
    candidate = packet.candidate
    matches = tuple(
        change
        for change in plan.proposed_changes
        if (
            isinstance(hybrid := change.proposed_json.get("hybrid_lineage"), dict)
            and hybrid.get("authored_quote_complete_proposition_id") == attribution.proposition.id
        )
    )
    if len(matches) != 1:
        raise ValueError("Authored quote prior subject proof requires its exact Assertion.")
    assertion = ProposedAssertion.model_validate_json(
        _canonical_json(matches[0].proposed_json["record"])
    )
    if assertion.subject_entity_id != candidate.subject_record_id:
        raise ValueError(
            "Authored quote subject differs from its independently verified prior occurrence."
        )
    return AuthoredQuoteSubjectDependency(
        assertion.id,
        candidate.subject_record_id,
        "Actor" if candidate.subject_record_id.startswith("act_") else "Organization",
        attribution.proposition.id,
        packet.prior_receipt_id,
    )


def _build_source_named_entity_changes(
    *,
    lineage: _Lineage,
    source_segment_id: str,
    provenance_activity_id: str,
    source_names: _SourceNameContext,
    selected_candidate_ids: set[str],
    typed_candidates: dict[str, _TypedTarget | None],
) -> tuple[PlannedProposedChange, ...]:
    typed_by_id: dict[str, _TypedTarget] = {}
    for candidate in lineage.mentions.candidates:
        if (
            candidate.source_segment_id != source_segment_id
            or candidate.id not in selected_candidate_ids
        ):
            continue
        typed = typed_candidates[candidate.id]
        if typed is not None:
            typed_by_id[typed.record_id] = typed
    changes: list[PlannedProposedChange] = []
    for typed in sorted(typed_by_id.values(), key=lambda item: item.record_id):
        candidate_id = _canonical_candidate_id(
            lineage, typed.record_id, typed_candidates=typed_candidates
        )
        changes.append(
            _planned_change(
                provenance_activity_id=provenance_activity_id,
                source_id=lineage.source_id,
                document_id=lineage.document_id,
                proposed_json={
                    "record_type": typed.record_type,
                    "stable_label": typed.record_id,
                    "record": typed.record_json,
                    "evidence": _candidate_evidence_json(
                        lineage, candidate_id, source_names=source_names
                    ),
                    "hybrid_lineage": _typed_candidate_lineage_json(
                        lineage,
                        candidate_id,
                    ),
                },
            )
        )
    return tuple(changes)


def _typed_candidate(
    lineage: _Lineage,
    candidate_id: str,
    source_names: _SourceNameContext,
) -> _TypedTarget | None:
    candidate = source_names.candidates_by_id.get(candidate_id)
    if candidate is None:
        raise ValueError("HP-7 semantic target references an unknown MentionCandidate.")
    interpreted = source_names.mentions_by_candidate_id.get(candidate.id)
    if interpreted is None:
        return None
    if interpreted.referentiality is not Referentiality.SPECIFIC_ENTITY:
        return None
    segment = source_names.source_segments_by_id.get(candidate.source_segment_id)
    if segment is None:
        raise ValueError("HP-7 candidate support SourceSegment is missing.")
    source_text = segment.exact_text
    if hashlib.sha256(source_text.encode()).hexdigest() != candidate.source_text_sha256:
        raise ValueError("HP-7 candidate support SourceSegment digest changed.")
    source_name = evaluate_source_name_admission(
        source_text=source_text,
        candidate=interpreted,
        mentions=source_names.mentions_by_segment_id[candidate.source_segment_id],
    )
    if not source_name.admitted:
        return None
    name, identity = _resolved_name(lineage.references, candidate)
    matches_canonical_spelling = candidate.text == name
    if interpreted.contextual_kind is ContextualKind.PERSON:
        record_id = _id("act", lineage.preview.representation_id, identity)
        record = Actor(id=record_id, name=name).model_dump(
            mode="json", exclude={"created_at", "updated_at"}
        )
        return _TypedTarget(
            "Actor", record_id, cast(dict[str, JsonValue], record), matches_canonical_spelling
        )
    is_organization = interpreted.contextual_kind in {
        ContextualKind.ORGANIZATION,
        ContextualKind.GOVERNMENT,
    } or (
        interpreted.contextual_kind is ContextualKind.GEOPOLITICAL_ENTITY
        and interpreted.discourse_role in {DiscourseRole.ACTOR, DiscourseRole.PARTICIPANT}
    )
    if not is_organization:
        return None
    record_id = _id("org", lineage.preview.representation_id, identity)
    organization_type = interpreted.contextual_kind.value
    record = Organization(
        id=record_id,
        name=name,
        organization_type=organization_type,
    ).model_dump(mode="json", exclude={"created_at", "updated_at"})
    return _TypedTarget(
        "Organization", record_id, cast(dict[str, JsonValue], record), matches_canonical_spelling
    )


def _canonical_candidate_id(
    lineage: _Lineage,
    record_id: str,
    *,
    typed_candidates: dict[str, _TypedTarget | None],
) -> str:
    matches: list[tuple[bool, int, str]] = []
    for ordinal, candidate in enumerate(lineage.mentions.candidates):
        typed = typed_candidates[candidate.id]
        if typed is None or typed.record_id != record_id:
            continue
        matches.append((not typed.matches_canonical_spelling, ordinal, candidate.id))
    if not matches:
        raise ValueError("HP-7 typed record has no source MentionCandidate.")
    return min(matches)[2]


def _candidate_evidence_json(
    lineage: _Lineage,
    candidate_id: str,
    *,
    source_names: _SourceNameContext,
) -> dict[str, JsonValue]:
    candidate = source_names.candidates_by_id.get(candidate_id)
    if candidate is None:
        raise ValueError("HP-7 candidate evidence references an unknown MentionCandidate.")
    node = source_names.paragraph
    view = source_names.text_view
    support = source_names.support_by_segment_id.get(candidate.source_segment_id)
    if support is None:
        raise ValueError("HP-7 candidate support SourceSegment is missing.")
    if (
        support.source_id != lineage.source_id
        or support.document_id != lineage.document_id
        or support.representation_id != lineage.preview.representation_id
        or support.text_view_id != view.id
        or support.node_ids != (node.id,)
    ):
        raise ValueError("HP-7 candidate support SourceSegment scope changed.")
    if support.exact_text[candidate.start : candidate.end] != candidate.text:
        raise ValueError("HP-7 candidate evidence does not match its SourceSegment.")
    start = support.start_char + candidate.start
    end = support.start_char + candidate.end
    if view.text[start:end] != candidate.text:
        raise ValueError("HP-7 candidate evidence does not replay exact source characters.")
    return {
        "source_id": lineage.source_id,
        "document_id": lineage.document_id,
        "selector_type": "pinned_text",
        "exact_text": candidate.text,
        "prefix_text": view.text[max(0, start - 32) : start],
        "suffix_text": view.text[end : min(len(view.text), end + 32)],
        "location": {
            "representation_id": lineage.preview.representation_id,
            "text_view_id": view.id,
            "start_char": start,
            "end_char": end,
            "node_ids": [node.id],
        },
    }


def _source_name_context(lineage: _Lineage) -> _SourceNameContext:
    node = next(
        (item for item in lineage.bundle.nodes if item.id == lineage.preview.paragraph_node_id),
        None,
    )
    if node is None or node.node_type != "paragraph":
        raise ValueError("HP-7 candidate evidence paragraph is missing or invalid.")
    view = next(
        (item for item in lineage.bundle.text_views if item.id == node.text_view_id),
        None,
    )
    if view is None:
        raise ValueError("HP-7 candidate evidence TextView is missing.")
    paragraph_text = view.text[node.start_char : node.end_char]
    source_segments_by_id = {
        hybrid_source_segment_id(lineage.preview.representation_id, node.id, item): item
        for item in paragraph_source_segments(paragraph_text, PARAGRAPH_SEGMENT_V2)
    }
    candidates_by_id = {item.id: item for item in lineage.mentions.candidates}
    mentions_by_candidate_id: dict[str, InterpretedSourceMention] = {}
    mentions_by_segment_id: dict[str, list[InterpretedSourceMention]] = {}
    for interpreted in interpreted_source_mentions(
        lineage.mentions.candidates, lineage.mentions.interpretations
    ):
        mentions_by_candidate_id[interpreted.candidate_id] = interpreted
        mentions_by_segment_id.setdefault(interpreted.source_segment_id, []).append(interpreted)
    support_by_segment_id: dict[str, EvidenceTarget] = {}
    for source_event in lineage.preview.source_grounded_events:
        support = lineage.evidence_by_id[source_event.mention.support_evidence_target_id]
        if (
            hashlib.sha256(support.exact_text.encode()).hexdigest()
            != source_event.source_text_sha256
        ):
            raise ValueError("HP-7 source Event support digest changed.")
        existing = support_by_segment_id.setdefault(source_event.source_segment_id, support)
        if existing != support:
            raise ValueError("HP-7 source segment has conflicting support evidence.")
    return _SourceNameContext(
        paragraph=node,
        text_view=view,
        candidates_by_id=candidates_by_id,
        source_segments_by_id=source_segments_by_id,
        support_by_segment_id=support_by_segment_id,
        mentions_by_candidate_id=mentions_by_candidate_id,
        mentions_by_segment_id={
            segment_id: tuple(mentions) for segment_id, mentions in mentions_by_segment_id.items()
        },
    )


def _resolved_name(
    references: HybridReferencePreview,
    candidate: MentionCandidate,
) -> tuple[str, str]:
    decisions = [
        item for item in references.reference_decisions if item.candidate_id == candidate.id
    ]
    if len(decisions) == 1 and decisions[0].status is ReferenceStatus.RESOLVED:
        antecedent_ids = set(decisions[0].antecedent_span_ids)
        antecedents = [
            declaration.expanded_span
            for declaration in references.alias_declarations
            if declaration.expanded_span.id in antecedent_ids
        ]
        antecedents.extend(
            span for span in references.semantic_antecedent_spans if span.id in antecedent_ids
        )
        if len(antecedents) == 1:
            return antecedents[0].text, antecedents[0].id
    return candidate.text, candidate.id


def _typed_candidate_lineage_json(
    lineage: _Lineage,
    candidate_id: str,
) -> dict[str, JsonValue]:
    interpretations = [
        item for item in lineage.mentions.interpretations if item.candidate_id == candidate_id
    ]
    reference_decisions = [
        item for item in lineage.references.reference_decisions if item.candidate_id == candidate_id
    ]
    return cast(
        dict[str, JsonValue],
        {
            "hp1_preview_id": lineage.mentions.id,
            "hp2_preview_id": lineage.references.id,
            "hp3_preview_id": lineage.triggers.parent_preview_id,
            "hp4_preview_id": lineage.triggers.id,
            "mention_candidate_id": candidate_id,
            "mention_interpretation_ids": sorted(item.id for item in interpretations),
            "reference_decision_ids": sorted(item.id for item in reference_decisions),
            "model_run_ids": sorted(item.model_run_id for item in interpretations),
            "source_trace_ids": sorted(
                {
                    *(item.trace_id for item in interpretations),
                    *(item.trace_id for item in reference_decisions),
                }
            ),
        },
    )


def _planned_change(
    *,
    provenance_activity_id: str,
    source_id: str,
    document_id: str,
    proposed_json: dict[str, JsonValue],
) -> PlannedProposedChange:
    return PlannedProposedChange(
        id=_id("pcg", provenance_activity_id, _canonical_json(proposed_json)),
        proposed_json=proposed_json,
        source_id=source_id,
        document_id=document_id,
        provenance_activity_id=provenance_activity_id,
    )


def pinned_text_evidence_selector(target: EvidenceTarget) -> dict[str, JsonValue]:
    return {
        "source_id": target.source_id,
        "document_id": target.document_id,
        "selector_type": "pinned_text",
        "exact_text": target.exact_text,
        "prefix_text": target.prefix_text,
        "suffix_text": target.suffix_text,
        "location": {
            "representation_id": target.representation_id,
            "text_view_id": target.text_view_id,
            "start_char": target.start_char,
            "end_char": target.end_char,
            "node_ids": list(target.node_ids),
        },
    }


def _decision_id(
    *,
    source_event: SourceGroundedEventDraft,
    advisory_gap_ids: tuple[str, ...],
    model_run_ids: tuple[str, ...],
    source_trace_ids: tuple[str, ...],
    proposal_ids: tuple[str, ...],
) -> str:
    return _id(
        "pad",
        source_event.id,
        "proposed",
        *advisory_gap_ids,
        *model_run_ids,
        *source_trace_ids,
        *proposal_ids,
    )


def _validate_existing_publication(
    *,
    ledger: HybridProposalLedger,
    proposed_changes: tuple[PlannedProposedChange, ...],
    provenance_activity_id: str,
    activity_type: str,
    input_ids: tuple[str, ...],
    activity: ProvenanceActivity,
    changes: tuple[ProposedChange, ...],
    error_label: str,
) -> None:
    if (
        activity.id != provenance_activity_id
        or activity.activity_type != activity_type
        or activity.agent != HYBRID_PROPOSAL_AGENT
        or activity.input_ids != input_ids
        or activity.output_ids != tuple(item.id for item in proposed_changes)
    ):
        raise ValueError(f"{error_label} existing provenance activity conflicts with its Plan.")
    actual = {item.id: item for item in changes}
    for planned in proposed_changes:
        existing = actual[planned.id]
        if (
            (
                existing.proposed_json != planned.proposed_json
                and not matches_reviewed_event(existing, planned.proposed_json, ledger)
            )
            or existing.source_id != planned.source_id
            or existing.document_id != planned.document_id
            or existing.provenance_activity_id != planned.provenance_activity_id
        ):
            raise ValueError(f"{error_label} existing ProposedChange conflicts with its Plan.")


def _plan_id(payload: dict[str, JsonValue]) -> str:
    return _id("hpp", _canonical_json(payload))


def _id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256("\x1f".join(parts).encode()).hexdigest()
    return f"{prefix}_{digest[:24]}"


def _ordered_distinct(label: str, values: tuple[str, ...]) -> None:
    if values != tuple(sorted(set(values))):
        raise ValueError(f"HP-7 {label} must be ordered and distinct.")


def _distinct(label: str, values: tuple[str, ...]) -> None:
    if len(set(values)) != len(values):
        raise ValueError(f"HP-7 {label} must be distinct.")


def _canonical_json(value: JsonValue) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
