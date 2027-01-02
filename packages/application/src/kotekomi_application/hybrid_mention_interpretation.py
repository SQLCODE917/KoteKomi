"""Source-grounded hybrid mention proposal and interpretation contracts."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal, Protocol, Self, cast

from kotekomi_domain import (
    DocumentNode,
    DocumentRepresentationBundle,
    ExtractionTask,
    ModelRun,
    ModelRunStatus,
)
from kotekomi_domain.models import (
    PDF_LITERAL_URI_DISPLAY_EDGE,
    JsonValue,
    validate_literal_uri_display_edge,
)
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.context_planning import (
    PARAGRAPH_SEGMENT_V2,
    SourceSegment,
    paragraph_source_segments,
)
from kotekomi_application.extraction_stage_trace import (
    ExtractionStageStatus,
    ExtractionStageTrace,
    validate_extraction_stage_trace_chain,
)
from kotekomi_application.hybrid_mention_boundary_adjudication import (
    MentionBoundaryAdjudication,
    effective_mention_candidate_ids,
    unresolved_mention_candidate_ids,
)
from kotekomi_application.mention_proposer import (
    MentionProposal,
    MentionProposalBatch,
    MentionProposalInput,
    MentionProposer,
)
from kotekomi_application.model_run_timing import ModelRunTiming
from kotekomi_application.organization_mention_boundary_reconciliation import (
    reconcile_organization_mention_boundaries,
)
from kotekomi_application.organization_mention_qualification import (
    MentionCandidate as OrganizationMentionCandidate,
)
from kotekomi_application.organization_mention_qualification import (
    MentionProposalObservation as OrganizationMentionProposalObservation,
)
from kotekomi_application.ports import ArchivePutOutcome
from kotekomi_application.source_occurrences import source_occurrences

HYBRID_MENTION_BOUNDARY_POLICY_ID = "hybrid_mention_boundary_v2"
HYBRID_MENTION_PREVIEW_POLICY_ID = "hybrid_mention_preview_v3"
HYBRID_MENTION_PROPOSAL_SCHEMA_ID = "hybrid_mention_occurrence_selection_text_v1"
HYBRID_MENTION_INTERPRETATION_SCHEMA_ID = "hybrid_mention_interpretation_text_v3"
HYBRID_MENTION_INTERPRETATION_PROMPT_ID = "hybrid_mention_interpretation_task_v3"

_SHA256_PATTERN = r"^[a-f0-9]{64}$"
_ID_PATTERN = r"^[a-z]+_[a-f0-9]{24}$"


class Referentiality(StrEnum):
    SPECIFIC_ENTITY = "specific_entity"
    GENERIC_CLASS = "generic_class"
    ANAPHORIC = "anaphoric"
    UNCLEAR = "unclear"


class ContextualKind(StrEnum):
    PERSON = "person"
    ORGANIZATION = "organization"
    GOVERNMENT = "government"
    GEOPOLITICAL_ENTITY = "geopolitical_entity"
    PLACE = "place"
    EVENT = "event"
    PROJECT = "project"
    INITIATIVE = "initiative"
    PRODUCT = "product"
    POLICY = "policy"
    PUBLICATION = "publication"
    OTHER = "other"
    UNCLEAR = "unclear"


class DiscourseRole(StrEnum):
    ACTOR = "actor"
    PARTICIPANT = "participant"
    ORIGIN = "origin"
    LOCATION = "location"
    OBJECT = "object"
    MODIFIER = "modifier"
    OTHER = "other"
    UNCLEAR = "unclear"


class MentionBoundaryStatus(StrEnum):
    RESOLVED = "resolved"
    AMBIGUOUS = "ambiguous"
    UNCONTESTED = "uncontested"
    SOURCE_EXCLUDED = "source_excluded"


class HybridPreviewStatus(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    BLOCKED = "blocked"


PROPOSER_CONTEXTUAL_KINDS = tuple(
    sorted(
        kind.value
        for kind in ContextualKind
        if kind not in {ContextualKind.OTHER, ContextualKind.UNCLEAR}
    )
)


class MentionObservation(BaseModel):
    """One source-valid observation with complete proposer lineage."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=_ID_PATTERN)]
    source_segment_id: Annotated[str, Field(min_length=1)]
    start: Annotated[int, Field(ge=0)]
    end: Annotated[int, Field(gt=0)]
    text: Annotated[str, Field(min_length=1)]
    type_hints: tuple[ContextualKind, ...]
    producer_id: Annotated[str, Field(min_length=1)]
    execution_record_id: Annotated[str, Field(min_length=1)]
    score: Annotated[float, Field(ge=0.0, le=1.0)] | None = None
    diagnostics: tuple[Annotated[str, Field(min_length=1)], ...] = ()

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if self.end <= self.start:
            raise ValueError("MentionObservation requires a valid half-open range.")
        if not self.type_hints:
            raise ValueError("MentionObservation requires at least one type hint.")
        if tuple(sorted(set(self.type_hints), key=lambda item: item.value)) != self.type_hints:
            raise ValueError("MentionObservation type hints must be ordered and distinct.")
        if tuple(sorted(set(self.diagnostics))) != self.diagnostics:
            raise ValueError("MentionObservation diagnostics must be ordered and distinct.")
        expected = _id(
            "mob",
            self.source_segment_id,
            str(self.start),
            str(self.end),
            self.text,
            self.producer_id,
            self.execution_record_id,
            *(hint.value for hint in self.type_hints),
        )
        if self.id != expected:
            raise ValueError("MentionObservation ID does not match its contents.")
        return self


