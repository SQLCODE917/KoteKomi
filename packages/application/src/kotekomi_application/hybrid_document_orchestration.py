"""HP-8 document scope, immutable checkpoints, coverage, and closure."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Protocol, cast, runtime_checkable

from kotekomi_domain import (
    AnalysisItemAttempt,
    AnalysisRun,
    AnalysisRunState,
    DocumentNode,
    DocumentRepresentationBundle,
    ExtractionTask,
    IngestionChangeSet,
    IngestionChangeSetOrigin,
    IngestionRun,
    ModelRun,
    ModelRunStatus,
    PlannedAnalysisItem,
)
from kotekomi_domain.models import JsonValue
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.analysis_coverage import (
    AnalysisCoverageLedger,
    freeze_analysis_plan,
    load_frozen_analysis_plan,
)
from kotekomi_application.authored_quote_context import (
    CommittedQuotePredecessor,
    build_authored_quote_context_packet,
)
from kotekomi_application.context_planning import (
    PARAGRAPH_SEGMENT_V2,
    PARAGRAPH_SEGMENT_V3,
    AnalysisUnitPlanningInput,
    ContextManifest,
    authored_quote_predecessor,
    load_context_manifest,
    paragraph_source_segments,
    plan_analysis_units_for_bundle,
)
from kotekomi_application.document_entity_reconciliation import (
    DocumentEntityReconciliationArchive,
    DocumentEntityReconciliationPreview,
    DocumentProposalPublicationLedger,
    ReconciledDocumentProposalPlan,
    build_document_entity_reconciliation_preview,
    build_reconciled_document_proposal_plan,
    publish_document_entity_reconciliation_preview,
    publish_reconciled_document_proposal_plan,
    submit_reconciled_document_proposal_plan,
)
from kotekomi_application.extraction_stage_trace import ExtractionStageStatus, ExtractionStageTrace
from kotekomi_application.hybrid_document_references import (
    LATE_NAMED_SOURCE_IDENTITY_POLICY_ID,
    LEGACY_NAMED_SOURCE_CONTEXT_POLICY_ID,
    NAMED_SOURCE_CONTEXT_POLICY_ID,
    NAMED_SOURCE_CONTEXT_TASK_TYPE,
    HybridReferencePreview,
    NamedSourceContextDecision,
    NamedSourceContextPacket,
    NamedSourceContextPolicyId,
    NamedSourceJudgmentEvidence,
    ReferenceDecision,
    canonical_hybrid_reference_preview_bytes,
    hybrid_reference_preview_from_bytes,
    named_source_context_task_input,
    named_source_judgment_targets,
    named_source_prompt_id,
)
from kotekomi_application.hybrid_entity_grounding import hybrid_entity_grounding_preview_from_bytes
from kotekomi_application.hybrid_event_semantics import (
    AUTHORED_QUOTE_ATTRIBUTION_POLICY_ID,
    AUTHORED_QUOTE_CARRIER_POLICY_ID,
    AuthoredQuoteContextPacket,
    HybridEventSemanticsPreview,
    HybridEventSemanticsStatus,
    native_literal_binding_matches_route,
)
from kotekomi_application.hybrid_event_semantics_preview import (
    VerifiedNativeDirectSource,
    VerifiedNativeRoleSource,
)
from kotekomi_application.hybrid_event_triggers import (
    HYBRID_EVENT_TRIGGER_POLICY_ID,
    TRIGGER_RECONCILIATION_POLICY_ID,
    HybridEventTriggerPreview,
)
from kotekomi_application.hybrid_mention_interpretation import (
    HybridExtractionPreview,
    canonical_hybrid_extraction_preview_bytes,
    hybrid_extraction_preview_from_bytes,
    hybrid_source_segment_id,
    validate_literal_uri_mention_decisions,
)
from kotekomi_application.hybrid_proposed_changes import (
    HybridProposalPlan,
    hybrid_proposal_plan_from_bytes,
    replay_hybrid_proposal_plan,
)
from kotekomi_application.hybrid_standing_facts import (
    HybridStandingFactLedger,
    StandingFactPlan,
    load_standing_fact_plan,
    standing_fact_plan_from_bytes,
)
from kotekomi_application.ingestion_change_sets import build_ingestion_change_set_record
from kotekomi_application.ingestion_runs import (
    CompleteIngestionRunCapturedInput,
    IngestionRunRepository,
    complete_ingestion_run_as_captured,
)
from kotekomi_application.linguistic_analysis import NATIVE_TOKEN_METADATA_POLICY_ID
from kotekomi_application.ports import ArchivePutOutcome
from kotekomi_application.predicate_argument_receipt import (
    PREDICATE_ARGUMENT_DISCOVERY_PIN,
    PREDICATE_ARGUMENT_RESOURCE_PIN,
    validate_predicate_argument_policy,
)
from kotekomi_application.semantic_proposition import (
    NATIVE_AUXILIARY_PRESENTATION_POLICY_ID,
    NATIVE_AUXILIARY_ROLE_POLICIES,
    NATIVE_LITERAL_ROLE_POLICIES,
)
from kotekomi_application.semantic_reference_validation_model_output import (
    SEMANTIC_REFERENCE_VALIDATION_SCHEMA_ID,
    parse_semantic_reference_candidate_validation_output,
)

HYBRID_DOCUMENT_POLICY_ID = "hybrid_document_pipeline_v1"
HYBRID_DOCUMENT_TASK_TYPE = "hybrid_document_paragraph"
_HASH_ID_LENGTH = 24
_SHA256 = r"^[a-f0-9]{64}$"


class HybridStageId(StrEnum):
    HP1_MENTIONS = "hp1_mentions"
    HP2_REFERENCES = "hp2_references"
    HP3_GROUNDING = "hp3_grounding"
    HP4_EVENT_TRIGGERS = "hp4_event_triggers"
    HP6_EVENT_SEMANTICS = "hp6_event_semantics"
    HP7_PROPOSAL_PLAN = "hp7_proposal_plan"
    HP10_STANDING_FACTS = "hp10_standing_facts"


HYBRID_STAGE_ORDER = tuple(HybridStageId)


class HybridStageDisposition(StrEnum):
    CREATED = "created"
    REUSED = "reused"
    NOT_RUN = "not_run"


class HybridParagraphStatus(StrEnum):
    COMPLETE = "complete"
    GAP = "gap"


class HybridDocumentCoverageStatus(StrEnum):
    COMPLETE = "complete"
    COMPLETE_WITH_GAPS = "complete_with_gaps"


class HybridPolicyPin(BaseModel):
    """One named byte or policy digest that affects HP-1 through HP-7."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["prompt", "schema", "ontology", "policy", "model_resource"]
    identity: Annotated[str, Field(min_length=1)]
    sha256: Annotated[str, Field(pattern=_SHA256)]


class HybridParagraphWork(BaseModel):
    """One immutable paragraph selected by the document policy."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    ordinal: Annotated[int, Field(ge=0)]
    analysis_unit_id: Annotated[str, Field(min_length=1)]
    analysis_unit_fingerprint: Annotated[str, Field(pattern=_SHA256)]
    paragraph_node_id: Annotated[str, Field(min_length=1)]
    source_text_sha256: Annotated[str, Field(pattern=_SHA256)]
    input_fingerprint: Annotated[str, Field(pattern=_SHA256)]


class HybridPipelinePolicyManifest(BaseModel):
    """Pinned document scope and configuration for one HP-8 run."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["hybrid_pipeline_policy_manifest_v1"] = (
        "hybrid_pipeline_policy_manifest_v1"
    )
    id: Annotated[str, Field(pattern=r"^hpm_[a-f0-9]{24}$")]
    policy_id: Literal["hybrid_document_pipeline_v1"] = HYBRID_DOCUMENT_POLICY_ID
    policy_digest: Annotated[str, Field(pattern=_SHA256)]
    representation_id: Annotated[str, Field(min_length=1)]
    frozen_analysis_plan_id: Annotated[str, Field(min_length=1)]
    frozen_analysis_plan_sha256: Annotated[str, Field(pattern=_SHA256)]
    selected_node_count: Annotated[int, Field(ge=0)]
    excluded_node_count: Annotated[int, Field(ge=0)]
    model_identity: dict[str, JsonValue]
    generation_parameters: dict[str, JsonValue]
    mention_proposer_identity: dict[str, JsonValue]
    entity_linker_identity: dict[str, JsonValue]
    pins: tuple[HybridPolicyPin, ...]
    work_items: tuple[HybridParagraphWork, ...]

    @model_validator(mode="after")
    def validate_contract(self) -> HybridPipelinePolicyManifest:
        if self.selected_node_count != len(self.work_items):
            raise ValueError("Hybrid policy selected-node count does not match its work.")
        if tuple(item.ordinal for item in self.work_items) != tuple(range(len(self.work_items))):
            raise ValueError("Hybrid paragraph work must use contiguous source order.")
        _distinct(
            "Hybrid paragraph node IDs", tuple(item.paragraph_node_id for item in self.work_items)
        )
        _distinct(
            "Hybrid AnalysisUnit IDs", tuple(item.analysis_unit_id for item in self.work_items)
        )
        if tuple(sorted(self.pins, key=lambda item: (item.kind, item.identity))) != self.pins:
            raise ValueError("Hybrid policy pins must use canonical order.")
        _ordered_distinct(
            "Hybrid policy pin identities",
            tuple(f"{item.kind}:{item.identity}" for item in self.pins),
        )
        policy_payload = _policy_payload(self)
        if self.policy_digest != _digest(policy_payload):
            raise ValueError("Hybrid policy digest does not match its pinned inputs.")
        for item in self.work_items:
            if item.input_fingerprint != _work_fingerprint(self.policy_digest, item):
                raise ValueError("Hybrid Paragraph Work fingerprint does not match its inputs.")
        if self.id != _content_id("hpm", self.model_dump(mode="json", exclude={"id"})):
            raise ValueError("Hybrid policy identity does not match its contents.")
        return self


class HybridParagraphStageRecord(BaseModel):
    """One stage disposition retained by a Paragraph Receipt."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    stage_id: HybridStageId
    disposition: HybridStageDisposition
    output_id: str | None = None
    output_sha256: Annotated[str, Field(pattern=_SHA256)] | None = None
    terminal_status: str | None = None
    diagnostics: tuple[Annotated[str, Field(min_length=1)], ...] = ()

    @model_validator(mode="after")
    def validate_contract(self) -> HybridParagraphStageRecord:
        has_output = self.output_id is not None
        if has_output != (self.output_sha256 is not None) or has_output != (
            self.terminal_status is not None
        ):
            raise ValueError("A stage output requires identity, digest, and terminal status.")
        if self.disposition is HybridStageDisposition.NOT_RUN:
            if has_output or not self.diagnostics:
                raise ValueError("A not-run stage requires only a terminal diagnostic.")
        elif not has_output:
            raise ValueError("An executed stage requires output evidence.")
        _ordered_distinct("Hybrid stage diagnostics", self.diagnostics)
        return self


class HybridParagraphContextPacket(BaseModel):
    """Versioned semantic digest selected for one exact static Work."""

    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, revalidate_instances="always"
    )

    schema_version: Literal[
        "hybrid_paragraph_context_packet_v1", "hybrid_paragraph_context_packet_v2"
    ] = "hybrid_paragraph_context_packet_v1"
    work_input_fingerprint: Annotated[str, Field(pattern=_SHA256)]
    semantic_packet_sha256: Annotated[str, Field(pattern=_SHA256)]
    authored_quote: AuthoredQuoteContextPacket | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    named_source_semantic_sha256: Annotated[str, Field(pattern=_SHA256)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def validate_quote_packet(self) -> HybridParagraphContextPacket:
        if (self.authored_quote is not None) != (
            self.schema_version == "hybrid_paragraph_context_packet_v2"
        ):
            raise ValueError("Paragraph context version differs from its authored quote packet.")
        if self.authored_quote is None:
            if self.named_source_semantic_sha256 is not None:
                raise ValueError("Named digest wrapper requires authored quote context.")
        elif self.semantic_packet_sha256 != _quote_context_digest(
            self.authored_quote, self.named_source_semantic_sha256
        ):
            raise ValueError("Paragraph context digest differs from its exact quote evidence.")
        return self


def _quote_context_digest(quote: AuthoredQuoteContextPacket, named_digest: str | None) -> str:
    return _digest({"quote": quote.semantic_sha256, "named_source": named_digest})


def bind_paragraph_context(
    work_fingerprint: str, named_digest: str | None, quote: AuthoredQuoteContextPacket | None
) -> HybridParagraphContextPacket | None:
    if quote is not None:
        return HybridParagraphContextPacket(
            schema_version="hybrid_paragraph_context_packet_v2",
            work_input_fingerprint=work_fingerprint,
            semantic_packet_sha256=_quote_context_digest(quote, named_digest),
            authored_quote=quote,
            named_source_semantic_sha256=named_digest,
        )
    if named_digest is None:
        return None
    return HybridParagraphContextPacket(
        work_input_fingerprint=work_fingerprint, semantic_packet_sha256=named_digest
    )


class HybridParagraphReceipt(BaseModel):
    """One immutable terminal checkpoint for one Paragraph Work item."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["hybrid_paragraph_receipt_v1", "hybrid_paragraph_receipt_v2"] = (
        "hybrid_paragraph_receipt_v1"
    )
    id: Annotated[str, Field(pattern=r"^hpr_[a-f0-9]{24}$")]
    policy_manifest_id: Annotated[str, Field(pattern=r"^hpm_[a-f0-9]{24}$")]
    policy_manifest_sha256: Annotated[str, Field(pattern=_SHA256)]
    representation_id: Annotated[str, Field(min_length=1)]
    paragraph_node_id: Annotated[str, Field(min_length=1)]
    analysis_unit_id: Annotated[str, Field(min_length=1)]
    input_fingerprint: Annotated[str, Field(pattern=_SHA256)]
    context_packet: HybridParagraphContextPacket | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    context_manifest_id: Annotated[str, Field(min_length=1)]
    status: HybridParagraphStatus
    stages: tuple[HybridParagraphStageRecord, ...]
    proposed_change_ids: tuple[Annotated[str, Field(min_length=1)], ...] = ()
    gap_reasons: tuple[Annotated[str, Field(min_length=1)], ...] = ()

    @property
    def execution_fingerprint(self) -> str:
        return paragraph_execution_fingerprint(self.input_fingerprint, self.context_packet)

    @model_validator(mode="after")
    def validate_contract(self) -> HybridParagraphReceipt:
        if tuple(item.stage_id for item in self.stages) != HYBRID_STAGE_ORDER:
            raise ValueError("Paragraph Receipt must record every HP stage in order.")
        _ordered_distinct("Paragraph Receipt ProposedChange IDs", self.proposed_change_ids)
        _ordered_distinct("Paragraph Receipt gap reasons", self.gap_reasons)
        if self.status is HybridParagraphStatus.COMPLETE and self.gap_reasons:
            raise ValueError("A complete Paragraph Receipt cannot record gaps.")
        if self.status is HybridParagraphStatus.GAP and not self.gap_reasons:
            raise ValueError("A gap Paragraph Receipt requires a reason.")
        if (self.schema_version == "hybrid_paragraph_receipt_v2") != (
            self.context_packet is not None
        ):
            raise ValueError("Paragraph Receipt version does not match its context packet.")
        if self.id != _receipt_id(self.execution_fingerprint):
            raise ValueError("Paragraph Receipt identity does not match its execution fingerprint.")
        return self


