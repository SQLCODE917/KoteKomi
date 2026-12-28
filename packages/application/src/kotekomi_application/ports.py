"""Application Layer Ports."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from kotekomi_domain import (
    Actor,
    ArgumentEdge,
    Assertion,
    AssertionEvidenceLink,
    AttributionBasis,
    Briefing,
    Document,
    Entity,
    Event,
    EventConstructionReview,
    EvidenceReanchoringRelation,
    EvidenceTarget,
    IdentityOccurrence,
    Organization,
    Outcome,
    Place,
    ProposedChange,
    ProvenanceActivity,
    Relationship,
    Source,
    SourceAuthority,
    SourceLineageRelation,
)

type AcceptedGraphRecord = (
    Entity
    | Actor
    | Organization
    | Place
    | Event
    | Assertion
    | Relationship
    | Outcome
    | ArgumentEdge
)
type AcceptedCanonicalRecord = (
    AcceptedGraphRecord | Source | Document | SourceLineageRelation | EvidenceTarget
)


@dataclass(frozen=True)
class LedgerInitResult:
    ledger_path: Path
    applied_migrations: tuple[str, ...]


class LedgerInitializer(Protocol):
    def initialize(self) -> LedgerInitResult: ...


@dataclass(frozen=True)
class ArchiveObject:
    relative_path: str
    size_bytes: int


class ArchivePutDisposition(StrEnum):
    CREATED = "created"
    REUSED = "reused"


@dataclass(frozen=True)
class ArchivePutOutcome:
    disposition: ArchivePutDisposition
    object: ArchiveObject


@dataclass(frozen=True)
class StagedArchiveObject:
    staged_relative_path: str
    final_object: ArchiveObject


@dataclass(frozen=True)
class BriefingCitation:
    number: int
    citation_key: str
    label: str
    summary: str
    confidence_label: str
    is_analytic_inference: bool
    entity_ids: tuple[str, ...] = ()
    actor_ids: tuple[str, ...] = ()
    organization_ids: tuple[str, ...] = ()
    place_ids: tuple[str, ...] = ()
    event_ids: tuple[str, ...] = ()
    source_ids: tuple[str, ...] = ()
    document_ids: tuple[str, ...] = ()
    evidence_target_ids: tuple[str, ...] = ()
    assertion_ids: tuple[str, ...] = ()
    relationship_ids: tuple[str, ...] = ()
    outcome_ids: tuple[str, ...] = ()
    argument_edge_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class BriefingCitationRegistry:
    briefing_id: str
    citations: tuple[BriefingCitation, ...]


@dataclass(frozen=True)
class BriefingNarrativeSentence:
    text: str
    citation_numbers: tuple[int, ...] = ()


@dataclass(frozen=True)
class BriefingJudgmentBasis:
    source_basis: tuple[BriefingNarrativeSentence, ...]
    observed_effects: tuple[BriefingNarrativeSentence, ...]
    assessment: BriefingNarrativeSentence
    confidence: BriefingNarrativeSentence


@dataclass(frozen=True)
class BriefingEvidenceQuality:
    claim: BriefingNarrativeSentence
    source_authority: SourceAuthority
    attribution_basis: AttributionBasis
    source_count: int
    evidence_target_count: int
    citation_numbers: tuple[int, ...] = ()


@dataclass(frozen=True)
class BriefingAnalyticTraceRow:
    finding: str
    support: str
    relation: str
    confidence_label: str
    citation_numbers: tuple[int, ...] = ()


@dataclass(frozen=True)
class BriefingCollectionRequirement:
    gap: str
    closes_with: str
    citation_numbers: tuple[int, ...] = ()


@dataclass(frozen=True)
class BriefingEntityEventIndexRow:
    record_type: str
    name: str
    context: str


@dataclass(frozen=True)
class BriefingReferenceAppendix:
    analytic_trace: tuple[BriefingAnalyticTraceRow, ...]
    collection_requirements: tuple[BriefingCollectionRequirement, ...]
    entity_event_index: tuple[BriefingEntityEventIndexRow, ...]


@dataclass(frozen=True)
class BriefingNarrative:
    executive_judgment: BriefingNarrativeSentence | None
    what_changed: tuple[BriefingNarrativeSentence, ...]
    judgment_basis: tuple[BriefingJudgmentBasis, ...]
    evidence_quality: tuple[BriefingEvidenceQuality, ...]
    collection_gaps: tuple[BriefingNarrativeSentence, ...]
    indicators_to_watch: tuple[BriefingNarrativeSentence, ...]
    implications: tuple[BriefingNarrativeSentence, ...]
    reference_appendix: BriefingReferenceAppendix


class ArchiveStore(Protocol):
    def initialize(self) -> None: ...
    def put_if_absent_or_identical(
        self,
        object_id: str,
        payload: bytes,
        expected_digest: str,
    ) -> ArchivePutOutcome: ...
    def read_raw_source(self, source_id: str) -> bytes: ...
    def read_briefing_markdown(self, briefing_id: str) -> str: ...
    def read_briefing_citations_json(self, briefing_id: str) -> str: ...
    def stage_briefing_markdown(
        self,
        briefing_id: str,
        markdown: str,
    ) -> StagedArchiveObject: ...
    def stage_briefing_citations_json(
        self,
        briefing_id: str,
        citations_json: str,
    ) -> StagedArchiveObject: ...
    def promote_staged_object(self, staged_object: StagedArchiveObject) -> ArchiveObject: ...
    def discard_staged_object(self, staged_object: StagedArchiveObject) -> None: ...


@dataclass(frozen=True)
class BriefingRenderInput:
    briefing_id: str
    title: str
    generated_at: str
    previous_briefing_id: str | None
    narrative: BriefingNarrative
    citation_registry: BriefingCitationRegistry
    entities: tuple[Entity, ...]
    actors: tuple[Actor, ...]
    organizations: tuple[Organization, ...]
    places: tuple[Place, ...]
    events: tuple[Event, ...]
    sources: tuple[Source, ...]
    documents: tuple[Document, ...]
    assertions: tuple[Assertion, ...]
    relationships: tuple[Relationship, ...]
    outcomes: tuple[Outcome, ...]
    argument_edges: tuple[ArgumentEdge, ...]
    evidence_targets: tuple[EvidenceTarget, ...]
    analytic_inference_assertion_ids: tuple[str, ...]
    citation_summary_overrides: dict[int, str] = field(default_factory=lambda: dict[int, str]())


@dataclass(frozen=True)
class BriefingMarkdown:
    markdown: str


class BriefingRenderer(Protocol):
    def render(self, render_input: BriefingRenderInput) -> BriefingMarkdown: ...


@dataclass(frozen=True)
class ModelRuntimeStatus:
    adapter: str
    endpoint: str
    model: str
    reachable: bool
    model_available: bool
    model_state: str | None
    idle_slots: int | None
    total_slots: int | None
    ready: bool
    error_code: str | None = None
    error_message: str | None = None
    configured_context_limit: int | None = None
    loaded_context_limit: int | None = None
    effective_context_limit: int | None = None

    def __post_init__(self) -> None:
        limits = (
            self.configured_context_limit,
            self.loaded_context_limit,
            self.effective_context_limit,
        )
        if all(value is None for value in limits):
            return
        if any(type(value) is not int or value <= 0 for value in limits):
            raise ValueError("Model runtime context limits must be positive integers together.")
        configured = self.configured_context_limit
        loaded = self.loaded_context_limit
        effective = self.effective_context_limit
        assert configured is not None and loaded is not None and effective is not None
        if effective != min(configured, loaded):
            raise ValueError("Model runtime effective context limit must be the lower limit.")


class ModelRuntimeReadiness(Protocol):
    def check_readiness(self) -> ModelRuntimeStatus: ...


class LedgerRepository(Protocol):
    def list_accepted_canonical_records(self) -> tuple[AcceptedCanonicalRecord, ...]: ...

    def save_entity(self, record: Entity) -> None: ...
    def get_entity(self, record_id: str) -> Entity | None: ...
    def list_entities(self) -> tuple[Entity, ...]: ...

    def save_actor(self, record: Actor) -> None: ...
    def get_actor(self, record_id: str) -> Actor | None: ...
    def list_actors(self) -> tuple[Actor, ...]: ...

    def save_organization(self, record: Organization) -> None: ...
    def get_organization(self, record_id: str) -> Organization | None: ...
    def list_organizations(self) -> tuple[Organization, ...]: ...

    def save_place(self, record: Place) -> None: ...
    def get_place(self, record_id: str) -> Place | None: ...
    def list_places(self) -> tuple[Place, ...]: ...

    def save_event(self, record: Event) -> None: ...
    def get_event(self, record_id: str) -> Event | None: ...
    def list_events(self) -> tuple[Event, ...]: ...

    def save_source(self, record: Source) -> None: ...
    def get_source(self, record_id: str) -> Source | None: ...
    def list_sources(self) -> tuple[Source, ...]: ...

    def save_document(self, record: Document) -> None: ...
    def get_document(self, record_id: str) -> Document | None: ...
    def list_documents(self) -> tuple[Document, ...]: ...

    def save_evidence_target(self, record: EvidenceTarget) -> None: ...
    def get_evidence_target(self, record_id: str) -> EvidenceTarget | None: ...
    def list_evidence_targets(self) -> tuple[EvidenceTarget, ...]: ...

    def save_identity_occurrence(self, record: IdentityOccurrence) -> None: ...
    def get_identity_occurrence(self, record_id: str) -> IdentityOccurrence | None: ...
    def list_identity_occurrences(self) -> tuple[IdentityOccurrence, ...]: ...

    def save_event_construction_review(self, record: EventConstructionReview) -> None: ...
    def get_event_construction_review(self, record_id: str) -> EventConstructionReview | None: ...
    def list_event_construction_reviews(self) -> tuple[EventConstructionReview, ...]: ...
    def get_event_construction_review_for_event(
        self, event_id: str
    ) -> EventConstructionReview | None: ...

    def get_assertion_evidence_link(self, record_id: str) -> AssertionEvidenceLink | None: ...
    def list_assertion_evidence_links(self) -> tuple[AssertionEvidenceLink, ...]: ...

    def save_evidence_reanchoring_relation(self, record: EvidenceReanchoringRelation) -> None: ...
    def get_evidence_reanchoring_relation(
        self, record_id: str
    ) -> EvidenceReanchoringRelation | None: ...
    def list_evidence_reanchoring_relations(self) -> tuple[EvidenceReanchoringRelation, ...]: ...

    def save_assertion(self, record: Assertion) -> None: ...
    def get_assertion(self, record_id: str) -> Assertion | None: ...
    def list_assertions(self) -> tuple[Assertion, ...]: ...

    def save_relationship(self, record: Relationship) -> None: ...
    def get_relationship(self, record_id: str) -> Relationship | None: ...
    def list_relationships(self) -> tuple[Relationship, ...]: ...

    def save_outcome(self, record: Outcome) -> None: ...
    def get_outcome(self, record_id: str) -> Outcome | None: ...
    def list_outcomes(self) -> tuple[Outcome, ...]: ...

    def save_argument_edge(self, record: ArgumentEdge) -> None: ...
    def get_argument_edge(self, record_id: str) -> ArgumentEdge | None: ...
    def list_argument_edges(self) -> tuple[ArgumentEdge, ...]: ...

    def save_provenance_activity(self, record: ProvenanceActivity) -> None: ...
    def get_provenance_activity(self, record_id: str) -> ProvenanceActivity | None: ...
    def list_provenance_activities(self) -> tuple[ProvenanceActivity, ...]: ...

    def save_proposed_change(self, record: ProposedChange) -> None: ...
    def get_proposed_change(self, record_id: str) -> ProposedChange | None: ...
    def list_proposed_changes(self) -> tuple[ProposedChange, ...]: ...

    def save_briefing(self, record: Briefing) -> None: ...
    def get_briefing(self, record_id: str) -> Briefing | None: ...
    def list_briefings(self) -> tuple[Briefing, ...]: ...