class MentionCandidate(BaseModel):
    """One exact source span with every matching proposer observation."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=_ID_PATTERN)]
    source_segment_id: Annotated[str, Field(min_length=1)]
    source_text_sha256: Annotated[str, Field(pattern=_SHA256_PATTERN)]
    start: Annotated[int, Field(ge=0)]
    end: Annotated[int, Field(gt=0)]
    text: Annotated[str, Field(min_length=1)]
    observation_ids: tuple[Annotated[str, Field(pattern=_ID_PATTERN)], ...]
    type_hints: tuple[ContextualKind, ...]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if self.end <= self.start:
            raise ValueError("MentionCandidate requires a valid half-open range.")
        _require_ordered_distinct("observation IDs", self.observation_ids)
        if not self.observation_ids:
            raise ValueError("MentionCandidate requires proposer evidence.")
        if not self.type_hints:
            raise ValueError("MentionCandidate requires at least one type hint.")
        if tuple(sorted(set(self.type_hints), key=lambda item: item.value)) != self.type_hints:
            raise ValueError("MentionCandidate type hints must be ordered and distinct.")
        expected = _id(
            "mnc",
            self.source_segment_id,
            self.source_text_sha256,
            str(self.start),
            str(self.end),
            self.text,
        )
        if self.id != expected:
            raise ValueError("MentionCandidate ID does not match its source span.")
        return self


class MentionBoundaryDecision(BaseModel):
    """One deterministic decision over an overlapping candidate component."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=_ID_PATTERN)]
    source_segment_id: Annotated[str, Field(min_length=1)]
    status: MentionBoundaryStatus
    rule_id: Annotated[str, Field(min_length=1)]
    candidate_ids: tuple[Annotated[str, Field(pattern=_ID_PATTERN)], ...]
    selected_candidate_ids: tuple[Annotated[str, Field(pattern=_ID_PATTERN)], ...]
    preserved_candidate_ids: tuple[Annotated[str, Field(pattern=_ID_PATTERN)], ...]
    alias_evidence_candidate_ids: tuple[Annotated[str, Field(pattern=_ID_PATTERN)], ...] = ()
    diagnostics: tuple[Annotated[str, Field(min_length=1)], ...] = ()

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        for label, values in (
            ("candidate IDs", self.candidate_ids),
            ("selected candidate IDs", self.selected_candidate_ids),
            ("preserved candidate IDs", self.preserved_candidate_ids),
            ("alias evidence candidate IDs", self.alias_evidence_candidate_ids),
            ("diagnostics", self.diagnostics),
        ):
            _require_ordered_distinct(label, values)
        if self.preserved_candidate_ids != self.candidate_ids:
            raise ValueError("MentionBoundaryDecision must preserve every candidate.")
        if not set(self.selected_candidate_ids).issubset(self.candidate_ids):
            raise ValueError("MentionBoundaryDecision selected an unknown candidate.")
        nonselecting = self.status in {
            MentionBoundaryStatus.AMBIGUOUS,
            MentionBoundaryStatus.SOURCE_EXCLUDED,
        }
        if self.status is MentionBoundaryStatus.AMBIGUOUS and self.selected_candidate_ids:
            raise ValueError("An ambiguous MentionBoundaryDecision cannot select a candidate.")
        if self.status is MentionBoundaryStatus.SOURCE_EXCLUDED and self.selected_candidate_ids:
            raise ValueError("A source-excluded MentionBoundaryDecision cannot select a candidate.")
        if not nonselecting and not self.selected_candidate_ids:
            raise ValueError("A resolved MentionBoundaryDecision must select a candidate.")
        if (self.status is MentionBoundaryStatus.SOURCE_EXCLUDED) != self.rule_id.startswith(
            "source_literal_uri_display_v1:"
        ):
            raise ValueError(
                "Source-excluded MentionBoundaryDecision requires exact URI display provenance."
            )
        if self.status is MentionBoundaryStatus.SOURCE_EXCLUDED and (
            len(self.candidate_ids) != 1 or self.alias_evidence_candidate_ids or self.diagnostics
        ):
            raise ValueError("A literal URI source exclusion must preserve one exact candidate.")
        expected = _id(
            "mbd",
            HYBRID_MENTION_BOUNDARY_POLICY_ID,
            self.source_segment_id,
            self.rule_id,
            *self.candidate_ids,
        )
        if self.id != expected:
            raise ValueError("MentionBoundaryDecision ID does not match its contents.")
        return self