class StaticMentionReceiptBinding(BaseModel):
    """The first verified paragraph receipt carrying HP1 for exact static Work."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    schema_version: Literal["static_mention_receipt_binding_v1"] = (
        "static_mention_receipt_binding_v1"
    )
    id: Annotated[str, Field(pattern=r"^hmb_[a-f0-9]{64}$")]
    work_input_fingerprint: Annotated[str, Field(pattern=_SHA256)]
    receipt_id: Annotated[str, Field(pattern=r"^hpr_[a-f0-9]{24}$")]
    receipt_sha256: Annotated[str, Field(pattern=_SHA256)]
    mention_preview_id: str
    mention_preview_sha256: Annotated[str, Field(pattern=_SHA256)]

    @model_validator(mode="after")
    def validate_contract(self) -> StaticMentionReceiptBinding:
        if self.id != static_mention_receipt_binding_id(self.work_input_fingerprint):
            raise ValueError("Static mention binding identity differs from its Work.")
        return self


@dataclass(frozen=True)
class IngestionParagraphCheckpoint:
    """The Ledger link from one running ingestion to its validated Archive receipt."""

    ingestion_run_id: str
    ordinal: int
    paragraph_node_id: str
    receipt_id: str
    receipt_sha256: str
    graph_delta_sha256: str | None = None


class HybridDocumentCoverageRecord(BaseModel):
    """One reconciled Paragraph Work result."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    ordinal: Annotated[int, Field(ge=0)]
    paragraph_node_id: Annotated[str, Field(min_length=1)]
    input_fingerprint: Annotated[str, Field(pattern=_SHA256)]
    receipt_id: Annotated[str, Field(pattern=r"^hpr_[a-f0-9]{24}$")]
    receipt_sha256: Annotated[str, Field(pattern=_SHA256)]
    status: HybridParagraphStatus
    proposed_change_ids: tuple[Annotated[str, Field(min_length=1)], ...] = ()
    gap_reasons: tuple[Annotated[str, Field(min_length=1)], ...] = ()


@dataclass(frozen=True)
class _CoverageOutcome:
    status: HybridDocumentCoverageStatus
    complete_count: int
    gap_count: int
    proposed_change_ids: tuple[str, ...]


def _coverage_outcome(records: tuple[HybridDocumentCoverageRecord, ...]) -> _CoverageOutcome:
    complete_count = sum(record.status is HybridParagraphStatus.COMPLETE for record in records)
    gap_count = sum(record.status is HybridParagraphStatus.GAP for record in records)
    return _CoverageOutcome(
        status=(
            HybridDocumentCoverageStatus.COMPLETE_WITH_GAPS
            if gap_count
            else HybridDocumentCoverageStatus.COMPLETE
        ),
        complete_count=complete_count,
        gap_count=gap_count,
        proposed_change_ids=tuple(
            sorted({item for record in records for item in record.proposed_change_ids})
        ),
    )


