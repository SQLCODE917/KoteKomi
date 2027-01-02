"""Run-specific immutable provisional changes bound to a committed paragraph."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Annotated, Literal, Protocol, Self, cast

from kotekomi_domain import (
    AttributionBasis,
    DocumentRepresentationBundle,
    EpistemicScope,
    Event,
    EventMention,
    EvidenceTarget,
    EvidenceValidationAttemptStatus,
    ProposedAssertion,
    canonical_evidence_target_digest,
)
from kotekomi_domain.models import JsonValue
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.accepted_graph_base import (
    AcceptedGraphBase,
    AcceptedGraphBaseArchive,
    PinnedIdentityReadLedger,
    load_accepted_graph_base,
)
from kotekomi_application.direct_source_event import (
    native_addressed_report_arguments,
    native_literal_object_participants,
)
from kotekomi_application.document_entity_reconciliation import (
    GRAPH_IDENTITY_RECONCILIATION_POLICY_ID,
    DirectEventSubjectBinding,
    GraphIdentityComponent,
    GraphIdentityMember,
    GraphIdentityReconciliationProof,
    ProposalEvidenceSelector,
    VerifiedGraphIdentityAuthority,
    bind_direct_event_subject,
)
from kotekomi_application.hybrid_document_orchestration import (
    HybridParagraphStageRecord,
    HybridParagraphStatus,
    HybridStageId,
    IngestionParagraphCheckpoint,
    ValidatedHybridParagraphReceipt,
    bind_paragraph_context,
    canonical_hybrid_paragraph_receipt_bytes,
    load_hybrid_pipeline_policy_manifest,
    named_source_policy,
    verify_authored_quote_prefix,
    verify_late_named_source_judgments,
)
from kotekomi_application.hybrid_document_references import (
    MAX_NAMED_SOURCE_JUDGMENTS,
    NAMED_SOURCE_CONTEXT_POLICY_ID,
    HybridReferencePreview,
    LateNamedSourceScope,
    NamedSourceContextCandidate,
    NamedSourceContextPacket,
    NamedSourceContextPolicyId,
    NamedSourceJudgmentEvidence,
)
from kotekomi_application.hybrid_entity_grounding import HybridEntityGroundingPreview
from kotekomi_application.hybrid_event_semantics import (
    DirectEventAssessment,
    HybridEventSemanticsPreview,
)
from kotekomi_application.hybrid_event_semantics_preview import (
    VerifiedNativeDirectSource,
    hybrid_event_evidence_attempt_id,
)
from kotekomi_application.hybrid_event_triggers import HybridEventTriggerPreview
from kotekomi_application.hybrid_mention_interpretation import HybridExtractionPreview
from kotekomi_application.hybrid_proposed_changes import (
    HybridProposalPlan,
    pinned_text_evidence_selector,
)
from kotekomi_application.hybrid_standing_facts import (
    HYBRID_STANDING_FACT_EVIDENCE_VALIDATOR,
    QualifiedStandingFactMember,
    StandingFactPlan,
    build_standing_fact_assertion,
    qualified_standing_fact_members,
)
from kotekomi_application.ingestion_inspection_reader import (
    RunningInspectionLedger,
    load_committed_paragraph_receipt_bindings,
)
from kotekomi_application.ingestion_observability import IngestionObservabilityArchive
from kotekomi_application.local_identity_projection import (
    LocalIdentityAppend,
    LocalIdentityAuthority,
    LocalIdentityFold,
    LocalIdentityMention,
    LocalIdentityProjection,
    apply_late_named_identity,
    exact_source_local_mention,
    source_local_named_ranges,
)
from kotekomi_application.named_source_context import NamedSourceContextIndex
from kotekomi_application.ports import ArchivePutOutcome
from kotekomi_application.record_serialization import canonical_record_json
from kotekomi_application.source_ranges import SourceRange

_SHA256 = r"^[a-f0-9]{64}$"


class GraphDeltaStageReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    stage: HybridParagraphStageRecord
    trace_ids: tuple[str, ...]


class GraphDraftRecordReference(BaseModel):
    """Exact typed plan reference; the receipt remains the original record authority."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    proposal_id: str
    record_type: str
    record_id: str


class ProvisionalEventDraft(BaseModel):
    """Source-grounded current planned Event node, never an accepted Event."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    proposal_id: str
    event_id: str
    source_grounded_event_id: str
    mentions: tuple[EventMention, ...]
    status: Literal["candidate"] = "candidate"


class ProvisionalQualifiedSubjectEdge(BaseModel):
    """Exact source-bound qualified subject before HP9 or human review."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    id: str
    event_id: str
    event_mention_id: str
    source_grounded_event_id: str
    complete_proposition_id: str
    subject_mention_id: str
    subject_provisional_entity_id: str
    relation_label: str
    subject_proposal_id: str
    event_proposal_id: str
    assertion_proposal_id: str
    support_evidence_target_id: str
    support_validation_attempt_id: str
    role_reference_decision_ids: tuple[str, ...]
    source_citation_reference_ids: tuple[str, ...]
    status: Literal["qualified_pending"] = "qualified_pending"


class QualifiedSourceParticipant(BaseModel):
    """Qualified source role, without any implicit accepted identity or edge."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    id: str
    span: SourceRange
    mention_id: str | None
    provisional_entity_id: str | None
    proposal_id: str | None
    identity_authority: LocalIdentityAuthority | None
    binding_status: Literal["exact_occurrence", "identity_held"]


class QualifiedReportedContent(BaseModel):
    """Exact governed content; its Event candidate is not a realized fact."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    span: SourceRange
    predicate: SourceRange
    modality_expression: SourceRange | None
    time_expression: SourceRange | None
    source_grounded_event_candidate_id: str | None
    status: Literal["reported_not_independently_asserted"] = "reported_not_independently_asserted"


class QualifiedAddressedReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    subject_edge_id: str
    recipient: QualifiedSourceParticipant
    content: QualifiedReportedContent
    predicate_argument_trace_id: str
    linguistic_trace_id: str


class QualifiedEventNeighborhood(BaseModel):
    """Source-bound literal roles of one qualified Event at its original commit.

    Ranges are absolute logical TextView offsets within the retained source
    context. This read projection is not an accepted or later reviewed graph.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    subject_edge_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    literal_assertion_proposal_id: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    literal_event_proposal_id: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    literal_support_evidence_target_id: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    complete_proposition_id: str
    assessment_preview_id: str
    source_context: ProposalEvidenceSelector
    subject_expression: SourceRange | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    predicate_expression: SourceRange
    literal_object: SourceRange
    time: SourceRange | None
    manner: SourceRange | None
    purpose: SourceRange | None = Field(default=None, exclude_if=lambda value: value is None)
    addressed_report: QualifiedAddressedReport | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    object_participants: tuple[QualifiedSourceParticipant, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    epistemic_scope: EpistemicScope
    attribution_basis: AttributionBasis
    polarity: Literal["affirmed"] = "affirmed"
    modality: Literal["actual"] = "actual"
    status: Literal["qualified_pending"] = "qualified_pending"

    @model_validator(mode="after")
    def validate_subject_authority(self) -> Self:
        literal = self.literal_assertion_proposal_id is not None
        if (
            literal != (self.literal_support_evidence_target_id is not None)
            or literal != (self.literal_event_proposal_id is not None)
            or literal == (self.subject_edge_id is not None)
            or (
                literal
                and (
                    self.subject_expression is None
                    or self.addressed_report is not None
                    or self.object_participants
                )
            )
        ):
            raise ValueError("Qualified source statement requires one exact subject authority.")
        return self

    @property
    def literal_participant_roles(
        self,
    ) -> tuple[tuple[QualifiedSourceParticipant, Literal["object", "recipient"]], ...]:
        """Keep the exact addressed role distinct from other named literal participants."""
        participants: tuple[
            tuple[QualifiedSourceParticipant, Literal["object", "recipient"]], ...
        ] = tuple((participant, "object") for participant in self.object_participants)
        if self.addressed_report is not None:
            return (*participants, (self.addressed_report.recipient, "recipient"))
        return participants


class QualifiedQuoteEvidence(BaseModel):
    """One separately verified source role of a cross-paragraph report."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    evidence_target_id: str
    validation_attempt_id: str
    source_context: ProposalEvidenceSelector