class MentionInterpretation(BaseModel):
    """One model judgment associated with its bound candidate and exact support."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=_ID_PATTERN)]
    candidate_id: Annotated[str, Field(pattern=_ID_PATTERN)]
    referentiality: Referentiality
    contextual_kind: ContextualKind
    discourse_role: DiscourseRole
    support_segment_id: Annotated[str, Field(min_length=1)]
    model_run_id: Annotated[str, Field(min_length=1)]
    trace_id: Annotated[str, Field(pattern=r"^xst_[a-f0-9]{24}$")]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        expected = _id(
            "mit",
            self.candidate_id,
            self.referentiality.value,
            self.contextual_kind.value,
            self.discourse_role.value,
            self.support_segment_id,
            self.model_run_id,
            self.trace_id,
        )
        if self.id != expected:
            raise ValueError("MentionInterpretation ID does not match its contents.")
        return self


class HybridExtractionPreview(BaseModel):
    """Immutable derived evidence for one terminal HP-1 run."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["hybrid_extraction_preview_v3"] = "hybrid_extraction_preview_v3"
    id: Annotated[str, Field(pattern=r"^hxp_[a-f0-9]{24}$")]
    representation_id: Annotated[str, Field(min_length=1)]
    paragraph_node_id: Annotated[str, Field(min_length=1)]
    context_manifest_id: Annotated[str, Field(min_length=1)]
    policy_id: Literal["hybrid_mention_preview_v3"] = HYBRID_MENTION_PREVIEW_POLICY_ID
    ontology_card_sha256: Annotated[str, Field(pattern=_SHA256_PATTERN)]
    observations: tuple[MentionObservation, ...] = ()
    candidates: tuple[MentionCandidate, ...] = ()
    boundary_decisions: tuple[MentionBoundaryDecision, ...] = ()
    boundary_adjudications: tuple[MentionBoundaryAdjudication, ...] = ()
    interpretations: tuple[MentionInterpretation, ...] = ()
    extraction_task_ids: tuple[Annotated[str, Field(min_length=1)], ...] = ()
    model_run_ids: tuple[Annotated[str, Field(min_length=1)], ...] = ()
    traces: tuple[ExtractionStageTrace, ...] = ()
    terminal_status: HybridPreviewStatus
    diagnostics: tuple[Annotated[str, Field(min_length=1)], ...] = ()

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        for label, values in (
            ("extraction task IDs", self.extraction_task_ids),
            ("model run IDs", self.model_run_ids),
            ("diagnostics", self.diagnostics),
        ):
            _require_ordered_distinct(label, values)
        if tuple(sorted(self.observations, key=_observation_key)) != self.observations:
            raise ValueError("HybridExtractionPreview observations must use source order.")
        if tuple(sorted(self.candidates, key=_candidate_key)) != self.candidates:
            raise ValueError("HybridExtractionPreview candidates must use source order.")
        if (
            tuple(
                sorted(self.boundary_decisions, key=lambda item: (item.source_segment_id, item.id))
            )
            != self.boundary_decisions
        ):
            raise ValueError("HybridExtractionPreview boundary decisions must be ordered.")
        if (
            tuple(
                sorted(
                    self.boundary_adjudications,
                    key=lambda item: (item.source_segment_id, item.boundary_decision_id, item.id),
                )
            )
            != self.boundary_adjudications
        ):
            raise ValueError("HybridExtractionPreview boundary adjudications must be ordered.")
        candidate_by_id = {item.id: item for item in self.candidates}
        if len(candidate_by_id) != len(self.candidates):
            raise ValueError("HybridExtractionPreview repeats a MentionCandidate.")
        observation_by_id = {item.id: item for item in self.observations}
        observation_ids = set(observation_by_id)
        if len(observation_by_id) != len(self.observations):
            raise ValueError("HybridExtractionPreview repeats a MentionObservation.")
        if any(
            not set(candidate.observation_ids).issubset(observation_ids)
            for candidate in self.candidates
        ):
            raise ValueError("HybridExtractionPreview candidate evidence is incomplete.")
        candidate_observation_ids = {
            observation_id
            for candidate in self.candidates
            for observation_id in candidate.observation_ids
        }
        if candidate_observation_ids != observation_ids:
            raise ValueError("HybridExtractionPreview must retain every valid observation.")
        trace_ids = {item.id for item in self.traces}
        if any(
            observation.execution_record_id not in self.model_run_ids
            and observation.execution_record_id not in trace_ids
            for observation in self.observations
        ):
            raise ValueError("HybridExtractionPreview observation provenance is missing.")
        decided_candidate_ids = tuple(
            candidate_id
            for decision in self.boundary_decisions
            for candidate_id in decision.candidate_ids
        )
        if len(set(decided_candidate_ids)) != len(decided_candidate_ids) or set(
            decided_candidate_ids
        ) != set(candidate_by_id):
            raise ValueError("HybridExtractionPreview decisions must partition its candidates.")
        if any(
            candidate_by_id[candidate_id].source_segment_id != decision.source_segment_id
            for decision in self.boundary_decisions
            for candidate_id in decision.candidate_ids
        ):
            raise ValueError("HybridExtractionPreview boundary source identity drifted.")
        decision_by_id = {item.id: item for item in self.boundary_decisions}
        if len(decision_by_id) != len(self.boundary_decisions):
            raise ValueError("HybridExtractionPreview repeats a boundary decision.")
        adjudicated_decision_ids: set[str] = set()
        for adjudication in self.boundary_adjudications:
            decision = decision_by_id.get(adjudication.boundary_decision_id)
            if decision is None:
                raise ValueError("HybridExtractionPreview adjudication parent is missing.")
            if adjudication.boundary_decision_id in adjudicated_decision_ids:
                raise ValueError("HybridExtractionPreview repeats a boundary adjudication.")
            adjudicated_decision_ids.add(adjudication.boundary_decision_id)
            if decision.status is not MentionBoundaryStatus.AMBIGUOUS:
                raise ValueError("Only an ambiguous boundary decision can be adjudicated.")
            if adjudication.source_segment_id != decision.source_segment_id:
                raise ValueError("HybridExtractionPreview adjudication source identity drifted.")
            if {item.candidate_id for item in adjudication.judgments} != set(
                decision.candidate_ids
            ):
                raise ValueError(
                    "HybridExtractionPreview adjudication must cover its parent candidates."
                )
            if any(
                candidate_by_id[item.candidate_id].source_text_sha256
                != adjudication.source_text_sha256
                for item in adjudication.judgments
            ):
                raise ValueError("HybridExtractionPreview adjudication source digest drifted.")
        selected_candidate_ids = set(
            effective_mention_candidate_ids(
                self.boundary_decisions,
                self.boundary_adjudications,
            )
        )
        interpretation_candidate_ids = tuple(item.candidate_id for item in self.interpretations)
        if len(set(interpretation_candidate_ids)) != len(interpretation_candidate_ids) or not set(
            interpretation_candidate_ids
        ).issubset(selected_candidate_ids):
            raise ValueError(
                "HybridExtractionPreview interpretations reference invalid candidates."
            )
        expected_interpretation_order = tuple(
            sorted(
                self.interpretations,
                key=lambda item: (*_candidate_key(candidate_by_id[item.candidate_id]), item.id),
            )
        )
        if expected_interpretation_order != self.interpretations:
            raise ValueError("HybridExtractionPreview interpretations must use source order.")
        interpretation_required_ids = {
            candidate_id
            for candidate_id in selected_candidate_ids
            if "kotekomi_reference_marker_v1"
            not in {
                observation_by_id[observation_id].producer_id
                for observation_id in candidate_by_id[candidate_id].observation_ids
            }
        }
        if self.terminal_status is HybridPreviewStatus.COMPLETE and (
            set(interpretation_candidate_ids) != interpretation_required_ids
        ):
            raise ValueError("A complete HybridExtractionPreview requires every interpretation.")
        if (
            self.terminal_status is HybridPreviewStatus.COMPLETE
            and unresolved_mention_candidate_ids(
                self.boundary_decisions,
                self.boundary_adjudications,
            )
        ):
            raise ValueError(
                "A complete HybridExtractionPreview cannot retain unresolved boundaries."
            )
        has_incomplete_stage = any(
            trace.status is not ExtractionStageStatus.COMPLETED for trace in self.traces
        )
        if self.terminal_status is HybridPreviewStatus.COMPLETE and has_incomplete_stage:
            raise ValueError("A complete HybridExtractionPreview cannot contain a failed stage.")
        if self.terminal_status is HybridPreviewStatus.PARTIAL and not self.diagnostics:
            raise ValueError("A partial HybridExtractionPreview requires a diagnostic.")
        if self.terminal_status is HybridPreviewStatus.BLOCKED and any(
            (
                self.observations,
                self.candidates,
                self.boundary_decisions,
                self.boundary_adjudications,
                self.interpretations,
            )
        ):
            raise ValueError(
                "A blocked HybridExtractionPreview cannot contain reconciled evidence."
            )
        if self.terminal_status is HybridPreviewStatus.BLOCKED and not self.diagnostics:
            raise ValueError("A blocked HybridExtractionPreview requires a diagnostic.")
        if (
            tuple(
                sorted(
                    self.traces, key=lambda item: (item.source_segment_id, item.ordinal, item.id)
                )
            )
            != self.traces
        ):
            raise ValueError("HybridExtractionPreview traces must be ordered.")
        trace_ids = {item.id for item in self.traces}
        if len(trace_ids) != len(self.traces):
            raise ValueError("HybridExtractionPreview repeats an ExtractionStageTrace.")
        if any(item.trace_id not in trace_ids for item in self.interpretations):
            raise ValueError("HybridExtractionPreview interpretation trace is missing.")
        if any(item.trace_id not in trace_ids for item in self.boundary_adjudications):
            raise ValueError("HybridExtractionPreview adjudication trace is missing.")
        if any(item.model_run_id not in self.model_run_ids for item in self.interpretations):
            raise ValueError("HybridExtractionPreview interpretation ModelRun is missing.")
        if any(
            item.model_run_id not in self.model_run_ids
            or item.extraction_task_id not in self.extraction_task_ids
            for item in self.boundary_adjudications
        ):
            raise ValueError("HybridExtractionPreview adjudication execution evidence is missing.")
        execution_ids = set(self.extraction_task_ids) | set(self.model_run_ids)
        if any(
            not set(trace.execution_record_ids).issubset(execution_ids) for trace in self.traces
        ):
            raise ValueError("HybridExtractionPreview trace execution evidence is missing.")
        traced_execution_ids = {
            execution_id for trace in self.traces for execution_id in trace.execution_record_ids
        }
        if traced_execution_ids != execution_ids:
            raise ValueError("HybridExtractionPreview must trace every execution record.")
        traced_source_segment_ids = {trace.source_segment_id for trace in self.traces}
        if any(
            interpretation.support_segment_id not in traced_source_segment_ids
            for interpretation in self.interpretations
        ):
            raise ValueError("HybridExtractionPreview interpretation support is missing.")
        traces_by_segment: dict[str, list[ExtractionStageTrace]] = defaultdict(list)
        for trace in self.traces:
            traces_by_segment[trace.source_segment_id].append(trace)
        for segment_traces in traces_by_segment.values():
            validate_extraction_stage_trace_chain(tuple(segment_traces))
        if self.id != _preview_id(self.model_dump(mode="json", exclude={"id"})):
            raise ValueError("HybridExtractionPreview ID does not match its contents.")
        return self