class HybridDocumentCoverageReport(BaseModel):
    """Immutable complete reconciliation for one Hybrid Pipeline Policy."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["hybrid_document_coverage_report_v1"] = (
        "hybrid_document_coverage_report_v1"
    )
    id: Annotated[str, Field(pattern=r"^hdc_[a-f0-9]{24}$")]
    policy_manifest_id: Annotated[str, Field(pattern=r"^hpm_[a-f0-9]{24}$")]
    policy_manifest_sha256: Annotated[str, Field(pattern=_SHA256)]
    representation_id: Annotated[str, Field(min_length=1)]
    status: HybridDocumentCoverageStatus
    required_paragraph_count: Annotated[int, Field(ge=0)]
    complete_paragraph_count: Annotated[int, Field(ge=0)]
    gap_paragraph_count: Annotated[int, Field(ge=0)]
    records: tuple[HybridDocumentCoverageRecord, ...]
    proposed_change_ids: tuple[Annotated[str, Field(min_length=1)], ...] = ()

    @classmethod
    def from_records(
        cls,
        *,
        policy_manifest_id: str,
        policy_manifest_sha256: str,
        representation_id: str,
        records: tuple[HybridDocumentCoverageRecord, ...],
    ) -> HybridDocumentCoverageReport:
        """Derive the coverage outcome and identity from ordered paragraph records."""
        outcome = _coverage_outcome(records)
        payload: dict[str, JsonValue] = {
            "schema_version": "hybrid_document_coverage_report_v1",
            "policy_manifest_id": policy_manifest_id,
            "policy_manifest_sha256": policy_manifest_sha256,
            "representation_id": representation_id,
            "status": outcome.status.value,
            "required_paragraph_count": len(records),
            "complete_paragraph_count": outcome.complete_count,
            "gap_paragraph_count": outcome.gap_count,
            "records": [record.model_dump(mode="json") for record in records],
            "proposed_change_ids": list(outcome.proposed_change_ids),
        }
        return cls.model_validate_json(
            _canonical_json({**payload, "id": _content_id("hdc", payload)})
        )

    @model_validator(mode="after")
    def validate_contract(self) -> HybridDocumentCoverageReport:
        if self.required_paragraph_count != len(self.records):
            raise ValueError("Hybrid coverage count does not match its records.")
        if tuple(item.ordinal for item in self.records) != tuple(range(len(self.records))):
            raise ValueError("Hybrid coverage records must use contiguous source order.")
        outcome = _coverage_outcome(self.records)
        if (outcome.complete_count, outcome.gap_count) != (
            self.complete_paragraph_count,
            self.gap_paragraph_count,
        ):
            raise ValueError("Hybrid coverage status counts do not match its records.")
        if self.status is not outcome.status:
            raise ValueError("Hybrid coverage terminal status does not match its records.")
        if self.proposed_change_ids != outcome.proposed_change_ids:
            raise ValueError("Hybrid coverage ProposedChange union is invalid.")
        if self.id != _content_id("hdc", self.model_dump(mode="json", exclude={"id"})):
            raise ValueError("Hybrid coverage identity does not match its contents.")
        return self


@runtime_checkable
class HybridDocumentArchive(DocumentEntityReconciliationArchive, Protocol):
    def put_hybrid_pipeline_policy_manifest(
        self,
        manifest: HybridPipelinePolicyManifest,
        payload: bytes,
        expected_sha256: str,
    ) -> ArchivePutOutcome: ...

    def read_hybrid_pipeline_policy_manifest(self, manifest_id: str) -> bytes: ...

    def put_hybrid_paragraph_receipt(
        self,
        receipt: HybridParagraphReceipt,
        payload: bytes,
        expected_sha256: str,
    ) -> ArchivePutOutcome: ...

    def read_hybrid_paragraph_receipt(self, receipt_id: str) -> bytes: ...

    def put_static_mention_receipt_binding(
        self, binding: StaticMentionReceiptBinding, payload: bytes, expected_sha256: str
    ) -> ArchivePutOutcome: ...

    def read_static_mention_receipt_binding(self, binding_id: str) -> bytes: ...

    def read_model_run_output(self, model_run_id: str) -> bytes: ...

    def put_hybrid_document_coverage_report(
        self,
        report: HybridDocumentCoverageReport,
        payload: bytes,
        expected_sha256: str,
    ) -> object: ...

    def read_hybrid_document_coverage_report(self, report_id: str) -> bytes: ...


@runtime_checkable
class HybridDocumentLedger(
    AnalysisCoverageLedger, HybridStandingFactLedger, DocumentProposalPublicationLedger, Protocol
):
    def list_ingestion_paragraph_checkpoints(
        self, ingestion_run_id: str
    ) -> tuple[IngestionParagraphCheckpoint, ...]: ...

    def save_ingestion_change_set(self, record: IngestionChangeSet) -> None: ...

    def get_ingestion_change_set(self, record_id: str) -> IngestionChangeSet | None: ...

    def get_ingestion_run(self, record_id: str) -> IngestionRun | None: ...

    def complete_ingestion_run_if_running(self, record: IngestionRun) -> bool: ...


@dataclass(frozen=True)
class HybridPolicyManifestInput:
    representation_id: str
    model_identity: dict[str, JsonValue]
    generation_parameters: dict[str, JsonValue]
    mention_proposer_identity: dict[str, JsonValue]
    entity_linker_identity: dict[str, JsonValue]
    pins: tuple[HybridPolicyPin, ...]


@dataclass(frozen=True)
class HybridDocumentPlan:
    manifest: HybridPipelinePolicyManifest
    sha256: str
    archive_path: str


@dataclass(frozen=True)
class HybridDocumentClosureInput:
    ingestion_run_id: str
    source_id: str
    document_id: str
    representation_id: str
    capture_provenance_activity_id: str
    normalized_source_url: str
    report_id: str
    analysis_origin: IngestionChangeSetOrigin
    closed_at: datetime


@dataclass(frozen=True)
class HybridDocumentClosureResult:
    ingestion_run: IngestionRun
    analysis_run: AnalysisRun
    change_set: IngestionChangeSet
    report: HybridDocumentCoverageReport
    reconciliation_preview: DocumentEntityReconciliationPreview
    document_proposal_plan: ReconciledDocumentProposalPlan


@dataclass(frozen=True)
class _HybridDocumentClosurePlan:
    analysis_run: AnalysisRun
    planned_items: tuple[PlannedAnalysisItem, ...]
    analysis_origin: IngestionChangeSetOrigin


def plan_hybrid_document(
    input: HybridPolicyManifestInput,
    ledger: HybridDocumentLedger,
    archive: HybridDocumentArchive,
) -> HybridDocumentPlan:
    """Freeze every paragraph and publish one pinned Hybrid Pipeline Policy."""
    bundle = _require_bundle(input.representation_id, ledger)
    analysis_plan, paragraphs = plan_analysis_units_for_bundle(
        AnalysisUnitPlanningInput(
            representation_id=input.representation_id,
            policy_id=HYBRID_DOCUMENT_POLICY_ID,
            task_type=HYBRID_DOCUMENT_TASK_TYPE,
            max_focus_nodes_per_unit=1,
            focus_node_types=("paragraph",),
        ),
        bundle,
        ledger,
    )
    frozen = freeze_analysis_plan(analysis_plan, ledger)
    if len(paragraphs) != len(frozen.units) or any(
        unit.focus_node_ids != (paragraph.id,)
        for unit, paragraph in zip(frozen.units, paragraphs, strict=True)
    ):
        raise ValueError("Hybrid document plan does not match the paragraph scope.")
    pins = input.pins
    if any(authored_quote_predecessor(paragraph, bundle) is not None for paragraph in paragraphs):
        pins = tuple(
            sorted(
                (
                    *pins,
                    HybridPolicyPin(
                        kind="policy",
                        identity=AUTHORED_QUOTE_CARRIER_POLICY_ID,
                        sha256=hashlib.sha256(
                            AUTHORED_QUOTE_CARRIER_POLICY_ID.encode()
                        ).hexdigest(),
                    ),
                    HybridPolicyPin(
                        kind="policy",
                        identity=AUTHORED_QUOTE_ATTRIBUTION_POLICY_ID,
                        sha256=hashlib.sha256(
                            AUTHORED_QUOTE_ATTRIBUTION_POLICY_ID.encode()
                        ).hexdigest(),
                    ),
                ),
                key=lambda pin: (pin.kind, pin.identity),
            )
        )
    base = {
        "schema_version": "hybrid_pipeline_policy_manifest_v1",
        "policy_id": HYBRID_DOCUMENT_POLICY_ID,
        "representation_id": input.representation_id,
        "frozen_analysis_plan_id": frozen.id,
        "frozen_analysis_plan_sha256": frozen.plan_digest,
        "selected_node_count": len(paragraphs),
        "excluded_node_count": len(bundle.nodes) - len(paragraphs),
        "model_identity": input.model_identity,
        "generation_parameters": input.generation_parameters,
        "mention_proposer_identity": input.mention_proposer_identity,
        "entity_linker_identity": input.entity_linker_identity,
        "pins": [item.model_dump(mode="json") for item in pins],
    }
    policy_digest = _digest(base)
    works: list[HybridParagraphWork] = []
    for ordinal, (unit, paragraph) in enumerate(zip(frozen.units, paragraphs, strict=True)):
        text_view = next(item for item in bundle.text_views if item.id == paragraph.text_view_id)
        text_digest = hashlib.sha256(
            text_view.text[paragraph.start_char : paragraph.end_char].encode()
        ).hexdigest()
        partial = HybridParagraphWork(
            ordinal=ordinal,
            analysis_unit_id=unit.id,
            analysis_unit_fingerprint=unit.fingerprint,
            paragraph_node_id=paragraph.id,
            source_text_sha256=text_digest,
            input_fingerprint="0" * 64,
        )
        works.append(
            partial.model_copy(
                update={"input_fingerprint": _work_fingerprint(policy_digest, partial)}
            )
        )
    payload = {
        **base,
        "policy_digest": policy_digest,
        "work_items": [item.model_dump(mode="json") for item in works],
    }
    manifest = HybridPipelinePolicyManifest.model_validate_json(
        _canonical_json({**payload, "id": _content_id("hpm", payload)})
    )
    canonical = canonical_hybrid_pipeline_policy_manifest_bytes(manifest)
    digest = hashlib.sha256(canonical).hexdigest()
    stored = archive.put_hybrid_pipeline_policy_manifest(manifest, canonical, digest)
    return HybridDocumentPlan(
        manifest,
        digest,
        stored.object.relative_path,
    )


def build_hybrid_paragraph_receipt(
    *,
    plan: HybridDocumentPlan,
    work: HybridParagraphWork,
    context_manifest_id: str,
    stages: tuple[HybridParagraphStageRecord, ...],
    proposed_change_ids: tuple[str, ...] = (),
    context_packet: HybridParagraphContextPacket | None = None,
) -> HybridParagraphReceipt:
    """Construct one terminal receipt from exact HP stage results."""
    manifest = plan.manifest
    if work not in manifest.work_items:
        raise ValueError("Paragraph Receipt work is outside the Hybrid Pipeline Policy.")
    gap_reasons = tuple(
        sorted(
            {
                f"{stage.stage_id.value}:{stage.terminal_status}"
                for stage in stages
                if stage.disposition is not HybridStageDisposition.NOT_RUN
                and stage.terminal_status != "complete"
            }
            | {
                f"{stage.stage_id.value}:{diagnostic}"
                for stage in stages
                for diagnostic in stage.diagnostics
                if stage.disposition is HybridStageDisposition.NOT_RUN
            }
        )
    )
    return HybridParagraphReceipt(
        schema_version=(
            "hybrid_paragraph_receipt_v2"
            if context_packet is not None
            else "hybrid_paragraph_receipt_v1"
        ),
        id=_receipt_id(paragraph_execution_fingerprint(work.input_fingerprint, context_packet)),
        context_packet=context_packet,
        policy_manifest_id=manifest.id,
        policy_manifest_sha256=plan.sha256,
        representation_id=manifest.representation_id,
        paragraph_node_id=work.paragraph_node_id,
        analysis_unit_id=work.analysis_unit_id,
        input_fingerprint=work.input_fingerprint,
        context_manifest_id=context_manifest_id,
        status=HybridParagraphStatus.GAP if gap_reasons else HybridParagraphStatus.COMPLETE,
        stages=stages,
        proposed_change_ids=tuple(sorted(set(proposed_change_ids))),
        gap_reasons=gap_reasons,
    )


def publish_hybrid_paragraph_receipt(
    receipt: HybridParagraphReceipt,
    archive: HybridDocumentArchive,
) -> tuple[str, str]:
    payload = canonical_hybrid_paragraph_receipt_bytes(receipt)
    digest = hashlib.sha256(payload).hexdigest()
    stored = archive.put_hybrid_paragraph_receipt(receipt, payload, digest)
    return digest, stored.object.relative_path


@dataclass(frozen=True)
class ValidatedHybridParagraphReceipt:
    """A Paragraph Receipt and the exact Source and stages it validates."""

    receipt: HybridParagraphReceipt
    bundle: DocumentRepresentationBundle
    node: DocumentNode
    source_text: str
    stage_outputs: Mapping[HybridStageId, object]
    native_direct_sources: tuple[VerifiedNativeDirectSource, ...] = ()
    qualified_role_identity_enabled: bool = False
    late_named_identity_enabled: bool = False
    native_role_sources: tuple[VerifiedNativeRoleSource, ...] = ()
    # None denotes a deliberately reduced historical inspection, not execution proof.
    hp1_raw_executions: tuple[tuple[ExtractionTask, ModelRun], ...] | None = None


@dataclass(frozen=True)
class VerifiedInspectionCoverage:
    """Exact Run, ChangeSet and coverage already checked by the inspection reader."""

    run: IngestionRun
    change_set: IngestionChangeSet
    report: HybridDocumentCoverageReport


QUALIFIED_ROLE_IDENTITY_POLICY_ID = "qualified_role_identity_alias_v1"


def qualified_role_identity_enabled(manifest: HybridPipelinePolicyManifest) -> bool:
    pins = tuple(
        pin for pin in manifest.pins if pin.identity.startswith("qualified_role_identity_alias_")
    )
    if not pins:
        return False
    if (
        len(pins) != 1
        or pins[0].identity != QUALIFIED_ROLE_IDENTITY_POLICY_ID
        or pins[0].kind != "policy"
        or pins[0].sha256 != hashlib.sha256(QUALIFIED_ROLE_IDENTITY_POLICY_ID.encode()).hexdigest()
    ):
        raise ValueError("Qualified role identity policy is invalid.")
    return True


def late_named_identity_enabled(manifest: HybridPipelinePolicyManifest) -> bool:
    pins = tuple(
        pin for pin in manifest.pins if pin.identity.startswith("late_named_source_identity_")
    )
    if not pins:
        return False
    if (
        len(pins) != 1
        or pins[0].identity != LATE_NAMED_SOURCE_IDENTITY_POLICY_ID
        or pins[0].kind != "policy"
        or pins[0].sha256
        != hashlib.sha256(LATE_NAMED_SOURCE_IDENTITY_POLICY_ID.encode()).hexdigest()
        or named_source_policy(manifest) != NAMED_SOURCE_CONTEXT_POLICY_ID
        or not qualified_role_identity_enabled(manifest)
    ):
        raise ValueError("Late named source identity policy is invalid.")
    return True


def authored_quote_context_enabled(manifest: HybridPipelinePolicyManifest) -> bool:
    pins = tuple(pin for pin in manifest.pins if pin.identity == AUTHORED_QUOTE_CARRIER_POLICY_ID)
    if not pins:
        return False
    if (
        len(pins) != 1
        or pins[0].kind != "policy"
        or pins[0].sha256 != hashlib.sha256(AUTHORED_QUOTE_CARRIER_POLICY_ID.encode()).hexdigest()
    ):
        raise ValueError("Authored quote carrier policy is invalid.")
    return True


def authored_quote_attribution_enabled(manifest: HybridPipelinePolicyManifest) -> bool:
    pins = tuple(
        pin for pin in manifest.pins if pin.identity == AUTHORED_QUOTE_ATTRIBUTION_POLICY_ID
    )
    if not pins:
        return False
    if (
        not authored_quote_context_enabled(manifest)
        or len(pins) != 1
        or pins[0].kind != "policy"
        or pins[0].sha256
        != hashlib.sha256(AUTHORED_QUOTE_ATTRIBUTION_POLICY_ID.encode()).hexdigest()
    ):
        raise ValueError("Authored quote attribution policy is invalid.")
    return True


def authored_quote_context_for_work(
    manifest: HybridPipelinePolicyManifest,
    work: HybridParagraphWork,
    bundle: DocumentRepresentationBundle,
    prior: tuple[ValidatedHybridParagraphReceipt, str] | None,
    ledger: HybridDocumentLedger,
) -> AuthoredQuoteContextPacket | None:
    if not authored_quote_context_enabled(manifest):
        return None
    node = next(item for item in bundle.nodes if item.id == work.paragraph_node_id)
    predecessor = None
    if prior is not None:
        previous, prior_digest = prior
        if (
            work.ordinal == 0
            or previous.node.id != manifest.work_items[work.ordinal - 1].paragraph_node_id
            or previous.receipt.input_fingerprint
            != manifest.work_items[work.ordinal - 1].input_fingerprint
            or previous.receipt.policy_manifest_id != manifest.id
            or previous.receipt.representation_id != bundle.representation.id
            or hashlib.sha256(
                canonical_hybrid_paragraph_receipt_bytes(previous.receipt)
            ).hexdigest()
            != prior_digest
        ):
            raise ValueError("Authored quote requires its exact prior committed source receipt.")
        predecessor = CommittedQuotePredecessor(
            receipt_id=previous.receipt.id,
            receipt_sha256=prior_digest,
            node_id=previous.node.id,
            triggers=previous.stage_outputs.get(HybridStageId.HP4_EVENT_TRIGGERS),
            semantics=previous.stage_outputs.get(HybridStageId.HP6_EVENT_SEMANTICS),
            standing_plan=previous.stage_outputs.get(HybridStageId.HP10_STANDING_FACTS),
        )
    document = ledger.get_document(bundle.representation.document_id)
    if document is None:
        raise ValueError("Authored quote Source Document is missing.")
    return build_authored_quote_context_packet(
        bundle, node, predecessor, document.source_id, ledger
    )


def verify_archived_authored_quote_predecessor(
    packet: AuthoredQuoteContextPacket,
    bundle: DocumentRepresentationBundle,
    ledger: HybridDocumentLedger,
    archive: HybridDocumentArchive,
    previous: tuple[ValidatedHybridParagraphReceipt, str] | None = None,
) -> tuple[ValidatedHybridParagraphReceipt, HybridPipelinePolicyManifest]:
    """Reopen the same prior receipt authority for standalone HP6/HP7/HP9 reads."""
    if previous is None:
        raw = archive.read_hybrid_paragraph_receipt(packet.prior_receipt_id)
        digest = hashlib.sha256(raw).hexdigest()
        prior_receipt = hybrid_paragraph_receipt_from_bytes(raw)
        if (prior_receipt.id, digest) != (packet.prior_receipt_id, packet.prior_receipt_sha256):
            raise ValueError("Authored quote prior receipt identity or digest differs.")
        manifest = load_hybrid_pipeline_policy_manifest(prior_receipt.policy_manifest_id, archive)
        prior_work = next(
            (
                work
                for work in manifest.work_items
                if work.paragraph_node_id == packet.prior_node_id
            ),
            None,
        )
        if prior_work is None:
            raise ValueError("Authored quote prior Work is absent.")
        previous = (
            validate_hybrid_paragraph_receipt(
                prior_receipt, manifest, prior_work, ledger, archive, source_bundle=bundle
            ),
            digest,
        )
    else:
        manifest = load_hybrid_pipeline_policy_manifest(
            previous[0].receipt.policy_manifest_id, archive
        )
    verify_authored_quote_prefix(packet, (previous[0].node.id, previous[0].receipt.id, previous[1]))
    if not authored_quote_attribution_enabled(manifest):
        raise ValueError("Authored quote attribution lacks its pinned current policy.")
    current = next(
        (work for work in manifest.work_items if work.paragraph_node_id == packet.quote_node_id),
        None,
    )
    if (
        current is None
        or authored_quote_context_for_work(manifest, current, bundle, previous, ledger) != packet
    ):
        raise ValueError("Authored quote attribution differs from its exact verified predecessor.")
    return previous[0], manifest


def verify_authored_quote_prefix(
    quote: AuthoredQuoteContextPacket | None, prior: tuple[str, str, str] | None
) -> None:
    if quote is not None and prior != (
        quote.prior_node_id,
        quote.prior_receipt_id,
        quote.prior_receipt_sha256,
    ):
        raise ValueError("Authored quote source differs from its actual committed predecessor.")


type ReplayedParagraphStages = ValidatedHybridParagraphReceipt


def read_validated_hybrid_paragraph_receipt(
    *,
    manifest: HybridPipelinePolicyManifest,
    work: HybridParagraphWork,
    ledger: HybridDocumentLedger,
    archive: HybridDocumentArchive,
    source_bundle: DocumentRepresentationBundle | None = None,
    context_packet: HybridParagraphContextPacket | None = None,
    verified_predecessor: tuple[ValidatedHybridParagraphReceipt, str] | None = None,
) -> tuple[ValidatedHybridParagraphReceipt, str] | None:
    """Validate a receipt and reuse prior proof only from the same ordered read."""
    receipt_id = _receipt_id(
        paragraph_execution_fingerprint(work.input_fingerprint, context_packet)
    )
    loaded = _read_bound_hybrid_paragraph_receipt(
        manifest,
        work,
        receipt_id,
        ledger,
        archive,
        source_bundle=source_bundle,
        verified_predecessor=verified_predecessor,
    )
    if loaded is None:
        return None
    validated, digest = loaded
    if validated.receipt.context_packet != context_packet:
        raise ValueError("Paragraph Receipt does not match its selected context packet.")
    return validated, digest


def _read_bound_hybrid_paragraph_receipt(
    manifest: HybridPipelinePolicyManifest,
    work: HybridParagraphWork,
    receipt_id: str,
    ledger: HybridDocumentLedger,
    archive: HybridDocumentArchive,
    *,
    expected_sha256: str | None = None,
    source_bundle: DocumentRepresentationBundle | None = None,
    verified_predecessor: tuple[ValidatedHybridParagraphReceipt, str] | None = None,
) -> tuple[ValidatedHybridParagraphReceipt, str] | None:
    """Read the exact selected immutable receipt, never infer a cache choice."""
    try:
        payload = archive.read_hybrid_paragraph_receipt(receipt_id)
    except FileNotFoundError:
        return None
    digest = hashlib.sha256(payload).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("Stored Hybrid coverage no longer matches its Paragraph Receipts.")
    receipt = hybrid_paragraph_receipt_from_bytes(payload)
    if receipt.id != receipt_id:
        raise ValueError("Paragraph Receipt identity does not match its selected Archive path.")
    return validate_hybrid_paragraph_receipt(
        receipt,
        manifest,
        work,
        ledger,
        archive,
        source_bundle=source_bundle,
        verified_predecessor=verified_predecessor,
    ), digest


def static_mention_receipt_binding_id(work_input_fingerprint: str) -> str:
    return "hmb_" + work_input_fingerprint


def static_mention_receipt_binding_from_bytes(payload: bytes) -> StaticMentionReceiptBinding:
    return _parse_canonical(payload, StaticMentionReceiptBinding, "Static mention receipt binding")


def _static_mention_stage(validated: ValidatedHybridParagraphReceipt) -> HybridParagraphStageRecord:
    stage = validated.receipt.stages[0]
    if (
        stage.stage_id is not HybridStageId.HP1_MENTIONS
        or stage.output_id is None
        or stage.output_sha256 is None
        or not isinstance(
            validated.stage_outputs.get(HybridStageId.HP1_MENTIONS), HybridExtractionPreview
        )
    ):
        raise ValueError("Static mention binding requires verified HP1 evidence.")
    return stage


def _legacy_reduced_hp1_scope(
    receipt: HybridParagraphReceipt,
    manifest: HybridPipelinePolicyManifest,
    ledger: HybridDocumentLedger,
    scope: VerifiedInspectionCoverage | None,
) -> bool:
    if scope is None:
        return False
    run, change_set, report = scope.run, scope.change_set, scope.report
    work_nodes = {work.paragraph_node_id: work.ordinal for work in manifest.work_items}
    selected = tuple(work_nodes.get(item.paragraph_node_id, -1) for item in report.records)
    return (
        receipt.schema_version == "hybrid_paragraph_receipt_v1"
        and run.document_reconciliation_policy_id is None
        and ledger.get_ingestion_run(run.id) == run
        and ledger.get_ingestion_change_set(change_set.id) == change_set
        and run.ingestion_change_set_id == change_set.id
        and change_set.ingestion_run_id == run.id
        and change_set.coverage_report_digest
        == hashlib.sha256(canonical_hybrid_document_coverage_report_bytes(report)).hexdigest()
        and report.policy_manifest_id == manifest.id
        and report.policy_manifest_sha256 == receipt.policy_manifest_sha256
        and report.representation_id == receipt.representation_id
        and len(report.records) < len(manifest.work_items)
        and all(index >= 0 for index in selected)
        and selected == tuple(sorted(set(selected)))
        and not ledger.list_ingestion_paragraph_checkpoints(run.id)
        and any(
            item.receipt_id == receipt.id
            and item.paragraph_node_id == receipt.paragraph_node_id
            and item.receipt_sha256
            == hashlib.sha256(canonical_hybrid_paragraph_receipt_bytes(receipt)).hexdigest()
            for item in report.records
        )
    )


def verify_hp1_raw_execution_custody(
    preview: HybridExtractionPreview,
    receipt: HybridParagraphReceipt,
    manifest: HybridPipelinePolicyManifest,
    ledger: HybridDocumentLedger,
    archive: HybridDocumentArchive,
    inspection_scope: VerifiedInspectionCoverage | None,
) -> tuple[tuple[ExtractionTask, ModelRun], ...] | None:
    """Verify raw custody once, without imposing current execution pins on scoped legacy data."""
    error = "Static HP1 evidence differs from its exact source or execution policy."
    if (
        not preview.model_run_ids
        and not preview.extraction_task_ids
        and not any(
            item.startswith("ext_")
            for trace in preview.traces
            for item in trace.execution_record_ids
        )
    ):
        return ()
    retained_runs = tuple(ledger.get_model_run(run_id) for run_id in preview.model_run_ids)
    if not any(retained_runs) and _legacy_reduced_hp1_scope(
        receipt, manifest, ledger, inspection_scope
    ):
        if ledger.get_context_manifest_artifact(preview.context_manifest_id) is not None or any(
            ledger.get_extraction_task(task_id) is not None
            for task_id in preview.extraction_task_ids
        ):
            raise ValueError(error)
        for run_id in preview.model_run_ids:
            try:
                archive.read_model_run_output(run_id)
            except FileNotFoundError:
                continue
            raise ValueError(error)
        return None
    execution_ids = {item for trace in preview.traces for item in trace.execution_record_ids}
    if not set((*preview.extraction_task_ids, *preview.model_run_ids)).issubset(execution_ids):
        raise ValueError(error)
    traces_by_run: dict[str, list[ExtractionStageTrace]] = {}
    trace_error = "Static HP1 output differs from its exact retained HP1 execution trace."
    for trace in preview.traces:
        if not any(item.startswith("ext_") for item in trace.execution_record_ids):
            continue
        if (
            len(trace.execution_record_ids) != 2
            or trace.execution_record_ids[0] not in preview.extraction_task_ids
            or trace.execution_record_ids[1] not in preview.model_run_ids
        ):
            raise ValueError(trace_error)
        traces_by_run.setdefault(trace.execution_record_ids[1], []).append(trace)
    task_ids: set[str] = set()
    executions: list[tuple[ExtractionTask, ModelRun]] = []
    for run_id, run in zip(preview.model_run_ids, retained_runs, strict=True):
        if run is None:
            raise ValueError(error)
        task = ledger.get_extraction_task(run.extraction_task_id)
        if (
            task is None
            or run.id != run_id
            or task.task_fingerprint != run.task_fingerprint
            or task.execution_spec_digest != run.execution_spec_digest
            or task.id not in preview.extraction_task_ids
        ):
            raise ValueError(error)
        if ledger.get_context_manifest_artifact(task.context_manifest_id) is None:
            raise ValueError(error)
        task_ids.add(task.id)
        executions.append((task, run))
        traces = traces_by_run.get(run.id, [])
        authoritative = {
            trace.id
            for trace in traces
            if trace.stage_id
            in {"mention_proposal", "mention_interpretation", "mention_boundary_adjudication"}
        }
        if not authoritative:
            raise ValueError(trace_error)
        for trace in traces:
            if (
                trace.execution_record_ids != (task.id, run.id)
                or trace.output.get("model_run_status") != run.status.value
                or trace.output.get("model_run_id", run.id) != run.id
            ):
                raise ValueError(trace_error)
            if trace.stage_id == "mention_interpretation_reuse":
                original_trace_id = trace.output.get("reused_from_trace_id")
                if not isinstance(original_trace_id, str) or original_trace_id not in authoritative:
                    raise ValueError(trace_error)
                continue
            if (
                trace.id not in authoritative
                or "raw_output_sha256" not in trace.output
                or trace.output.get("raw_output_sha256") != run.output_digest
            ):
                raise ValueError(trace_error)
            if run.execution_receipt is not None:
                visible = trace.input.get("model_visible_input")
                if not isinstance(visible, str) or hashlib.sha256(visible.encode()).hexdigest() != (
                    run.execution_receipt.get("rendered_input_digest")
                ):
                    raise ValueError(trace_error)
            elif run.output_digest is not None:
                raise ValueError(trace_error)
        if (
            run.output_digest is not None
            and hashlib.sha256(archive.read_model_run_output(run.id)).hexdigest()
            != run.output_digest
        ):
            raise ValueError(error)
    if task_ids != set(preview.extraction_task_ids):
        raise ValueError(error)
    if ledger.get_context_manifest_artifact(preview.context_manifest_id) is None:
        raise ValueError(error)
    return tuple(executions)


def verify_static_mention_execution(
    manifest: HybridPipelinePolicyManifest,
    work: HybridParagraphWork,
    validated: ValidatedHybridParagraphReceipt,
    ledger: HybridDocumentLedger,
) -> None:
    """Verify pinned execution semantics over the already checked raw custody."""
    preview = validated.stage_outputs.get(HybridStageId.HP1_MENTIONS)
    if not isinstance(preview, HybridExtractionPreview):
        raise ValueError("Static mention receipt lacks its verified HP1 preview.")
    error = "Static HP1 evidence differs from its exact source or execution policy."
    pins = {(p.kind, p.identity): p.sha256 for p in manifest.pins}
    if (
        validated.receipt.input_fingerprint != work.input_fingerprint
        or preview.representation_id != manifest.representation_id
        or preview.paragraph_node_id != work.paragraph_node_id
        or pins.get(("policy", preview.policy_id))
        != hashlib.sha256(preview.policy_id.encode()).hexdigest()
        or pins.get(("prompt", "hybrid_mention_ontology_card_v1")) != preview.ontology_card_sha256
    ):
        raise ValueError(error)
    segments = {
        hybrid_source_segment_id(manifest.representation_id, work.paragraph_node_id, segment): (
            segment.exact_text,
            hashlib.sha256(segment.exact_text.encode()).hexdigest(),
        )
        for segment in paragraph_source_segments(validated.source_text, PARAGRAPH_SEGMENT_V2)
    }
    for candidate in preview.candidates:
        source = segments.get(candidate.source_segment_id)
        if (
            source is None
            or candidate.source_text_sha256 != source[1]
            or candidate.end > len(source[0])
            or source[0][candidate.start : candidate.end] != candidate.text
        ):
            raise ValueError(error)
    if any(
        trace.source_segment_id not in segments
        or segments[trace.source_segment_id][1] != trace.source_text_sha256
        for trace in preview.traces
    ):
        raise ValueError(error)
    contexts: dict[str, ContextManifest] = {}

    def context_for(context_id: str) -> ContextManifest:
        if context_id not in contexts:
            context = load_context_manifest(context_id, ledger, verified_bundle=validated.bundle)
            if (
                context.representation_id != manifest.representation_id
                or context.analysis_unit_payload.get("focus_node_ids") != [work.paragraph_node_id]
                or context.tokenizer_id != manifest.model_identity.get("tokenizer_id")
                or context.model_context_limit != manifest.model_identity.get("context_tokens")
                or context.reserved_output_tokens
                != manifest.model_identity.get("reserved_output_tokens")
                or context.safety_margin_tokens
                != manifest.model_identity.get("safety_margin_tokens")
                or pins.get(("prompt", context.prompt_id)) != context.prompt_digest
                or pins.get(("schema", context.schema_id)) != context.schema_digest
            ):
                raise ValueError(error)
            contexts[context_id] = context
        return contexts[context_id]

    if validated.hp1_raw_executions is None:
        raise ValueError(error)
    context_for(preview.context_manifest_id)
    for task, run in validated.hp1_raw_executions:
        context = context_for(task.context_manifest_id)
        if task.context_manifest_digest != context.manifest_digest:
            raise ValueError(error)
        if task.prompt_id == "hybrid_gliner_labels_v1":
            if (
                task.schema_id != "hybrid_mention_proposal_batch_v1"
                or run.runtime_identity != "in_process:gliner"
                or run.prompt_digest
                != _digest(
                    {"type_hints": manifest.mention_proposer_identity.get("requested_kinds")}
                )
                or run.schema_digest != hashlib.sha256(task.schema_id.encode()).hexdigest()
            ):
                raise ValueError(error)
            if run.status is ModelRunStatus.SUCCEEDED and any(
                run.model_identity.get(key) != manifest.mention_proposer_identity.get(pin_key)
                for key, pin_key in (
                    ("name", "model_id"),
                    ("proposer_id", "producer_id"),
                    ("revision", "model_revision"),
                )
            ):
                raise ValueError(error)
        elif (
            task.prompt_id != context.prompt_id
            or task.schema_id != context.schema_id
            or run.prompt_digest != context.prompt_digest
            or run.schema_digest != context.schema_digest
            or any(
                run.model_identity.get(key) != manifest.model_identity.get(key)
                for key in ("name", "weights_digest", "runtime", "tokenizer_id")
            )
            or run.generation_parameters != manifest.generation_parameters
        ):
            raise ValueError(error)


def read_static_mention_receipt(
    *,
    manifest: HybridPipelinePolicyManifest,
    work: HybridParagraphWork,
    ledger: HybridDocumentLedger,
    archive: HybridDocumentArchive,
    include_legacy: bool = True,
) -> tuple[ValidatedHybridParagraphReceipt, str] | None:
    """Use existing verified v1 or first variant; no standalone HP1 cache."""
    binding_id = static_mention_receipt_binding_id(work.input_fingerprint)
    try:
        raw = archive.read_static_mention_receipt_binding(binding_id)
    except FileNotFoundError:
        loaded = (
            read_validated_hybrid_paragraph_receipt(
                manifest=manifest, work=work, ledger=ledger, archive=archive
            )
            if include_legacy
            else None
        )
        if loaded is not None:
            verify_static_mention_execution(manifest, work, loaded[0], ledger)
        return loaded
    binding = static_mention_receipt_binding_from_bytes(raw)
    if binding.id != binding_id or binding.work_input_fingerprint != work.input_fingerprint:
        raise ValueError("Static mention binding belongs to different Work.")
    loaded = _read_bound_hybrid_paragraph_receipt(
        manifest,
        work,
        binding.receipt_id,
        ledger,
        archive,
        expected_sha256=binding.receipt_sha256,
    )
    if loaded is None:
        raise ValueError("Static mention binding lost its verified paragraph receipt.")
    validated, digest = loaded
    stage = _static_mention_stage(validated)
    if (stage.output_id, stage.output_sha256) != (
        binding.mention_preview_id,
        binding.mention_preview_sha256,
    ):
        raise ValueError("Static mention binding differs from its verified HP1 stage.")
    verify_static_mention_execution(manifest, work, validated, ledger)
    return validated, digest


def bind_static_mention_receipt(
    validated: ValidatedHybridParagraphReceipt,
    receipt_sha256: str,
    archive: HybridDocumentArchive,
) -> StaticMentionReceiptBinding:
    """Retain the first fully verified stage; never replace prior HP1 authority."""
    receipt = validated.receipt
    stage = _static_mention_stage(validated)
    assert stage.output_id is not None and stage.output_sha256 is not None
    binding_id = static_mention_receipt_binding_id(receipt.input_fingerprint)
    try:
        existing = archive.read_static_mention_receipt_binding(binding_id)
    except FileNotFoundError:
        binding = StaticMentionReceiptBinding(
            id=binding_id,
            work_input_fingerprint=receipt.input_fingerprint,
            receipt_id=receipt.id,
            receipt_sha256=receipt_sha256,
            mention_preview_id=stage.output_id,
            mention_preview_sha256=stage.output_sha256,
        )
        payload = (_canonical_json(binding.model_dump(mode="json")) + "\n").encode()
        archive.put_static_mention_receipt_binding(
            binding, payload, hashlib.sha256(payload).hexdigest()
        )
        return binding
    binding = static_mention_receipt_binding_from_bytes(existing)
    if (
        binding.id != binding_id
        or binding.work_input_fingerprint != receipt.input_fingerprint
        or (binding.mention_preview_id, binding.mention_preview_sha256)
        != (stage.output_id, stage.output_sha256)
    ):
        raise ValueError("Static mention binding cannot replace verified HP1 evidence.")
    return binding


def validate_native_linguistic_metadata_policy(
    pins: tuple[HybridPolicyPin, ...], hp4: HybridEventTriggerPreview
) -> None:
    pin = tuple(x for x in pins if x.identity == NATIVE_TOKEN_METADATA_POLICY_ID)
    if pin and tuple((x.kind, x.sha256) for x in pin) != (
        ("policy", hashlib.sha256(NATIVE_TOKEN_METADATA_POLICY_ID.encode()).hexdigest()),
    ):
        raise ValueError("Paragraph Receipt linguistic native metadata policy is invalid.")
    expected = NATIVE_TOKEN_METADATA_POLICY_ID if pin else None
    if any(
        t.configuration.get("token_metadata_policy") != expected
        for t in hp4.traces
        if t.stage_id == "linguistic_analysis"
    ):
        raise ValueError(
            "Paragraph Receipt linguistic native metadata differs from HP4 trace policy."
        )


def validate_standing_fact_route_policy(
    pins: tuple[HybridPolicyPin, ...], hp10: StandingFactPlan
) -> None:
    """Bind the retained Standing Fact Plan to its declared ordinary Work policy."""
    actual = tuple(pin for pin in pins if pin.identity.startswith("hybrid_standing_fact_v"))
    if tuple((pin.kind, pin.identity, pin.sha256) for pin in actual) != (
        ("policy", hp10.policy_id, hashlib.sha256(hp10.policy_id.encode()).hexdigest()),
    ):
        raise ValueError("Paragraph Receipt Standing Fact route policy is invalid.")


def validate_event_semantics_route_policy(
    pins: tuple[HybridPolicyPin, ...], hp6: HybridEventSemanticsPreview
) -> None:
    """Bind current literal correspondence to its declared ordinary Work policy."""
    actual = tuple(
        pin
        for pin in pins
        if pin.identity.startswith("hybrid_event_semantics_v")
        and not (pin.identity == "hybrid_event_semantics_v4" and pin.kind == "ontology")
    )
    if hp6.route_policy_id is None:
        # Historical Previews had no route policy field. Preserve their exact
        # reads but never permit a current Work pin to claim a historical output.
        legacy_ids = {
            f"hybrid_event_semantics_v{version}"
            for version in (6, 7, 8, 11, 12, 14, 15, 16, 18, 19)
        }
        if len(actual) <= 1 and all(
            pin.identity in legacy_ids
            and pin.kind == "policy"
            and pin.sha256 == hashlib.sha256(pin.identity.encode()).hexdigest()
            for pin in actual
        ):
            return
    elif tuple((pin.kind, pin.identity, pin.sha256) for pin in actual) == (
        ("policy", hp6.route_policy_id, hashlib.sha256(hp6.route_policy_id.encode()).hexdigest()),
    ):
        return
    raise ValueError("Paragraph Receipt Event semantics route policy is invalid.")


def validate_event_trigger_route_policy(
    pins: tuple[HybridPolicyPin, ...],
    hp4: HybridEventTriggerPreview,
    paragraph_text: str,
) -> None:
    """Bind the current source-route proof to this ordinary policy and actual Source."""
    reconciliations = tuple(
        trace
        for trace in hp4.traces
        if trace.stage_id == "event_trigger_reconciliation"
        and trace.stage_version == TRIGGER_RECONCILIATION_POLICY_ID
    )
    expected = {HYBRID_EVENT_TRIGGER_POLICY_ID, TRIGGER_RECONCILIATION_POLICY_ID}
    actual = tuple(pin for pin in pins if pin.identity in expected)
    if not actual and hp4.policy_id != HYBRID_EVENT_TRIGGER_POLICY_ID and not reconciliations:
        return
    if (
        hp4.policy_id != HYBRID_EVENT_TRIGGER_POLICY_ID
        or len(actual) != len(expected)
        or {pin.identity for pin in actual} != expected
        or any(
            pin.kind != "policy" or pin.sha256 != hashlib.sha256(pin.identity.encode()).hexdigest()
            for pin in actual
        )
    ):
        raise ValueError("Paragraph Receipt deterministic Event route policy is invalid.")
    source_digests = {
        hybrid_source_segment_id(
            hp4.representation_id, hp4.paragraph_node_id, segment
        ): hashlib.sha256(segment.exact_text.encode()).hexdigest()
        for segment in paragraph_source_segments(paragraph_text, PARAGRAPH_SEGMENT_V3)
    }
    failures = tuple(
        trace
        for trace in hp4.traces
        if trace.stage_id == "event_candidate_analysis"
        and trace.status is ExtractionStageStatus.FAILED
    )
    completed_or_failed = (*reconciliations, *failures)
    if any(
        source_digests.get(trace.source_segment_id) != trace.source_text_sha256
        for trace in completed_or_failed
    ):
        raise ValueError("Paragraph Receipt deterministic Event route differs from its Source.")
    if len(completed_or_failed) != len(source_digests) or {
        trace.source_segment_id for trace in completed_or_failed
    } != set(source_digests):
        raise ValueError("Paragraph Receipt deterministic Event route segment coverage is invalid.")


def named_source_policy(
    manifest: HybridPipelinePolicyManifest,
) -> NamedSourceContextPolicyId | None:
    pins = tuple(
        pin
        for pin in manifest.pins
        if pin.identity in (LEGACY_NAMED_SOURCE_CONTEXT_POLICY_ID, NAMED_SOURCE_CONTEXT_POLICY_ID)
    )
    if not pins:
        return None
    (pin,) = pins
    if pin.kind != "policy" or pin.sha256 != hashlib.sha256(pin.identity.encode()).hexdigest():
        raise ValueError("Named source context policy is invalid.")
    return (
        LEGACY_NAMED_SOURCE_CONTEXT_POLICY_ID
        if pin.identity == LEGACY_NAMED_SOURCE_CONTEXT_POLICY_ID
        else NAMED_SOURCE_CONTEXT_POLICY_ID
    )


def verify_named_source_decisions(
    preview: HybridReferencePreview,
    manifest: HybridPipelinePolicyManifest,
    bundle: DocumentRepresentationBundle,
    ledger: HybridDocumentLedger,
    archive: HybridDocumentArchive,
) -> None:
    """Reopen exact named-source local task, trace and actual bounded verdict."""
    verify_named_source_judgment_evidence(
        preview.named_source_context,
        preview.reference_decisions,
        preview.named_source_decisions,
        tuple(
            trace for trace in preview.traces if trace.stage_id == NAMED_SOURCE_CONTEXT_TASK_TYPE
        ),
        preview.named_source_overflow_mention_ids,
        manifest,
        bundle,
        ledger,
        archive,
    )


def verify_late_named_source_judgments(
    evidence: NamedSourceJudgmentEvidence,
    reference_preview: HybridReferencePreview,
    manifest: HybridPipelinePolicyManifest,
    bundle: DocumentRepresentationBundle,
    ledger: HybridDocumentLedger,
    archive: HybridDocumentArchive,
) -> None:
    if evidence.packet.late_scope is None or not late_named_identity_enabled(manifest):
        raise ValueError("Late named-source judgment lacks its exact pinned scope.")
    verify_named_source_judgment_evidence(
        evidence.packet,
        reference_preview.reference_decisions,
        evidence.decisions,
        evidence.traces,
        evidence.overflow_mention_ids,
        manifest,
        bundle,
        ledger,
        archive,
    )


def verify_named_source_judgment_evidence(
    packet: NamedSourceContextPacket | None,
    reference_decisions: tuple[ReferenceDecision, ...],
    decisions: tuple[NamedSourceContextDecision, ...],
    traces: tuple[ExtractionStageTrace, ...],
    overflow_ids: tuple[str, ...],
    manifest: HybridPipelinePolicyManifest,
    bundle: DocumentRepresentationBundle,
    ledger: HybridDocumentLedger,
    archive: HybridDocumentArchive,
) -> None:
    """One exact raw-output, trace and context verifier for earlier or late source judgments."""
    eligible, overflow = named_source_judgment_targets(packet, reference_decisions)
    expected_targets = {target.mention_id for target in eligible}
    actual_targets = {decision.target_mention_id for decision in decisions}
    expected_traces = {decision.trace_id for decision in decisions}
    actual_traces = {
        trace.id for trace in traces if trace.stage_id == NAMED_SOURCE_CONTEXT_TASK_TYPE
    }
    if (
        expected_targets != actual_targets
        or tuple(d.target_mention_id for d in decisions) != tuple(t.mention_id for t in eligible)
        or overflow_ids != overflow
        or len(decisions) != len(expected_targets)
        or expected_traces != actual_traces
        or len(expected_traces) != len(expected_targets)
        or len(traces) != len(expected_traces)
    ):
        raise ValueError("Paragraph Receipt lacks exact named source judgment coverage.")
    if packet is None or not eligible:
        return
    prompt_id = named_source_prompt_id(packet.policy_id)
    error = "Named source judgment differs from its exact retained execution."
    targets = {target.mention_id: target for target in packet.targets}
    trace_by_id = {trace.id: trace for trace in traces}
    pins = {(pin.kind, pin.identity): pin.sha256 for pin in manifest.pins}
    contexts: dict[str, ContextManifest] = {}
    for decision in decisions:
        target = targets[decision.target_mention_id]
        if target.selected_prior_mention_id != decision.prior_mention_id:
            raise ValueError(error)
        prior = next(
            entry for entry in target.candidates if entry.mention_id == decision.prior_mention_id
        )
        local_input = named_source_context_task_input(
            target, prior, policy_id=packet.policy_id, bundle=bundle, late_scope=packet.late_scope
        )
        task = ledger.get_extraction_task(decision.extraction_task_id)
        run = ledger.get_model_run(decision.model_run_id)
        trace = trace_by_id[decision.trace_id]
        if (
            task is None
            or run is None
            or task.task_type != NAMED_SOURCE_CONTEXT_TASK_TYPE
            or task.input_candidate_ids != (target.mention_id, prior.mention_id)
            or task.context_manifest_payload.get("task_local_input_digest")
            != hashlib.sha256(local_input).hexdigest()
            or run.extraction_task_id != task.id
            or run.task_fingerprint != task.task_fingerprint
            or run.execution_spec_digest != task.execution_spec_digest
            or (decision.verdict is not None) != (run.status is ModelRunStatus.SUCCEEDED)
            or run.status != decision.model_status
            or run.output_digest != decision.raw_output_sha256
            or trace.stage_id != NAMED_SOURCE_CONTEXT_TASK_TYPE
            or trace.stage_version != prompt_id
            or trace.source_segment_id != target.source_segment_id
            or trace.source_text_sha256 != target.source_text_sha256
            or trace.input_record_ids != tuple(sorted(task.input_candidate_ids))
            or trace.execution_record_ids != (task.id, run.id)
            or trace.configuration.get("packet_sha256") != packet.semantic_packet_sha256
            or trace.output.get("raw_output_sha256") != run.output_digest
            or trace.output.get("model_run_status") != run.status.value
            or trace.output.get("verdict") != (decision.verdict.value if decision.verdict else None)
            or trace.output.get("reason") != decision.reason
            or trace.status
            != (
                ExtractionStageStatus.COMPLETED
                if decision.verdict is not None
                else ExtractionStageStatus.BLOCKED
            )
        ):
            raise ValueError(error)
        if task.context_manifest_id not in contexts:
            contexts[task.context_manifest_id] = load_context_manifest(
                task.context_manifest_id, ledger, verified_bundle=bundle
            )
        context = contexts[task.context_manifest_id]
        rendered = context.rendered_input + b"\n\n[task]\n" + local_input
        if packet.late_scope is not None:
            node = next(n for n in bundle.nodes if n.id == target.span.node_id)
            view = next(v for v in bundle.text_views if v.id == node.text_view_id)
            segment = next(
                s
                for s in paragraph_source_segments(
                    view.text[node.start_char : node.end_char], PARAGRAPH_SEGMENT_V3
                )
                if hybrid_source_segment_id(bundle.representation.id, node.id, s)
                == target.source_segment_id
            )
            if (
                context.source_segment_policy_id != PARAGRAPH_SEGMENT_V3
                or context.source_segment_label != segment.label
                or context.analysis_unit_payload.get("source_segment_label") != segment.label
                or context.analysis_unit_payload.get("planner_policy_id")
                != LATE_NAMED_SOURCE_IDENTITY_POLICY_ID
            ):
                raise ValueError(error)
        if (
            context.analysis_unit_payload.get("focus_node_ids") != [target.span.node_id]
            or context.prompt_id != prompt_id
            or task.prompt_id != context.prompt_id
            or task.schema_id != context.schema_id
            or context.schema_id != SEMANTIC_REFERENCE_VALIDATION_SCHEMA_ID
            or task.context_manifest_digest != context.manifest_digest
            or pins.get(("prompt", context.prompt_id)) != context.prompt_digest
            or pins.get(("schema", context.schema_id)) != context.schema_digest
            or run.prompt_digest != context.prompt_digest
            or run.schema_digest != context.schema_digest
            or any(
                run.model_identity.get(key) != manifest.model_identity.get(key)
                for key in ("name", "weights_digest", "runtime", "tokenizer_id")
            )
            or run.generation_parameters != manifest.generation_parameters
            or trace.input.get("model_visible_input") != rendered.decode()
            or (
                run.execution_receipt is not None
                and run.execution_receipt.get("rendered_input_digest")
                != hashlib.sha256(rendered).hexdigest()
            )
        ):
            raise ValueError(error)
        if run.output_digest is not None:
            raw = archive.read_model_run_output(run.id)
            if hashlib.sha256(raw).hexdigest() != run.output_digest:
                raise ValueError(error)
            if run.status is ModelRunStatus.SUCCEEDED:
                if run.execution_receipt is None:
                    raise ValueError(error)
                verdict = parse_semantic_reference_candidate_validation_output(raw)
                if verdict.verdict != decision.verdict or verdict.reason != decision.reason:
                    raise ValueError(error)
        elif run.status is ModelRunStatus.SUCCEEDED:
            raise ValueError(error)


def read_hybrid_paragraph_stage_outputs(
    receipt: HybridParagraphReceipt, archive: HybridDocumentArchive
) -> dict[HybridStageId, object]:
    """Read the exact top-level stage bytes named by one verified receipt."""
    outputs: dict[HybridStageId, object] = {}
    for stage in receipt.stages:
        if stage.disposition is HybridStageDisposition.NOT_RUN:
            continue
        assert stage.output_id is not None and stage.output_sha256 is not None
        raw, parsed = read_hybrid_stage_output(stage.stage_id, stage.output_id, archive)
        if hashlib.sha256(raw).hexdigest() != stage.output_sha256:
            raise ValueError("Paragraph Receipt stage digest does not match Archive bytes.")
        parsed_id = getattr(parsed, "id", None)
        if parsed_id != stage.output_id:
            raise ValueError("Paragraph Receipt stage identity does not match Archive bytes.")
        if hybrid_stage_output_status(parsed) != stage.terminal_status:
            raise ValueError("Paragraph Receipt stage status does not match Archive bytes.")
        outputs[stage.stage_id] = parsed
    return outputs


def validate_hybrid_paragraph_receipt(
    receipt: HybridParagraphReceipt,
    manifest: HybridPipelinePolicyManifest,
    work: HybridParagraphWork,
    ledger: HybridDocumentLedger,
    archive: HybridDocumentArchive,
    *,
    source_bundle: DocumentRepresentationBundle | None = None,
    verified_predecessor: tuple[ValidatedHybridParagraphReceipt, str] | None = None,
    inspection_scope: VerifiedInspectionCoverage | None = None,
) -> ValidatedHybridParagraphReceipt:
    """Validate one receipt, reusing only the ordered same-snapshot prior receipt proof."""
    manifest_payload = archive.read_hybrid_pipeline_policy_manifest(manifest.id)
    if (
        hybrid_pipeline_policy_manifest_from_bytes(manifest_payload) != manifest
        or hashlib.sha256(manifest_payload).hexdigest() != receipt.policy_manifest_sha256
    ):
        raise ValueError("Paragraph Receipt policy evidence does not match its digest.")
    if (
        receipt.policy_manifest_id != manifest.id
        or receipt.representation_id != manifest.representation_id
        or receipt.paragraph_node_id != work.paragraph_node_id
        or receipt.analysis_unit_id != work.analysis_unit_id
        or receipt.input_fingerprint != work.input_fingerprint
    ):
        raise ValueError("Paragraph Receipt does not match its planned work.")
    bundle = (
        source_bundle
        if source_bundle is not None
        else _require_bundle(receipt.representation_id, ledger)
    )
    node = next((item for item in bundle.nodes if item.id == receipt.paragraph_node_id), None)
    if (
        node is None
        or node.node_type != "paragraph"
        or bundle.representation.id != receipt.representation_id
    ):
        raise ValueError("Paragraph Receipt authoritative node is missing or invalid.")
    text_view = next(
        (item for item in bundle.text_views if item.id == node.text_view_id),
        None,
    )
    if text_view is None:
        raise ValueError("Paragraph Receipt authoritative text view is missing.")
    source_text = text_view.text[node.start_char : node.end_char]
    if hashlib.sha256(source_text.encode()).hexdigest() != work.source_text_sha256:
        raise ValueError("Paragraph Receipt authoritative text digest changed.")
    outputs = read_hybrid_paragraph_stage_outputs(receipt, archive)
    hp10 = outputs.get(HybridStageId.HP10_STANDING_FACTS)
    if isinstance(hp10, StandingFactPlan):
        validate_standing_fact_route_policy(manifest.pins, hp10)
    hp6 = outputs.get(HybridStageId.HP6_EVENT_SEMANTICS)
    if isinstance(hp6, HybridEventSemanticsPreview):
        validate_event_semantics_route_policy(manifest.pins, hp6)
    _validate_stage_lineage(receipt, outputs)
    hp1 = outputs.get(HybridStageId.HP1_MENTIONS)
    if isinstance(hp1, HybridExtractionPreview):
        validate_literal_uri_mention_decisions(hp1, bundle)
    named_policy = named_source_policy(manifest)
    hp2 = outputs.get(HybridStageId.HP2_REFERENCES)
    hp4 = outputs.get(HybridStageId.HP4_EVENT_TRIGGERS)
    named = hp2.named_source_context if isinstance(hp2, HybridReferencePreview) else None
    quote = receipt.context_packet.authored_quote if receipt.context_packet else None
    quote_enabled = authored_quote_context_enabled(manifest)
    quote_attribution_enabled = authored_quote_attribution_enabled(manifest)
    quote_predecessor = None
    if quote_enabled:
        structural = authored_quote_predecessor(node, bundle)
        if (structural is None) != (quote is None):
            raise ValueError("Authored quote receipt is missing or outside its source dependency.")
        if quote is not None:
            if work.ordinal == 0 or structural is None:
                raise ValueError("Authored quote requires its earlier source paragraph.")
            prior_work = manifest.work_items[work.ordinal - 1]
            if prior_work.paragraph_node_id != structural[0].id:
                raise ValueError("Authored quote predecessor Work is invalid.")
            previous = verified_predecessor
            if previous is None:
                previous = _read_bound_hybrid_paragraph_receipt(
                    manifest,
                    prior_work,
                    quote.prior_receipt_id,
                    ledger,
                    archive,
                    expected_sha256=quote.prior_receipt_sha256,
                    source_bundle=bundle,
                )
            if previous is None:
                raise ValueError("Authored quote predecessor receipt is missing.")
            verify_authored_quote_prefix(
                quote, (previous[0].node.id, previous[0].receipt.id, previous[1])
            )
            quote_predecessor = previous
            expected_quote = authored_quote_context_for_work(
                manifest, work, bundle, previous, ledger
            )
            if expected_quote != quote:
                raise ValueError("Authored quote packet differs from its exact retained carrier.")
    elif quote is not None:
        raise ValueError("Authored quote context lacks its pinned policy.")
    if isinstance(hp6, HybridEventSemanticsPreview) and hp6.authored_quote_context != (
        quote if hp6.terminal_status is not HybridEventSemanticsStatus.BLOCKED else None
    ):
        raise ValueError("HP-6 authored quote candidate differs from its exact receipt context.")
    if isinstance(hp6, HybridEventSemanticsPreview) and (
        hp6.authored_quote_attribution_policy
        != (
            AUTHORED_QUOTE_ATTRIBUTION_POLICY_ID
            if quote is not None
            and quote_attribution_enabled
            and hp6.terminal_status is not HybridEventSemanticsStatus.BLOCKED
            else None
        )
    ):
        raise ValueError("HP-6 authored quote attribution differs from its pinned policy.")
    if named_policy is not None:
        if named is not None and named.policy_id != named_policy:
            raise ValueError("Named source context packet differs from its pinned policy.")
        if isinstance(hp2, HybridReferencePreview):
            verify_named_source_decisions(hp2, manifest, bundle, ledger, archive)
    elif named is not None:
        raise ValueError("Named source context lacks its pinned policy.")
    if named_policy is not None or quote is not None:
        expected = bind_paragraph_context(
            work.input_fingerprint,
            named.semantic_packet_sha256 if named is not None else None,
            quote,
        )
        if receipt.context_packet != expected:
            raise ValueError("Paragraph Receipt differs from its exact named/quote context.")
    if isinstance(hp4, HybridEventTriggerPreview):
        validate_native_linguistic_metadata_policy(manifest.pins, hp4)
        validate_event_trigger_route_policy(manifest.pins, hp4, source_text)
    if isinstance(hp4, HybridEventTriggerPreview) and isinstance(hp6, HybridEventSemanticsPreview):
        fingerprint = next(
            (
                pin.sha256
                for pin in manifest.pins
                if pin.kind == "model_resource" and pin.identity == PREDICATE_ARGUMENT_RESOURCE_PIN
            ),
            None,
        )
        discovery = next(
            (pin for pin in manifest.pins if pin.identity == PREDICATE_ARGUMENT_DISCOVERY_PIN), None
        )
        if discovery is not None and (
            discovery.kind != "policy"
            or discovery.sha256
            != hashlib.sha256(PREDICATE_ARGUMENT_DISCOVERY_PIN.encode()).hexdigest()
            or fingerprint is None
        ):
            raise ValueError("Paragraph Receipt native predicate discovery policy is invalid.")
        validate_predicate_argument_policy(
            hp4, hp6.traces, fingerprint, native_discovery=discovery is not None
        )
        bindings = tuple(
            pin for pin in manifest.pins if pin.identity.startswith("native_literal_roles_")
        )
        if len(bindings) > 1:
            raise ValueError("Paragraph Receipt has conflicting native literal role policies.")
        binding = bindings[0] if bindings else None
        if binding is not None and (
            binding.identity not in NATIVE_LITERAL_ROLE_POLICIES
            or binding.kind != "policy"
            or binding.sha256 != hashlib.sha256(binding.identity.encode()).hexdigest()
            or discovery is None
        ):
            raise ValueError("Paragraph Receipt native literal role policy is invalid.")
        if binding is not None and not native_literal_binding_matches_route(
            binding.identity, hp6.route_policy_id
        ):
            raise ValueError(
                "Paragraph Receipt native context binding and Event route policy disagree."
            )
        auxiliary_pin = next(
            (
                pin
                for pin in manifest.pins
                if pin.identity == NATIVE_AUXILIARY_PRESENTATION_POLICY_ID
            ),
            None,
        )
        if auxiliary_pin is not None and (
            auxiliary_pin.kind != "policy"
            or auxiliary_pin.sha256
            != hashlib.sha256(NATIVE_AUXILIARY_PRESENTATION_POLICY_ID.encode()).hexdigest()
            or binding is None
            or binding.identity not in NATIVE_AUXILIARY_ROLE_POLICIES
        ):
            raise ValueError("Paragraph Receipt auxiliary presentation policy is invalid.")
        if any(
            item.auxiliary_presentation_policy is not None and auxiliary_pin is None
            for item in hp6.direct_assessments
        ):
            raise ValueError("Paragraph Receipt auxiliary presentation lacks its pinned policy.")
        if any(
            item.specialist_binding_policy != (binding.identity if binding is not None else None)
            for item in hp6.direct_assessments
            if item.predicate_argument_trace_id is not None
        ):
            raise ValueError(
                "Paragraph Receipt literal binding policy differs from its specialist assessment."
            )
    hp7 = outputs.get(HybridStageId.HP7_PROPOSAL_PLAN)
    replayed_parent = None
    if isinstance(hp7, HybridProposalPlan):
        replayed_parent = replay_hybrid_proposal_plan(
            hp7.id,
            ledger,
            archive,
            source_bundle=bundle,
            verified_quote_predecessor=quote_predecessor,
        )
        if replayed_parent.plan != hp7:
            raise ValueError("Paragraph Receipt HP-7 replay changed its Plan.")
    if isinstance(hp10, StandingFactPlan):
        if (
            load_standing_fact_plan(
                hp10.id, ledger, archive, source_bundle=bundle, replayed_parent=replayed_parent
            )
            != hp10
        ):
            raise ValueError("Paragraph Receipt HP-10 replay changed its Plan.")
        proposal_ids = tuple(sorted(item.id for item in hp10.proposed_changes))
        if receipt.proposed_change_ids != proposal_ids:
            raise ValueError("Paragraph Receipt ProposedChange IDs do not match HP-10.")
    elif receipt.proposed_change_ids:
        raise ValueError("Paragraph Receipt has proposals without an HP-10 Plan.")
    validated = ValidatedHybridParagraphReceipt(
        receipt,
        bundle,
        node,
        source_text,
        outputs,
        replayed_parent.native_direct_sources if replayed_parent else (),
        qualified_role_identity_enabled(manifest),
        late_named_identity_enabled(manifest),
        replayed_parent.native_role_sources if replayed_parent else (),
        verify_hp1_raw_execution_custody(hp1, receipt, manifest, ledger, archive, inspection_scope)
        if isinstance(hp1, HybridExtractionPreview)
        else None,
    )
    if validated.hp1_raw_executions and _legacy_reduced_hp1_scope(
        receipt, manifest, ledger, inspection_scope
    ):
        verify_static_mention_execution(manifest, work, validated, ledger)
    return validated


def build_hybrid_document_coverage_report(
    *,
    ingestion_run_id: str,
    manifest: HybridPipelinePolicyManifest,
    ledger: HybridDocumentLedger,
    archive: HybridDocumentArchive,
) -> HybridDocumentCoverageReport:
    """Require the exact committed Run receipt for every planned paragraph."""
    checkpoints = ledger.list_ingestion_paragraph_checkpoints(ingestion_run_id)
    if any(item.ingestion_run_id != ingestion_run_id for item in checkpoints):
        raise ValueError("Hybrid document coverage includes a foreign Run checkpoint.")
    report = _reconcile_hybrid_document_coverage_report(
        manifest=manifest,
        bindings=checkpoints,
        ledger=ledger,
        archive=archive,
    )
    canonical = canonical_hybrid_document_coverage_report_bytes(report)
    digest = hashlib.sha256(canonical).hexdigest()
    archive.put_hybrid_document_coverage_report(report, canonical, digest)
    return report


def _reconcile_hybrid_document_coverage_report(
    *,
    manifest: HybridPipelinePolicyManifest,
    bindings: tuple[IngestionParagraphCheckpoint, ...] | tuple[HybridDocumentCoverageRecord, ...],
    ledger: HybridDocumentLedger,
    archive: HybridDocumentArchive,
    replayed_stages: list[ReplayedParagraphStages] | None = None,
) -> HybridDocumentCoverageReport:
    manifest_payload = archive.read_hybrid_pipeline_policy_manifest(manifest.id)
    if hybrid_pipeline_policy_manifest_from_bytes(manifest_payload) != manifest:
        raise ValueError("Hybrid document coverage policy evidence changed.")
    manifest_sha256 = hashlib.sha256(manifest_payload).hexdigest()
    records: list[HybridDocumentCoverageRecord] = []
    source_bundle: DocumentRepresentationBundle | None = None
    previous: tuple[ValidatedHybridParagraphReceipt, str] | None = None
    if len(bindings) < len(manifest.work_items):
        raise ValueError(f"Hybrid document coverage is missing paragraph {len(bindings)}.")
    if len(bindings) != len(manifest.work_items):
        raise ValueError("Hybrid document coverage has unexpected paragraph bindings.")
    for work, bound in zip(manifest.work_items, bindings, strict=True):
        if (bound.ordinal, bound.paragraph_node_id) != (work.ordinal, work.paragraph_node_id):
            raise ValueError("Hybrid document coverage does not match ordered planned work.")
        loaded = _read_bound_hybrid_paragraph_receipt(
            manifest,
            work,
            bound.receipt_id,
            ledger,
            archive,
            expected_sha256=bound.receipt_sha256,
            source_bundle=source_bundle,
            verified_predecessor=previous,
        )
        if loaded is None:
            raise ValueError(f"Hybrid document coverage is missing paragraph {work.ordinal}.")
        validated, receipt_sha256 = loaded
        source_bundle = validated.bundle
        previous = loaded
        receipt = validated.receipt
        if replayed_stages is not None:
            replayed_stages.append(validated)
        records.append(
            HybridDocumentCoverageRecord(
                ordinal=work.ordinal,
                paragraph_node_id=work.paragraph_node_id,
                input_fingerprint=work.input_fingerprint,
                receipt_id=receipt.id,
                receipt_sha256=receipt_sha256,
                status=receipt.status,
                proposed_change_ids=receipt.proposed_change_ids,
                gap_reasons=receipt.gap_reasons,
            )
        )
    return HybridDocumentCoverageReport.from_records(
        policy_manifest_id=manifest.id,
        policy_manifest_sha256=manifest_sha256,
        representation_id=manifest.representation_id,
        records=tuple(records),
    )


def close_hybrid_document_ingestion(
    input: HybridDocumentClosureInput,
    *,
    ledger: HybridDocumentLedger,
    archive: HybridDocumentArchive,
) -> HybridDocumentClosureResult:
    """Close one fully accounted HP-8 document inside the caller's transaction."""
    coverage_bytes = archive.read_hybrid_document_coverage_report(input.report_id)
    report, manifest = _load_hybrid_document_coverage_scope(
        input.report_id, coverage_bytes, archive
    )
    if (
        report.representation_id != input.representation_id
        or manifest.representation_id != input.representation_id
    ):
        raise ValueError("HP-8 closure representation does not match its coverage.")
    ingestion_run = ledger.get_ingestion_run(input.ingestion_run_id)
    if ingestion_run is None:
        raise ValueError("HP-8 closure references a missing IngestionRun.")
    frozen = load_frozen_analysis_plan(
        manifest.frozen_analysis_plan_id,
        ledger,
        expected_sha256=manifest.frozen_analysis_plan_sha256,
    )
    analysis_run_id = _content_id("arn", {"coverage_report_id": report.id})
    existing_run = ledger.get_analysis_run(analysis_run_id)
    existing_items = (
        tuple(ledger.list_planned_items_for_analysis_run(analysis_run_id))
        if existing_run is not None
        else ()
    )
    # Check the receipt bytes after admitting the frozen plan and before writing the closure.
    replayed_stages: list[ReplayedParagraphStages] = []
    _verify_hybrid_document_coverage_report(
        report, manifest, ledger, archive, replayed_stages=replayed_stages
    )
    checkpoints = ledger.list_ingestion_paragraph_checkpoints(input.ingestion_run_id)
    if any(item.ingestion_run_id != input.ingestion_run_id for item in checkpoints) or tuple(
        (item.ordinal, item.paragraph_node_id, item.receipt_id, item.receipt_sha256)
        for item in checkpoints
    ) != tuple(
        (item.ordinal, item.paragraph_node_id, item.receipt_id, item.receipt_sha256)
        for item in report.records
    ):
        raise ValueError("HP-8 closure coverage differs from its Run's committed receipts.")
    receipts = tuple(v.receipt for v in replayed_stages)
    model_runs_by_paragraph = tuple(
        hybrid_stage_model_runs(v.stage_outputs) for v in replayed_stages
    )
    closure = _build_hybrid_document_closure_plan(
        input=input,
        report=report,
        manifest=manifest,
        ingestion_run=ingestion_run,
        analysis_run_id=analysis_run_id,
        frozen_analysis_plan_id=frozen.id,
        receipts=receipts,
        existing_run=existing_run,
        existing_items=existing_items,
    )
    if existing_run is None:
        ledger.commit_analysis_run_scope(
            analysis_run=closure.analysis_run,
            planned_items=closure.planned_items,
        )
    _record_hybrid_analysis_attempts(
        planned_items=closure.planned_items,
        model_runs_by_paragraph=model_runs_by_paragraph,
        ledger=ledger,
    )
    from kotekomi_application.committed_graph_delta import (
        CommittedGraphArchive,
        CommittedGraphLedger,
        read_graph_identity_reconciliation_authority,
    )

    parents = tuple(
        plan
        for v in replayed_stages
        if isinstance(
            plan := v.stage_outputs.get(HybridStageId.HP10_STANDING_FACTS), StandingFactPlan
        )
    )
    graph_authority = read_graph_identity_reconciliation_authority(
        input.ingestion_run_id,
        cast(CommittedGraphLedger, ledger),
        cast(CommittedGraphArchive, archive),
        bindings=tuple(zip(checkpoints, replayed_stages, strict=True)),
    )
    reconciliation_preview = build_document_entity_reconciliation_preview(
        parents,
        ledger,
        representation_id=input.representation_id,
        graph_authority=graph_authority,
    )
    publish_document_entity_reconciliation_preview(reconciliation_preview, archive)
    document_proposal_plan = build_reconciled_document_proposal_plan(
        reconciliation_preview, parents, ledger, graph_authority=graph_authority
    )
    publish_reconciled_document_proposal_plan(document_proposal_plan, archive)
    submit_reconciled_document_proposal_plan(
        document_proposal_plan,
        submitted_at=input.closed_at,
        ledger=ledger,
        archive=archive,
    )
    change_set = build_ingestion_change_set_record(
        ingestion_run_id=input.ingestion_run_id,
        analysis_run_id=closure.analysis_run.id,
        representation_id=input.representation_id,
        coverage_report_digest=hashlib.sha256(coverage_bytes).hexdigest(),
        proposed_change_ids=tuple(item.id for item in document_proposal_plan.proposed_changes),
        analysis_origin=closure.analysis_origin,
        closed_at=input.closed_at,
    )
    ledger.save_ingestion_change_set(change_set)
    captured = complete_ingestion_run_as_captured(
        CompleteIngestionRunCapturedInput(
            ingestion_run_id=input.ingestion_run_id,
            normalized_source_url=input.normalized_source_url,
            source_id=input.source_id,
            document_id=input.document_id,
            representation_id=input.representation_id,
            provenance_activity_id=input.capture_provenance_activity_id,
            analysis_run_id=closure.analysis_run.id,
            ingestion_change_set_id=change_set.id,
        ),
        cast(IngestionRunRepository, ledger),
        _FixedClock(input.closed_at),
    )
    return HybridDocumentClosureResult(
        captured,
        closure.analysis_run,
        change_set,
        report,
        reconciliation_preview,
        document_proposal_plan,
    )