class QualifiedAuthoredQuoteNeighborhood(BaseModel):
    """Original committed outer report, not a qualified proposition inside its quote."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    subject_edge_id: str
    event_id: str
    event_mention_id: str
    source_grounded_event_id: str
    complete_proposition_id: str
    subject_mention_id: str
    subject_provisional_entity_id: str
    subject_proposal_id: str
    event_proposal_id: str
    assertion_proposal_id: str
    relation_label: str
    assessment_preview_id: str
    prior_receipt_id: str
    quote_receipt_id: str
    carrier: QualifiedQuoteEvidence
    quote: QualifiedQuoteEvidence
    subject_expression: SourceRange
    predicate_expression: SourceRange
    literal_object: SourceRange
    source_citation_reference_ids: tuple[str, ...]
    epistemic_scope: EpistemicScope
    attribution_basis: AttributionBasis
    polarity: Literal["affirmed"] = "affirmed"
    modality: Literal["actual"] = "actual"
    status: Literal["qualified_pending"] = "qualified_pending"


class QualifiedStandingFactEndpoint(BaseModel):
    """An exact literal or a source-local entity occurrence, never a guessed alias."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    span: SourceRange
    mention_id: str | None
    record_id: str | None
    provisional_entity_id: str | None
    binding_status: Literal["literal", "exact_occurrence", "identity_held"]