class PreviewStore(Protocol):
    """Publish and reload immutable HybridExtractionPreview evidence."""

    def put_hybrid_extraction_preview(
        self,
        preview: HybridExtractionPreview,
        payload: bytes,
        expected_sha256: str,
    ) -> ArchivePutOutcome: ...

    def read_hybrid_extraction_preview(self, preview_id: str) -> bytes: ...


class HybridExecutionLedger(Protocol):
    def save_extraction_task(self, record: ExtractionTask) -> None: ...
    def save_model_run(self, record: ModelRun) -> None: ...


class HybridModelOutputArchive(Protocol):
    def put_model_run_output(
        self,
        model_run_id: str,
        payload: bytes,
        expected_digest: str,
    ) -> object: ...


@dataclass(frozen=True)
class MentionOccurrenceSelection:
    """One model selection over a KoteKomi-owned source-occurrence range."""

    source_segment_label: str
    first_occurrence_id: str
    last_occurrence_id: str


@dataclass(frozen=True)
class MentionProposalLineRejection:
    """One malformed proposal line retained without erasing valid lines."""

    line_number: int
    line: str
    code: str


@dataclass(frozen=True)
class MentionOccurrenceSelectionBatch:
    selections: tuple[MentionOccurrenceSelection, ...]
    rejections: tuple[MentionProposalLineRejection, ...] = ()


@dataclass(frozen=True)
class MentionProposalAbstention:
    reason: str


@dataclass(frozen=True)
class MentionInterpretationDraft:
    referentiality: Referentiality
    contextual_kind: ContextualKind
    discourse_role: DiscourseRole
    support_segment_label: str


@dataclass(frozen=True)
class RecordedMentionProposalOutcome:
    extraction_task: ExtractionTask
    model_run: ModelRun
    batch: MentionProposalBatch | None


def run_recorded_mention_proposer(
    *,
    representation_id: str,
    context_manifest_id: str,
    context_manifest_digest: str,
    context_manifest_payload: dict[str, JsonValue],
    proposal_input: MentionProposalInput,
    proposer: MentionProposer,
    ledger: HybridExecutionLedger,
    archive: HybridModelOutputArchive,
) -> RecordedMentionProposalOutcome:
    """Run one specialized proposer and retain the same task/run lineage as an LLM task."""
    input_bytes = canonical_mention_proposal_input_bytes(proposal_input)
    prompt_bytes = _canonical_json({"type_hints": list(proposal_input.type_hints)}).encode()
    schema_bytes = b"hybrid_mention_proposal_batch_v1"
    proposer_name = type(proposer).__name__
    task_payload: dict[str, JsonValue] = {
        "task_type": "hybrid_mention_proposal",
        "representation_id": representation_id,
        "context_manifest_id": context_manifest_id,
        "context_manifest_digest": context_manifest_digest,
        "proposer": proposer_name,
        "input_sha256": hashlib.sha256(input_bytes).hexdigest(),
        "prompt_sha256": hashlib.sha256(prompt_bytes).hexdigest(),
        "schema_sha256": hashlib.sha256(schema_bytes).hexdigest(),
    }
    fingerprint = hashlib.sha256(_canonical_json(task_payload).encode()).hexdigest()
    execution_spec_digest = hashlib.sha256(
        _canonical_json({**task_payload, "runtime": "in_process:gliner"}).encode()
    ).hexdigest()
    task = ExtractionTask(
        id=f"ext_{fingerprint[:24]}",
        task_type="hybrid_mention_proposal",
        context_manifest_id=context_manifest_id,
        context_manifest_digest=context_manifest_digest,
        context_manifest_payload=context_manifest_payload,
        prompt_id="hybrid_gliner_labels_v1",
        schema_id="hybrid_mention_proposal_batch_v1",
        model_profile_id="gliner-medium-v2.1",
        execution_spec_digest=execution_spec_digest,
        task_fingerprint=fingerprint,
    )
    ledger.save_extraction_task(task)
    model_run_id = f"mrn_{uuid.uuid4().hex}"
    timing = ModelRunTiming.start()
    try:
        batch = proposer.propose(proposal_input)
    except Exception as error:
        run = _specialized_model_run(
            model_run_id=model_run_id,
            task=task,
            model_identity={"name": proposer_name, "weights_digest": None},
            prompt_digest=hashlib.sha256(prompt_bytes).hexdigest(),
            schema_digest=hashlib.sha256(schema_bytes).hexdigest(),
            execution_spec_digest=execution_spec_digest,
            status=ModelRunStatus.RUNTIME_FAILED,
            timing=timing,
            error=error,
        )
        ledger.save_model_run(run)
        return RecordedMentionProposalOutcome(task, run, None)
    payload = _mention_proposal_batch_bytes(batch)
    output_digest = hashlib.sha256(payload).hexdigest()
    model_identity: dict[str, JsonValue] = {
        "name": batch.model_id,
        "revision": batch.model_revision,
        "proposer_id": batch.proposer_id,
    }
    execution_receipt = _specialized_execution_receipt(
        model_identity=model_identity,
        input_bytes=input_bytes,
        output_bytes=payload,
    )
    try:
        archive.put_model_run_output(model_run_id, payload, output_digest)
    except Exception as error:
        run = _specialized_model_run(
            model_run_id=model_run_id,
            task=task,
            model_identity=model_identity,
            prompt_digest=hashlib.sha256(prompt_bytes).hexdigest(),
            schema_digest=hashlib.sha256(schema_bytes).hexdigest(),
            execution_spec_digest=execution_spec_digest,
            status=ModelRunStatus.OUTPUT_ARCHIVE_FAILED,
            timing=timing,
            error=error,
            execution_receipt=execution_receipt,
        )
        ledger.save_model_run(run)
        return RecordedMentionProposalOutcome(task, run, None)
    run = _specialized_model_run(
        model_run_id=model_run_id,
        task=task,
        model_identity=model_identity,
        prompt_digest=hashlib.sha256(prompt_bytes).hexdigest(),
        schema_digest=hashlib.sha256(schema_bytes).hexdigest(),
        execution_spec_digest=execution_spec_digest,
        status=ModelRunStatus.SUCCEEDED,
        timing=timing,
        output_digest=output_digest,
        execution_receipt=execution_receipt,
        outcome_metadata={
            "configuration": {key: value for key, value in batch.configuration},
            "proposal_count": len(batch.proposals),
        },
    )
    ledger.save_model_run(run)
    return RecordedMentionProposalOutcome(task, run, batch)