def _build_hybrid_document_closure_plan(
    *,
    input: HybridDocumentClosureInput,
    report: HybridDocumentCoverageReport,
    manifest: HybridPipelinePolicyManifest,
    ingestion_run: IngestionRun,
    analysis_run_id: str,
    frozen_analysis_plan_id: str,
    receipts: tuple[HybridParagraphReceipt, ...],
    existing_run: AnalysisRun | None,
    existing_items: tuple[PlannedAnalysisItem, ...],
) -> _HybridDocumentClosurePlan:
    """Resolve deterministic closure state before applying ledger effects."""
    state = (
        AnalysisRunState.COMPLETE_WITH_GAPS
        if report.status is HybridDocumentCoverageStatus.COMPLETE_WITH_GAPS
        else AnalysisRunState.COMPLETE
    )
    expected_run = AnalysisRun(
        id=analysis_run_id,
        document_id=input.document_id,
        representation_id=input.representation_id,
        frozen_analysis_plan_id=frozen_analysis_plan_id,
        coverage_policy_id=HYBRID_DOCUMENT_POLICY_ID,
        state=state,
        started_at=ingestion_run.started_at,
        completed_at=input.closed_at,
    )
    planned_items = tuple(
        PlannedAnalysisItem(
            id=_content_id(
                "pai",
                {
                    "analysis_run_id": analysis_run_id,
                    "analysis_unit_id": work.analysis_unit_id,
                },
            ),
            analysis_run_id=analysis_run_id,
            analysis_unit_id=work.analysis_unit_id,
            task_type=HYBRID_DOCUMENT_TASK_TYPE,
            required=True,
            dependencies=(),
            expected_manifest_id=receipt.context_manifest_id,
            input_fingerprint=receipt.execution_fingerprint,
        )
        for work, receipt in zip(manifest.work_items, receipts, strict=True)
    )
    if existing_run is not None:
        expected_run = expected_run.model_copy(
            update={
                "started_at": existing_run.started_at,
                "completed_at": existing_run.completed_at,
            }
        )
        if existing_run != expected_run or tuple(
            sorted(existing_items, key=lambda item: item.id)
        ) != tuple(sorted(planned_items, key=lambda item: item.id)):
            raise ValueError("Existing HP-8 AnalysisRun conflicts with document coverage.")
        expected_run = existing_run
    analysis_origin = input.analysis_origin
    if report.required_paragraph_count == 0:
        analysis_origin = (
            IngestionChangeSetOrigin.REUSED
            if existing_run is not None
            else IngestionChangeSetOrigin.EXECUTED
        )
    return _HybridDocumentClosurePlan(expected_run, planned_items, analysis_origin)