class QualifiedStandingFactNeighborhood(BaseModel):
    """Original committed HP10 standing report, not a later accepted relationship."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    assertion_proposal_id: str
    complete_proposition_id: str
    qualification_id: str
    proposition_decision_id: str
    draft_id: str
    source_plan_id: str
    relation_label: str
    subject: QualifiedStandingFactEndpoint
    object: QualifiedStandingFactEndpoint
    relation_expression: SourceRange | None
    role_title: SourceRange | None
    evidence_target_id: str
    evidence_validation_attempt_id: str
    source_context: ProposalEvidenceSelector
    epistemic_scope: EpistemicScope
    attribution_basis: AttributionBasis
    status: Literal["qualified_pending"] = "qualified_pending"


type CommittedGraphDeltaVersion = Literal[
    "committed_graph_delta_v1",
    "committed_graph_delta_v2",
    "committed_graph_delta_v3",
    "committed_graph_delta_v4",
]


class CommittedGraphDelta(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    schema_version: CommittedGraphDeltaVersion = "committed_graph_delta_v2"
    ingestion_run_id: str
    base_sha256: Annotated[str, Field(pattern=_SHA256)]
    previous_delta_sha256: Annotated[str, Field(pattern=_SHA256)] | None
    source_id: str
    document_id: str
    identity: LocalIdentityAppend
    receipt_status: HybridParagraphStatus
    gap_reasons: tuple[str, ...]
    stages: tuple[GraphDeltaStageReference, ...]
    proposal_plan_id: str | None
    proposal_plan_stage: HybridStageId | None
    planned_records: tuple[GraphDraftRecordReference, ...]
    event_drafts: tuple[ProvisionalEventDraft, ...]
    qualified_subject_edges: tuple[ProvisionalQualifiedSubjectEdge, ...]
    qualified_addressed_reports: tuple[QualifiedAddressedReport, ...] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    late_named_identity: tuple[NamedSourceJudgmentEvidence, ...] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def validate_report_version(self) -> Self:
        reports = self.qualified_addressed_reports
        if (self.schema_version == "committed_graph_delta_v4") != (
            self.late_named_identity is not None
        ):
            raise ValueError("Graph delta late named identity requires its exact current version.")
        if self.late_named_identity is not None and (
            len(self.late_named_identity) > 1
            or any(e.packet.late_scope is None for e in self.late_named_identity)
        ):
            raise ValueError("Graph delta malformed late named identity evidence.")
        if self.schema_version not in (
            "committed_graph_delta_v3",
            "committed_graph_delta_v4",
        ) and any(r.qualified_role_alias is not None for r in self.identity.redirects):
            raise ValueError("Legacy graph delta cannot declare qualified role identity redirects.")
        if self.schema_version == "committed_graph_delta_v1":
            if reports is not None:
                raise ValueError("Legacy graph delta cannot declare addressed report connections.")
            return self
        if reports is None:
            raise ValueError("Current graph delta requires its addressed report connections.")
        subject_ids = {edge.id for edge in self.qualified_subject_edges}
        if (
            len({report.subject_edge_id for report in reports}) != len(reports)
            or len({report.recipient.id for report in reports}) != len(reports)
            or any(report.subject_edge_id not in subject_ids for report in reports)
        ):
            raise ValueError("Graph delta report connection differs from its exact subject edge.")
        return self


class CommittedGraphPrefix(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    ingestion_run_id: str
    base_sha256: str
    base: AcceptedGraphBase
    delta_sha256s: tuple[str, ...]
    deltas: tuple[CommittedGraphDelta, ...]
    identities: LocalIdentityProjection
    qualified_event_neighborhoods: tuple[QualifiedEventNeighborhood, ...]
    qualified_authored_quote_neighborhoods: tuple[QualifiedAuthoredQuoteNeighborhood, ...] = ()
    qualified_standing_fact_neighborhoods: tuple[QualifiedStandingFactNeighborhood, ...] = ()


class CommittedGraphArchive(AcceptedGraphBaseArchive, IngestionObservabilityArchive, Protocol):
    def put_committed_graph_delta(
        self, delta: CommittedGraphDelta, payload: bytes, expected_sha256: str
    ) -> ArchivePutOutcome: ...
    def read_committed_graph_delta(self, sha256: str) -> bytes: ...


class CommittedGraphLedger(RunningInspectionLedger, Protocol):
    def save_ingestion_paragraph_checkpoint(
        self, checkpoint: IngestionParagraphCheckpoint, *, representation_id: str
    ) -> None: ...


def canonical_committed_graph_delta_bytes(delta: CommittedGraphDelta) -> bytes:
    return canonical_record_json(delta).encode()


def committed_graph_delta_from_bytes(payload: bytes) -> CommittedGraphDelta:
    delta = CommittedGraphDelta.model_validate_json(payload)
    if canonical_committed_graph_delta_bytes(delta) != payload:
        raise ValueError("Committed graph delta is not its exact canonical encoding.")
    return delta


@dataclass(frozen=True)
class _PreparedParagraphIdentity:
    checkpoint: IngestionParagraphCheckpoint
    validated: ValidatedHybridParagraphReceipt
    source_id: str
    previous_delta_sha256: str | None
    identity: LocalIdentityAppend
    qualified_facts: tuple[QualifiedStandingFactMember, ...]
    late_packet: NamedSourceContextPacket | None


class CommittedGraphFold:
    """Single run-owned provisional cursor and indexed identity fold."""

    def __init__(
        self,
        ingestion_run_id: str,
        base_sha256: str,
        base: AcceptedGraphBase,
        *,
        expected_source_id: str | None = None,
        expected_document_id: str | None = None,
        expected_representation_id: str | None = None,
    ) -> None:
        self._run_id = ingestion_run_id
        self._base_sha256 = base_sha256
        self._base = base
        self._identities = LocalIdentityFold(ingestion_run_id, PinnedIdentityReadLedger(base))
        self._digests: list[str] = []
        self._deltas: list[CommittedGraphDelta] = []
        self._qualified_event_neighborhoods: list[QualifiedEventNeighborhood] = []
        self._qualified_authored_quote_neighborhoods: list[QualifiedAuthoredQuoteNeighborhood] = []
        self._qualified_standing_fact_neighborhoods: list[QualifiedStandingFactNeighborhood] = []
        self._prepared_neighborhoods: (
            tuple[
                CommittedGraphDelta,
                tuple[QualifiedEventNeighborhood, ...],
                tuple[QualifiedAuthoredQuoteNeighborhood, ...],
                tuple[QualifiedStandingFactNeighborhood, ...],
            ]
            | None
        ) = None
        self._document_scope: tuple[str, str] | None = None
        self._named_context: NamedSourceContextIndex | None = None
        self._prepared_identity: _PreparedParagraphIdentity | None = None
        self._prepared_named: (
            tuple[LocalIdentityAppend, tuple[NamedSourceContextCandidate, ...]] | None
        ) = None
        self._expected_scope = (
            expected_source_id,
            expected_document_id,
            expected_representation_id,
        )

    def enable_named_source_context(
        self, policy_id: NamedSourceContextPolicyId = NAMED_SOURCE_CONTEXT_POLICY_ID
    ) -> None:
        if self._deltas:
            raise ValueError("Named context mode must be pinned before the first paragraph.")
        self._named_context = NamedSourceContextIndex(policy_id)

    def named_source_context_packet(
        self,
        preview: HybridExtractionPreview,
        preview_sha256: str,
        bundle: DocumentRepresentationBundle,
        ordinal: int,
        source_id: str,
    ) -> NamedSourceContextPacket | None:
        if self._named_context is None:
            return None
        if ordinal != len(self._deltas):
            raise ValueError("Named source context requires the next committed source ordinal.")
        return self._named_context.packet(
            preview,
            preview_sha256,
            bundle,
            ordinal,
            has_exact_authority=lambda span: self._identities.has_exact_actor_authority(
                source_id, bundle, span
            ),
        )

    def _prepare_identity(
        self,
        checkpoint: IngestionParagraphCheckpoint,
        validated: ValidatedHybridParagraphReceipt,
        source_id: str,
    ) -> _PreparedParagraphIdentity:
        receipt = validated.receipt
        quote = receipt.context_packet.authored_quote if receipt.context_packet else None
        last = self._deltas[-1].identity if self._deltas else None
        verify_authored_quote_prefix(
            quote, (last.paragraph_node_id, last.receipt_id, last.receipt_sha256) if last else None
        )
        hp2 = validated.stage_outputs.get(HybridStageId.HP2_REFERENCES)
        named = hp2.named_source_context if isinstance(hp2, HybridReferencePreview) else None
        if self._named_context is not None:
            hp1 = validated.stage_outputs.get(HybridStageId.HP1_MENTIONS)
            digest = receipt.stages[0].output_sha256
            if not isinstance(hp1, HybridExtractionPreview) or digest is None:
                raise ValueError("Named source context lacks the exact HP1 proof.")
            expected = self.named_source_context_packet(
                hp1,
                digest,
                validated.bundle,
                checkpoint.ordinal,
                source_id,
            )
            expected_binding = bind_paragraph_context(
                receipt.input_fingerprint,
                expected.semantic_packet_sha256 if expected is not None else None,
                quote,
            )
            if named != expected or receipt.context_packet != expected_binding:
                raise ValueError(
                    "Named source context differs from the exact committed source prefix."
                )
        elif named is not None:
            raise ValueError("Named source context requires its pinned policy.")
        plan = validated.stage_outputs.get(HybridStageId.HP10_STANDING_FACTS)
        qualified_facts = (
            qualified_standing_fact_members(plan) if isinstance(plan, StandingFactPlan) else ()
        )
        identity = self._identities.prepare(
            validated,
            checkpoint.receipt_sha256,
            ordinal=checkpoint.ordinal,
            named_context_verified=self._named_context is not None,
            qualified_facts=qualified_facts,
        )
        late_packet = None
        if validated.late_named_identity_enabled:
            if self._named_context is None:
                raise ValueError("Late named identity requires the pinned existing named context.")
            if isinstance(hp2, HybridReferencePreview):
                hp1 = validated.stage_outputs.get(HybridStageId.HP1_MENTIONS)
                digest = receipt.stages[0].output_sha256
                if not isinstance(hp1, HybridExtractionPreview) or digest is None:
                    raise ValueError("Late named identity lacks exact current HP1.")
                earlier_targets: set[str] = (
                    {t.mention_id for t in named.targets} if named is not None else set()
                )
                excluded = (
                    earlier_targets
                    | {d.candidate_id for d in hp2.reference_decisions}
                    | {d.target_mention_id for d in hp2.named_source_decisions}
                    | set(hp2.named_source_overflow_mention_ids)
                )
                # Do not reopen an already established current identity/role anchor.
                # This also prevents late judgments from extending a same-packet redirect chain.
                current_candidates = self._named_context.prepare(
                    identity, validated, qualified_facts
                )
                excluded.update(
                    candidate.mention_id
                    for candidate in current_candidates
                    if candidate.qualified_roles
                )
                redirect_targets = {redirect.to_entity_id for redirect in identity.redirects}
                eligible = frozenset(
                    row.mention_id
                    for row in identity.mentions
                    if row.authority is LocalIdentityAuthority.PROVISIONAL
                    and row.occurrence.record_type == "Actor"
                    and row.mention_id not in excluded
                    and row.provisional_entity_id not in redirect_targets
                )
                scope = LateNamedSourceScope(
                    receipt_id=receipt.id,
                    receipt_sha256=checkpoint.receipt_sha256,
                    pre_identity_sha256=hashlib.sha256(
                        canonical_record_json(identity).encode()
                    ).hexdigest(),
                    accepted_base_sha256=self._base_sha256,
                    previous_delta_sha256=self._digests[-1] if self._digests else None,
                    remaining_judgments=MAX_NAMED_SOURCE_JUDGMENTS
                    - len(hp2.named_source_decisions),
                )
                late_packet = self._named_context.packet(
                    hp1,
                    digest,
                    validated.bundle,
                    checkpoint.ordinal,
                    late_scope=scope,
                    earlier_current=current_candidates,
                    late_eligible_ids=eligible,
                )
        return _PreparedParagraphIdentity(
            checkpoint,
            validated,
            source_id,
            self._digests[-1] if self._digests else None,
            identity,
            qualified_facts,
            late_packet,
        )

    def prepare_late_named_identity(
        self,
        checkpoint: IngestionParagraphCheckpoint,
        validated: ValidatedHybridParagraphReceipt,
        source_id: str,
    ) -> NamedSourceContextPacket | None:
        """Prepare one exact checked current receipt before its optional bounded judgment."""
        receipt = validated.receipt
        if (
            not validated.late_named_identity_enabled
            or checkpoint.ordinal != len(self._deltas)
            or checkpoint.ingestion_run_id != self._run_id
            or checkpoint.receipt_id != receipt.id
            or checkpoint.paragraph_node_id != validated.node.id
            or hashlib.sha256(canonical_hybrid_paragraph_receipt_bytes(receipt)).hexdigest()
            != checkpoint.receipt_sha256
            or any(
                expected is not None and actual != expected
                for expected, actual in zip(
                    self._expected_scope,
                    (
                        source_id,
                        validated.bundle.representation.document_id,
                        receipt.representation_id,
                    ),
                    strict=True,
                )
            )
        ):
            raise ValueError(
                "Late named identity requires the exact checked current source receipt."
            )
        prepared = self._prepare_identity(checkpoint, validated, source_id)
        self._prepared_identity = prepared
        return prepared.late_packet

    def prepare(
        self,
        checkpoint: IngestionParagraphCheckpoint,
        validated: ValidatedHybridParagraphReceipt,
        *,
        source_id: str,
        ledger: CommittedGraphLedger,
        schema_version: CommittedGraphDeltaVersion | None = None,
        late_named_evidence: NamedSourceJudgmentEvidence | None = None,
        archive: CommittedGraphArchive | None = None,
    ) -> CommittedGraphDelta:
        receipt = validated.receipt
        if schema_version is None:
            schema_version = (
                "committed_graph_delta_v4"
                if validated.late_named_identity_enabled
                else "committed_graph_delta_v3"
                if validated.qualified_role_identity_enabled
                else "committed_graph_delta_v2"
            )
        if (schema_version == "committed_graph_delta_v4") != validated.late_named_identity_enabled:
            raise ValueError(
                "Graph delta version differs from its pinned late named identity policy."
            )
        if (
            schema_version in ("committed_graph_delta_v3", "committed_graph_delta_v4")
        ) != validated.qualified_role_identity_enabled:
            raise ValueError(
                "Graph delta version differs from its pinned qualified role identity policy."
            )
        if (
            checkpoint.ingestion_run_id != self._run_id
            or checkpoint.receipt_id != receipt.id
            or checkpoint.paragraph_node_id != validated.node.id
        ):
            raise ValueError(
                "Graph delta requires the exact Run and validated paragraph checkpoint."
            )
        document_id = validated.bundle.representation.document_id
        actual_scope = (source_id, document_id, receipt.representation_id)
        if any(
            expected is not None and expected != actual
            for expected, actual in zip(self._expected_scope, actual_scope, strict=True)
        ):
            raise ValueError("Graph delta Source differs from its terminal IngestionRun.")
        if self._document_scope is not None and self._document_scope != (source_id, document_id):
            raise ValueError("Graph delta cannot mix foreign source scopes.")
        if self._document_scope is None:
            document = ledger.get_document(document_id)
            if document is None or (document.id, document.source_id) != (document_id, source_id):
                raise ValueError("Graph delta source differs from the validated Document.")
        if checkpoint.ordinal < len(self._deltas):
            prior = self._deltas[checkpoint.ordinal]
            identity = self._identities.prepare(
                validated, checkpoint.receipt_sha256, ordinal=checkpoint.ordinal
            )
            if prior.identity != identity or prior.schema_version != schema_version:
                raise ValueError("Repeated committed graph delta differs from its exact receipt.")
            return prior
        if checkpoint.ordinal != len(self._deltas):
            raise ValueError("Graph delta requires the next contiguous paragraph.")
        prepared = self._prepared_identity
        if (
            prepared is None
            or prepared.checkpoint != checkpoint
            or prepared.validated is not validated
            or prepared.source_id != source_id
            or prepared.previous_delta_sha256 != (self._digests[-1] if self._digests else None)
        ):
            prepared = self._prepare_identity(checkpoint, validated, source_id)
        identity = prepared.identity
        qualified_facts = prepared.qualified_facts
        expected_late = prepared.late_packet
        if (expected_late is None) != (late_named_evidence is None):
            raise ValueError(
                "Graph delta differs from its exact prepared late named identity packet."
            )
        if late_named_evidence is not None:
            if late_named_evidence.packet != expected_late or archive is None:
                raise ValueError(
                    "Graph delta differs from its exact prepared late named identity packet."
                )
            hp2 = validated.stage_outputs.get(HybridStageId.HP2_REFERENCES)
            if not isinstance(hp2, HybridReferencePreview):
                raise ValueError("Late named identity lacks exact HP2 evidence.")
            manifest = load_hybrid_pipeline_policy_manifest(receipt.policy_manifest_id, archive)
            verify_late_named_source_judgments(
                late_named_evidence, hp2, manifest, validated.bundle, ledger, archive
            )
            identity = apply_late_named_identity(identity, late_named_evidence)
        plan = validated.stage_outputs.get(HybridStageId.HP10_STANDING_FACTS)
        if self._named_context is not None:
            self._prepared_named = (
                identity,
                self._named_context.prepare(identity, validated, qualified_facts),
            )
        stages = tuple(
            GraphDeltaStageReference(
                stage=stage,
                trace_ids=_stage_trace_ids(validated.stage_outputs.get(stage.stage_id)),
            )
            for stage in receipt.stages
        )
        plan_stage = HybridStageId.HP10_STANDING_FACTS
        if not isinstance(plan, StandingFactPlan):
            plan = validated.stage_outputs.get(HybridStageId.HP7_PROPOSAL_PLAN)
            plan_stage = HybridStageId.HP7_PROPOSAL_PLAN
        planned, events = _draft_record_references(plan)
        semantics = validated.stage_outputs.get(HybridStageId.HP6_EVENT_SEMANTICS)
        edges, neighborhoods = _qualified_subject_edges(
            plan, identity, ledger, semantics, validated.native_direct_sources
        )
        quote_neighborhoods = _project_qualified_authored_quote_neighborhoods(
            plan, semantics, self._deltas[-1] if self._deltas else None, receipt.id, ledger
        )
        standing_neighborhoods = _project_qualified_standing_fact_neighborhoods(
            qualified_facts, identity, ledger
        )
        delta = CommittedGraphDelta(
            schema_version=schema_version,
            ingestion_run_id=self._run_id,
            base_sha256=self._base_sha256,
            previous_delta_sha256=self._digests[-1] if self._digests else None,
            source_id=source_id,
            document_id=document_id,
            identity=identity,
            receipt_status=receipt.status,
            gap_reasons=receipt.gap_reasons,
            stages=stages,
            proposal_plan_id=plan.id
            if isinstance(plan, (HybridProposalPlan, StandingFactPlan))
            else None,
            proposal_plan_stage=plan_stage
            if isinstance(plan, (HybridProposalPlan, StandingFactPlan))
            else None,
            planned_records=planned,
            event_drafts=events,
            qualified_subject_edges=edges,
            qualified_addressed_reports=(
                tuple(
                    row.addressed_report
                    for row in neighborhoods
                    if row.addressed_report is not None
                )
                if schema_version != "committed_graph_delta_v1"
                else None
            ),
            late_named_identity=((late_named_evidence,) if late_named_evidence is not None else ())
            if schema_version == "committed_graph_delta_v4"
            else None,
        )
        self._prepared_neighborhoods = (
            delta,
            neighborhoods,
            quote_neighborhoods,
            standing_neighborhoods,
        )
        return delta

    def apply(self, delta: CommittedGraphDelta, sha256: str) -> None:
        ordinal = delta.identity.ordinal
        if hashlib.sha256(canonical_committed_graph_delta_bytes(delta)).hexdigest() != sha256:
            raise ValueError("Graph delta digest differs from its exact bytes.")
        if delta.ingestion_run_id != self._run_id or delta.base_sha256 != self._base_sha256:
            raise ValueError("Graph delta belongs to a foreign Run or accepted base.")
        if ordinal < len(self._deltas):
            if delta != self._deltas[ordinal] or sha256 != self._digests[ordinal]:
                raise ValueError("Repeated committed graph delta differs from its exact bytes.")
            return
        if (
            ordinal != len(self._deltas)
            or delta.previous_delta_sha256 != (self._digests[-1] if self._digests else None)
            or (
                self._document_scope is not None
                and self._document_scope != (delta.source_id, delta.document_id)
            )
        ):
            raise ValueError("Graph delta must extend the exact committed source cursor.")
        if self._named_context is not None and (
            self._prepared_named is None or self._prepared_named[0] != delta.identity
        ):
            raise ValueError("Named source context requires its exact prepared committed receipt.")
        prepared = self._prepared_neighborhoods
        # A cross-parent report is derived from the verified receipt, not
        # serialized in v1 deltas. Applying unprepared bytes would omit it.
        if prepared is None or prepared[0] != delta:
            raise ValueError("Qualified Event neighborhood requires its exact prepared receipt.")
        self._identities.apply(delta.identity)
        if self._named_context is not None:
            assert self._prepared_named is not None
            self._named_context.apply(self._prepared_named[1])
            self._prepared_named = None
        self._document_scope = (delta.source_id, delta.document_id)
        self._digests.append(sha256)
        self._deltas.append(delta)
        self._qualified_event_neighborhoods.extend(prepared[1])
        self._qualified_authored_quote_neighborhoods.extend(prepared[2])
        self._qualified_standing_fact_neighborhoods.extend(prepared[3])
        self._prepared_neighborhoods = None
        self._prepared_identity = None

    def snapshot(self) -> CommittedGraphPrefix:
        identities = self._identities.snapshot().model_copy(
            update={"authority_view": "pinned_accepted_base"}
        )
        return CommittedGraphPrefix(
            ingestion_run_id=self._run_id,
            base_sha256=self._base_sha256,
            base=self._base,
            delta_sha256s=tuple(self._digests),
            deltas=tuple(self._deltas),
            identities=identities,
            qualified_event_neighborhoods=tuple(self._qualified_event_neighborhoods),
            qualified_authored_quote_neighborhoods=tuple(
                self._qualified_authored_quote_neighborhoods
            ),
            qualified_standing_fact_neighborhoods=tuple(
                self._qualified_standing_fact_neighborhoods
            ),
        )


def _stage_trace_ids(output: object) -> tuple[str, ...]:
    if isinstance(
        output,
        (
            HybridExtractionPreview,
            HybridReferencePreview,
            HybridEntityGroundingPreview,
            HybridEventTriggerPreview,
            HybridEventSemanticsPreview,
            HybridProposalPlan,
            StandingFactPlan,
        ),
    ):
        return tuple(trace.id for trace in output.traces)
    return ()


def _draft_record_references(
    plan: object,
) -> tuple[tuple[GraphDraftRecordReference, ...], tuple[ProvisionalEventDraft, ...]]:
    if not isinstance(plan, (HybridProposalPlan, StandingFactPlan)):
        return (), ()
    references: list[GraphDraftRecordReference] = []
    events: list[ProvisionalEventDraft] = []
    for change in plan.proposed_changes:
        body = change.proposed_json
        record_id, record_type = body.get("stable_label"), body.get("record_type")
        if not isinstance(record_id, str) or not isinstance(record_type, str):
            raise ValueError("Graph draft must identify its existing typed planned record.")
        references.append(
            GraphDraftRecordReference(
                proposal_id=change.id,
                record_type=record_type,
                record_id=record_id,
            )
        )
        if record_type != "Event":
            continue
        lineage = body.get("hybrid_lineage")
        source_event = (
            lineage.get("source_grounded_event_id") if isinstance(lineage, dict) else None
        )
        record = body.get("record")
        if not isinstance(source_event, str) or not isinstance(record, dict):
            raise ValueError("Event draft lacks exact source-grounded planned proof.")
        event = Event.model_validate_json(json.dumps(cast(dict[str, JsonValue], record)))
        if event.id != record_id or not event.mentions:
            raise ValueError("Event draft differs from its exact planned source mentions.")
        events.append(
            ProvisionalEventDraft(
                proposal_id=change.id,
                event_id=event.id,
                source_grounded_event_id=source_event,
                mentions=event.mentions,
            )
        )
    return tuple(references), tuple(events)


def _qualified_subject_edges(
    plan: object,
    identity: LocalIdentityAppend,
    ledger: CommittedGraphLedger,
    semantics: object,
    native_sources: tuple[VerifiedNativeDirectSource, ...],
) -> tuple[tuple[ProvisionalQualifiedSubjectEdge, ...], tuple[QualifiedEventNeighborhood, ...]]:
    if not isinstance(plan, StandingFactPlan):
        return (), ()
    # The same already validated HP10 member occurrences as the identity fold;
    # no new name or selector task and no canonical HP9 mapping yet.
    members = {row.occurrence.proposed_change_id: row for row in identity.mentions}
    occurrences = {key: row.occurrence for key, row in members.items()}
    edges: list[ProvisionalQualifiedSubjectEdge] = []
    neighborhoods: list[QualifiedEventNeighborhood] = []
    assessments = (
        {item.proposition.id: item for item in semantics.direct_assessments}
        if isinstance(semantics, HybridEventSemanticsPreview)
        else {}
    )
    native_by_proposition = {source.complete_proposition_id: source for source in native_sources}
    if len(native_by_proposition) != len(native_sources):
        raise ValueError("Qualified Event graph repeats an exact verified native source.")
    for parent in plan.proposed_changes:
        lineage = parent.proposed_json.get("hybrid_lineage")
        if (
            parent.proposed_json.get("record_type") != "Assertion"
            or not isinstance(lineage, dict)
            or "direct_event_complete_proposition_id" not in lineage
        ):
            continue
        binding = bind_direct_event_subject(plan, parent, occurrences, ledger)
        assessment = assessments.get(binding.complete_proposition_id)
        if (
            assessment is None
            or not isinstance(semantics, HybridEventSemanticsPreview)
            or lineage.get("hp6_preview_id") != semantics.id
        ):
            raise ValueError("Qualified Event neighborhood lacks its verified HP-6 assessment.")
        if binding.subject is None:
            neighborhoods.append(
                _project_qualified_event_neighborhood(
                    None,
                    binding,
                    assessment,
                    semantics,
                    native_by_proposition.get(binding.complete_proposition_id),
                    identity,
                    ledger,
                    literal_assertion_proposal_id=parent.id,
                )
            )
            continue
        subject = members[binding.subject.proposed_change_id]
        mention = binding.event.mentions[0]
        edge = ProvisionalQualifiedSubjectEdge(
            id=_qualified_edge_id(mention.id, binding.complete_proposition_id, subject.mention_id),
            event_id=binding.event.id,
            event_mention_id=mention.id,
            source_grounded_event_id=binding.source_grounded_event_id,
            complete_proposition_id=binding.complete_proposition_id,
            subject_mention_id=subject.mention_id,
            subject_provisional_entity_id=subject.provisional_entity_id,
            relation_label=binding.assertion.relation_label,
            subject_proposal_id=binding.subject.proposed_change_id,
            event_proposal_id=binding.event_change.id,
            assertion_proposal_id=parent.id,
            support_evidence_target_id=binding.support.id,
            support_validation_attempt_id=binding.support_validation_attempt_id,
            role_reference_decision_ids=binding.role_reference_decision_ids,
            source_citation_reference_ids=binding.source_citation_reference_ids,
        )
        neighborhoods.append(
            _project_qualified_event_neighborhood(
                edge,
                binding,
                assessment,
                semantics,
                native_by_proposition.get(binding.complete_proposition_id),
                identity,
                ledger,
            )
        )
        edges.append(edge)
    return tuple(edges), tuple(neighborhoods)


def _project_qualified_event_neighborhood(
    edge: ProvisionalQualifiedSubjectEdge | None,
    binding: DirectEventSubjectBinding,
    assessment: DirectEventAssessment,
    semantics: HybridEventSemanticsPreview,
    native_source: VerifiedNativeDirectSource | None,
    identity: LocalIdentityAppend,
    ledger: CommittedGraphLedger,
    *,
    literal_assertion_proposal_id: str | None = None,
) -> QualifiedEventNeighborhood:
    """Carry exact already-qualified roles; no new role or identity decision."""
    support, claim, bound = binding.support, binding.assertion, assessment.bound
    if (
        assessment.proposition.id != binding.complete_proposition_id
        or assessment.source_grounded_event_id != binding.source_grounded_event_id
        or assessment.subject_candidate_id != (edge.subject_mention_id if edge else None)
        or (edge is None) != (literal_assertion_proposal_id is not None)
        or (
            edge is None
            and (
                not bound.complete_native_literal_subject
                or claim.subject_entity_id is not None
                or claim.subject_value != bound.subject.text
            )
        )
        or assessment.proposition.evidence_target_id != support.id
        or assessment.decision.disposition.value != "supported"
        or assessment.role_reference_decision_ids != binding.role_reference_decision_ids
        or {marker.reference_id for marker in bound.citation_markers}
        != set(binding.source_citation_reference_ids)
        or hashlib.sha256(support.exact_text.encode()).hexdigest() != assessment.source_text_sha256
        or claim.relation_label != bound.predicate_label
        or claim.object_value != bound.object.text
        or claim.qualifiers.get("time") != (bound.time.text if bound.time else None)
        or claim.qualifiers.get("manner") != (bound.manner.text if bound.manner else None)
        or claim.qualifiers.get("purpose") != (bound.purpose.text if bound.purpose else None)
        or claim.qualifiers.get("predicate_expression")
        != (bound.predicate_expression.text if assessment.auxiliary_presentation_policy else None)
    ):
        raise ValueError(
            "Qualified Event neighborhood differs from its exact supported proposition."
        )

    _require_native_direct_source(assessment, semantics, native_source)
    report = (
        _project_qualified_addressed_report(
            edge, binding, assessment, semantics, native_source, identity, ledger
        )
        if edge is not None
        else None
    )
    return QualifiedEventNeighborhood(
        subject_edge_id=edge.id if edge else None,
        literal_assertion_proposal_id=literal_assertion_proposal_id,
        literal_event_proposal_id=binding.event_change.id if edge is None else None,
        literal_support_evidence_target_id=support.id if edge is None else None,
        complete_proposition_id=binding.complete_proposition_id,
        assessment_preview_id=semantics.id,
        source_context=ProposalEvidenceSelector.model_validate_json(
            json.dumps(pinned_text_evidence_selector(support))
        ),
        subject_expression=_absolute_source_range(support, bound.subject),
        predicate_expression=_absolute_source_range(support, bound.predicate_expression),
        literal_object=_absolute_source_range(support, bound.object),
        time=_absolute_source_range(support, bound.time) if bound.time else None,
        manner=_absolute_source_range(support, bound.manner) if bound.manner else None,
        purpose=_absolute_source_range(support, bound.purpose) if bound.purpose else None,
        addressed_report=report,
        object_participants=(
            _project_qualified_object_participants(
                edge, binding.support, assessment, native_source, identity
            )
            if report is None and edge is not None
            else ()
        ),
        epistemic_scope=claim.epistemic_scope,
        attribution_basis=claim.attribution_basis,
    )


def _require_native_direct_source(
    assessment: DirectEventAssessment,
    semantics: HybridEventSemanticsPreview,
    native_source: VerifiedNativeDirectSource | None,
) -> None:
    if assessment.predicate_argument_trace_id is None:
        if native_source is not None:
            raise ValueError("Qualified Event has foreign verified native source.")
        return
    if native_source is None or (
        native_source.complete_proposition_id != assessment.proposition.id
        or native_source.source_grounded_event_id != assessment.source_grounded_event_id
        or native_source.receipt_trace_id != assessment.predicate_argument_trace_id
        or native_source.linguistic_trace_id != assessment.linguistic_trace_id
        or native_source.receipt.parent_preview_id != semantics.parent_preview_id
        or native_source.receipt.parent_preview_sha256 != semantics.parent_preview_sha256
        or native_source.receipt.linguistic_trace_id != native_source.linguistic_trace_id
        or native_source.receipt.source_text_sha256 != assessment.source_text_sha256
    ):
        raise ValueError("Qualified Event differs from its exact verified native source.")


def _qualified_source_participant(
    edge: ProvisionalQualifiedSubjectEdge,
    support: EvidenceTarget,
    span: SourceRange,
    identity: LocalIdentityAppend,
    role: str,
) -> QualifiedSourceParticipant:
    row = exact_source_local_mention(
        identity.mentions,
        source_id=support.source_id,
        document_id=support.document_id,
        representation_id=support.representation_id,
        text_view_id=support.text_view_id,
        span=span,
    )
    return QualifiedSourceParticipant(
        id=_qualified_edge_id(
            edge.event_mention_id,
            edge.complete_proposition_id,
            f"{role}:{span.start}:{span.end}",
        ),
        span=span,
        mention_id=row.mention_id if row else None,
        provisional_entity_id=row.provisional_entity_id if row else None,
        proposal_id=row.occurrence.proposed_change_id if row else None,
        identity_authority=row.authority if row else None,
        binding_status=(
            "exact_occurrence"
            if row and row.authority is not LocalIdentityAuthority.HELD
            else "identity_held"
        ),
    )


def _project_qualified_object_participants(
    edge: ProvisionalQualifiedSubjectEdge,
    support: EvidenceTarget,
    assessment: DirectEventAssessment,
    native_source: VerifiedNativeDirectSource | None,
    identity: LocalIdentityAppend,
) -> tuple[QualifiedSourceParticipant, ...]:
    if native_source is None:
        return ()
    names = source_local_named_ranges(identity.mentions, support)
    spans = native_literal_object_participants(
        bound=assessment.bound,
        receipt=native_source.receipt,
        source_text=support.exact_text,
        tokens=native_source.tokens,
        named_occurrences=names,
    )
    return tuple(
        _qualified_source_participant(
            edge, support, _absolute_source_range(support, span), identity, "object"
        )
        for span in spans
    )


def _project_qualified_addressed_report(
    edge: ProvisionalQualifiedSubjectEdge,
    binding: DirectEventSubjectBinding,
    assessment: DirectEventAssessment,
    semantics: HybridEventSemanticsPreview,
    native_source: VerifiedNativeDirectSource | None,
    identity: LocalIdentityAppend,
    ledger: CommittedGraphLedger,
) -> QualifiedAddressedReport | None:
    """Project roles once from the typed source that HP6 already verified.

    Legacy graph deltas derive this same connection; new deltas carry it on
    their existing checkpoint digest without a new qualification or acceptance.
    """
    if native_source is None:
        return None
    support = binding.support
    bound = native_addressed_report_arguments(
        bound=assessment.bound,
        receipt=native_source.receipt,
        source_text=support.exact_text,
        tokens=native_source.tokens,
    )
    if bound is None:
        return None
    recipient_span = _absolute_source_range(support, bound.recipient)
    predicate = _absolute_source_range(support, bound.content_predicate)
    candidate_ids: list[str] = []
    for candidate in semantics.source_grounded_events:
        if candidate.mention.support_evidence_target_id != support.id:
            continue
        target = ledger.get_evidence_target(candidate.mention.head_evidence_target_id)
        if target is not None and (
            target.source_id,
            target.document_id,
            target.representation_id,
            target.text_view_id,
            target.start_char,
            target.end_char,
            target.exact_text,
        ) == (
            support.source_id,
            support.document_id,
            support.representation_id,
            support.text_view_id,
            predicate.start,
            predicate.end,
            predicate.text,
        ):
            candidate_ids.append(candidate.id)
    return QualifiedAddressedReport(
        subject_edge_id=edge.id,
        recipient=_qualified_source_participant(
            edge, support, recipient_span, identity, "recipient"
        ),
        content=QualifiedReportedContent(
            span=_absolute_source_range(support, bound.content),
            predicate=predicate,
            modality_expression=(
                _absolute_source_range(support, bound.modality_expression)
                if bound.modality_expression
                else None
            ),
            time_expression=(
                _absolute_source_range(support, bound.time_expression)
                if bound.time_expression
                else None
            ),
            source_grounded_event_candidate_id=candidate_ids[0]
            if len(candidate_ids) == 1
            else None,
        ),
        predicate_argument_trace_id=native_source.receipt_trace_id,
        linguistic_trace_id=native_source.linguistic_trace_id,
    )


def _qualified_edge_id(mention_id: str, proposition_id: str, subject_id: str) -> str:
    key = "\x1f".join((mention_id, proposition_id, subject_id))
    return "pge_" + hashlib.sha256(key.encode()).hexdigest()[:24]


def _absolute_source_range(target: EvidenceTarget, span: SourceRange) -> SourceRange:
    if target.exact_text[span.start : span.end] != span.text:
        raise ValueError("Qualified Event role range differs from its exact Source.")
    return SourceRange(
        start=target.start_char + span.start,
        end=target.start_char + span.end,
        text=span.text,
    )


def _quote_evidence(target: EvidenceTarget, attempt_id: str) -> QualifiedQuoteEvidence:
    return QualifiedQuoteEvidence(
        evidence_target_id=target.id,
        validation_attempt_id=attempt_id,
        source_context=ProposalEvidenceSelector.model_validate_json(
            json.dumps(pinned_text_evidence_selector(target))
        ),
    )


def _project_qualified_authored_quote_neighborhoods(
    plan: object,
    semantics: object,
    prior: CommittedGraphDelta | None,
    quote_receipt_id: str,
    ledger: CommittedGraphLedger,
) -> tuple[QualifiedAuthoredQuoteNeighborhood, ...]:
    """Bind the already validated quote record to its actually committed carrier."""
    attribution = (
        semantics.authored_quote_attribution
        if isinstance(semantics, HybridEventSemanticsPreview)
        else None
    )
    supported = attribution is not None and attribution.decision.disposition.value == "supported"
    if not isinstance(plan, StandingFactPlan):
        if supported:
            raise ValueError("Authored quote graph lacks its verified HP-10 plan.")
        return ()
    changes = [
        change
        for change in plan.proposed_changes
        if change.proposed_json.get("record_type") == "Assertion"
        and isinstance(lineage := change.proposed_json.get("hybrid_lineage"), dict)
        and "authored_quote_complete_proposition_id" in lineage
    ]
    if not supported:
        if changes:
            raise ValueError("Authored quote graph requires its supported outer report.")
        return ()
    assert attribution is not None and isinstance(semantics, HybridEventSemanticsPreview)
    packet = semantics.authored_quote_context
    if packet is None or packet.candidate is None or prior is None or len(changes) != 1:
        raise ValueError("Authored quote graph lacks its exact committed carrier and Assertion.")
    candidate = packet.candidate
    (change,) = changes
    lineage = change.proposed_json["hybrid_lineage"]
    assert isinstance(lineage, dict)
    claim = ProposedAssertion.model_validate_json(json.dumps(change.proposed_json["record"]))
    subject = next(
        (
            row
            for row in prior.identity.mentions
            if row.occurrence.proposed_change_id == candidate.subject_proposal_id
        ),
        None,
    )
    event = next(
        (row for row in prior.event_drafts if row.proposal_id == candidate.event_proposal_id), None
    )
    carrier = ledger.get_evidence_target(candidate.carrier_evidence_target_id)
    quote = ledger.get_evidence_target(packet.quote_evidence_target_id)
    if (
        subject is None
        or event is None
        or carrier is None
        or quote is None
        or prior.proposal_plan_id != lineage.get("authored_quote_prior_plan_id")
        or prior.identity.representation_id != packet.representation_id
        or prior.identity.paragraph_node_id != packet.prior_node_id
        or (prior.identity.receipt_id, prior.identity.receipt_sha256)
        != (packet.prior_receipt_id, packet.prior_receipt_sha256)
        or subject.mention_id != candidate.subject_candidate_id
        or subject.occurrence.original_record_id != candidate.subject_record_id
        or subject.occurrence.record_type not in {"Actor", "Organization"}
        or event.source_grounded_event_id != candidate.source_grounded_event_id
        or len(event.mentions) != 1
        or event.mentions[0].id != candidate.event_mention_id
        or lineage.get("authored_quote_complete_proposition_id") != attribution.proposition.id
        or lineage.get("authored_quote_context_sha256") != packet.semantic_sha256
        or lineage.get("hp6_preview_id") != semantics.id
        or claim.subject_entity_id != candidate.subject_record_id
        or claim.evidence_target_ids != (carrier.id, quote.id)
        or claim.source_ids != (prior.source_id,)
        or (change.source_id, change.document_id) != (prior.source_id, prior.document_id)
        or (carrier.source_id, carrier.document_id, carrier.representation_id, carrier.node_ids)
        != (prior.source_id, prior.document_id, packet.representation_id, (packet.prior_node_id,))
        or (quote.source_id, quote.document_id, quote.representation_id, quote.node_ids)
        != (prior.source_id, prior.document_id, packet.representation_id, (packet.quote_node_id,))
        or canonical_evidence_target_digest(carrier) != candidate.carrier_evidence_sha256
        or canonical_evidence_target_digest(quote) != packet.quote_evidence_sha256
        or claim.relation_label != candidate.predicate_lemma.casefold()
        or claim.object_value != quote.exact_text
        or claim.epistemic_scope is not EpistemicScope.SOURCE_REPORT
        or claim.attribution_basis is not AttributionBasis.REPORTED_BY_SOURCE
        or claim.qualifiers
        != {
            "polarity": "affirmed",
            "modality": "actual",
            "predicate_expression": candidate.predicate.text,
            "reported_content": "authored_quote",
        }
    ):
        raise ValueError("Authored quote graph differs from its exact earlier carrier or evidence.")
    subject_span = _absolute_source_range(carrier, candidate.subject)
    member_location = subject.occurrence.evidence.location
    if (
        member_location.representation_id != packet.representation_id
        or (member_location.start_char, member_location.end_char)
        != (subject_span.start, subject_span.end)
        or subject.occurrence.evidence.exact_text != subject_span.text
    ):
        raise ValueError("Authored quote graph subject differs from the exact prior occurrence.")
    citations = lineage.get("source_citation_reference_ids")
    if not isinstance(citations, list) or not all(isinstance(item, str) for item in citations):
        raise ValueError("Authored quote graph lacks its retained citation proof.")
    target_attempts = (
        candidate.carrier_validation_attempt_id,
        hybrid_event_evidence_attempt_id(quote.id),
    )
    if change.proposed_json.get("evidence_links") != [
        {
            "evidence_target_id": target.id,
            "validation_attempt_id": attempt_id,
            "role": "direct_support",
            "polarity": "supports",
            "necessity": "required",
        }
        for target, attempt_id in zip((carrier, quote), target_attempts, strict=True)
    ]:
        raise ValueError("Authored quote graph differs from its exact two-role evidence links.")
    return (
        QualifiedAuthoredQuoteNeighborhood(
            subject_edge_id=_qualified_edge_id(
                candidate.event_mention_id, attribution.proposition.id, subject.mention_id
            ),
            event_id=event.event_id,
            event_mention_id=candidate.event_mention_id,
            source_grounded_event_id=candidate.source_grounded_event_id,
            complete_proposition_id=attribution.proposition.id,
            subject_mention_id=subject.mention_id,
            subject_provisional_entity_id=subject.provisional_entity_id,
            subject_proposal_id=candidate.subject_proposal_id,
            event_proposal_id=candidate.event_proposal_id,
            assertion_proposal_id=change.id,
            relation_label=claim.relation_label,
            assessment_preview_id=semantics.id,
            prior_receipt_id=packet.prior_receipt_id,
            quote_receipt_id=quote_receipt_id,
            carrier=_quote_evidence(carrier, target_attempts[0]),
            quote=_quote_evidence(quote, target_attempts[1]),
            subject_expression=subject_span,
            predicate_expression=_absolute_source_range(carrier, candidate.predicate),
            literal_object=SourceRange(
                start=quote.start_char, end=quote.end_char, text=quote.exact_text
            ),
            source_citation_reference_ids=tuple(cast(list[str], citations)),
            epistemic_scope=claim.epistemic_scope,
            attribution_basis=claim.attribution_basis,
        ),
    )


def _standing_source_range(
    target: EvidenceTarget, start: int | None, end: int | None, text: str | None
) -> SourceRange:
    if start is None or end is None or text is None:
        raise ValueError("Standing Fact graph lacks its exact source role.")
    return _absolute_source_range(target, SourceRange(start=start, end=end, text=text))


def _project_qualified_standing_fact_neighborhoods(
    qualified_facts: tuple[QualifiedStandingFactMember, ...],
    identity: LocalIdentityAppend,
    ledger: CommittedGraphLedger,
) -> tuple[QualifiedStandingFactNeighborhood, ...]:
    """Read exact qualified HP10 roles through this committed local identity append."""
    mentions = {row.mention_id: row for row in identity.mentions}
    result: list[QualifiedStandingFactNeighborhood] = []
    for member in qualified_facts:
        draft, change = member.draft, member.assertion
        claim = ProposedAssertion.model_validate_json(json.dumps(change.proposed_json["record"]))
        target = ledger.get_evidence_target(member.proposition.evidence_target_id)
        if target is None or (
            target.source_id,
            target.document_id,
            target.representation_id,
            target.node_ids,
        ) != (
            change.source_id,
            change.document_id,
            identity.representation_id,
            (identity.paragraph_node_id,),
        ):
            raise ValueError("Standing Fact graph lacks its exact source EvidenceTarget.")
        links = change.proposed_json.get("evidence_links")
        if not isinstance(links, list) or len(links) != 1 or not isinstance(links[0], dict):
            raise ValueError("Standing Fact graph lacks its exact evidence link.")
        link = links[0]
        attempt_id = link.get("validation_attempt_id")
        attempt = (
            ledger.get_evidence_validation_attempt(attempt_id)
            if isinstance(attempt_id, str)
            else None
        )
        if (
            attempt is None
            or attempt.evidence_target_id != target.id
            or attempt.target_digest != canonical_evidence_target_digest(target)
            or attempt.validator_version != HYBRID_STANDING_FACT_EVIDENCE_VALIDATOR
            or attempt.status is not EvidenceValidationAttemptStatus.SUCCEEDED
            or link
            != {
                "evidence_target_id": target.id,
                "validation_attempt_id": attempt.id,
                "role": "direct_support",
                "polarity": "supports",
                "necessity": "required",
            }
        ):
            raise ValueError("Standing Fact graph differs from its exact support evidence.")
        expected = build_standing_fact_assertion(
            draft=draft,
            representation_id=identity.representation_id,
            subject_entity_id=claim.subject_entity_id,
            object_entity_id=claim.object_entity_id,
            source_id=target.source_id,
            evidence_target_id=target.id,
        )
        if claim != expected:
            raise ValueError("Standing Fact graph differs from its exact qualified Assertion.")

        def endpoint(
            span: SourceRange, candidate_id: str | None, record_id: str | None
        ) -> QualifiedStandingFactEndpoint:
            if (candidate_id is None) != (record_id is None):
                raise ValueError("Standing Fact graph entity differs from its exact source role.")
            row = mentions.get(candidate_id) if candidate_id else None
            if row is not None:
                location = row.occurrence.evidence.location
                if (
                    row.occurrence.original_record_id != record_id
                    or location.representation_id != identity.representation_id
                    or (location.start_char, location.end_char) != (span.start, span.end)
                    or row.occurrence.evidence.exact_text != span.text
                ):
                    raise ValueError(
                        "Standing Fact graph entity differs from its exact occurrence."
                    )
            # Some reference-bound facts need an earlier antecedent. Preserve
            # the qualified original record and literal witness without making
            # up a local endpoint when this append has no exact occurrence.
            return QualifiedStandingFactEndpoint(
                span=span,
                mention_id=candidate_id,
                record_id=record_id if row is not None else None,
                provisional_entity_id=row.provisional_entity_id if row else None,
                binding_status=(
                    "exact_occurrence" if row else "identity_held" if candidate_id else "literal"
                ),
            )

        role = draft.role_assignment
        result.append(
            QualifiedStandingFactNeighborhood(
                assertion_proposal_id=change.id,
                complete_proposition_id=member.proposition.id,
                qualification_id=member.qualification.id,
                proposition_decision_id=member.proposition_decision.id,
                draft_id=draft.id,
                source_plan_id=member.plan_id,
                relation_label=claim.relation_label,
                subject=endpoint(
                    _standing_source_range(
                        target, draft.subject_start, draft.subject_end, draft.subject_text
                    ),
                    draft.subject_candidate_id,
                    claim.subject_entity_id,
                ),
                object=endpoint(
                    _standing_source_range(
                        target, draft.object_start, draft.object_end, draft.object_text
                    ),
                    draft.object_candidate_id,
                    claim.object_entity_id,
                ),
                relation_expression=(
                    _standing_source_range(
                        target, draft.relation_start, draft.relation_end, draft.relation_label
                    )
                    if draft.relation_start is not None
                    else None
                ),
                role_title=_absolute_source_range(target, role.title) if role else None,
                evidence_target_id=target.id,
                evidence_validation_attempt_id=attempt.id,
                source_context=ProposalEvidenceSelector.model_validate_json(
                    json.dumps(pinned_text_evidence_selector(target))
                ),
                epistemic_scope=claim.epistemic_scope,
                attribution_basis=claim.attribution_basis,
            )
        )
    return tuple(result)


def open_committed_graph_fold(
    ingestion_run_id: str, ledger: RunningInspectionLedger, archive: AcceptedGraphBaseArchive
) -> CommittedGraphFold:
    run = ledger.get_ingestion_run(ingestion_run_id)
    if run is None or run.id != ingestion_run_id or run.accepted_graph_base_sha256 is None:
        raise ValueError(
            "IngestionRun has no pinned accepted graph base; graph deltas unavailable."
        )
    base = load_accepted_graph_base(run.accepted_graph_base_sha256, archive)
    return CommittedGraphFold(
        run.id,
        run.accepted_graph_base_sha256,
        base,
        expected_source_id=run.source_id,
        expected_document_id=run.document_id,
        expected_representation_id=run.representation_id,
    )


def _read_checkpoint_graph_delta(
    digest: str, archive: CommittedGraphArchive
) -> CommittedGraphDelta:
    payload = archive.read_committed_graph_delta(digest)
    if hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError("Committed graph delta digest differs from its checkpoint.")
    return committed_graph_delta_from_bytes(payload)


def bind_committed_graph_delta(
    *,
    fold: CommittedGraphFold,
    checkpoint: IngestionParagraphCheckpoint,
    validated: ValidatedHybridParagraphReceipt,
    source_id: str,
    ledger: CommittedGraphLedger,
    archive: CommittedGraphArchive,
    late_named_evidence: NamedSourceJudgmentEvidence | None = None,
) -> tuple[IngestionParagraphCheckpoint, CommittedGraphDelta]:
    """Stage exact delta then bind it in the caller's checkpoint transaction."""
    existing = (
        _read_checkpoint_graph_delta(checkpoint.graph_delta_sha256, archive)
        if checkpoint.graph_delta_sha256 is not None
        else None
    )
    schema_version = existing.schema_version if existing is not None else None
    if existing is not None and existing.late_named_identity and late_named_evidence is None:
        late_named_evidence = existing.late_named_identity[0]
    delta = fold.prepare(
        checkpoint,
        validated,
        source_id=source_id,
        ledger=ledger,
        schema_version=schema_version,
        late_named_evidence=late_named_evidence,
        archive=archive,
    )
    payload = canonical_committed_graph_delta_bytes(delta)
    digest = hashlib.sha256(payload).hexdigest()
    if checkpoint.graph_delta_sha256 is not None and checkpoint.graph_delta_sha256 != digest:
        raise ValueError("Supplied graph delta digest disagrees with exact prepared proof.")
    archive.put_committed_graph_delta(delta, payload, digest)
    if archive.read_committed_graph_delta(digest) != payload:
        raise ValueError("Committed graph delta could not be verified before checkpoint binding.")
    bound = replace(checkpoint, graph_delta_sha256=digest)
    ledger.save_ingestion_paragraph_checkpoint(
        bound, representation_id=validated.receipt.representation_id
    )
    return bound, delta