def canonical_mention_proposal_input_bytes(proposal_input: MentionProposalInput) -> bytes:
    """Serialize the exact specialist-model input for trace and replay evidence."""
    return _canonical_json(
        {
            "source_segments": [
                {
                    "end_char": item.end_char,
                    "exact_text": item.exact_text,
                    "label": item.label,
                    "start_char": item.start_char,
                }
                for item in proposal_input.source_segments
            ],
            "type_hints": list(proposal_input.type_hints),
        }
    ).encode()


def observation_from_proposal(
    *,
    proposal: MentionProposal,
    source_segment_id: str,
    producer_id: str,
    execution_record_id: str,
) -> MentionObservation:
    hints = tuple(ContextualKind(value) for value in proposal.type_hints)
    return MentionObservation(
        id=_id(
            "mob",
            source_segment_id,
            str(proposal.start),
            str(proposal.end),
            proposal.text,
            producer_id,
            execution_record_id,
            *(hint.value for hint in hints),
        ),
        source_segment_id=source_segment_id,
        start=proposal.start,
        end=proposal.end,
        text=proposal.text,
        type_hints=hints,
        producer_id=producer_id,
        execution_record_id=execution_record_id,
        score=proposal.score,
    )


def map_occurrence_selections_to_observations(
    *,
    selections: tuple[MentionOccurrenceSelection, ...],
    source_segments: tuple[SourceSegment, ...],
    source_segment_ids: dict[str, str],
    producer_id: str,
    execution_record_id: str,
) -> tuple[MentionObservation, ...]:
    """Construct exact mention spans from supplied occurrence-range selections."""
    segments = {segment.label: segment for segment in source_segments}
    observations: list[MentionObservation] = []
    for selection in selections:
        segment = segments.get(selection.source_segment_label)
        if segment is None:
            raise ValueError("Mention selection references an unknown SourceSegment.")
        occurrences = source_occurrences(segment.exact_text)
        occurrence_by_id = {item.occurrence_id: item for item in occurrences}
        first = occurrence_by_id.get(selection.first_occurrence_id)
        last = occurrence_by_id.get(selection.last_occurrence_id)
        if first is None or last is None:
            raise ValueError("Mention selection references an unknown SourceOccurrence.")
        first_index = occurrences.index(first)
        last_index = occurrences.index(last)
        if first_index > last_index:
            raise ValueError("Mention selection occurrence range is reversed.")
        text = segment.exact_text[first.start : last.end]
        proposal = MentionProposal(
            source_segment_label=segment.label,
            text=text,
            start=first.start,
            end=last.end,
            type_hints=(ContextualKind.UNCLEAR.value,),
        )
        observations.append(
            observation_from_proposal(
                proposal=proposal,
                source_segment_id=source_segment_ids[segment.label],
                producer_id=producer_id,
                execution_record_id=execution_record_id,
            )
        )
    return tuple(sorted(observations, key=_observation_key))


def fuse_mention_observations(
    *,
    source_segments: dict[str, str],
    observations: tuple[MentionObservation, ...],
) -> tuple[MentionCandidate, ...]:
    """Fuse equal source ranges while retaining every proposer observation."""
    grouped: dict[tuple[str, int, int, str], list[MentionObservation]] = defaultdict(list)
    for observation in observations:
        source = source_segments.get(observation.source_segment_id)
        if source is None:
            raise ValueError("MentionObservation references an unknown SourceSegment.")
        if (
            observation.end > len(source)
            or source[observation.start : observation.end] != observation.text
        ):
            raise ValueError("MentionObservation does not match authoritative source characters.")
        grouped[
            (
                observation.source_segment_id,
                observation.start,
                observation.end,
                observation.text,
            )
        ].append(observation)
    candidates: list[MentionCandidate] = []
    for (segment_id, start, end, text), values in sorted(grouped.items()):
        source_digest = hashlib.sha256(source_segments[segment_id].encode()).hexdigest()
        observation_ids = tuple(sorted(item.id for item in values))
        type_hints = tuple(
            sorted(
                {hint for item in values for hint in item.type_hints},
                key=lambda item: item.value,
            )
        )
        candidates.append(
            MentionCandidate(
                id=_id("mnc", segment_id, source_digest, str(start), str(end), text),
                source_segment_id=segment_id,
                source_text_sha256=source_digest,
                start=start,
                end=end,
                text=text,
                observation_ids=observation_ids,
                type_hints=type_hints,
            )
        )
    return tuple(candidates)


@dataclass(frozen=True)
class LiteralUriSegmentScope:
    segment: SourceSegment
    proof_ranges: tuple[tuple[str, int, int], ...]

    def component_proof(self, start: int, end: int) -> str | None:
        """A complete URI or a span extending into substantive prose is not excluded."""
        matching = tuple(
            edge_id
            for edge_id, lower, upper in self.proof_ranges
            if lower <= start < end <= upper and (start, end) != (lower, upper)
        )
        return matching[0] if len(matching) == 1 else None