def load_hybrid_pipeline_policy_manifest(
    manifest_id: str,
    archive: HybridDocumentArchive,
) -> HybridPipelinePolicyManifest:
    payload = archive.read_hybrid_pipeline_policy_manifest(manifest_id)
    manifest = hybrid_pipeline_policy_manifest_from_bytes(payload)
    if manifest.id != manifest_id:
        raise ValueError("Stored Hybrid Pipeline Policy identity does not match its path.")
    return manifest


def load_hybrid_document_coverage_report(
    report_id: str,
    ledger: HybridDocumentLedger,
    archive: HybridDocumentArchive,
) -> HybridDocumentCoverageReport:
    payload = archive.read_hybrid_document_coverage_report(report_id)
    report, manifest = _load_hybrid_document_coverage_scope(report_id, payload, archive)
    _verify_hybrid_document_coverage_report(report, manifest, ledger, archive)
    return report


def replay_hybrid_document_coverage_with_stages(
    report_id: str,
    payload: bytes,
    ledger: HybridDocumentLedger,
    archive: HybridDocumentArchive,
) -> tuple[HybridDocumentCoverageReport, tuple[ReplayedParagraphStages, ...]]:
    """Replay the selected coverage bytes and return their independently checked stages."""
    report, manifest = _load_hybrid_document_coverage_scope(report_id, payload, archive)
    replayed_stages: list[ReplayedParagraphStages] = []
    _verify_hybrid_document_coverage_report(
        report, manifest, ledger, archive, replayed_stages=replayed_stages
    )
    return report, tuple(replayed_stages)