def read_graph_identity_reconciliation_authority(
    ingestion_run_id: str,
    ledger: CommittedGraphLedger,
    archive: CommittedGraphArchive,
    *,
    bindings: tuple[tuple[IngestionParagraphCheckpoint, ValidatedHybridParagraphReceipt], ...]
    | None = None,
    prefix: CommittedGraphPrefix | None = None,
) -> VerifiedGraphIdentityAuthority | None:
    """Carry only source-verified current graph identity membership into HP9."""
    run = ledger.get_ingestion_run(ingestion_run_id)
    if run is None or run.id != ingestion_run_id:
        raise ValueError("HP9 graph identity authority lacks its exact Run.")
    if run.document_reconciliation_policy_id is None:
        return None
    if run.document_reconciliation_policy_id != GRAPH_IDENTITY_RECONCILIATION_POLICY_ID:
        raise ValueError("HP9 graph identity authority has a foreign reconciliation policy.")
    if bindings is None:
        bindings = load_committed_paragraph_receipt_bindings(ingestion_run_id, ledger, archive)
    if prefix is None:
        prefix = _replay_committed_graph_bindings(ingestion_run_id, ledger, archive, bindings)
    if (
        prefix.ingestion_run_id != ingestion_run_id
        or prefix.base_sha256 != run.accepted_graph_base_sha256
        or tuple(cp.graph_delta_sha256 for cp, _ in bindings) != prefix.delta_sha256s
        or tuple(cp.receipt_id for cp, _ in bindings) != prefix.identities.receipt_ids
    ):
        raise ValueError("HP9 graph identity authority differs from exact committed prefix.")
    rows = {
        m.mention_id: m for m in prefix.identities.mentions if m.occurrence.record_type == "Actor"
    }
    protected = {
        m.occurrence.proposed_change_id
        for m in rows.values()
        if m.authority is LocalIdentityAuthority.HELD
    }
    for (_, v), delta in zip(bindings, prefix.deltas, strict=True):
        hp2 = v.stage_outputs.get(HybridStageId.HP2_REFERENCES)
        if isinstance(hp2, HybridReferencePreview) and hp2.named_source_context is not None:
            supported = {
                d.target_mention_id
                for d in hp2.named_source_decisions
                if d.verdict is not None and d.verdict.value == "supported"
            }
            prior_decided = {d.candidate_id for d in hp2.reference_decisions}
            protected.update(
                rows[t.mention_id].occurrence.proposed_change_id
                for t in hp2.named_source_context.targets
                if t.mention_id in rows
                and t.mention_id not in supported
                and t.mention_id not in prior_decided
            )
        for evidence in delta.late_named_identity or ():
            supported = {
                d.target_mention_id
                for d in evidence.decisions
                if d.verdict is not None and d.verdict.value == "supported"
            }
            protected.update(
                rows[t.mention_id].occurrence.proposed_change_id
                for t in evidence.packet.targets
                if t.mention_id in rows and t.mention_id not in supported
            )
    by_entity: dict[str, list[LocalIdentityMention]] = defaultdict(list)
    for row in rows.values():
        by_entity[row.current_entity_id].append(row)
    redirects = {r.from_entity_id: r for r in prefix.identities.redirects}
    components: list[GraphIdentityComponent] = []
    supported_bases = {"contextual_named_reference", "qualified_role_source_alias"}
    for entity, members in sorted(by_entity.items()):
        if len(members) < 2 or any(
            m.authority
            not in {
                LocalIdentityAuthority.PROVISIONAL,
                LocalIdentityAuthority.CONTEXTUAL_NAMED_REFERENCE,
                LocalIdentityAuthority.QUALIFIED_ROLE_SOURCE_ALIAS,
            }
            for m in members
        ):
            continue
        anchors = tuple(m for m in members if m.provisional_entity_id == entity)
        if len(anchors) != 1:
            continue
        proof = tuple(
            redirects.get(m.provisional_entity_id)
            for m in members
            if m.provisional_entity_id != entity
        )
        if any(r is None or r.basis not in supported_bases for r in proof):
            continue
        components.append(
            GraphIdentityComponent(
                canonical_proposed_change_id=anchors[0].occurrence.proposed_change_id,
                members=tuple(
                    GraphIdentityMember(
                        mention_id=m.mention_id,
                        proposed_change_id=m.occurrence.proposed_change_id,
                        occurrence_sha256=hashlib.sha256(
                            canonical_record_json(m.occurrence).encode()
                        ).hexdigest(),
                    )
                    for m in sorted(members, key=lambda m: m.occurrence.proposed_change_id)
                ),
                redirect_sha256s=tuple(
                    sorted(
                        hashlib.sha256(canonical_record_json(r).encode()).hexdigest()
                        for r in proof
                        if r is not None
                    )
                ),
            )
        )
    return VerifiedGraphIdentityAuthority(
        GraphIdentityReconciliationProof(
            ingestion_run_id=ingestion_run_id,
            accepted_base_sha256=prefix.base_sha256,
            delta_sha256s=prefix.delta_sha256s,
            components=tuple(components),
            protected_proposed_change_ids=tuple(sorted(protected)),
        ),
        frozenset(r.id for r in prefix.base.records),
    )