def literal_uri_segment_scopes(
    bundle: DocumentRepresentationBundle,
    node: DocumentNode,
) -> dict[str, LiteralUriSegmentScope]:
    """Carry exact native URI display authority into each source segment's coordinates."""
    edges = tuple(
        e
        for e in bundle.edges
        if e.edge_type == PDF_LITERAL_URI_DISPLAY_EDGE and e.to_node_id == node.id
    )
    if not edges:
        return {}
    view = next(v for v in bundle.text_views if v.id == node.text_view_id)
    text = view.text[node.start_char : node.end_char]
    proofs = tuple(
        (
            edge.id,
            validate_literal_uri_display_edge(
                edge, node, view.text, bundle.representation.input_blob_digest
            ),
        )
        for edge in edges
    )
    scopes: dict[str, LiteralUriSegmentScope] = {}
    for segment in paragraph_source_segments(text, PARAGRAPH_SEGMENT_V2):
        offset = node.start_char + segment.start_char
        ranges = tuple(
            (edge_id, proof.start_char - offset, proof.end_char - offset)
            for edge_id, proof in proofs
            if proof.start_char < node.start_char + segment.end_char and offset < proof.end_char
        )
        scopes[hybrid_source_segment_id(bundle.representation.id, node.id, segment)] = (
            LiteralUriSegmentScope(segment, ranges)
        )
    return scopes


def literal_uri_candidate_exclusions(
    bundle: DocumentRepresentationBundle,
    node: DocumentNode,
    candidates: tuple[MentionCandidate, ...],
) -> dict[str, str]:
    """Return exact native literal link proofs for proper internal mention components."""
    return _literal_uri_component_candidates(literal_uri_segment_scopes(bundle, node), candidates)


def _literal_uri_component_candidates(
    scopes: dict[str, LiteralUriSegmentScope],
    candidates: tuple[MentionCandidate, ...],
) -> dict[str, str]:
    if not scopes:
        return {}
    result: dict[str, str] = {}
    for candidate in candidates:
        scope = scopes.get(candidate.source_segment_id)
        if (
            scope is None
            or scope.segment.exact_text[candidate.start : candidate.end] != candidate.text
        ):
            raise ValueError("Literal URI mention candidate differs from its exact source.")
        proof = scope.component_proof(candidate.start, candidate.end)
        if proof is not None:
            result[candidate.id] = proof
    return result


def validate_literal_uri_mention_decisions(
    preview: HybridExtractionPreview,
    bundle: DocumentRepresentationBundle,
) -> dict[str, LiteralUriSegmentScope]:
    """Verify decisions and carry the same exact scope to subsequent consumers."""
    recorded = {
        candidate_id: decision.rule_id
        for decision in preview.boundary_decisions
        if decision.status is MentionBoundaryStatus.SOURCE_EXCLUDED
        for candidate_id in decision.candidate_ids
    }
    if not recorded and not any(
        e.edge_type == PDF_LITERAL_URI_DISPLAY_EDGE and e.to_node_id == preview.paragraph_node_id
        for e in bundle.edges
    ):
        return {}
    node = next(n for n in bundle.nodes if n.id == preview.paragraph_node_id)
    scopes = literal_uri_segment_scopes(bundle, node)
    expected = {
        candidate_id: f"source_literal_uri_display_v1:{edge_id}"
        for candidate_id, edge_id in _literal_uri_component_candidates(
            scopes, preview.candidates
        ).items()
    }
    if recorded != expected:
        raise ValueError(
            "Mention boundary source exclusion differs from exact literal URI display proof."
        )
    return scopes


def reconcile_mention_boundaries(
    *,
    source_segments: dict[str, str],
    observations: tuple[MentionObservation, ...],
    candidates: tuple[MentionCandidate, ...],
    source_exclusions: dict[str, str] | None = None,
) -> tuple[tuple[MentionBoundaryDecision, ...], tuple[MentionCandidate, ...]]:
    """Apply exact source exclusions before the existing overlapping mention rules."""
    observations_by_id = {item.id: item for item in observations}
    candidates_by_id = {item.id: item for item in candidates}
    decisions: list[MentionBoundaryDecision] = []
    selected_ids: set[str] = set()
    for source_segment_id in sorted(source_segments):
        segment_candidates = tuple(
            candidate
            for candidate in candidates
            if candidate.source_segment_id == source_segment_id
        )
        if not segment_candidates:
            continue
        excluded = tuple(
            c for c in segment_candidates if source_exclusions and c.id in source_exclusions
        )
        for candidate in excluded:
            assert source_exclusions is not None
            rule_id = f"source_literal_uri_display_v1:{source_exclusions[candidate.id]}"
            decisions.append(
                MentionBoundaryDecision(
                    id=_id(
                        "mbd",
                        HYBRID_MENTION_BOUNDARY_POLICY_ID,
                        source_segment_id,
                        rule_id,
                        candidate.id,
                    ),
                    source_segment_id=source_segment_id,
                    status=MentionBoundaryStatus.SOURCE_EXCLUDED,
                    rule_id=rule_id,
                    candidate_ids=(candidate.id,),
                    selected_candidate_ids=(),
                    preserved_candidate_ids=(candidate.id,),
                )
            )
        segment_candidates = tuple(c for c in segment_candidates if c not in excluded)
        reference_marker_candidates = tuple(
            candidate
            for candidate in segment_candidates
            if any(
                observations_by_id[observation_id].producer_id == "kotekomi_reference_marker_v1"
                for observation_id in candidate.observation_ids
            )
        )
        for candidate in reference_marker_candidates:
            selected_ids.add(candidate.id)
            decisions.append(
                MentionBoundaryDecision(
                    id=_id(
                        "mbd",
                        HYBRID_MENTION_BOUNDARY_POLICY_ID,
                        source_segment_id,
                        "exact_reference_marker_v2",
                        candidate.id,
                    ),
                    source_segment_id=source_segment_id,
                    status=MentionBoundaryStatus.UNCONTESTED,
                    rule_id="exact_reference_marker_v2",
                    candidate_ids=(candidate.id,),
                    selected_candidate_ids=(candidate.id,),
                    preserved_candidate_ids=(candidate.id,),
                    diagnostics=(),
                )
            )
        named_candidates = tuple(
            candidate
            for candidate in segment_candidates
            if candidate not in reference_marker_candidates
        )
        if not named_candidates:
            continue
        old_candidates = tuple(
            OrganizationMentionCandidate(
                id=candidate.id,
                source_segment_id=candidate.source_segment_id,
                source_text_digest=candidate.source_text_sha256,
                text=candidate.text,
                start=candidate.start,
                end=candidate.end,
                observations=tuple(
                    OrganizationMentionProposalObservation(
                        proposer_id=observations_by_id[observation_id].producer_id,
                        text=observations_by_id[observation_id].text,
                        start=observations_by_id[observation_id].start,
                        end=observations_by_id[observation_id].end,
                        score=observations_by_id[observation_id].score,
                        model_run_id=observations_by_id[observation_id].execution_record_id,
                    )
                    for observation_id in candidate.observation_ids
                ),
            )
            for candidate in named_candidates
        )
        result = reconcile_organization_mention_boundaries(
            source_text=source_segments[source_segment_id],
            source_segment_id=source_segment_id,
            candidates=old_candidates,
        )
        for old_decision in result.decisions:
            status = MentionBoundaryStatus(old_decision.status.value)
            candidate_ids = tuple(sorted(old_decision.candidate_ids))
            selected = tuple(sorted(old_decision.selected_candidate_ids))
            selected_ids.update(selected)
            decisions.append(
                MentionBoundaryDecision(
                    id=_id(
                        "mbd",
                        HYBRID_MENTION_BOUNDARY_POLICY_ID,
                        source_segment_id,
                        old_decision.rule_id,
                        *candidate_ids,
                    ),
                    source_segment_id=source_segment_id,
                    status=status,
                    rule_id=old_decision.rule_id,
                    candidate_ids=candidate_ids,
                    selected_candidate_ids=selected,
                    preserved_candidate_ids=candidate_ids,
                    alias_evidence_candidate_ids=tuple(
                        sorted(old_decision.alias_evidence_candidate_ids)
                    ),
                    diagnostics=tuple(sorted(old_decision.diagnostics)),
                )
            )
    selected_candidates = tuple(
        candidates_by_id[candidate_id]
        for candidate_id in sorted(
            selected_ids,
            key=lambda item: _candidate_key(candidates_by_id[item]),
        )
    )
    ordered_decisions = tuple(sorted(decisions, key=lambda item: (item.source_segment_id, item.id)))
    return ordered_decisions, selected_candidates