def _load_hybrid_document_coverage_scope(
    report_id: str, payload: bytes, archive: HybridDocumentArchive
) -> tuple[HybridDocumentCoverageReport, HybridPipelinePolicyManifest]:
    report = hybrid_document_coverage_report_from_bytes(payload)
    if report.id != report_id:
        raise ValueError("Stored Hybrid coverage identity does not match its path.")
    manifest = load_hybrid_pipeline_policy_manifest(report.policy_manifest_id, archive)
    manifest_bytes = canonical_hybrid_pipeline_policy_manifest_bytes(manifest)
    if hashlib.sha256(manifest_bytes).hexdigest() != report.policy_manifest_sha256:
        raise ValueError("Hybrid coverage policy evidence does not match its digest.")
    return report, manifest


def _verify_hybrid_document_coverage_report(
    report: HybridDocumentCoverageReport,
    manifest: HybridPipelinePolicyManifest,
    ledger: HybridDocumentLedger,
    archive: HybridDocumentArchive,
    *,
    replayed_stages: list[ReplayedParagraphStages] | None = None,
) -> None:
    rebuilt = _reconcile_hybrid_document_coverage_report(
        manifest=manifest,
        bindings=report.records,
        ledger=ledger,
        archive=archive,
        replayed_stages=replayed_stages,
    )
    if rebuilt != report:
        raise ValueError("Stored Hybrid coverage no longer matches its Paragraph Receipts.")