def read_committed_graph_prefix(
    ingestion_run_id: str,
    ledger: CommittedGraphLedger,
    archive: CommittedGraphArchive,
) -> CommittedGraphPrefix:
    """Replay only exact committed chain in one Ledger snapshot; legacy NULL is unavailable."""
    return _replay_committed_graph_bindings(
        ingestion_run_id,
        ledger,
        archive,
        load_committed_paragraph_receipt_bindings(ingestion_run_id, ledger, archive),
    )


def _replay_committed_graph_bindings(
    ingestion_run_id: str,
    ledger: CommittedGraphLedger,
    archive: CommittedGraphArchive,
    bindings: tuple[tuple[IngestionParagraphCheckpoint, ValidatedHybridParagraphReceipt], ...],
) -> CommittedGraphPrefix:
    """Shared internal projection from bindings already verified by the receipt reader."""
    fold = open_committed_graph_fold(ingestion_run_id, ledger, archive)
    document_id = None
    source_id = None
    for checkpoint, validated in bindings:
        digest = checkpoint.graph_delta_sha256
        if digest is None:
            raise ValueError("Committed graph delta is unavailable for this legacy checkpoint.")
        if document_id is None:
            manifest = load_hybrid_pipeline_policy_manifest(
                validated.receipt.policy_manifest_id, archive
            )
            policy = named_source_policy(manifest)
            if policy is not None:
                fold.enable_named_source_context(policy)
            document_id = validated.bundle.representation.document_id
            document = ledger.get_document(document_id)
            if document is None or document.id != document_id:
                raise ValueError("Committed graph delta lacks its exact Source Document.")
            source_id = document.source_id
        if document_id != validated.bundle.representation.document_id or source_id is None:
            raise ValueError("Committed graph delta has foreign source scope.")
        # Legacy v1/v2 checkpoints retain their exact encoding. The current v3
        # identity decision also requires its pinned Work policy; all replay Source.
        delta = _read_checkpoint_graph_delta(digest, archive)
        expected = fold.prepare(
            checkpoint,
            validated,
            source_id=source_id,
            ledger=ledger,
            schema_version=delta.schema_version,
            late_named_evidence=delta.late_named_identity[0] if delta.late_named_identity else None,
            archive=archive,
        )
        if delta != expected:
            raise ValueError(
                "Committed graph delta differs from its exact validated paragraph proof."
            )
        fold.apply(delta, digest)
    return fold.snapshot()