def parse_mention_proposal_output(
    raw_output: bytes,
) -> MentionOccurrenceSelectionBatch | MentionProposalAbstention:
    try:
        text = raw_output.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("Mention proposal output must be UTF-8 text.") from error
    lines = text.splitlines()
    if not lines:
        raise ValueError("Mention proposal output requires at least one line.")
    if len(lines) == 1 and lines[0].startswith("abstain: "):
        reason = lines[0].removeprefix("abstain: ")
        if not reason or reason != reason.strip():
            raise ValueError("Mention proposal abstention requires a reason.")
        return MentionProposalAbstention(reason)
    selections: list[MentionOccurrenceSelection] = []
    rejections: list[MentionProposalLineRejection] = []
    seen: set[MentionOccurrenceSelection] = set()
    for line_number, line in enumerate(lines, start=1):
        try:
            selection = _parse_mention_proposal_line(line)
            if selection in seen:
                raise ValueError("duplicate_proposal")
        except ValueError as error:
            rejections.append(MentionProposalLineRejection(line_number, line, str(error)))
            continue
        seen.add(selection)
        selections.append(selection)
    return MentionOccurrenceSelectionBatch(tuple(selections), tuple(rejections))


def parse_mention_interpretation_output(raw_output: bytes) -> MentionInterpretationDraft:
    text = _strict_utf8_lines(raw_output, "Mention interpretation")
    lines = text.splitlines()
    expected_keys = ("referentiality", "contextual_kind", "discourse_role", "support")
    if len(lines) != len(expected_keys):
        raise ValueError("Mention interpretation output must contain exactly four lines.")
    values: dict[str, str] = {}
    for line, expected_key in zip(lines, expected_keys, strict=True):
        key, separator, value = line.partition(": ")
        if not separator or key != expected_key or not value:
            raise ValueError("Mention interpretation fields or field order are invalid.")
        values[key] = value
    support_label = values["support"]
    if (support_label[0], support_label[-1]) in {("[", "]"), ("<", ">")}:
        support_label = support_label[1:-1]
    if re.fullmatch(r"s[1-9][0-9]*", support_label) is None:
        raise ValueError("Mention interpretation support requires one SourceSegment label.")
    try:
        return MentionInterpretationDraft(
            referentiality=Referentiality(values["referentiality"]),
            contextual_kind=ContextualKind(values["contextual_kind"]),
            discourse_role=DiscourseRole(values["discourse_role"]),
            support_segment_label=support_label,
        )
    except ValueError as error:
        raise ValueError("Mention interpretation contains an unknown label value.") from error


def mention_proposal_schema_bytes() -> bytes:
    return (
        b"mention: <sN> | <first supplied occurrence ID> | <last supplied occurrence ID>\n"
        b"... one line for each proposal\n\n"
        b"or\n\n"
        b"abstain: <non-empty reason>\n"
    )


def mention_interpretation_schema_bytes() -> bytes:
    return (
        b"referentiality: <allowed Referentiality value>\n"
        b"contextual_kind: <allowed ContextualKind value>\n"
        b"discourse_role: <allowed DiscourseRole value>\n"
        b"support: <one visible SourceSegment label, optionally in square or angle brackets>\n"
    )


def _parse_mention_proposal_line(line: str) -> MentionOccurrenceSelection:
    if not line or line != line.strip():
        raise ValueError("untrimmed_or_empty_line")
    if (
        not line.startswith("mention: ")
        and re.fullmatch(r"s[1-9][0-9]* \| o[1-9][0-9]* \| o[1-9][0-9]*", line) is None
    ):
        raise ValueError("unknown_line")
    parts = line.removeprefix("mention: ").split(" | ")
    if len(parts) != 3 or any(not part for part in parts):
        raise ValueError("invalid_mention_shape")
    segment, first_occurrence_id, last_occurrence_id = parts
    if not segment.startswith("s") or not segment[1:].isdigit():
        raise ValueError("invalid_source_segment_label")
    if not re.fullmatch(r"o[1-9][0-9]*", first_occurrence_id) or not re.fullmatch(
        r"o[1-9][0-9]*", last_occurrence_id
    ):
        raise ValueError("invalid_source_occurrence_id")
    return MentionOccurrenceSelection(segment, first_occurrence_id, last_occurrence_id)