def canonical_hybrid_pipeline_policy_manifest_bytes(
    manifest: HybridPipelinePolicyManifest,
) -> bytes:
    return (_canonical_json(manifest.model_dump(mode="json")) + "\n").encode()


def hybrid_pipeline_policy_manifest_from_bytes(payload: bytes) -> HybridPipelinePolicyManifest:
    return _parse_canonical(payload, HybridPipelinePolicyManifest, "Hybrid Pipeline Policy")


def canonical_hybrid_paragraph_receipt_bytes(receipt: HybridParagraphReceipt) -> bytes:
    return (_canonical_json(receipt.model_dump(mode="json")) + "\n").encode()


def hybrid_paragraph_receipt_from_bytes(payload: bytes) -> HybridParagraphReceipt:
    return _parse_canonical(payload, HybridParagraphReceipt, "Paragraph Receipt")


def canonical_hybrid_document_coverage_report_bytes(
    report: HybridDocumentCoverageReport,
) -> bytes:
    return (_canonical_json(report.model_dump(mode="json")) + "\n").encode()


def hybrid_document_coverage_report_from_bytes(payload: bytes) -> HybridDocumentCoverageReport:
    return _parse_canonical(payload, HybridDocumentCoverageReport, "Hybrid coverage report")


@dataclass(frozen=True)
class _FixedClock:
    value: datetime

    def now(self) -> datetime:
        return self.value


