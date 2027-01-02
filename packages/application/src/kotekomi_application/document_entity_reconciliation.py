"""HP-9 document-local reconciliation of mention-derived entity proposals."""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Literal, Protocol, Self, cast

from kotekomi_domain import (
    Actor,
    Assertion,
    DocumentRepresentationBundle,
    Event,
    EventMention,
    EvidenceTarget,
    EvidenceValidationAttemptStatus,
    Organization,
    ProposedAssertion,
    ProposedChange,
    ProvenanceActivity,
    ReviewStatus,
    canonical_evidence_target_digest,
)
from kotekomi_domain.models import (
    AssertionStatus,
    AssertionType,
    AttributionBasis,
    EpistemicScope,
    JsonValue,
)
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.document_proposal_replay import (
    DocumentReplayLedger,
    plan_document_replay_supersessions,
)
from kotekomi_application.event_participants import matches_reviewed_event
from kotekomi_application.extraction_stage_trace import (
    ExtractionStageStatus,
    ExtractionStageTrace,
    build_extraction_stage_trace,
    validate_extraction_stage_trace_chain,
)
from kotekomi_application.hybrid_proposed_changes import (
    HYBRID_PROPOSAL_ACTIVITY_TYPE,
    HYBRID_PROPOSAL_AGENT,
    HybridProposalLedger,
    HybridProposalPlan,
    PlannedProposedChange,
    build_hybrid_proposal_plan,
    canonical_hybrid_proposal_plan_bytes,
    load_hybrid_proposal_plan,
    submit_planned_proposal_batch,
    validate_planned_proposed_changes,
)
from kotekomi_application.hybrid_standing_facts import (
    HybridStandingFactArchive,
    HybridStandingFactLedger,
    StandingFactDisposition,
    StandingFactPlan,
    StandingFactPublicationArchive,
    canonical_standing_fact_plan_bytes,
    is_source_derived_standing_fact_lineage,
    load_standing_fact_plan,
)
from kotekomi_application.ports import ArchivePutOutcome
from kotekomi_application.proposed_change_review import APPROVED_ACTIVITY_TYPE

DOCUMENT_ENTITY_RECONCILIATION_POLICY_ID = "document_entity_reconciliation_v2"
GRAPH_IDENTITY_RECONCILIATION_POLICY_ID = "committed_graph_identity_reconciliation_v1"
DOCUMENT_PROPOSAL_PLAN_POLICY_ID = "reconciled_document_proposal_plan_v2"
DOCUMENT_PROPOSAL_ACTIVITY_TYPE = "reconciled_document_proposal_batch_submitted"
_SHA256 = r"^[a-f0-9]{64}$"

type ReconciledRecordType = Literal["Actor", "Organization"]
type ParagraphProposalPlan = HybridProposalPlan | StandingFactPlan


class IdentityDecisionStatus(StrEnum):
    CLUSTERED = "clustered"
    SINGLETON = "singleton"


class IdentityMatchMethod(StrEnum):
    EXACT_NORMALIZED_NAME = "exact_normalized_name"
    UNIQUE_DOCUMENT_SUFFIX_ALIAS = "unique_document_suffix_alias"
    SINGLETON = "singleton"
    COMMITTED_GRAPH_IDENTITY = "committed_graph_identity"


class ProposalEvidenceLocation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    representation_id: Annotated[str, Field(min_length=1)]
    text_view_id: Annotated[str, Field(min_length=1)]
    start_char: Annotated[int, Field(ge=0)]
    end_char: Annotated[int, Field(gt=0)]
    node_ids: tuple[Annotated[str, Field(min_length=1)], ...]

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.end_char <= self.start_char or not self.node_ids:
            raise ValueError("Proposal evidence requires a non-empty structural range.")
        _distinct("evidence node IDs", self.node_ids)
        return self


class ProposalEvidenceSelector(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    selector_type: Literal["pinned_text"] = "pinned_text"
    source_id: Annotated[str, Field(min_length=1)]
    document_id: Annotated[str, Field(min_length=1)]
    exact_text: Annotated[str, Field(min_length=1)]
    prefix_text: str
    suffix_text: str
    location: ProposalEvidenceLocation


class ParentProposalPlanReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    plan_id: Annotated[str, Field(pattern=r"^(hpp|sfp)_[a-f0-9]{24}$")]
    sha256: Annotated[str, Field(pattern=_SHA256)]
    paragraph_node_id: Annotated[str, Field(min_length=1)]


class EntityMentionEvidence(BaseModel):
    """One mention-derived proposal and all evidence HP-9 received for it."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    proposed_change_id: Annotated[str, Field(pattern=r"^pcg_[a-f0-9]{24}$")]
    original_record_id: Annotated[str, Field(pattern=r"^(act|org)_[a-f0-9]{24}$")]
    record_type: ReconciledRecordType
    observed_name: Annotated[str, Field(min_length=1)]
    name_key: Annotated[str, Field(min_length=1)]
    evidence: ProposalEvidenceSelector
    hybrid_lineage: dict[str, JsonValue]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if self.name_key != normalize_entity_name(self.observed_name):
            raise ValueError("Entity mention name key does not match its observed name.")
        expected_prefix = "act_" if self.record_type == "Actor" else "org_"
        if not self.original_record_id.startswith(expected_prefix):
            raise ValueError("Entity mention record type does not match its record identity.")
        return self


class GraphIdentityMember(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    mention_id: str
    proposed_change_id: str
    occurrence_sha256: Annotated[str, Field(pattern=_SHA256)]


class GraphIdentityComponent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    canonical_proposed_change_id: str
    members: tuple[GraphIdentityMember, ...]
    redirect_sha256s: tuple[Annotated[str, Field(pattern=_SHA256)], ...]


class GraphIdentityReconciliationProof(BaseModel):
    """Exact committed prefix and source-owned identity hypotheses, not accepted graph writes."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    policy_id: Literal["committed_graph_identity_reconciliation_v1"] = (
        GRAPH_IDENTITY_RECONCILIATION_POLICY_ID
    )
    ingestion_run_id: str
    accepted_base_sha256: Annotated[str, Field(pattern=_SHA256)]
    delta_sha256s: tuple[Annotated[str, Field(pattern=_SHA256)], ...]
    components: tuple[GraphIdentityComponent, ...]
    protected_proposed_change_ids: tuple[str, ...]


@dataclass(frozen=True)
class VerifiedGraphIdentityAuthority:
    proof: GraphIdentityReconciliationProof
    accepted_record_ids: frozenset[str]


class IdentityMatchJustification(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=r"^imj_[a-f0-9]{24}$")]
    policy_id: Literal[
        "document_entity_reconciliation_v2", "committed_graph_identity_reconciliation_v1"
    ] = DOCUMENT_ENTITY_RECONCILIATION_POLICY_ID
    method: IdentityMatchMethod
    name_key: Annotated[str, Field(min_length=1)]
    proposed_change_ids: tuple[Annotated[str, Field(pattern=r"^pcg_[a-f0-9]{24}$")], ...]
    evidence: tuple[EntityMentionEvidence, ...]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if not self.evidence:
            raise ValueError("Identity justification requires source evidence.")
        _ordered_distinct("justification ProposedChange IDs", self.proposed_change_ids)
        if self.proposed_change_ids != tuple(item.proposed_change_id for item in self.evidence):
            raise ValueError("Identity justification inputs do not match its evidence.")
        member_name_keys = {item.name_key for item in self.evidence}
        if self.method is IdentityMatchMethod.COMMITTED_GRAPH_IDENTITY:
            if self.name_key not in member_name_keys or len(self.evidence) < 2:
                raise ValueError(
                    "Graph identity justification lacks its exact observed canonical member."
                )
        elif self.method is IdentityMatchMethod.UNIQUE_DOCUMENT_SUFFIX_ALIAS:
            if self.name_key not in member_name_keys or len(member_name_keys) < 2:
                raise ValueError("Suffix-alias justification requires a canonical observed name.")
            if any(
                not terminal_entity_name_match(item, self.name_key) for item in member_name_keys
            ):
                raise ValueError("Suffix-alias evidence does not match the canonical name key.")
        elif member_name_keys != {self.name_key}:
            raise ValueError("Identity justification evidence has conflicting name keys.")
        if len({item.record_type for item in self.evidence}) != 1:
            raise ValueError("Identity justification evidence mixes record types.")
        graph_method = self.method is IdentityMatchMethod.COMMITTED_GRAPH_IDENTITY
        if graph_method != (self.policy_id == GRAPH_IDENTITY_RECONCILIATION_POLICY_ID):
            raise ValueError("Identity justification method differs from its pinned policy.")
        if not graph_method and self.method is not _match_method(self.evidence, self.name_key):
            raise ValueError("Identity justification method does not match its evidence.")
        expected = _id(
            "imj",
            self.policy_id,
            self.method.value,
            self.name_key,
            *self.proposed_change_ids,
        )
        if self.id != expected:
            raise ValueError("Identity match justification ID does not match its contents.")
        return self


class EntityIdentityCluster(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=r"^eic_[a-f0-9]{24}$")]
    representation_id: Annotated[str, Field(min_length=1)]
    policy_id: Literal["document_entity_reconciliation_v2"] = (
        DOCUMENT_ENTITY_RECONCILIATION_POLICY_ID
    )
    record_type: ReconciledRecordType
    record_id: Annotated[str, Field(pattern=r"^(act|org)_[a-f0-9]{24}$")]
    name_key: Annotated[str, Field(min_length=1)]
    preferred_name: Annotated[str, Field(min_length=1)]
    observed_names: tuple[Annotated[str, Field(min_length=1)], ...]
    observed_organization_types: tuple[Annotated[str, Field(min_length=1)], ...] = ()
    member_proposed_change_ids: tuple[Annotated[str, Field(pattern=r"^pcg_[a-f0-9]{24}$")], ...]
    member_record_ids: tuple[Annotated[str, Field(pattern=r"^(act|org)_[a-f0-9]{24}$")], ...]
    justification_id: Annotated[str, Field(pattern=r"^imj_[a-f0-9]{24}$")]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        for label, values in (
            ("observed names", self.observed_names),
            ("observed Organization types", self.observed_organization_types),
            ("member ProposedChange IDs", self.member_proposed_change_ids),
            ("member record IDs", self.member_record_ids),
        ):
            _ordered_distinct(label, values)
        if self.preferred_name not in self.observed_names:
            raise ValueError("Entity cluster preferred name must be observed in source evidence.")
        if not self.member_proposed_change_ids or not self.member_record_ids:
            raise ValueError("Entity cluster requires at least one member.")
        if self.record_type == "Actor" and self.observed_organization_types:
            raise ValueError("Actor clusters cannot contain Organization type observations.")
        prefix = "act" if self.record_type == "Actor" else "org"
        expected_record_id = _id(
            prefix,
            self.representation_id,
            self.record_type,
            self.policy_id,
            self.name_key,
        )
        if self.record_id != expected_record_id:
            raise ValueError("Entity cluster record ID does not match its deterministic key.")
        expected_id = _id(
            "eic",
            self.representation_id,
            self.record_type,
            self.policy_id,
            self.name_key,
        )
        if self.id != expected_id:
            raise ValueError("Entity identity cluster ID does not match its deterministic key.")
        return self


class EntityIdentityDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=r"^eid_[a-f0-9]{24}$")]
    proposed_change_id: Annotated[str, Field(pattern=r"^pcg_[a-f0-9]{24}$")]
    original_record_id: Annotated[str, Field(pattern=r"^(act|org)_[a-f0-9]{24}$")]
    cluster_id: Annotated[str, Field(pattern=r"^eic_[a-f0-9]{24}$")]
    reconciled_record_id: Annotated[str, Field(pattern=r"^(act|org)_[a-f0-9]{24}$")]
    justification_id: Annotated[str, Field(pattern=r"^imj_[a-f0-9]{24}$")]
    status: IdentityDecisionStatus

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        expected = _id(
            "eid",
            self.proposed_change_id,
            self.original_record_id,
            self.cluster_id,
            self.reconciled_record_id,
            self.justification_id,
            self.status.value,
        )
        if self.id != expected:
            raise ValueError("Entity identity decision ID does not match its contents.")
        return self


class DocumentEntityReconciliationPreview(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[
        "document_entity_reconciliation_preview_v2", "document_entity_reconciliation_preview_v3"
    ] = "document_entity_reconciliation_preview_v2"
    id: Annotated[str, Field(pattern=r"^erp_[a-f0-9]{24}$")]
    representation_id: Annotated[str, Field(min_length=1)]
    policy_id: Literal["document_entity_reconciliation_v2"] = (
        DOCUMENT_ENTITY_RECONCILIATION_POLICY_ID
    )
    parent_plans: tuple[ParentProposalPlanReference, ...]
    clusters: tuple[EntityIdentityCluster, ...]
    decisions: tuple[EntityIdentityDecision, ...]
    justifications: tuple[IdentityMatchJustification, ...]
    traces: tuple[ExtractionStageTrace, ...]
    diagnostics: tuple[Annotated[str, Field(min_length=1)], ...] = ()
    graph_identity_proof: GraphIdentityReconciliationProof | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if (self.schema_version == "document_entity_reconciliation_preview_v3") != (
            self.graph_identity_proof is not None
        ):
            raise ValueError("HP9 graph identity proof requires its exact Preview version.")
        if self.graph_identity_proof is None and any(
            j.method is IdentityMatchMethod.COMMITTED_GRAPH_IDENTITY for j in self.justifications
        ):
            raise ValueError("HP9 graph identity justification requires retained graph proof.")
        _ordered_distinct("parent Plan IDs", tuple(item.plan_id for item in self.parent_plans))
        _ordered_distinct("cluster IDs", tuple(item.id for item in self.clusters))
        _ordered_distinct("decision IDs", tuple(item.id for item in self.decisions))
        _ordered_distinct("justification IDs", tuple(item.id for item in self.justifications))
        _ordered_distinct("trace IDs", tuple(item.id for item in self.traces))
        _ordered_distinct("diagnostics", self.diagnostics)
        cluster_ids = {item.id for item in self.clusters}
        justification_ids = {item.id for item in self.justifications}
        _ordered_distinct(
            "decision ProposedChange IDs",
            tuple(sorted(item.proposed_change_id for item in self.decisions)),
        )
        if any(item.cluster_id not in cluster_ids for item in self.decisions):
            raise ValueError("Entity decision references a missing cluster.")
        if any(item.justification_id not in justification_ids for item in self.decisions):
            raise ValueError("Entity decision references a missing justification.")
        if len(self.decisions) != len(self.traces):
            raise ValueError("Every Entity Identity Decision requires one stage trace.")
        trace_by_decision_id: dict[str, tuple[EntityIdentityDecision, ExtractionStageTrace]] = {}
        for trace in self.traces:
            raw_decision = trace.output.get("decision")
            if not isinstance(raw_decision, dict):
                raise ValueError("HP-9 stage trace is missing its identity decision.")
            traced_decision = EntityIdentityDecision.model_validate_json(
                _canonical_json(raw_decision)
            )
            trace_by_decision_id[traced_decision.id] = (traced_decision, trace)
        if trace_by_decision_id.keys() != {item.id for item in self.decisions}:
            raise ValueError("HP-9 stage traces do not cover every identity decision.")
        clustered_proposal_ids = {
            item for cluster in self.clusters for item in cluster.member_proposed_change_ids
        }
        if clustered_proposal_ids != {item.proposed_change_id for item in self.decisions}:
            raise ValueError("HP-9 clusters and identity decisions cover different inputs.")
        decisions_by_cluster: dict[str, list[EntityIdentityDecision]] = defaultdict(list)
        for decision in self.decisions:
            decisions_by_cluster[decision.cluster_id].append(decision)
        justification_by_id = {item.id: item for item in self.justifications}
        for cluster in self.clusters:
            justification = justification_by_id.get(cluster.justification_id)
            if justification is None:
                raise ValueError("Entity cluster references a missing justification.")
            decisions = tuple(
                sorted(
                    decisions_by_cluster.get(cluster.id, ()),
                    key=lambda item: item.proposed_change_id,
                )
            )
            evidence = justification.evidence
            if (
                justification.name_key != cluster.name_key
                or justification.proposed_change_ids != cluster.member_proposed_change_ids
                or tuple(sorted({item.observed_name for item in evidence}))
                != cluster.observed_names
                or tuple(sorted({item.original_record_id for item in evidence}))
                != cluster.member_record_ids
                or any(item.record_type != cluster.record_type for item in evidence)
            ):
                raise ValueError("Entity cluster does not match its justification evidence.")
            if (
                tuple(item.proposed_change_id for item in decisions)
                != cluster.member_proposed_change_ids
            ):
                raise ValueError("Entity cluster does not have one decision per member.")
            for decision in decisions:
                if (
                    decision.original_record_id
                    != next(
                        item.original_record_id
                        for item in evidence
                        if item.proposed_change_id == decision.proposed_change_id
                    )
                    or decision.reconciled_record_id != cluster.record_id
                    or decision.justification_id != justification.id
                ):
                    raise ValueError("Entity identity decision conflicts with its cluster.")
                traced_decision, trace = trace_by_decision_id[decision.id]
                raw_justification = trace.output.get("justification")
                if (
                    traced_decision != decision
                    or not isinstance(raw_justification, dict)
                    or IdentityMatchJustification.model_validate_json(
                        _canonical_json(raw_justification)
                    )
                    != justification
                ):
                    raise ValueError("HP-9 stage trace does not replay its decision evidence.")
        for trace in self.traces:
            validate_extraction_stage_trace_chain((trace,))
        expected = _content_id("erp", _document_record_payload(self, omit_id=True))
        if self.id != expected:
            raise ValueError("Document reconciliation Preview ID does not match its contents.")
        return self


class ReconciledDocumentProposalPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["reconciled_document_proposal_plan_v2"] = (
        "reconciled_document_proposal_plan_v2"
    )
    id: Annotated[str, Field(pattern=r"^rdp_[a-f0-9]{24}$")]
    representation_id: Annotated[str, Field(min_length=1)]
    policy_id: Literal["reconciled_document_proposal_plan_v2"] = DOCUMENT_PROPOSAL_PLAN_POLICY_ID
    parent_preview_id: Annotated[str, Field(pattern=r"^erp_[a-f0-9]{24}$")]
    parent_preview_sha256: Annotated[str, Field(pattern=_SHA256)]
    parent_plans: tuple[ParentProposalPlanReference, ...]
    provenance_activity_id: Annotated[str, Field(pattern=r"^prv_[a-f0-9]{24}$")]
    proposed_changes: tuple[PlannedProposedChange, ...]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        _ordered_distinct("parent Plan IDs", tuple(item.plan_id for item in self.parent_plans))
        _ordered_distinct(
            "planned ProposedChange IDs", tuple(item.id for item in self.proposed_changes)
        )
        if any(
            item.provenance_activity_id != self.provenance_activity_id
            for item in self.proposed_changes
        ):
            raise ValueError("Document Plan changes must share one provenance activity.")
        expected = _content_id("rdp", _document_record_payload(self, omit_id=True))
        if self.id != expected:
            raise ValueError("Reconciled Document Proposal Plan ID does not match its contents.")
        return self


@dataclass(frozen=True)
class _ReplayedDocumentPlan:
    preview: DocumentEntityReconciliationPreview
    parents: tuple[ParagraphProposalPlan, ...]
    plan: ReconciledDocumentProposalPlan


class QualifiedEventSubjectLinkStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    HELD = "held"


class QualifiedEventSubjectLink(BaseModel):
    """A read projection of one existing qualified source-report subject, never a new fact."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    event_id: str
    event_mention: EventMention
    source_grounded_event_id: str
    complete_proposition_id: str
    assertion: ProposedAssertion
    subject_occurrence: EntityMentionEvidence
    subject_identity: EntityIdentityDecision
    support: EvidenceTarget
    support_validation_attempt_id: str
    role_reference_decision_ids: tuple[str, ...]
    source_citation_reference_ids: tuple[str, ...]
    event_proposal_id: str
    assertion_proposal_id: str
    subject_proposal_id: str
    event_review_status: ReviewStatus
    assertion_review_status: ReviewStatus
    subject_review_status: ReviewStatus
    status: QualifiedEventSubjectLinkStatus
    held_reason: str | None = None


class QualifiedEventSubjectLedger(HybridStandingFactLedger, Protocol):
    def get_assertion(self, record_id: str) -> Assertion | None: ...


class DocumentEntityReconciliationArchive(HybridStandingFactArchive, Protocol):
    def put_document_entity_reconciliation_preview(
        self,
        preview: DocumentEntityReconciliationPreview,
        payload: bytes,
        expected_sha256: str,
    ) -> ArchivePutOutcome: ...

    def read_document_entity_reconciliation_preview(self, preview_id: str) -> bytes: ...

    def put_reconciled_document_proposal_plan(
        self,
        plan: ReconciledDocumentProposalPlan,
        payload: bytes,
        expected_sha256: str,
    ) -> ArchivePutOutcome: ...

    def read_reconciled_document_proposal_plan(self, plan_id: str) -> bytes: ...


def normalize_entity_name(value: str) -> str:
    """Return the deliberately conservative HP-9 exact-name key."""
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def _graph_identity_name_keys(
    occurrences: tuple[EntityMentionEvidence, ...],
    keys: dict[str, str],
    authority: VerifiedGraphIdentityAuthority,
    representation_id: str,
) -> tuple[dict[str, str], frozenset[str]]:
    resolved = dict(keys)
    by_id = {o.proposed_change_id: o for o in occurrences}
    protected = set(authority.proof.protected_proposed_change_ids)
    for pid in protected:
        occurrence = by_id.get(pid)
        if occurrence is None or occurrence.record_type != "Actor":
            raise ValueError("HP9 protected identity does not match its exact parent occurrence.")
        resolved[pid] = occurrence.name_key
    graph_keys: set[str] = set()
    for component in authority.proof.components:
        ids = {m.proposed_change_id for m in component.members}
        if component.canonical_proposed_change_id not in ids or len(ids) != len(component.members):
            raise ValueError("HP9 committed identity component has invalid membership.")
        for member in component.members:
            occurrence = by_id.get(member.proposed_change_id)
            if (
                occurrence is None
                or occurrence.record_type != "Actor"
                or hashlib.sha256(
                    _canonical_json(occurrence.model_dump(mode="json")).encode()
                ).hexdigest()
                != member.occurrence_sha256
            ):
                raise ValueError(
                    "HP9 committed identity component differs from exact parent occurrence."
                )
        key = by_id[component.canonical_proposed_change_id].name_key
        old_keys = {resolved[pid] for pid in ids}
        # Never silently pull an unrelated legacy cluster member into the reviewed component.
        affected = {
            o.proposed_change_id
            for o in occurrences
            if o.record_type == "Actor" and resolved[o.proposed_change_id] in old_keys | {key}
        }
        if (
            protected & ids
            or affected != ids
            or any(
                _id("act", representation_id, "Actor", DOCUMENT_ENTITY_RECONCILIATION_POLICY_ID, k)
                in authority.accepted_record_ids
                for k in old_keys | {key}
            )
        ):
            continue
        if any(resolved[pid] != key for pid in ids):
            resolved.update((pid, key) for pid in ids)
            graph_keys.add(key)
    return resolved, frozenset(graph_keys)


def build_document_entity_reconciliation_preview(
    plans: tuple[ParagraphProposalPlan, ...],
    ledger: HybridProposalLedger,
    *,
    representation_id: str | None = None,
    graph_authority: VerifiedGraphIdentityAuthority | None = None,
) -> DocumentEntityReconciliationPreview:
    """Reconcile document-local Actor and Organization proposals without Ledger writes."""
    parent_plans = _parent_plan_references(plans)
    representation_id = _representation_id(plans, expected=representation_id)
    bundle = ledger.get_document_representation_bundle(representation_id)
    if bundle is None:
        raise ValueError("HP-9 authoritative DocumentRepresentationBundle is missing.")
    raw_changes = _unique_raw_changes(plans)
    if any(item.document_id != bundle.representation.document_id for item in raw_changes.values()):
        raise ValueError("HP-9 parent Plan contains a foreign Document proposal.")
    if len({item.source_id for item in raw_changes.values()}) > 1:
        raise ValueError("HP-9 parent Plans contain proposals from multiple Sources.")
    occurrences = entity_mention_evidence(raw_changes.values(), bundle)
    canonical_keys = _document_local_name_keys(occurrences)
    graph_keys: frozenset[str] = frozenset()
    graph_proof = None
    if graph_authority is not None:
        changed, graph_keys = _graph_identity_name_keys(
            occurrences, canonical_keys, graph_authority, representation_id
        )
        if changed != canonical_keys:
            canonical_keys = changed
            graph_proof = graph_authority.proof
    grouped: dict[tuple[ReconciledRecordType, str], list[EntityMentionEvidence]] = defaultdict(list)
    for occurrence in occurrences:
        grouped[(occurrence.record_type, canonical_keys[occurrence.proposed_change_id])].append(
            occurrence
        )
    clusters: list[EntityIdentityCluster] = []
    decisions: list[EntityIdentityDecision] = []
    justifications: list[IdentityMatchJustification] = []
    traces: list[ExtractionStageTrace] = []
    for (record_type, name_key), members_list in sorted(grouped.items()):
        members = tuple(sorted(members_list, key=lambda item: item.proposed_change_id))
        method = (
            IdentityMatchMethod.COMMITTED_GRAPH_IDENTITY
            if record_type == "Actor" and name_key in graph_keys
            else _match_method(members, name_key)
        )
        proposed_change_ids = tuple(item.proposed_change_id for item in members)
        justification_policy = (
            GRAPH_IDENTITY_RECONCILIATION_POLICY_ID
            if method is IdentityMatchMethod.COMMITTED_GRAPH_IDENTITY
            else DOCUMENT_ENTITY_RECONCILIATION_POLICY_ID
        )
        justification = IdentityMatchJustification(
            id=_id(
                "imj",
                justification_policy,
                method.value,
                name_key,
                *proposed_change_ids,
            ),
            policy_id=justification_policy,
            method=method,
            name_key=name_key,
            proposed_change_ids=proposed_change_ids,
            evidence=members,
        )
        prefix = "act" if record_type == "Actor" else "org"
        record_id = _id(
            prefix,
            representation_id,
            record_type,
            DOCUMENT_ENTITY_RECONCILIATION_POLICY_ID,
            name_key,
        )
        cluster_id = _id(
            "eic",
            representation_id,
            record_type,
            DOCUMENT_ENTITY_RECONCILIATION_POLICY_ID,
            name_key,
        )
        observed_types = _observed_organization_types(raw_changes, proposed_change_ids)
        cluster = EntityIdentityCluster(
            id=cluster_id,
            representation_id=representation_id,
            record_type=record_type,
            record_id=record_id,
            name_key=name_key,
            preferred_name=_preferred_observed_name(members, name_key),
            observed_names=tuple(sorted({item.observed_name for item in members})),
            observed_organization_types=observed_types,
            member_proposed_change_ids=proposed_change_ids,
            member_record_ids=tuple(sorted({item.original_record_id for item in members})),
            justification_id=justification.id,
        )
        clusters.append(cluster)
        justifications.append(justification)
        status = (
            IdentityDecisionStatus.CLUSTERED
            if len(members) > 1
            else IdentityDecisionStatus.SINGLETON
        )
        for member in members:
            decision = EntityIdentityDecision(
                id=_id(
                    "eid",
                    member.proposed_change_id,
                    member.original_record_id,
                    cluster.id,
                    cluster.record_id,
                    justification.id,
                    status.value,
                ),
                proposed_change_id=member.proposed_change_id,
                original_record_id=member.original_record_id,
                cluster_id=cluster.id,
                reconciled_record_id=cluster.record_id,
                justification_id=justification.id,
                status=status,
            )
            decisions.append(decision)
            traces.append(_decision_trace(decision, member, cluster, justification))
    ordered_records = {
        "parent_plans": parent_plans,
        "clusters": tuple(sorted(clusters, key=lambda item: item.id)),
        "decisions": tuple(sorted(decisions, key=lambda item: item.id)),
        "justifications": tuple(sorted(justifications, key=lambda item: item.id)),
        "traces": tuple(sorted(traces, key=lambda item: item.id)),
    }
    diagnostics = _entity_type_conflict_diagnostics(occurrences)
    payload: dict[str, JsonValue] = {
        "schema_version": "document_entity_reconciliation_preview_v3"
        if graph_proof is not None
        else "document_entity_reconciliation_preview_v2",
        "representation_id": representation_id,
        "policy_id": DOCUMENT_ENTITY_RECONCILIATION_POLICY_ID,
        **{
            field: [cast(JsonValue, item.model_dump(mode="json")) for item in records]
            for field, records in ordered_records.items()
        },
        "diagnostics": list(diagnostics),
    }
    if graph_proof is not None:
        payload["graph_identity_proof"] = cast(JsonValue, graph_proof.model_dump(mode="json"))
    return DocumentEntityReconciliationPreview.model_validate(
        {
            **payload,
            "id": _content_id("erp", payload),
            **ordered_records,
            "diagnostics": diagnostics,
            "graph_identity_proof": graph_proof,
        }
    )


def build_reconciled_document_proposal_plan(
    preview: DocumentEntityReconciliationPreview,
    plans: tuple[ParagraphProposalPlan, ...],
    ledger: HybridProposalLedger,
    *,
    graph_authority: VerifiedGraphIdentityAuthority | None = None,
) -> ReconciledDocumentProposalPlan:
    """Rewrite paragraph Plans into one globally referentially valid review batch."""
    if preview != build_document_entity_reconciliation_preview(
        plans, ledger, representation_id=preview.representation_id, graph_authority=graph_authority
    ):
        raise ValueError("HP-9 Preview does not match its parent Plans and graph authority.")
    raw_changes = _unique_raw_changes(plans)
    _validate_authored_quote_parent_membership(plans)
    justification_by_id = {item.id: item for item in preview.justifications}
    cluster_by_member = {
        proposed_change_id: cluster
        for cluster in preview.clusters
        for proposed_change_id in cluster.member_proposed_change_ids
    }
    record_mapping: dict[str, str] = {}
    decision_ids_by_cluster: dict[str, list[str]] = defaultdict(list)
    for decision in preview.decisions:
        prior = record_mapping.setdefault(
            decision.original_record_id, decision.reconciled_record_id
        )
        if prior != decision.reconciled_record_id:
            raise ValueError("HP-9 assigned one original record to conflicting clusters.")
        decision_ids_by_cluster[decision.cluster_id].append(decision.id)
    provenance_id = _id("prv", DOCUMENT_PROPOSAL_ACTIVITY_TYPE, preview.id)
    final_changes: list[PlannedProposedChange] = []
    for cluster in preview.clusters:
        members = tuple(raw_changes[item] for item in cluster.member_proposed_change_ids)
        proposed_json = _cluster_proposed_json(
            cluster,
            members,
            justification_by_id[cluster.justification_id],
            preview_id=preview.id,
            decision_ids=decision_ids_by_cluster[cluster.id],
            record_mapping=record_mapping,
        )
        final_changes.append(_document_planned_change(provenance_id, members[0], proposed_json))
    for change in raw_changes.values():
        record_type = change.proposed_json.get("record_type")
        if record_type in {"Actor", "Organization"}:
            if change.id not in cluster_by_member:
                raise ValueError("HP-9 lost one named-entity proposal during reconciliation.")
            continue
        proposed_json = _rewrite_non_entity_proposal(change, record_mapping, preview.id)
        final_changes.append(_document_planned_change(provenance_id, change, proposed_json))
    planned = tuple(sorted(final_changes, key=lambda item: item.id))
    validate_planned_proposed_changes(planned, ledger, error_label="HP-9 Document Plan")
    preview_bytes = canonical_document_entity_reconciliation_preview_bytes(preview)
    payload: dict[str, JsonValue] = {
        "schema_version": "reconciled_document_proposal_plan_v2",
        "representation_id": preview.representation_id,
        "policy_id": DOCUMENT_PROPOSAL_PLAN_POLICY_ID,
        "parent_preview_id": preview.id,
        "parent_preview_sha256": hashlib.sha256(preview_bytes).hexdigest(),
        "parent_plans": [
            cast(JsonValue, item.model_dump(mode="json")) for item in preview.parent_plans
        ],
        "provenance_activity_id": provenance_id,
        "proposed_changes": [cast(JsonValue, item.model_dump(mode="json")) for item in planned],
    }
    return ReconciledDocumentProposalPlan.model_validate(
        {
            **payload,
            "id": _content_id("rdp", payload),
            "parent_plans": preview.parent_plans,
            "proposed_changes": planned,
        }
    )


def publish_document_entity_reconciliation_preview(
    preview: DocumentEntityReconciliationPreview,
    archive: DocumentEntityReconciliationArchive,
) -> tuple[str, str]:
    payload = canonical_document_entity_reconciliation_preview_bytes(preview)
    digest = hashlib.sha256(payload).hexdigest()
    stored = archive.put_document_entity_reconciliation_preview(preview, payload, digest)
    return digest, stored.object.relative_path


def publish_reconciled_document_proposal_plan(
    plan: ReconciledDocumentProposalPlan,
    archive: DocumentEntityReconciliationArchive,
) -> tuple[str, str]:
    payload = canonical_reconciled_document_proposal_plan_bytes(plan)
    digest = hashlib.sha256(payload).hexdigest()
    stored = archive.put_reconciled_document_proposal_plan(plan, payload, digest)
    return digest, stored.object.relative_path


class DocumentProposalPublicationLedger(HybridProposalLedger, DocumentReplayLedger, Protocol):
    """The existing atomic publication port plus indexed prior-document lookup."""


def submit_reconciled_document_proposal_plan(
    plan: ReconciledDocumentProposalPlan,
    *,
    submitted_at: datetime,
    ledger: DocumentProposalPublicationLedger,
    archive: DocumentEntityReconciliationArchive | None = None,
) -> str:
    return submit_planned_proposal_batch(
        proposed_changes=plan.proposed_changes,
        provenance_activity_id=plan.provenance_activity_id,
        activity_type=DOCUMENT_PROPOSAL_ACTIVITY_TYPE,
        input_ids=(plan.parent_preview_id,),
        submitted_at=submitted_at,
        ledger=ledger,
        error_label="HP-9",
        supersession_policy=lambda changes: plan_document_replay_supersessions(
            changes,
            ledger,
            now=submitted_at,
            activity_type=DOCUMENT_PROPOSAL_ACTIVITY_TYPE,
            activity_agent=HYBRID_PROPOSAL_AGENT,
            event_route_archive=archive,
        ),
    )


if TYPE_CHECKING:
    from kotekomi_application.graph_patch_review import VerifiedAssertionPublication


def validate_reconciled_assertion_parents(
    proposals: tuple[ProposedChange, ...],
    ledger: HybridStandingFactLedger,
    archive: StandingFactPublicationArchive,
    *,
    verified_publication: VerifiedAssertionPublication | None = None,
) -> dict[str, PlannedProposedChange]:
    """Verify each requested Assertion and return exact qualified HP10 bindings."""
    replays: dict[str, _ReplayedDocumentPlan] = {}
    if verified_publication is not None:
        if len(proposals) != 1:
            raise ValueError("Verified review publication requires its exact selected Assertion.")
        retained = verified_publication.retained_for(proposals[0], ledger, archive)
        replays[retained.preview.id] = retained
    bindings: dict[str, PlannedProposedChange] = {}
    for proposal in proposals:
        if proposal.proposed_json.get("record_type") != "Assertion":
            continue
        _validate_reconciled_direct_event_assertion(proposal, ledger, archive, replays)
        lineage = proposal.proposed_json.get("hybrid_lineage")
        if not isinstance(lineage, dict) or "hp10_standing_fact_draft_id" not in lineage:
            continue
        implicit = is_source_derived_standing_fact_lineage(lineage)
        if implicit or "identity_reconciliation" in proposal.proposed_json:
            bindings[proposal.id] = _validate_reconciled_standing_fact_parent(
                proposal,
                ledger,
                archive,
                implicit=implicit,
                replays=replays,
                error=(
                    "The implicit standing fact differs from its published exact "
                    "Standing Fact binding."
                    if implicit
                    else "The Standing Fact proposal no longer matches its exact retained binding."
                ),
            )
    return bindings


def _validate_reconciled_standing_fact_parent(
    proposal: ProposedChange,
    ledger: HybridStandingFactLedger,
    archive: StandingFactPublicationArchive,
    *,
    implicit: bool,
    error: str,
    replays: dict[str, _ReplayedDocumentPlan],
) -> PlannedProposedChange:
    """Reopen the actual HP9 batch and return its exact qualified HP10 parent claim."""

    def eligible(plan: ParagraphProposalPlan, change: PlannedProposedChange) -> bool:
        return isinstance(plan, StandingFactPlan) and any(
            draft.source_derived == implicit
            and any(
                decision.draft_id == draft.id
                and decision.disposition is StandingFactDisposition.PROPOSED
                and change.id in decision.proposed_change_ids
                for decision in plan.decisions
            )
            for draft in plan.drafts
        )

    return _validate_reconciled_assertion_parent(
        proposal, ledger, archive, eligible, error=error, replays=replays
    )


def _validate_reconciled_direct_event_assertion(
    proposal: ProposedChange,
    ledger: HybridStandingFactLedger,
    archive: StandingFactPublicationArchive,
    replays: dict[str, _ReplayedDocumentPlan],
) -> None:
    """Reopen the same HP9 parent path; HP10 carries the exact parent HP7 Event proposition."""
    lineage = proposal.proposed_json.get("hybrid_lineage")
    if not isinstance(lineage, dict) or not any(
        key in lineage
        for key in (
            "direct_event_complete_proposition_id",
            "authored_quote_complete_proposition_id",
        )
    ):
        return
    if "identity_reconciliation" not in proposal.proposed_json:
        if "authored_quote_complete_proposition_id" in lineage:
            raise ValueError("Authored quote Assertion requires the reconciled exact prior parent.")
        # The existing standalone HP7 submit command uses this same deterministic plan.
        preview_id = lineage.get("hp6_preview_id")
        activity = (
            ledger.get_provenance_activity(proposal.provenance_activity_id)
            if proposal.provenance_activity_id
            else None
        )
        error = "The direct Event Assertion differs from its exact published source proposition."
        if (
            not isinstance(preview_id, str)
            or activity is None
            or activity.activity_type != HYBRID_PROPOSAL_ACTIVITY_TYPE
            or activity.input_ids != (preview_id,)
            or proposal.id not in activity.output_ids
        ):
            raise ValueError(error)
        plan = build_hybrid_proposal_plan(preview_id, ledger, archive)
        matches = [change for change in plan.proposed_changes if change.id == proposal.id]
        if (
            plan.provenance_activity_id != activity.id
            or tuple(change.id for change in plan.proposed_changes) != activity.output_ids
            or len(matches) != 1
            or matches[0].proposed_json != proposal.proposed_json
            or matches[0].source_id != proposal.source_id
            or matches[0].document_id != proposal.document_id
        ):
            raise ValueError(error)
        return

    _validate_reconciled_assertion_parent(
        proposal,
        ledger,
        archive,
        _direct_event_parent,
        error="The direct Event Assertion differs from its exact published source proposition.",
        replays=replays,
    )


def _direct_event_parent(plan: ParagraphProposalPlan, change: PlannedProposedChange) -> bool:
    lineage = change.proposed_json.get("hybrid_lineage")
    return isinstance(lineage, dict) and any(
        key in lineage
        for key in (
            "direct_event_complete_proposition_id",
            "authored_quote_complete_proposition_id",
        )
    )


def _validate_reconciled_assertion_parent(
    proposal: ProposedChange,
    ledger: HybridStandingFactLedger,
    archive: StandingFactPublicationArchive | DocumentEntityReconciliationArchive,
    eligible: Callable[[ParagraphProposalPlan, PlannedProposedChange], bool],
    *,
    error: str,
    replays: dict[str, _ReplayedDocumentPlan],
) -> PlannedProposedChange:
    reconciliation = proposal.proposed_json.get("identity_reconciliation")
    if not isinstance(reconciliation, dict):
        raise ValueError(error)
    preview_id = reconciliation.get("preview_id")
    parent_change_id = reconciliation.get("parent_proposed_change_id")
    activity = (
        ledger.get_provenance_activity(proposal.provenance_activity_id)
        if proposal.provenance_activity_id
        else None
    )
    if (
        not isinstance(preview_id, str)
        or not isinstance(parent_change_id, str)
        or activity is None
        or activity.activity_type != DOCUMENT_PROPOSAL_ACTIVITY_TYPE
        or activity.input_ids != (preview_id,)
        or proposal.id not in activity.output_ids
    ):
        raise ValueError(error)
    proof = replays.get(preview_id)
    if proof is None:
        proof = _replay_document_preview(preview_id, ledger, archive)
        replays[preview_id] = proof
    if proof.preview.id != preview_id:
        raise ValueError(error)
    parents = [
        change
        for plan in proof.parents
        for change in plan.proposed_changes
        if change.id == parent_change_id
        and change.proposed_json.get("record_type") == "Assertion"
        and eligible(plan, change)
    ]
    if len(parents) != 1 or (
        parents[0].proposed_json.get("hybrid_lineage")
        != proposal.proposed_json.get("hybrid_lineage")
    ):
        raise ValueError(error)
    rebuilt = proof.plan
    matches = [item for item in rebuilt.proposed_changes if item.id == proposal.id]
    if (
        rebuilt.provenance_activity_id != activity.id
        or tuple(item.id for item in rebuilt.proposed_changes) != activity.output_ids
        or len(matches) != 1
        or matches[0].proposed_json != proposal.proposed_json
        or matches[0].source_id != proposal.source_id
        or matches[0].document_id != proposal.document_id
    ):
        raise ValueError(error)
    return parents[0]


def _replay_graph_identity_authority(
    preview: DocumentEntityReconciliationPreview,
    ledger: HybridProposalLedger,
    archive: StandingFactPublicationArchive | DocumentEntityReconciliationArchive,
) -> VerifiedGraphIdentityAuthority | None:
    if preview.graph_identity_proof is None:
        return None
    # Exact graph replay is needed here only for a direct retained v3 preview read;
    # ordinary graph review already carries the verified same-operation prefix.
    from kotekomi_application.committed_graph_delta import (
        CommittedGraphArchive,
        CommittedGraphLedger,
        read_graph_identity_reconciliation_authority,
    )

    authority = read_graph_identity_reconciliation_authority(
        preview.graph_identity_proof.ingestion_run_id,
        cast(CommittedGraphLedger, ledger),
        cast(CommittedGraphArchive, archive),
    )
    if authority is None or authority.proof != preview.graph_identity_proof:
        raise ValueError(
            "Stored HP9 graph identity proof differs from exact committed source prefix."
        )
    return authority


def load_document_entity_reconciliation_preview(
    preview_id: str,
    *,
    ledger: HybridProposalLedger,
    archive: DocumentEntityReconciliationArchive,
) -> DocumentEntityReconciliationPreview:
    payload = archive.read_document_entity_reconciliation_preview(preview_id)
    preview = document_entity_reconciliation_preview_from_bytes(payload)
    if preview.id != preview_id:
        raise ValueError("Stored HP-9 Preview identity does not match its path.")
    plans = tuple(_load_parent_plan(item.plan_id, ledger, archive) for item in preview.parent_plans)
    authority = _replay_graph_identity_authority(preview, ledger, archive)
    if preview != build_document_entity_reconciliation_preview(
        plans, ledger, representation_id=preview.representation_id, graph_authority=authority
    ):
        raise ValueError("Stored HP-9 Preview no longer matches its parent evidence.")
    return preview


@dataclass(frozen=True)
class RetainedDocumentPlan(_ReplayedDocumentPlan):
    """The exact HP9 closure and parents read from already verified paragraph proofs."""

    preview_sha256: str
    plan_sha256: str


def read_document_plan_from_parents(
    plans: tuple[ParagraphProposalPlan, ...],
    *,
    representation_id: str,
    proposed_change_ids: tuple[str, ...],
    ledger: HybridProposalLedger,
    archive: DocumentEntityReconciliationArchive,
    legacy_unreconciled_ids: tuple[str, ...] | None = None,
    graph_authority: VerifiedGraphIdentityAuthority | None = None,
) -> RetainedDocumentPlan | None:
    """Verify the archived HP9 bytes and exact closure membership, with one legacy read path."""
    preview = build_document_entity_reconciliation_preview(
        plans, ledger, representation_id=representation_id, graph_authority=graph_authority
    )
    try:
        preview_bytes = archive.read_document_entity_reconciliation_preview(preview.id)
    except FileNotFoundError:
        if (
            graph_authority is None
            and legacy_unreconciled_ids is not None
            and proposed_change_ids == legacy_unreconciled_ids
        ):
            return None
        raise ValueError("Ingestion HP-9 reconciliation evidence is missing.") from None
    if preview_bytes != canonical_document_entity_reconciliation_preview_bytes(preview):
        raise ValueError("Stored HP-9 Preview no longer matches its parent evidence.")
    plan = build_reconciled_document_proposal_plan(
        preview, plans, ledger, graph_authority=graph_authority
    )
    payload = archive.read_reconciled_document_proposal_plan(plan.id)
    if payload != canonical_reconciled_document_proposal_plan_bytes(plan):
        raise ValueError("Stored HP-9 Document Plan no longer matches its parent evidence.")
    if proposed_change_ids != tuple(item.id for item in plan.proposed_changes):
        raise ValueError("IngestionChangeSet does not match its HP-9 Document Plan.")
    return RetainedDocumentPlan(
        preview,
        plans,
        plan,
        hashlib.sha256(preview_bytes).hexdigest(),
        hashlib.sha256(payload).hexdigest(),
    )


def load_reconciled_document_proposal_plan(
    plan_id: str,
    *,
    ledger: HybridProposalLedger,
    archive: DocumentEntityReconciliationArchive,
) -> ReconciledDocumentProposalPlan:
    return _replay_document_plan(plan_id, ledger, archive).plan


def _replay_document_preview(
    preview_id: str,
    ledger: HybridProposalLedger,
    archive: StandingFactPublicationArchive | DocumentEntityReconciliationArchive,
) -> _ReplayedDocumentPlan:
    preview = document_entity_reconciliation_preview_from_bytes(
        archive.read_document_entity_reconciliation_preview(preview_id)
    )
    if preview.id != preview_id:
        raise ValueError("Stored HP-9 Preview identity does not match its path.")
    parents = tuple(
        _load_parent_plan(item.plan_id, ledger, archive) for item in preview.parent_plans
    )
    return _ReplayedDocumentPlan(
        preview,
        parents,
        build_reconciled_document_proposal_plan(
            preview,
            parents,
            ledger,
            graph_authority=_replay_graph_identity_authority(preview, ledger, archive),
        ),
    )


def _replay_document_plan(
    plan_id: str, ledger: HybridProposalLedger, archive: DocumentEntityReconciliationArchive
) -> _ReplayedDocumentPlan:
    plan = reconciled_document_proposal_plan_from_bytes(
        archive.read_reconciled_document_proposal_plan(plan_id)
    )
    proof = _replay_document_preview(plan.parent_preview_id, ledger, archive)
    if plan.id != plan_id or plan != proof.plan:
        raise ValueError("Stored HP-9 Document Plan no longer matches its parent evidence.")
    return proof


def require_committed_document_activity(
    activity: ProvenanceActivity | None,
    expected_output_ids: tuple[str, ...],
    *,
    expected_preview_id: str | None = None,
) -> ProvenanceActivity:
    """One HP9 commitment authority for cold qualified and candidate projections."""
    if (
        activity is None
        or activity.activity_type != DOCUMENT_PROPOSAL_ACTIVITY_TYPE
        or activity.agent != HYBRID_PROPOSAL_AGENT
        or len(activity.input_ids) != 1
        or (expected_preview_id is not None and activity.input_ids != (expected_preview_id,))
        or activity.output_ids != expected_output_ids
    ):
        raise ValueError("Read projection requires the exact committed HP-9 Plan.")
    return activity


def project_qualified_event_subject_links(
    plan_id: str,
    ledger: QualifiedEventSubjectLedger,
    archive: DocumentEntityReconciliationArchive,
) -> tuple[QualifiedEventSubjectLink, ...]:
    """Read one committed Plan's exact direct Event subjects; never change its review records."""
    return _project_qualified_event_subject_links(
        _replay_document_plan(plan_id, ledger, archive), ledger, archive
    )


@dataclass(frozen=True)
class DirectEventSubjectBinding:
    """Exact original paragraph proof, without HP9 canonical/review authority."""

    source_grounded_event_id: str
    complete_proposition_id: str
    assertion: ProposedAssertion
    event: Event
    event_change: PlannedProposedChange
    subject: EntityMentionEvidence | None
    support: EvidenceTarget
    support_validation_attempt_id: str
    role_reference_decision_ids: tuple[str, ...]
    source_citation_reference_ids: tuple[str, ...]


def bind_direct_event_subject(
    parent_plan: ParagraphProposalPlan,
    parent: PlannedProposedChange,
    original_occurrences: Mapping[str, EntityMentionEvidence],
    ledger: HybridProposalLedger,
) -> DirectEventSubjectBinding:
    """One exact source proof used by the live draft and final qualified Event read."""
    lineage = parent.proposed_json.get("hybrid_lineage")
    if (
        parent.proposed_json.get("record_type") != "Assertion"
        or not isinstance(lineage, dict)
        or not isinstance(
            proposition_id := lineage.get("direct_event_complete_proposition_id"), str
        )
    ):
        raise ValueError("Qualified Event subject requires a direct source proposition.")
    claim = ProposedAssertion.model_validate_json(_canonical_json(parent.proposed_json["record"]))
    source_event = lineage.get("source_grounded_event_id")
    candidate = lineage.get("subject_candidate_id")
    literal_subject = claim.subject_entity_id is None
    if (
        not isinstance(source_event, str)
        or (literal_subject and (candidate is not None or not isinstance(claim.subject_value, str)))
        or (not literal_subject and not isinstance(candidate, str))
        or claim.object_entity_id is not None
        or not isinstance(claim.object_value, str)
        or claim.assertion_type is not AssertionType.SOURCE_CLAIM
        or claim.epistemic_scope is not EpistemicScope.SOURCE_REPORT
        or claim.attribution_basis is not AttributionBasis.REPORTED_BY_SOURCE
        or claim.qualifiers.get("modality") != "actual"
        or claim.qualifiers.get("polarity") != "affirmed"
    ):
        raise ValueError(
            "Qualified Event subject requires its exact actual source-report proposition."
        )
    parent_events = tuple(
        change
        for change in parent_plan.proposed_changes
        if change.proposed_json.get("record_type") == "Event"
        and isinstance(event_lineage := change.proposed_json.get("hybrid_lineage"), dict)
        and event_lineage.get("source_grounded_event_id") == source_event
    )
    subject_members = tuple(
        original_occurrences[change.id]
        for change in parent_plan.proposed_changes
        if change.id in original_occurrences
        and original_occurrences[change.id].original_record_id == claim.subject_entity_id
        and original_occurrences[change.id].hybrid_lineage.get("mention_candidate_id") == candidate
    )
    if len(parent_events) != 1 or len(subject_members) != (0 if literal_subject else 1):
        raise ValueError("Qualified Event subject lacks a unique exact source occurrence.")
    event_change = parent_events[0]
    subject = subject_members[0] if subject_members else None
    if (event_change.source_id, event_change.document_id) != (parent.source_id, parent.document_id):
        raise ValueError("Qualified Event subject belongs to a foreign source plan.")
    event = Event.model_validate_json(_canonical_json(event_change.proposed_json["record"]))
    if len(event.mentions) != 1 or claim.evidence_target_ids != (
        event.mentions[0].support_evidence_target_id,
    ):
        raise ValueError("Qualified Event subject lacks the exact sibling EventMention support.")
    mention = event.mentions[0]
    support = ledger.get_evidence_target(mention.support_evidence_target_id)
    if (
        support is None
        or (support.source_id, support.document_id) != (parent.source_id, parent.document_id)
        or support.representation_id != parent_plan.representation_id
    ):
        raise ValueError("Qualified Event subject differs from its exact source support.")
    if subject is not None:
        selector = subject.evidence
        if (
            support.source_id,
            support.document_id,
            support.representation_id,
            support.text_view_id,
        ) != (
            selector.source_id,
            selector.document_id,
            selector.location.representation_id,
            selector.location.text_view_id,
        ) or not (
            support.start_char
            <= selector.location.start_char
            < selector.location.end_char
            <= support.end_char
        ):
            raise ValueError("Qualified Event subject differs from its exact source support.")
    evidence_links = parent.proposed_json.get("evidence_links")
    if (
        not isinstance(evidence_links, list)
        or len(evidence_links) != 1
        or not isinstance(direct_support := evidence_links[0], dict)
        or direct_support.get("evidence_target_id") != support.id
        or direct_support.get("role") != "direct_support"
        or direct_support.get("polarity") != "supports"
        or direct_support.get("necessity") != "required"
        or not isinstance(attempt_id := direct_support.get("validation_attempt_id"), str)
    ):
        raise ValueError("Qualified Event subject lacks its validated direct support.")
    attempt = ledger.get_evidence_validation_attempt(attempt_id)
    if (
        attempt is None
        or attempt.id != attempt_id
        or attempt.evidence_target_id != support.id
        or attempt.target_digest != canonical_evidence_target_digest(support)
        or attempt.status is not EvidenceValidationAttemptStatus.SUCCEEDED
    ):
        raise ValueError("Qualified Event subject lacks its exact retained validation attempt.")
    return DirectEventSubjectBinding(
        source_grounded_event_id=source_event,
        complete_proposition_id=proposition_id,
        assertion=claim,
        event=event,
        event_change=event_change,
        subject=subject,
        support=support,
        support_validation_attempt_id=attempt_id,
        role_reference_decision_ids=_lineage_ids(lineage, "role_reference_decision_ids"),
        source_citation_reference_ids=_lineage_ids(lineage, "source_citation_reference_ids"),
    )


def _project_qualified_event_subject_links(
    proof: _ReplayedDocumentPlan,
    ledger: QualifiedEventSubjectLedger,
    archive: DocumentEntityReconciliationArchive,
) -> tuple[QualifiedEventSubjectLink, ...]:
    """Project already verified Plan evidence at its committed Ledger boundary."""
    plan = proof.plan
    require_committed_document_activity(
        ledger.get_provenance_activity(plan.provenance_activity_id),
        tuple(change.id for change in plan.proposed_changes),
        expected_preview_id=plan.parent_preview_id,
    )
    parent_by_change = {
        change.id: parent for parent in proof.parents for change in parent.proposed_changes
    }
    original_occurrences = {
        item.proposed_change_id: item
        for justification in proof.preview.justifications
        for item in justification.evidence
    }
    identities = {item.proposed_change_id: item for item in proof.preview.decisions}
    changes_by_record = {
        cast(str, change.proposed_json["stable_label"]): change for change in plan.proposed_changes
    }
    events_by_parent = {
        cast(
            str,
            cast(dict[str, JsonValue], change.proposed_json["identity_reconciliation"])[
                "parent_proposed_change_id"
            ],
        ): change
        for change in plan.proposed_changes
        if change.proposed_json.get("record_type") == "Event"
    }

    result: list[QualifiedEventSubjectLink] = []
    replays = {proof.preview.id: proof}
    for planned in plan.proposed_changes:
        lineage = planned.proposed_json.get("hybrid_lineage")
        if (
            planned.proposed_json.get("record_type") != "Assertion"
            or not isinstance(lineage, dict)
            or "direct_event_complete_proposition_id" not in lineage
        ):
            continue
        assertion_row = _committed_change(planned, ledger)
        parent = _validate_reconciled_assertion_parent(
            assertion_row,
            ledger,
            archive,
            _direct_event_parent,
            error="The direct Event Assertion differs from its exact published source proposition.",
            replays=replays,
        )
        claim = ProposedAssertion.model_validate_json(
            _canonical_json(planned.proposed_json["record"])
        )
        binding = bind_direct_event_subject(
            parent_by_change[parent.id], parent, original_occurrences, ledger
        )
        subject = binding.subject
        if subject is None:
            # Literal source statements have no canonical subject mapping or
            # named Event-subject link. The already verified HP9 parent remains
            # the exact literal Assertion authority.
            if claim.model_copy(update={"id": binding.assertion.id}) != binding.assertion:
                raise ValueError("Qualified literal source Assertion differs from its parent.")
            continue
        identity = identities[subject.proposed_change_id]
        event_change = events_by_parent.get(binding.event_change.id)
        subject_change = (
            changes_by_record.get(claim.subject_entity_id)
            if claim.subject_entity_id is not None
            else None
        )
        if (
            identity.reconciled_record_id != claim.subject_entity_id
            or event_change is None
            or subject_change is None
            or subject_change.proposed_json.get("record_type") != subject.record_type
            or any(
                (change.source_id, change.document_id) != (planned.source_id, planned.document_id)
                for change in (event_change, subject_change)
            )
        ):
            raise ValueError("Qualified Event subject differs from its canonical Plan binding.")
        event_row = _committed_change(event_change, ledger)
        subject_row = _committed_change(subject_change, ledger)
        event = Event.model_validate_json(_canonical_json(event_change.proposed_json["record"]))
        if (
            event.mentions != binding.event.mentions
            or claim.evidence_target_ids != binding.assertion.evidence_target_ids
            or claim.model_copy(
                update={
                    "id": binding.assertion.id,
                    "subject_entity_id": binding.assertion.subject_entity_id,
                }
            )
            != binding.assertion
        ):
            raise ValueError(
                "Qualified Event subject differs from its exact canonical source proposition."
            )
        mention = event.mentions[0]
        if event_row.proposed_json != event_change.proposed_json:
            # _committed_change admitted only the already authenticated human
            # participant delta. Preserve it, but do not extend the older proof.
            status, reason = (
                QualifiedEventSubjectLinkStatus.HELD,
                "reviewed_endpoint_differs_from_plan",
            )
        else:
            status, reason = _qualified_event_link_status(
                claim, event, assertion_row, event_row, subject_row, ledger
            )
        result.append(
            QualifiedEventSubjectLink(
                event_id=event.id,
                event_mention=mention,
                source_grounded_event_id=binding.source_grounded_event_id,
                complete_proposition_id=binding.complete_proposition_id,
                assertion=claim,
                subject_occurrence=subject,
                subject_identity=identity,
                support=binding.support,
                support_validation_attempt_id=binding.support_validation_attempt_id,
                role_reference_decision_ids=binding.role_reference_decision_ids,
                source_citation_reference_ids=binding.source_citation_reference_ids,
                event_proposal_id=event_row.id,
                assertion_proposal_id=assertion_row.id,
                subject_proposal_id=subject_row.id,
                event_review_status=event_row.review_status,
                assertion_review_status=assertion_row.review_status,
                subject_review_status=subject_row.review_status,
                status=status,
                held_reason=reason,
            )
        )
    return tuple(result)


def _lineage_ids(lineage: dict[str, JsonValue], key: str) -> tuple[str, ...]:
    values = lineage.get(key, [])
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        raise ValueError("Qualified Event subject has malformed reference lineage.")
    return tuple(cast(list[str], values))


def _committed_change(
    planned: PlannedProposedChange, ledger: QualifiedEventSubjectLedger
) -> ProposedChange:
    row = ledger.get_proposed_change(planned.id)
    if (
        row is None
        or (row.id, row.source_id, row.document_id, row.provenance_activity_id)
        != (planned.id, planned.source_id, planned.document_id, planned.provenance_activity_id)
        or (
            row.proposed_json != planned.proposed_json
            and not matches_reviewed_event(row, planned.proposed_json, ledger)
        )
    ):
        raise ValueError("Qualified Event link differs from the committed Plan proposal.")
    return row


def _qualified_event_link_status(
    claim: ProposedAssertion,
    event: Event,
    assertion_row: ProposedChange,
    event_row: ProposedChange,
    subject_row: ProposedChange,
    ledger: QualifiedEventSubjectLedger,
) -> tuple[QualifiedEventSubjectLinkStatus, str | None]:
    rows = (assertion_row, event_row, subject_row)
    if any(row.review_status not in {ReviewStatus.PENDING, ReviewStatus.APPROVED} for row in rows):
        return QualifiedEventSubjectLinkStatus.HELD, "review_not_unchanged_or_active"
    subject_id = cast(str, claim.subject_entity_id)
    accepted_subject = (
        ledger.get_actor(subject_id)
        if subject_row.proposed_json["record_type"] == "Actor"
        else ledger.get_organization(subject_id)
    )
    accepted_claim = ledger.get_assertion(claim.id)
    for row, accepted in (
        (assertion_row, accepted_claim),
        (event_row, ledger.get_event(event.id)),
        (subject_row, accepted_subject),
    ):
        if row.review_status is ReviewStatus.PENDING:
            if row.accepted_json is not None:
                return QualifiedEventSubjectLinkStatus.HELD, "pending_row_has_accepted_snapshot"
            continue
        snapshot = row.accepted_json
        if snapshot is None or accepted is None or snapshot != accepted.model_dump(mode="json"):
            return QualifiedEventSubjectLinkStatus.HELD, "accepted_record_missing_or_changed"
        if isinstance(accepted, Assertion):
            # Canonical predicate assignment is a separate human act; in this
            # projection only the identical literal label is independently proved.
            expected = claim.model_dump(mode="json", exclude={"relation_label"})
            actual = accepted.model_dump(mode="json")
            if (
                accepted.status is not AssertionStatus.REPORTED
                or accepted.predicate != claim.relation_label
                or any(actual.get(key) != value for key, value in expected.items())
                or not any(
                    (activity := ledger.get_provenance_activity(activity_id)) is not None
                    and activity.activity_type == APPROVED_ACTIVITY_TYPE
                    and activity.input_ids == (row.id,)
                    and accepted.id in activity.output_ids
                    for activity_id in accepted.provenance_activity_ids
                )
            ):
                return (
                    QualifiedEventSubjectLinkStatus.HELD,
                    "accepted_assertion_differs_from_source_proof",
                )
        else:
            proposed_record = cast(dict[str, JsonValue], row.proposed_json["record"])
            if any(snapshot.get(key) != value for key, value in proposed_record.items()):
                return QualifiedEventSubjectLinkStatus.HELD, "accepted_endpoint_differs_from_plan"
    if all(row.review_status is ReviewStatus.APPROVED for row in rows):
        return QualifiedEventSubjectLinkStatus.ACCEPTED, None
    return QualifiedEventSubjectLinkStatus.PENDING, None


def canonical_document_entity_reconciliation_preview_bytes(
    preview: DocumentEntityReconciliationPreview,
) -> bytes:
    return (_canonical_json(_document_record_payload(preview)) + "\n").encode()


def document_entity_reconciliation_preview_from_bytes(
    payload: bytes,
) -> DocumentEntityReconciliationPreview:
    return _parse_canonical(payload, DocumentEntityReconciliationPreview, "HP-9 Preview")


def canonical_reconciled_document_proposal_plan_bytes(
    plan: ReconciledDocumentProposalPlan,
) -> bytes:
    return (_canonical_json(_document_record_payload(plan)) + "\n").encode()


def reconciled_document_proposal_plan_from_bytes(
    payload: bytes,
) -> ReconciledDocumentProposalPlan:
    return _parse_canonical(payload, ReconciledDocumentProposalPlan, "HP-9 Document Plan")


def _canonical_parent_plan_bytes(plan: ParagraphProposalPlan) -> bytes:
    if isinstance(plan, StandingFactPlan):
        return canonical_standing_fact_plan_bytes(plan)
    return canonical_hybrid_proposal_plan_bytes(plan)


def _load_parent_plan(
    plan_id: str,
    ledger: HybridProposalLedger,
    archive: HybridStandingFactArchive,
) -> ParagraphProposalPlan:
    if plan_id.startswith("sfp_"):
        return load_standing_fact_plan(
            plan_id,
            cast(HybridStandingFactLedger, ledger),
            archive,
        )
    return load_hybrid_proposal_plan(plan_id, ledger, archive)


def _parent_plan_references(
    plans: tuple[ParagraphProposalPlan, ...],
) -> tuple[ParentProposalPlanReference, ...]:
    references = tuple(
        sorted(
            (
                ParentProposalPlanReference(
                    plan_id=plan.id,
                    sha256=hashlib.sha256(_canonical_parent_plan_bytes(plan)).hexdigest(),
                    paragraph_node_id=plan.paragraph_node_id,
                )
                for plan in plans
            ),
            key=lambda item: item.plan_id,
        )
    )
    if len({item.plan_id for item in references}) != len(references):
        raise ValueError("HP-9 parent Plans must be distinct.")
    if len({item.paragraph_node_id for item in references}) != len(references):
        raise ValueError("HP-9 parent Plans must cover distinct paragraphs.")
    return references


def _representation_id(plans: tuple[ParagraphProposalPlan, ...], *, expected: str | None) -> str:
    values = {item.representation_id for item in plans}
    if not values and expected is not None:
        return expected
    if len(values) != 1:
        raise ValueError("HP-9 requires parent Plans for exactly one representation.")
    actual = next(iter(values))
    if expected is not None and actual != expected:
        raise ValueError("HP-9 parent Plans do not match the expected representation.")
    return actual


def _unique_raw_changes(
    plans: tuple[ParagraphProposalPlan, ...],
) -> dict[str, PlannedProposedChange]:
    changes: dict[str, PlannedProposedChange] = {}
    for plan in plans:
        for change in plan.proposed_changes:
            prior = changes.get(change.id)
            if prior is not None and prior != change:
                raise ValueError("HP-9 parent Plans conflict for one ProposedChange ID.")
            changes[change.id] = change
    return dict(sorted(changes.items()))


def entity_mention_evidence(
    changes: Iterable[PlannedProposedChange],
    bundle: DocumentRepresentationBundle,
) -> tuple[EntityMentionEvidence, ...]:
    occurrences: list[EntityMentionEvidence] = []
    for change in changes:
        record_type = change.proposed_json.get("record_type")
        if record_type not in {"Actor", "Organization"}:
            continue
        record_payload = change.proposed_json.get("record")
        if not isinstance(record_payload, dict):
            raise ValueError("HP-9 named-entity proposal is missing its record body.")
        record = (
            Actor.model_validate_json(_canonical_json(record_payload))
            if record_type == "Actor"
            else Organization.model_validate_json(_canonical_json(record_payload))
        )
        evidence = ProposalEvidenceSelector.model_validate_json(
            _canonical_json(change.proposed_json.get("evidence"))
        )
        _validate_selector(evidence, bundle)
        if evidence.source_id != change.source_id or evidence.document_id != change.document_id:
            raise ValueError("HP-9 evidence does not belong to its ProposedChange.")
        if evidence.document_id != bundle.representation.document_id:
            raise ValueError("HP-9 evidence belongs to a foreign Document.")
        lineage = change.proposed_json.get("hybrid_lineage")
        if not isinstance(lineage, dict):
            raise ValueError("HP-9 named-entity proposal is missing Hybrid lineage.")
        mention_id = lineage.get("mention_candidate_id")
        if not isinstance(mention_id, str) or not mention_id:
            raise ValueError("HP-9 Hybrid lineage is missing its MentionCandidate.")
        occurrences.append(
            EntityMentionEvidence(
                proposed_change_id=change.id,
                original_record_id=record.id,
                record_type=cast(ReconciledRecordType, record_type),
                observed_name=record.name,
                name_key=normalize_entity_name(record.name),
                evidence=evidence,
                hybrid_lineage=lineage,
            )
        )
    return tuple(sorted(occurrences, key=lambda item: item.proposed_change_id))


def _match_method(
    members: tuple[EntityMentionEvidence, ...], canonical_name_key: str
) -> IdentityMatchMethod:
    member_keys = {item.name_key for item in members}
    if len(member_keys) > 1:
        if canonical_name_key not in member_keys or any(
            not terminal_entity_name_match(item, canonical_name_key) for item in member_keys
        ):
            raise ValueError("Entity suffix-alias cluster is not source-explainable.")
        return IdentityMatchMethod.UNIQUE_DOCUMENT_SUFFIX_ALIAS
    if len(members) > 1:
        return IdentityMatchMethod.EXACT_NORMALIZED_NAME
    return IdentityMatchMethod.SINGLETON


def _document_local_name_keys(
    occurrences: tuple[EntityMentionEvidence, ...],
) -> dict[str, str]:
    """Resolve only unique same-kind terminal-name aliases within one Document."""
    keys_by_type: dict[ReconciledRecordType, set[str]] = defaultdict(set)
    for item in occurrences:
        keys_by_type[item.record_type].add(item.name_key)
    resolved: dict[str, str] = {}
    for item in occurrences:
        if item.record_type != "Actor":
            resolved[item.proposed_change_id] = item.name_key
            continue
        candidates = tuple(
            sorted(
                key
                for key in keys_by_type[item.record_type]
                if key != item.name_key and terminal_entity_name_match(item.name_key, key)
            )
        )
        resolved[item.proposed_change_id] = candidates[0] if len(candidates) == 1 else item.name_key
    return resolved


def terminal_entity_name_match(shorter: str, longer: str) -> bool:
    shorter_words = shorter.split()
    longer_words = longer.split()
    return (
        bool(shorter_words)
        and len(shorter_words) < len(longer_words)
        and longer_words[-len(shorter_words) :] == shorter_words
    ) or shorter == longer


def _preferred_observed_name(
    members: tuple[EntityMentionEvidence, ...], canonical_name_key: str
) -> str:
    canonical_names = tuple(
        sorted(item.observed_name for item in members if item.name_key == canonical_name_key)
    )
    if not canonical_names:
        raise ValueError("Entity cluster canonical name has no exact source observation.")
    return canonical_names[0]


def _entity_type_conflict_diagnostics(
    occurrences: tuple[EntityMentionEvidence, ...],
) -> tuple[str, ...]:
    types_by_key: dict[str, set[ReconciledRecordType]] = defaultdict(set)
    for item in occurrences:
        types_by_key[item.name_key].add(item.record_type)
    return tuple(
        sorted(
            f"entity_type_conflict:{name_key}:Actor,Organization"
            for name_key, record_types in types_by_key.items()
            if record_types == {"Actor", "Organization"}
        )
    )


def _observed_organization_types(
    changes: Mapping[str, PlannedProposedChange], proposal_ids: tuple[str, ...]
) -> tuple[str, ...]:
    values: set[str] = set()
    for proposal_id in proposal_ids:
        change = changes[proposal_id]
        if change.proposed_json.get("record_type") != "Organization":
            continue
        record = Organization.model_validate_json(
            _canonical_json(change.proposed_json.get("record"))
        )
        if record.organization_type is not None:
            values.add(record.organization_type)
    return tuple(sorted(values))


def _decision_trace(
    decision: EntityIdentityDecision,
    member: EntityMentionEvidence,
    cluster: EntityIdentityCluster,
    justification: IdentityMatchJustification,
) -> ExtractionStageTrace:
    return build_extraction_stage_trace(
        trace_run_id=f"hp9:{cluster.representation_id}",
        ordinal=0,
        stage_id="document_entity_reconciliation",
        stage_version=justification.policy_id,
        producer_id=HYBRID_PROPOSAL_AGENT,
        source_segment_id=member.evidence.location.node_ids[0],
        source_text_sha256=hashlib.sha256(member.evidence.exact_text.encode()).hexdigest(),
        configuration=cast(
            dict[str, JsonValue],
            {
                "name_normalization": ["unicode_nfc", "casefold", "whitespace_collapse"],
                "preserve_punctuation": True,
                "scope": "document_local",
            },
        ),
        input_payload={
            "mention": cast(JsonValue, member.model_dump(mode="json")),
            "cluster_member_proposed_change_ids": list(cluster.member_proposed_change_ids),
        },
        output_payload={
            "decision": cast(JsonValue, decision.model_dump(mode="json")),
            "justification": cast(JsonValue, justification.model_dump(mode="json")),
        },
        status=ExtractionStageStatus.COMPLETED,
        input_record_ids=tuple(sorted((member.proposed_change_id, member.original_record_id))),
    )


def _reconciled_reference_ids(
    reference_ids: Iterable[str], record_mapping: Mapping[str, str]
) -> tuple[str, ...]:
    """Resolve local identity aliases and preserve references outside reconciliation."""
    return tuple(sorted({record_mapping.get(record_id, record_id) for record_id in reference_ids}))


def _cluster_proposed_json(
    cluster: EntityIdentityCluster,
    members: tuple[PlannedProposedChange, ...],
    justification: IdentityMatchJustification,
    *,
    preview_id: str,
    decision_ids: list[str],
    record_mapping: dict[str, str],
) -> dict[str, JsonValue]:
    member_evidence = tuple(
        sorted(
            (item.evidence for item in justification.evidence),
            key=lambda item: (
                item.location.text_view_id,
                item.location.start_char,
                item.location.end_char,
            ),
        )
    )
    if cluster.record_type == "Actor":
        records = tuple(
            Actor.model_validate_json(_canonical_json(item.proposed_json["record"]))
            for item in members
        )
        record = Actor(
            id=cluster.record_id,
            name=cluster.preferred_name,
            role_names=tuple(sorted({role for item in records for role in item.role_names})),
            organization_ids=_reconciled_reference_ids(
                (organization_id for item in records for organization_id in item.organization_ids),
                record_mapping,
            ),
        )
    else:
        organization_type = (
            cluster.observed_organization_types[0]
            if len(cluster.observed_organization_types) == 1
            else None
        )
        record = Organization(
            id=cluster.record_id,
            name=cluster.preferred_name,
            organization_type=organization_type,
        )
    record_json = cast(
        dict[str, JsonValue], record.model_dump(mode="json", exclude={"created_at", "updated_at"})
    )
    return cast(
        dict[str, JsonValue],
        {
            "record_type": cluster.record_type,
            "stable_label": cluster.record_id,
            "record": record_json,
            "evidence": cast(JsonValue, member_evidence[0].model_dump(mode="json")),
            "identity_reconciliation": {
                "preview_id": preview_id,
                "cluster_id": cluster.id,
                "justification_id": cluster.justification_id,
                "decision_ids": decision_ids,
                "member_proposed_change_ids": list(cluster.member_proposed_change_ids),
                "member_record_ids": list(cluster.member_record_ids),
                "mention_evidence": [
                    cast(JsonValue, item.model_dump(mode="json")) for item in member_evidence
                ],
                "member_hybrid_lineage": [
                    {
                        "proposed_change_id": item.proposed_change_id,
                        "hybrid_lineage": item.hybrid_lineage,
                    }
                    for item in justification.evidence
                ],
                "observed_names": list(cluster.observed_names),
                "observed_organization_types": list(cluster.observed_organization_types),
            },
        },
    )


def _reference_rewrites(
    reference_ids: Iterable[str], record_mapping: Mapping[str, str]
) -> dict[str, str]:
    """Record the actual identity changes for the references in one proposal."""
    return {
        record_id: record_mapping[record_id]
        for record_id in reference_ids
        if record_id in record_mapping and record_mapping[record_id] != record_id
    }


def _validate_authored_quote_parent_membership(plans: tuple[ParagraphProposalPlan, ...]) -> None:
    """The ordinary batch must actually contain the verified prior carrier and member."""
    by_id = {plan.id: plan for plan in plans}
    for plan in plans:
        for change in plan.proposed_changes:
            lineage = change.proposed_json.get("hybrid_lineage")
            if (
                not isinstance(lineage, dict)
                or "authored_quote_complete_proposition_id" not in lineage
            ):
                continue
            prior_id = lineage.get("authored_quote_prior_plan_id")
            prior = by_id.get(prior_id) if isinstance(prior_id, str) else None
            if (
                prior is None
                or prior.id == plan.id
                or prior.paragraph_node_id != lineage.get("authored_quote_prior_node_id")
                or prior.representation_id != plan.representation_id
            ):
                raise ValueError("HP-9 authored quote lacks its exact prior paragraph plan.")
            subject = next(
                (
                    item
                    for item in prior.proposed_changes
                    if item.id == lineage.get("authored_quote_prior_subject_proposal_id")
                ),
                None,
            )
            event = next(
                (
                    item
                    for item in prior.proposed_changes
                    if item.id == lineage.get("authored_quote_prior_event_proposal_id")
                ),
                None,
            )
            claim = ProposedAssertion.model_validate_json(
                _canonical_json(change.proposed_json["record"])
            )
            if (
                subject is None
                or event is None
                or subject.proposed_json.get("record_type") not in {"Actor", "Organization"}
                or subject.proposed_json.get("stable_label") != claim.subject_entity_id
                or not isinstance(
                    subject_lineage := subject.proposed_json.get("hybrid_lineage"), dict
                )
                or subject_lineage.get("mention_candidate_id")
                != lineage.get("subject_candidate_id")
                or event.proposed_json.get("record_type") != "Event"
                or not isinstance(event_lineage := event.proposed_json.get("hybrid_lineage"), dict)
                or event_lineage.get("source_grounded_event_id")
                != lineage.get("source_grounded_event_id")
                or (subject.source_id, subject.document_id)
                != (change.source_id, change.document_id)
                or (event.source_id, event.document_id) != (change.source_id, change.document_id)
            ):
                raise ValueError(
                    "HP-9 authored quote differs from its exact earlier carrier and subject."
                )


def _rewrite_non_entity_proposal(
    change: PlannedProposedChange,
    record_mapping: dict[str, str],
    preview_id: str,
) -> dict[str, JsonValue]:
    proposed = cast(dict[str, JsonValue], json.loads(_canonical_json(change.proposed_json)))
    record_type = proposed.get("record_type")
    record = proposed.get("record")
    if not isinstance(record, dict):
        raise ValueError("HP-9 non-entity proposal is missing its record body.")
    if record_type == "Event":
        event = Event.model_validate_json(_canonical_json(record))
        referenced_ids = (*event.participant_actor_ids, *event.participant_organization_ids)
        applied_mapping = _reference_rewrites(referenced_ids, record_mapping)
        event = event.model_copy(
            update={
                "participant_actor_ids": _reconciled_reference_ids(
                    event.participant_actor_ids, applied_mapping
                ),
                "participant_organization_ids": _reconciled_reference_ids(
                    event.participant_organization_ids, applied_mapping
                ),
            }
        )
        proposed["record"] = cast(
            JsonValue, event.model_dump(mode="json", exclude={"created_at", "updated_at"})
        )
    elif record_type == "Assertion":
        assertion = ProposedAssertion.model_validate_json(_canonical_json(record))
        referenced_ids = (
            record_id
            for record_id in (assertion.subject_entity_id, assertion.object_entity_id)
            if record_id is not None
        )
        applied_mapping = _reference_rewrites(referenced_ids, record_mapping)
        update: dict[str, object] = {
            "subject_entity_id": (
                applied_mapping.get(assertion.subject_entity_id, assertion.subject_entity_id)
                if assertion.subject_entity_id is not None
                else None
            ),
            "object_entity_id": (
                applied_mapping.get(assertion.object_entity_id, assertion.object_entity_id)
                if assertion.object_entity_id is not None
                else None
            ),
        }
        rewritten = assertion.model_copy(update=update)
        if applied_mapping:
            assertion_id = _id(
                "ast",
                rewritten.subject_entity_id or _canonical_json(rewritten.subject_value),
                rewritten.relation_label,
                rewritten.object_entity_id or _canonical_json(rewritten.object_value),
                _canonical_json(rewritten.qualifiers),
                *rewritten.evidence_target_ids,
            )
            rewritten = rewritten.model_copy(update={"id": assertion_id})
        proposed["record"] = cast(JsonValue, rewritten.model_dump(mode="json", exclude_none=True))
        proposed["stable_label"] = rewritten.id
    else:
        raise ValueError(f"HP-9 does not support proposal record type: {record_type}")
    proposed["identity_reconciliation"] = {
        "preview_id": preview_id,
        "parent_proposed_change_id": change.id,
        "rewritten_record_ids": dict(sorted(applied_mapping.items())),
    }
    return proposed


def document_proposed_change_id(
    provenance_activity_id: str, proposed_json: dict[str, JsonValue]
) -> str:
    """Derive the immutable HP9 content ID from its original body and Activity."""
    return _id("pcg", provenance_activity_id, _canonical_json(proposed_json))


def _document_planned_change(
    provenance_activity_id: str,
    parent: PlannedProposedChange,
    proposed_json: dict[str, JsonValue],
) -> PlannedProposedChange:
    return PlannedProposedChange(
        id=document_proposed_change_id(provenance_activity_id, proposed_json),
        proposed_json=proposed_json,
        source_id=parent.source_id,
        document_id=parent.document_id,
        provenance_activity_id=provenance_activity_id,
    )


def _validate_selector(
    evidence: ProposalEvidenceSelector,
    bundle: DocumentRepresentationBundle,
) -> None:
    location = evidence.location
    if location.representation_id != bundle.representation.id:
        raise ValueError("HP-9 proposal evidence references a foreign representation.")
    view = next((item for item in bundle.text_views if item.id == location.text_view_id), None)
    if view is None or location.end_char > len(view.text):
        raise ValueError("HP-9 proposal evidence text selector is invalid.")
    if view.text[location.start_char : location.end_char] != evidence.exact_text:
        raise ValueError("HP-9 proposal evidence exact text does not replay.")
    if (
        view.text[max(0, location.start_char - len(evidence.prefix_text)) : location.start_char]
        != evidence.prefix_text
    ):
        raise ValueError("HP-9 proposal evidence prefix does not replay.")
    if (
        view.text[location.end_char : location.end_char + len(evidence.suffix_text)]
        != evidence.suffix_text
    ):
        raise ValueError("HP-9 proposal evidence suffix does not replay.")
    nodes = {item.id: item for item in bundle.nodes}
    for node_id in location.node_ids:
        node = nodes.get(node_id)
        if (
            node is None
            or node.text_view_id != location.text_view_id
            or node.start_char > location.start_char
            or node.end_char < location.end_char
        ):
            raise ValueError("HP-9 proposal evidence node selector is invalid.")


def _canonical_json(value: JsonValue) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _content_id(prefix: str, payload: JsonValue) -> str:
    return _id(prefix, _canonical_json(payload))


def _id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256("\x1f".join(parts).encode()).hexdigest()
    return f"{prefix}_{digest[:24]}"


def _ordered_distinct(label: str, values: tuple[str, ...]) -> None:
    if values != tuple(sorted(set(values))):
        raise ValueError(f"HP-9 {label} must be ordered and distinct.")


def _distinct(label: str, values: tuple[str, ...]) -> None:
    if len(set(values)) != len(values):
        raise ValueError(f"HP-9 {label} must be distinct.")


def _document_record_payload(
    record: DocumentEntityReconciliationPreview | ReconciledDocumentProposalPlan,
    *,
    omit_id: bool = False,
) -> dict[str, JsonValue]:
    """Project the top-level scalar and record lists without recursive aggregate serialization.

    This is the same per-record JSON used to build the immutable document IDs.
    Individual typed records still own their canonical serialization.
    """
    payload: dict[str, JsonValue] = {}
    for field_name in type(record).model_fields:
        if omit_id and field_name == "id":
            continue
        value: object = getattr(record, field_name)
        if field_name == "graph_identity_proof" and value is None:
            continue  # historical v2 canonical payload did not have this field
        if isinstance(value, BaseModel):
            payload[field_name] = cast(JsonValue, value.model_dump(mode="json"))
        elif isinstance(value, tuple):
            payload[field_name] = [
                cast(JsonValue, item.model_dump(mode="json"))
                if isinstance(item, BaseModel)
                else cast(JsonValue, item)
                for item in cast(tuple[object, ...], value)
            ]
        else:
            payload[field_name] = cast(JsonValue, value)
    return payload


def _parse_canonical[ModelT: DocumentEntityReconciliationPreview | ReconciledDocumentProposalPlan](
    payload: bytes, model: type[ModelT], label: str
) -> ModelT:
    try:
        parsed = model.model_validate_json(payload)
    except (ValueError, json.JSONDecodeError) as error:
        raise ValueError(f"{label} is not valid JSON.") from error
    if (_canonical_json(_document_record_payload(parsed)) + "\n").encode() != payload:
        raise ValueError(f"{label} does not use canonical encoding.")
    return parsed