def build_mention_interpretation(
    *,
    draft: MentionInterpretationDraft,
    candidate: MentionCandidate,
    support_segment_id: str,
    model_run_id: str,
    trace_id: str,
) -> MentionInterpretation:
    interpretation_id = _id(
        "mit",
        candidate.id,
        draft.referentiality.value,
        draft.contextual_kind.value,
        draft.discourse_role.value,
        support_segment_id,
        model_run_id,
        trace_id,
    )
    return MentionInterpretation(
        id=interpretation_id,
        candidate_id=candidate.id,
        referentiality=draft.referentiality,
        contextual_kind=draft.contextual_kind,
        discourse_role=draft.discourse_role,
        support_segment_id=support_segment_id,
        model_run_id=model_run_id,
        trace_id=trace_id,
    )


def build_hybrid_extraction_preview(**values: object) -> HybridExtractionPreview:
    payload = dict(values)
    payload.setdefault("schema_version", "hybrid_extraction_preview_v3")
    payload.setdefault("policy_id", HYBRID_MENTION_PREVIEW_POLICY_ID)
    for field_name in (
        "observations",
        "candidates",
        "boundary_decisions",
        "boundary_adjudications",
        "interpretations",
        "extraction_task_ids",
        "model_run_ids",
        "traces",
        "diagnostics",
    ):
        payload.setdefault(field_name, ())
    json_payload = cast(dict[str, JsonValue], _json_copy(payload))
    json_payload["id"] = _preview_id(json_payload)
    return HybridExtractionPreview.model_validate_json(_canonical_json(json_payload))


def canonical_hybrid_extraction_preview_bytes(preview: HybridExtractionPreview) -> bytes:
    return _canonical_json(preview.model_dump(mode="json")).encode("utf-8")


def hybrid_extraction_preview_sha256(preview: HybridExtractionPreview) -> str:
    return hashlib.sha256(canonical_hybrid_extraction_preview_bytes(preview)).hexdigest()


def hybrid_extraction_preview_from_bytes(payload: bytes) -> HybridExtractionPreview:
    return HybridExtractionPreview.model_validate_json(payload)


def hybrid_source_segment_id(
    representation_id: str,
    node_id: str,
    segment: SourceSegment,
) -> str:
    """Derive the stable HP-1 identity for one paragraph SourceSegment."""
    return _id(
        "seg",
        representation_id,
        node_id,
        segment.label,
        str(segment.start_char),
        str(segment.end_char),
        hashlib.sha256(segment.exact_text.encode()).hexdigest(),
    )


def _strict_utf8_lines(raw_output: bytes, label: str) -> str:
    try:
        text = raw_output.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"{label} output must be UTF-8 text.") from error
    lines = text.splitlines()
    if not lines or any(not line or line != line.strip() for line in lines):
        raise ValueError(f"{label} output must contain only trimmed non-empty lines.")
    return text


def _mention_proposal_batch_bytes(batch: MentionProposalBatch) -> bytes:
    payload: dict[str, JsonValue] = {
        "schema_version": "hybrid_mention_proposal_batch_v1",
        "proposer_id": batch.proposer_id,
        "model_id": batch.model_id,
        "model_revision": batch.model_revision,
        "configuration": {key: value for key, value in batch.configuration},
        "load_elapsed_milliseconds": batch.load_elapsed_milliseconds,
        "inference_elapsed_milliseconds": batch.inference_elapsed_milliseconds,
        "proposals": [
            {
                "source_segment_label": item.source_segment_label,
                "text": item.text,
                "start": item.start,
                "end": item.end,
                "type_hints": list(item.type_hints),
                "score": item.score,
            }
            for item in batch.proposals
        ],
    }
    return _canonical_json(payload).encode()


def _specialized_model_run(
    *,
    model_run_id: str,
    task: ExtractionTask,
    model_identity: dict[str, JsonValue],
    prompt_digest: str,
    schema_digest: str,
    execution_spec_digest: str,
    status: ModelRunStatus,
    timing: ModelRunTiming,
    output_digest: str | None = None,
    execution_receipt: dict[str, JsonValue] | None = None,
    outcome_metadata: dict[str, JsonValue] | None = None,
    error: Exception | None = None,
) -> ModelRun:
    completed_at, diagnostics = timing.finish(300_000)
    return ModelRun(
        id=model_run_id,
        extraction_task_id=task.id,
        task_fingerprint=task.task_fingerprint,
        model_identity=model_identity,
        runtime_identity="in_process:gliner",
        tokenizer_id="character_offsets_v1",
        prompt_digest=prompt_digest,
        schema_digest=schema_digest,
        execution_spec_digest=execution_spec_digest,
        generation_parameters={},
        raw_output_artifact_id=(model_run_id if output_digest is not None else None),
        output_digest=output_digest,
        status=status,
        error_code=type(error).__name__ if error is not None else None,
        error_message=str(error) if error is not None else None,
        started_at=timing.started_at,
        completed_at=completed_at,
        execution_diagnostics=diagnostics,
        execution_receipt=execution_receipt,
        task_metadata={"authority": "derived_diagnostic"},
        outcome_metadata=outcome_metadata or {},
    )


def _specialized_execution_receipt(
    *,
    model_identity: dict[str, JsonValue],
    input_bytes: bytes,
    output_bytes: bytes,
) -> dict[str, JsonValue]:
    return {
        "model_identity_digest": hashlib.sha256(
            _canonical_json(model_identity).encode()
        ).hexdigest(),
        "generation_parameters_digest": hashlib.sha256(b"{}").hexdigest(),
        "rendered_input_digest": hashlib.sha256(input_bytes).hexdigest(),
        "input_token_count": len(input_bytes.decode("utf-8")),
        "output_token_count": len(output_bytes.decode("utf-8")),
        "output_token_probabilities": [],
    }


def _preview_id(payload: dict[str, JsonValue]) -> str:
    return f"hxp_{hashlib.sha256(_canonical_json(payload).encode()).hexdigest()[:24]}"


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
    raise TypeError(f"Unsupported HybridExtractionPreview value: {type(value).__name__}")


def _id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256(chr(31).join(parts).encode("utf-8")).hexdigest()
    return f"{prefix}_{digest[:24]}"


def _require_ordered_distinct(label: str, values: tuple[str, ...]) -> None:
    if tuple(sorted(set(values))) != values:
        raise ValueError(f"Hybrid extraction {label} must be ordered and distinct.")


def _observation_key(item: MentionObservation) -> tuple[str, int, int, str, str]:
    return item.source_segment_id, item.start, item.end, item.text, item.id


def _candidate_key(item: MentionCandidate) -> tuple[str, int, int, str, str]:
    return item.source_segment_id, item.start, item.end, item.text, item.id