def hybrid_stage_output_status(output: object) -> str:
    """Return the terminal status of an executed output, including plans with no status field."""
    terminal = getattr(output, "terminal_status", "complete")
    return cast(str, getattr(terminal, "value", terminal))


def read_hybrid_stage_output(
    stage_id: HybridStageId,
    output_id: str,
    archive: HybridDocumentArchive,
) -> tuple[bytes, object]:
    if stage_id is HybridStageId.HP1_MENTIONS:
        raw = archive.read_hybrid_extraction_preview(output_id)
        parsed = hybrid_extraction_preview_from_bytes(raw)
        canonical = canonical_hybrid_extraction_preview_bytes(parsed)
    elif stage_id is HybridStageId.HP2_REFERENCES:
        raw = archive.read_hybrid_reference_preview(output_id)
        parsed = hybrid_reference_preview_from_bytes(raw)
        canonical = canonical_hybrid_reference_preview_bytes(parsed)
    elif stage_id is HybridStageId.HP3_GROUNDING:
        raw = archive.read_hybrid_entity_grounding_preview(output_id)
        return raw, hybrid_entity_grounding_preview_from_bytes(raw)
    elif stage_id is HybridStageId.HP4_EVENT_TRIGGERS:
        return archive.read_hybrid_event_trigger_preview(output_id)
    elif stage_id is HybridStageId.HP6_EVENT_SEMANTICS:
        return archive.read_hybrid_event_semantics_preview(output_id)
    elif stage_id is HybridStageId.HP7_PROPOSAL_PLAN:
        raw = archive.read_hybrid_proposal_plan(output_id)
        return raw, hybrid_proposal_plan_from_bytes(raw)
    else:
        raw = archive.read_standing_fact_plan(output_id)
        return raw, standing_fact_plan_from_bytes(raw)
    # The HP-1 and HP-2 decoders validate the model without checking its encoding.
    if canonical != raw:
        raise ValueError("Hybrid stage output does not use canonical encoding.")
    return raw, parsed


def hybrid_stage_model_runs(
    outputs: Mapping[HybridStageId, object],
) -> tuple[tuple[HybridStageId, str], ...]:
    """Read ModelRun memberships from parsed stage outputs."""
    references: list[tuple[HybridStageId, str]] = []
    for stage_id, output in outputs.items():
        raw_model_run_ids = getattr(output, "model_run_ids", ())
        if not isinstance(raw_model_run_ids, tuple):
            raise ValueError("Hybrid stage ModelRun references are invalid.")
        for model_run_id in cast(tuple[object, ...], raw_model_run_ids):
            if not isinstance(model_run_id, str):
                raise ValueError("Hybrid stage ModelRun references are invalid.")
            references.append((stage_id, model_run_id))
    return tuple(references)


def _record_hybrid_analysis_attempts(
    *,
    planned_items: tuple[PlannedAnalysisItem, ...],
    model_runs_by_paragraph: tuple[tuple[tuple[HybridStageId, str], ...], ...],
    ledger: HybridDocumentLedger,
) -> None:
    memberships = tuple(
        (item, stage_id, model_run_id)
        for item, model_runs in zip(planned_items, model_runs_by_paragraph, strict=True)
        for stage_id, model_run_id in model_runs
    )
    requested_ids = tuple(sorted({model_run_id for _, _, model_run_id in memberships}))
    found_ids = {run.id for run in ledger.list_model_runs_by_ids(requested_ids)}
    if found_ids != set(requested_ids):
        raise ValueError("Hybrid analysis membership references a missing ModelRun.")
    for item, stage_id, model_run_id in memberships:
        ledger.save_analysis_item_attempt(
            AnalysisItemAttempt(
                id=_content_id(
                    "aia",
                    {
                        "planned_item_id": item.id,
                        "model_run_id": model_run_id,
                        "execution_role": stage_id.value,
                    },
                ),
                planned_item_id=item.id,
                model_run_id=model_run_id,
                execution_role=stage_id.value,
            )
        )


def _validate_stage_lineage(
    receipt: HybridParagraphReceipt,
    outputs: dict[HybridStageId, object],
) -> None:
    hp1 = outputs.get(HybridStageId.HP1_MENTIONS)
    if hp1 is None:
        raise ValueError("Paragraph Receipt requires HP-1 evidence.")
    if (
        getattr(hp1, "representation_id", None) != receipt.representation_id
        or getattr(hp1, "paragraph_node_id", None) != receipt.paragraph_node_id
        or getattr(hp1, "context_manifest_id", None) != receipt.context_manifest_id
    ):
        raise ValueError("Paragraph Receipt HP-1 source binding is invalid.")
    previous = hp1
    for stage_id in HYBRID_STAGE_ORDER[1:]:
        current = outputs.get(stage_id)
        if current is None:
            following = HYBRID_STAGE_ORDER[stage_id_index(stage_id) + 1 :]
            if any(outputs.get(later) is not None for later in following):
                raise ValueError("Paragraph Receipt skips an executed stage.")
            break
        parent_id = (
            getattr(current, "parent_plan_id", None)
            if stage_id is HybridStageId.HP10_STANDING_FACTS
            else getattr(current, "parent_preview_id", None)
        )
        if parent_id != getattr(previous, "id", None):
            raise ValueError("Paragraph Receipt stage parent lineage is invalid.")
        if (
            getattr(current, "representation_id", receipt.representation_id)
            != receipt.representation_id
        ):
            raise ValueError("Paragraph Receipt stage representation is invalid.")
        if (
            getattr(current, "paragraph_node_id", receipt.paragraph_node_id)
            != receipt.paragraph_node_id
        ):
            raise ValueError("Paragraph Receipt stage paragraph is invalid.")
        previous = current


def stage_id_index(stage_id: HybridStageId) -> int:
    return HYBRID_STAGE_ORDER.index(stage_id)


def _policy_payload(manifest: HybridPipelinePolicyManifest) -> dict[str, JsonValue]:
    return {
        "schema_version": manifest.schema_version,
        "policy_id": manifest.policy_id,
        "representation_id": manifest.representation_id,
        "frozen_analysis_plan_id": manifest.frozen_analysis_plan_id,
        "frozen_analysis_plan_sha256": manifest.frozen_analysis_plan_sha256,
        "selected_node_count": manifest.selected_node_count,
        "excluded_node_count": manifest.excluded_node_count,
        "model_identity": cast(JsonValue, manifest.model_identity),
        "generation_parameters": cast(JsonValue, manifest.generation_parameters),
        "mention_proposer_identity": cast(JsonValue, manifest.mention_proposer_identity),
        "entity_linker_identity": cast(JsonValue, manifest.entity_linker_identity),
        "pins": [cast(JsonValue, item.model_dump(mode="json")) for item in manifest.pins],
    }


def _work_fingerprint(policy_digest: str, work: HybridParagraphWork) -> str:
    return _digest(
        {
            "policy_digest": policy_digest,
            "ordinal": work.ordinal,
            "analysis_unit_id": work.analysis_unit_id,
            "analysis_unit_fingerprint": work.analysis_unit_fingerprint,
            "paragraph_node_id": work.paragraph_node_id,
            "source_text_sha256": work.source_text_sha256,
        }
    )


def _require_bundle(
    representation_id: str,
    ledger: AnalysisCoverageLedger,
) -> DocumentRepresentationBundle:
    bundle = ledger.get_document_representation_bundle(representation_id)
    if bundle is None:
        raise ValueError("Hybrid document orchestration requires a representation.")
    return bundle


def paragraph_execution_fingerprint(
    static_work_fingerprint: str,
    context_packet: HybridParagraphContextPacket | None,
) -> str:
    """Only semantic packet evidence may vary the reusable static Work key."""
    if context_packet is None:
        return static_work_fingerprint
    context_packet = HybridParagraphContextPacket.model_validate(context_packet)
    if context_packet.work_input_fingerprint != static_work_fingerprint:
        raise ValueError("Paragraph context packet is outside its static Work.")
    return _digest(
        {
            "static_work_fingerprint": static_work_fingerprint,
            "context_packet_version": context_packet.schema_version,
            "semantic_packet_sha256": context_packet.semantic_packet_sha256,
        }
    )


def _receipt_id(input_fingerprint: str) -> str:
    return f"hpr_{input_fingerprint[:_HASH_ID_LENGTH]}"


def _content_id(prefix: str, payload: object) -> str:
    return f"{prefix}_{_digest(payload)[:_HASH_ID_LENGTH]}"


def _digest(payload: object) -> str:
    return hashlib.sha256(_canonical_json(payload).encode()).hexdigest()


def _canonical_json(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _parse_canonical[T: BaseModel](payload: bytes, model: type[T], label: str) -> T:
    try:
        json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{label} is not valid JSON.") from error
    try:
        parsed = model.model_validate_json(payload)
    except ValueError as error:
        raise ValueError(f"{label} failed contract validation: {error}") from error
    canonical = (_canonical_json(parsed.model_dump(mode="json")) + "\n").encode()
    if canonical != payload:
        raise ValueError(f"{label} does not use canonical encoding.")
    return parsed


def _ordered_distinct(label: str, values: tuple[str, ...]) -> None:
    if tuple(sorted(set(values))) != values:
        raise ValueError(f"{label} must be ordered and distinct.")


def _distinct(label: str, values: tuple[str, ...]) -> None:
    if len(set(values)) != len(values):
        raise ValueError(f"{label} must be distinct.")
