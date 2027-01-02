"""Domain Core models and validation rules."""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Literal, Self, cast
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
CanonicalPredicate = Annotated[
    str,
    StringConstraints(pattern=r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$"),
]
Confidence = Annotated[float, Field(ge=0.0, le=1.0)]
type JsonValue = str | int | float | bool | None | list[JsonValue] | dict[str, JsonValue]

EntityId = Annotated[str, Field(pattern=r"^ent_[A-Za-z0-9][A-Za-z0-9_-]*$")]
ActorId = Annotated[str, Field(pattern=r"^act_[A-Za-z0-9][A-Za-z0-9_-]*$")]
OrganizationId = Annotated[str, Field(pattern=r"^org_[A-Za-z0-9][A-Za-z0-9_-]*$")]
EventId = Annotated[str, Field(pattern=r"^evt_[A-Za-z0-9][A-Za-z0-9_-]*$")]
EventMentionId = Annotated[str, Field(pattern=r"^evm_[A-Za-z0-9][A-Za-z0-9_-]*$")]
PlaceId = Annotated[str, Field(pattern=r"^plc_[A-Za-z0-9][A-Za-z0-9_-]*$")]
SourceId = Annotated[str, Field(pattern=r"^src_[A-Za-z0-9][A-Za-z0-9_-]*$")]
DocumentId = Annotated[str, Field(pattern=r"^doc_[A-Za-z0-9][A-Za-z0-9_-]*$")]
EvidenceTargetId = Annotated[str, Field(pattern=r"^etg_[A-Za-z0-9][A-Za-z0-9_-]*$")]
EvidenceValidationAttemptId = Annotated[str, Field(pattern=r"^eva_[A-Za-z0-9][A-Za-z0-9_-]*$")]
ProcessingTaskFingerprintId = Annotated[str, Field(pattern=r"^ptf_[A-Za-z0-9][A-Za-z0-9_-]*$")]
ProcessingAttemptId = Annotated[str, Field(pattern=r"^pat_[A-Za-z0-9][A-Za-z0-9_-]*$")]
ProcessingAttemptOutcomeId = Annotated[str, Field(pattern=r"^pao_[A-Za-z0-9][A-Za-z0-9_-]*$")]
AssertionEvidenceLinkId = Annotated[str, Field(pattern=r"^ael_[A-Za-z0-9][A-Za-z0-9_-]*$")]
EvidenceReanchoringRelationId = Annotated[str, Field(pattern=r"^erl_[A-Za-z0-9][A-Za-z0-9_-]*$")]
AssertionId = Annotated[str, Field(pattern=r"^ast_[A-Za-z0-9][A-Za-z0-9_-]*$")]
IdentityOccurrenceId = Annotated[str, Field(pattern=r"^ioc_[A-Za-z0-9][A-Za-z0-9_-]*$")]
EventConstructionReviewId = Annotated[str, Field(pattern=r"^ecr_[A-Za-z0-9][A-Za-z0-9_-]*$")]
RelationshipId = Annotated[str, Field(pattern=r"^rel_[A-Za-z0-9][A-Za-z0-9_-]*$")]
OutcomeId = Annotated[str, Field(pattern=r"^out_[A-Za-z0-9][A-Za-z0-9_-]*$")]
ArgumentEdgeId = Annotated[str, Field(pattern=r"^arg_[A-Za-z0-9][A-Za-z0-9_-]*$")]
ProvenanceActivityId = Annotated[str, Field(pattern=r"^prv_[A-Za-z0-9][A-Za-z0-9_-]*$")]
ProposedChangeId = Annotated[str, Field(pattern=r"^pcg_[A-Za-z0-9][A-Za-z0-9_-]*$")]
BriefingId = Annotated[str, Field(pattern=r"^brf_[A-Za-z0-9][A-Za-z0-9_-]*$")]
RawBlobId = Annotated[str, Field(pattern=r"^blb_[A-Za-z0-9][A-Za-z0-9_-]*$")]
SourceCaptureId = Annotated[str, Field(pattern=r"^cap_[A-Za-z0-9][A-Za-z0-9_-]*$")]
CaptureDocumentResolutionId = Annotated[str, Field(pattern=r"^cdr_[A-Za-z0-9][A-Za-z0-9_-]*$")]
DocumentRevisionRelationId = Annotated[str, Field(pattern=r"^drv_[A-Za-z0-9][A-Za-z0-9_-]*$")]
SourceLineageRelationId = Annotated[str, Field(pattern=r"^slr_[A-Za-z0-9][A-Za-z0-9_-]*$")]
DocumentRepresentationId = Annotated[str, Field(pattern=r"^rep_[A-Za-z0-9][A-Za-z0-9_-]*$")]
TextViewId = Annotated[str, Field(pattern=r"^tvw_[A-Za-z0-9][A-Za-z0-9_-]*$")]
DocumentNodeId = Annotated[str, Field(pattern=r"^nod_[A-Za-z0-9][A-Za-z0-9_-]*$")]
DocumentEdgeId = Annotated[str, Field(pattern=r"^deg_[A-Za-z0-9][A-Za-z0-9_-]*$")]
ParseQualityReportId = Annotated[str, Field(pattern=r"^pqr_[A-Za-z0-9][A-Za-z0-9_-]*$")]
SourceRegionId = Annotated[str, Field(pattern=r"^srg_[A-Za-z0-9][A-Za-z0-9_-]*$")]
ContextManifestId = Annotated[str, Field(pattern=r"^ctx_[A-Za-z0-9][A-Za-z0-9_-]*$")]
AnalysisUnitId = Annotated[str, Field(pattern=r"^anu_[A-Za-z0-9][A-Za-z0-9_-]*$")]
AnalysisPlanId = Annotated[str, Field(pattern=r"^anp_[A-Za-z0-9][A-Za-z0-9_-]*$")]
AnalysisRunId = Annotated[str, Field(pattern=r"^arn_[A-Za-z0-9][A-Za-z0-9_-]*$")]
PlannedAnalysisItemId = Annotated[str, Field(pattern=r"^pai_[A-Za-z0-9][A-Za-z0-9_-]*$")]
AnalysisItemAttemptId = Annotated[str, Field(pattern=r"^aia_[A-Za-z0-9][A-Za-z0-9_-]*$")]
ExtractionTaskId = Annotated[str, Field(pattern=r"^ext_[A-Za-z0-9][A-Za-z0-9_-]*$")]
ModelInputAdmissionId = Annotated[str, Field(pattern=r"^mia_[A-Za-z0-9][A-Za-z0-9_-]*$")]
ModelRunId = Annotated[str, Field(pattern=r"^mrn_[A-Za-z0-9][A-Za-z0-9_-]*$")]
IngestionRunId = Annotated[str, Field(pattern=r"^igr_[A-Za-z0-9][A-Za-z0-9_-]*$")]
IngestionChangeSetId = Annotated[str, Field(pattern=r"^ics_[A-Za-z0-9][A-Za-z0-9_-]*$")]
PdfPreflightReportId = Annotated[str, Field(pattern=r"^pfr_[A-Za-z0-9][A-Za-z0-9_-]*$")]
PdfPageInventoryId = Annotated[str, Field(pattern=r"^ppi_[A-Za-z0-9][A-Za-z0-9_-]*$")]
PdfPageExtractionStatusId = Annotated[str, Field(pattern=r"^pes_[A-Za-z0-9][A-Za-z0-9_-]*$")]
PdfTransformationArtifactId = Annotated[str, Field(pattern=r"^pta_[A-Za-z0-9][A-Za-z0-9_-]*$")]
DocumentTableId = Annotated[str, Field(pattern=r"^tbl_[A-Za-z0-9][A-Za-z0-9_-]*$")]
DocumentTableFragmentId = Annotated[str, Field(pattern=r"^tfr_[A-Za-z0-9][A-Za-z0-9_-]*$")]
DocumentTableRowId = Annotated[str, Field(pattern=r"^trw_[A-Za-z0-9][A-Za-z0-9_-]*$")]
DocumentTableCellId = Annotated[str, Field(pattern=r"^tcl_[A-Za-z0-9][A-Za-z0-9_-]*$")]
DocumentTableAnnotationId = Annotated[str, Field(pattern=r"^tan_[A-Za-z0-9][A-Za-z0-9_-]*$")]
DocumentReferenceId = Annotated[str, Field(pattern=r"^drf_[A-Za-z0-9][A-Za-z0-9_-]*$")]
DocumentSourceSelectorId = Annotated[str, Field(pattern=r"^dss_[A-Za-z0-9][A-Za-z0-9_-]*$")]
NewsRightsProfileId = Annotated[str, Field(pattern=r"^nrp_[A-Za-z0-9][A-Za-z0-9_-]*$")]
NewsDeliveryEnvelopeArtifactId = Annotated[str, Field(pattern=r"^nde_[A-Za-z0-9][A-Za-z0-9_-]*$")]
NewsRevisionClassificationId = Annotated[str, Field(pattern=r"^nrc_[A-Za-z0-9][A-Za-z0-9_-]*$")]
NewsRepresentationMetadataId = Annotated[str, Field(pattern=r"^nrm_[A-Za-z0-9][A-Za-z0-9_-]*$")]


def utc_now() -> datetime:
    return datetime.now(UTC)


class DomainModel(BaseModel):
    """Base model for immutable Domain Core records."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class EntityKind(StrEnum):
    ACTOR = "actor"
    ORGANIZATION = "organization"
    EVENT = "event"
    PLACE = "place"


class SourceType(StrEnum):
    ARTICLE = "article"
    TRANSCRIPT = "transcript"
    PDF = "pdf"
    BLOG_POST = "blog_post"
    SOCIAL_POST = "social_post"
    FILING = "filing"
    PRESS_RELEASE = "press_release"
    MANUAL_FILE = "manual_file"


class DocumentVersionKind(StrEnum):
    ORIGINAL = "original"
    UPDATE = "update"
    CORRECTION = "correction"
    CLARIFICATION = "clarification"
    WITHDRAWAL = "withdrawal"
    UNKNOWN = "unknown"


class DocumentRevisionType(StrEnum):
    UPDATES = "updates"
    CORRECTS = "corrects"
    CLARIFIES = "clarifies"
    SUPERSEDES = "supersedes"
    WITHDRAWS = "withdraws"


class SourceLineageRelationType(StrEnum):
    """Reviewed cross-source relationship admitted to the canonical Ledger."""

    VERBATIM_REPUBLICATION = "verbatim_republication"


class CrossSourceRelationState(StrEnum):
    """What the Ledger records about a Document's cross-source lineage."""

    RECORDED_RELATION = "recorded_relation"
    NO_CROSS_SOURCE_RELATION_RECORDED = "no_cross_source_relation_recorded"


class EvidenceGraphViewKind(StrEnum):
    """The accepted-Ledger time boundary for a derived evidence graph view."""

    CURRENT = "current"
    AS_OF = "as_of"


class EvidenceGraphDimensionName(StrEnum):
    VALIDATED_EVIDENCE = "validated_evidence"
    CONTRADICTION = "contradiction"
    SUPPORT = "support"
    SOURCE_LINEAGE = "source_lineage"


class EvidenceGraphDimensionValue(StrEnum):
    PRESENT = "present"
    ABSENT = "absent"
    UNKNOWN = "unknown"
    RECORDED_RELATION = "recorded_relation"


class EvidenceGraphScoreValue(StrEnum):
    SUPPORTED = "supported"
    CONTESTED = "contested"


class TextViewKind(StrEnum):
    LOGICAL = "logical"
    DISPLAY = "display"
    VERBATIM = "verbatim"
    PROVIDER_BODY = "provider_body"


class RepresentationAnalyzability(StrEnum):
    ACCEPTABLE = "acceptable"
    DEGRADED = "degraded"
    BLOCKED = "blocked"


class DocumentEdgeProvenanceKind(StrEnum):
    DETERMINISTIC = "deterministic"
    PARSER = "parser"
    PROPOSED = "proposed"
    REVIEWED = "reviewed"


class SourceCoordinateSystem(StrEnum):
    PDF_POINTS_TOP_LEFT_V1 = "pdf_points_top_left_v1"
    PDF_POINTS_BOTTOM_LEFT_RAW_V1 = "pdf_points_bottom_left_raw_v1"


class PdfExtractionPath(StrEnum):
    EMBEDDED = "embedded"
    OCR = "ocr"
    MIXED = "mixed"
    INACCESSIBLE = "inaccessible"


class PdfPageQualityStatus(StrEnum):
    ACCEPTABLE = "acceptable"
    DEGRADED = "degraded"
    BLOCKED = "blocked"


class PdfPageInventoryDisposition(StrEnum):
    COMPLETE = "complete"
    UNAVAILABLE = "unavailable"


class PdfTransformationType(StrEnum):
    REPAIR = "repair"
    RENDER = "render"
    OCR = "ocr"


class TableAnnotationKind(StrEnum):
    CAPTION = "caption"
    UNIT = "unit"
    NOTE = "note"


class DocumentReferenceKind(StrEnum):
    FOOTNOTE = "footnote"
    CROSS_REFERENCE = "cross_reference"
    CITATION = "citation"


class DocumentSourceSelectorKind(StrEnum):
    XML_PATH = "xml_path"
    DOM_PATH = "dom_path"
    PROVIDER_ELEMENT = "provider_element"


class NewsBodyElementKind(StrEnum):
    HEADLINE = "headline"
    SUBTITLE = "subtitle"
    BYLINE = "byline"
    DATELINE = "dateline"
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    QUOTE = "quote"
    LIST = "list"
    LIST_ITEM = "list_item"
    CAPTION = "caption"
    MEDIA_REFERENCE = "media_reference"


class NewsFormatPrecedence(StrEnum):
    PROVIDER_NATIVE = "provider_native"
    NEWSML_G2 = "newsml_g2"
    NEWSARTICLE_JSON_LD = "newsarticle_json_ld"
    SEMANTIC_HTML = "semantic_html"
    MAIN_TEXT_FALLBACK = "main_text_fallback"


class NewsUsePurpose(StrEnum):
    ARCHIVE = "archive"
    BODY_TEXT = "body_text"
    LOG = "log"
    DIAGNOSTIC = "diagnostic"
    PUBLIC_FIXTURE = "public_fixture"
    EXPORT = "export"
    SEARCH_INDEX = "search_index"
    EMBEDDING = "embedding"
    MODEL_CONTEXT = "model_context"
    REVIEW = "review"
    BRIEFING = "briefing"
    GRAPH_PUBLICATION = "graph_publication"


class EvidenceValidationAttemptStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class ProcessingAttemptStatus(StrEnum):
    SUCCEEDED = "succeeded"
    BLOCKED = "blocked"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class ModelRunStatus(StrEnum):
    SUCCEEDED = "succeeded"
    ABSTAINED = "abstained"
    INPUT_BLOCKED = "input_blocked"
    INVALID_OUTPUT = "invalid_output"
    RUNTIME_FAILED = "runtime_failed"
    OUTPUT_ARCHIVE_FAILED = "output_archive_failed"
    PUBLISH_FAILED = "publish_failed"
    CANCELLED = "cancelled"


class ProcessingArtifactKind(StrEnum):
    DOCUMENT_REPRESENTATION = "document_representation"
    TEXT_VIEW = "text_view"
    DOCUMENT_NODE = "document_node"
    DOCUMENT_EDGE = "document_edge"
    SOURCE_REGION = "source_region"
    QUALITY_REPORT = "quality_report"
    PROVENANCE_ACTIVITY = "provenance_activity"
    PDF_PREFLIGHT_REPORT = "pdf_preflight_report"
    PDF_PAGE_INVENTORY = "pdf_page_inventory"
    PDF_PAGE_EXTRACTION_STATUS = "pdf_page_extraction_status"
    PDF_TRANSFORMATION_ARTIFACT = "pdf_transformation_artifact"
    PDF_TRANSFORMATION_BLOB = "pdf_transformation_blob"
    NEWS_DELIVERY_ENVELOPE = "news_delivery_envelope"
    NEWS_RIGHTS_PROFILE = "news_rights_profile"
    NEWS_REVISION_CLASSIFICATION = "news_revision_classification"
    NEWS_REPRESENTATION_METADATA = "news_representation_metadata"


class OutputDisposition(StrEnum):
    CREATED = "created"
    REUSED = "reused"


class ProcessingStage(StrEnum):
    BUILD_IDENTITY = "build_identity"
    ATTEMPT_START = "attempt_start"
    PARSER = "parser"
    ARCHIVE = "archive"
    REPRESENTATION_VALIDATION = "representation_validation"
    PERSISTENCE = "persistence"
    RECONCILIATION = "reconciliation"


class AssertionEvidenceRole(StrEnum):
    DIRECT_SUPPORT = "direct_support"
    ATTRIBUTION = "attribution"
    DEFINITION = "definition"
    SCOPE = "scope"
    TEMPORAL_ANCHOR = "temporal_anchor"
    IDENTITY_RESOLUTION = "identity_resolution"
    CONTRADICTION = "contradiction"
    BACKGROUND = "background"


class EvidencePolarity(StrEnum):
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    CONTEXTUALIZES = "contextualizes"


class EvidenceNecessity(StrEnum):
    REQUIRED = "required"
    SUPPLEMENTARY = "supplementary"


class AssertionType(StrEnum):
    REPORTED_OBSERVATION = "reported_observation"
    SOURCE_CLAIM = "source_claim"
    DIRECT_QUOTE = "direct_quote"
    ANALYTIC_INFERENCE = "analytic_inference"
    CORROBORATION = "corroboration"
    CONTRADICTION = "contradiction"
    OUTCOME_OBSERVATION = "outcome_observation"
    STATUS_UPDATE = "status_update"


class AssertionStatus(StrEnum):
    PROPOSED = "proposed"
    REPORTED = "reported"
    CORROBORATED = "corroborated"
    CONFIRMED = "confirmed"
    CONTRADICTED = "contradicted"
    SUPERSEDED = "superseded"
    RETRACTED = "retracted"


class EpistemicScope(StrEnum):
    SOURCE_REPORT = "source_report"
    ATTRIBUTED_STATEMENT = "attributed_statement"
    WORLD_STATE = "world_state"
    CAUSAL_EXPLANATION = "causal_explanation"
    ANALYTIC_INFERENCE = "analytic_inference"


class SourceAuthority(StrEnum):
    PRIMARY = "primary"
    SECONDARY = "secondary"
    TERTIARY = "tertiary"
    UNKNOWN = "unknown"
    NOT_APPLICABLE = "not_applicable"


class AttributionBasis(StrEnum):
    DIRECT_DOCUMENT = "direct_document"
    QUOTED_STATEMENT = "quoted_statement"
    REPORTED_BY_SOURCE = "reported_by_source"
    ANONYMOUS_SOURCE = "anonymous_source"
    UNCLEAR = "unclear"
    NOT_APPLICABLE = "not_applicable"


class ArgumentEdgeRelation(StrEnum):
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    WEAKENS = "weakens"
    CONTEXTUALIZES = "contextualizes"
    INFERS = "infers"
    CORROBORATES = "corroborates"


class ReviewStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EDITED = "edited"
    SUPERSEDED = "superseded"


class IngestionRunStatus(StrEnum):
    RUNNING = "running"
    CAPTURED = "captured"
    ERROR = "error"


class IngestionChangeSetOrigin(StrEnum):
    EXECUTED = "executed"
    REUSED = "reused"


class IngestionFailureStage(StrEnum):
    INTERRUPTION = "interruption"
    ADMISSION = "admission"
    SOURCE_VALIDATION = "source_validation"
    ARCHIVE = "archive"
    SOURCE_CAPTURE = "source_capture"
    DOCUMENT_REPRESENTATION = "document_representation"
    AUTOMATIC_EXTRACTION = "automatic_extraction"
    RUN_PERSISTENCE = "run_persistence"


class IngestionFailureCode(StrEnum):
    USER_INTERRUPTED = "user_interrupted"
    FILE_NOT_FOUND = "file_not_found"
    UNSUPPORTED_FILE_TYPE = "unsupported_file_type"
    SOURCE_URL_INVALID = "source_url_invalid"
    ARCHIVE_INITIALIZATION_FAILED = "archive_initialization_failed"
    SOURCE_CAPTURE_FAILED = "source_capture_failed"
    DOCUMENT_REPRESENTATION_BLOCKED = "document_representation_blocked"
    DOCUMENT_REPRESENTATION_FAILED = "document_representation_failed"
    INGESTION_RUN_TRANSITION_CONFLICT = "ingestion_run_transition_conflict"
    MODEL_RUNTIME_UNAVAILABLE = "model_runtime_unavailable"
    AUTOMATIC_EXTRACTION_FAILED = "automatic_extraction_failed"


def is_accepted_status(status: AssertionStatus) -> bool:
    return status is not AssertionStatus.PROPOSED


class Entity(DomainModel):
    id: EntityId
    entity_kind: EntityKind
    canonical_name: NonEmptyStr
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class Actor(DomainModel):
    id: ActorId
    name: NonEmptyStr
    role_names: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    organization_ids: tuple[OrganizationId, ...] = Field(default_factory=tuple)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class Organization(DomainModel):
    id: OrganizationId
    name: NonEmptyStr
    organization_type: NonEmptyStr | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class Place(DomainModel):
    id: PlaceId
    name: NonEmptyStr
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


def deterministic_event_mention_id(
    *,
    head_evidence_target_id: str,
    expression_evidence_target_id: str,
    support_evidence_target_id: str,
) -> str:
    """Derive one EventMention identity from its authoritative evidence identities."""
    values = (
        head_evidence_target_id,
        expression_evidence_target_id,
        support_evidence_target_id,
    )
    return f"evm_{hashlib.sha256(chr(31).join(values).encode()).hexdigest()[:24]}"


class EventMention(DomainModel):
    """One embedded link from an Event to its exact source evidence."""

    id: EventMentionId
    head_evidence_target_id: EvidenceTargetId
    expression_evidence_target_id: EvidenceTargetId
    support_evidence_target_id: EvidenceTargetId

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        expected = deterministic_event_mention_id(
            head_evidence_target_id=self.head_evidence_target_id,
            expression_evidence_target_id=self.expression_evidence_target_id,
            support_evidence_target_id=self.support_evidence_target_id,
        )
        if self.id != expected:
            raise ValueError("EventMention ID does not match its evidence identities.")
        return self


class Event(DomainModel):
    id: EventId
    name: NonEmptyStr
    start_at: datetime | None = None
    end_at: datetime | None = None
    place_id: PlaceId | None = None
    participant_actor_ids: tuple[ActorId, ...] = Field(default_factory=tuple)
    participant_organization_ids: tuple[OrganizationId, ...] = Field(default_factory=tuple)
    mentions: tuple[EventMention, ...] = Field(default_factory=tuple)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def validate_mentions(self) -> Self:
        mention_ids = tuple(item.id for item in self.mentions)
        if len(set(mention_ids)) != len(mention_ids):
            raise ValueError("Event mentions must use distinct identities.")
        return self


class Source(DomainModel):
    id: SourceId
    source_type: SourceType
    identity_policy_id: NonEmptyStr
    canonical_identity_key: NonEmptyStr
    provider_namespace: NonEmptyStr | None = None
    provider_item_id: NonEmptyStr | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class RawBlob(DomainModel):
    id: RawBlobId
    hash_algorithm: NonEmptyStr
    digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    byte_length: Annotated[int, Field(ge=0)]
    media_type: NonEmptyStr
    storage_locator: NonEmptyStr
    created_at: datetime = Field(default_factory=utc_now)


class SourceCapture(DomainModel):
    id: SourceCaptureId
    source_id: SourceId
    blob_id: RawBlobId
    idempotency_key: NonEmptyStr
    retrieval_method: NonEmptyStr
    requested_uri: NonEmptyStr | None = None
    canonical_uri: NonEmptyStr | None = None
    request_metadata: dict[str, JsonValue] = Field(default_factory=dict)
    response_metadata: dict[str, JsonValue] = Field(default_factory=dict)
    provider_item_id: NonEmptyStr | None = None
    provider_version: NonEmptyStr | None = None
    rights_profile_id: NonEmptyStr | None = None
    embargo_until: datetime | None = None
    captured_at: datetime = Field(default_factory=utc_now)
    transaction_time: datetime = Field(default_factory=utc_now)


class ProviderIdentity(DomainModel):
    provider_namespace: NonEmptyStr
    provider_item_id: NonEmptyStr
    provider_version: NonEmptyStr
    provider_status: NonEmptyStr
    normalized_version_key: NonEmptyStr
    canonical_uri: NonEmptyStr | None = None


class NewsBodyElement(DomainModel):
    element_key: NonEmptyStr
    kind: NewsBodyElementKind
    order_index: Annotated[int, Field(ge=0)]
    hierarchy_path: tuple[NonEmptyStr, ...]
    source_path: tuple[NonEmptyStr, ...]
    text: str = ""
    media_reference: NonEmptyStr | None = None

    @model_validator(mode="after")
    def validate_content(self) -> Self:
        if not self.text and self.media_reference is None:
            raise ValueError("NewsBodyElement requires text or a media reference.")
        if self.kind is NewsBodyElementKind.MEDIA_REFERENCE and self.media_reference is None:
            raise ValueError("A media-reference element requires media_reference.")
        return self


class NewsRightsFacts(DomainModel):
    usage_terms: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    distribution_scopes: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    provider_signals: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    embargo_until: datetime | None = None
    entitlement_expires_at: datetime | None = None
    archive_permitted: bool


class ProviderNewsItem(DomainModel):
    identity: ProviderIdentity
    version_created_at: datetime
    first_published_at: datetime | None = None
    updated_at: datetime | None = None
    language: NonEmptyStr | None = None
    headlines: tuple[NonEmptyStr, ...]
    bylines: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    dateline: NonEmptyStr | None = None
    subjects: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    locations: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    body_elements: tuple[NewsBodyElement, ...]
    media_references: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    rights: NewsRightsFacts
    raw_metadata: dict[str, JsonValue] = Field(default_factory=dict)
    format_precedence: NewsFormatPrecedence

    @model_validator(mode="after")
    def validate_body_order(self) -> Self:
        order = tuple(element.order_index for element in self.body_elements)
        if order != tuple(range(len(order))):
            raise ValueError("ProviderNewsItem body elements must be contiguous from zero.")
        if len({element.element_key for element in self.body_elements}) != len(self.body_elements):
            raise ValueError("ProviderNewsItem element keys must be unique.")
        forbidden_metadata_keys = {"articleBody", "body", "content", "text"}
        if forbidden_metadata_keys.intersection(self.raw_metadata):
            raise ValueError("ProviderNewsItem raw_metadata must not duplicate article body text.")
        return self


class NewsRightsProfile(DomainModel):
    id: NewsRightsProfileId
    policy_id: NonEmptyStr
    facts_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    provider_namespace: NonEmptyStr
    usage_terms: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    distribution_scopes: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    provider_signals: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    embargo_until: datetime | None = None
    entitlement_expires_at: datetime | None = None
    archive_permitted: bool
    allowed_purposes: tuple[NewsUsePurpose, ...]
    created_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def validate_purposes(self) -> Self:
        if len(set(self.allowed_purposes)) != len(self.allowed_purposes):
            raise ValueError("NewsRightsProfile allowed purposes must be unique.")
        facts = NewsRightsFacts(
            usage_terms=self.usage_terms,
            distribution_scopes=self.distribution_scopes,
            provider_signals=self.provider_signals,
            embargo_until=self.embargo_until,
            entitlement_expires_at=self.entitlement_expires_at,
            archive_permitted=self.archive_permitted,
        )
        canonical_facts = json.dumps(
            facts.model_dump(mode="json"),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        if hashlib.sha256(canonical_facts.encode()).hexdigest() != self.facts_digest:
            raise ValueError("NewsRightsProfile facts_digest must match its rights facts.")
        return self


class NewsDeliveryEnvelopeArtifact(DomainModel):
    id: NewsDeliveryEnvelopeArtifactId
    capture_id: SourceCaptureId
    blob_id: RawBlobId
    envelope_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    retrieval_method: NonEmptyStr
    requested_uri: NonEmptyStr | None = None
    canonical_uri: NonEmptyStr | None = None
    response_status: Annotated[int, Field(ge=100, le=599)] | None = None
    safe_metadata: dict[str, JsonValue] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def reject_secret_metadata(self) -> Self:
        forbidden = {"authorization", "cookie", "set-cookie", "proxy-authorization"}
        if _json_contains_forbidden_key(self.safe_metadata, forbidden):
            raise ValueError("News delivery envelope metadata must not contain secrets.")
        return self


class NewsRevisionClassification(DomainModel):
    id: NewsRevisionClassificationId
    document_id: DocumentId
    source_id: SourceId
    provider_namespace: NonEmptyStr
    provider_item_id: NonEmptyStr
    provider_version: NonEmptyStr
    provider_status: NonEmptyStr
    normalized_version_key: NonEmptyStr
    generic_kind: DocumentVersionKind
    previous_document_id: DocumentId | None = None
    provider_kind: NonEmptyStr
    classification_basis: tuple[NonEmptyStr, ...]
    content_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    rights_profile_id: NewsRightsProfileId
    recorded_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def validate_revision_shape(self) -> Self:
        if self.generic_kind is DocumentVersionKind.UNKNOWN:
            raise ValueError("News revision classification cannot be unknown.")
        if self.generic_kind is DocumentVersionKind.ORIGINAL:
            if self.previous_document_id is not None:
                raise ValueError("Original news revision cannot have a predecessor.")
        elif self.previous_document_id is None:
            raise ValueError("A non-original news revision requires a predecessor.")
        if not self.classification_basis:
            raise ValueError("News revision classification requires an explicit basis.")
        return self


class NewsRepresentationMetadata(DomainModel):
    id: NewsRepresentationMetadataId
    representation_id: DocumentRepresentationId
    document_id: DocumentId
    revision_classification_id: NewsRevisionClassificationId
    rights_profile_id: NewsRightsProfileId
    adapter_name: NonEmptyStr
    adapter_version: NonEmptyStr
    format_precedence: NewsFormatPrecedence
    provider_status: NonEmptyStr
    version_created_at: datetime
    first_published_at: datetime | None = None
    updated_at: datetime | None = None
    language: NonEmptyStr | None = None
    headlines: tuple[NonEmptyStr, ...]
    bylines: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    dateline: NonEmptyStr | None = None
    subjects: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    locations: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    media_references: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    raw_metadata: dict[str, JsonValue] = Field(default_factory=dict)


class CaptureDocumentResolution(DomainModel):
    id: CaptureDocumentResolutionId
    capture_id: SourceCaptureId
    document_id: DocumentId
    resolution_policy: NonEmptyStr
    resolution_basis: NonEmptyStr
    created_at: datetime = Field(default_factory=utc_now)


class Document(DomainModel):
    id: DocumentId
    source_id: SourceId
    content_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    provider_version: NonEmptyStr | None = None
    publication_time: datetime | None = None
    provider_update_time: datetime | None = None
    version_kind: DocumentVersionKind = DocumentVersionKind.UNKNOWN
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class DocumentRevisionRelation(DomainModel):
    id: DocumentRevisionRelationId
    earlier_document_id: DocumentId
    later_document_id: DocumentId
    relation_type: DocumentRevisionType
    basis: NonEmptyStr
    recorded_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def validate_documents(self) -> Self:
        if self.earlier_document_id == self.later_document_id:
            raise ValueError("Document revision relation cannot reference one Document twice.")
        return self


class SourceLineageRelation(DomainModel):
    """A human-reviewed relation between two distinct source Documents.

    The only DR-6.1B relation is an exact-byte verbatim republication.  It
    deliberately records no claim about sources that have no such relation.
    """

    id: SourceLineageRelationId
    document_ids: tuple[DocumentId, DocumentId]
    relation_type: SourceLineageRelationType
    shared_content_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    rationale: NonEmptyStr
    review_provenance_activity_id: ProvenanceActivityId
    reviewed_at: datetime

    @model_validator(mode="after")
    def validate_cross_source_pair(self) -> Self:
        if self.document_ids[0] >= self.document_ids[1]:
            raise ValueError("Source lineage Document IDs must be distinct and lexically ordered.")
        return self


class DocumentRepresentation(DomainModel):
    id: DocumentRepresentationId
    document_id: DocumentId
    parser_name: NonEmptyStr
    parser_version: NonEmptyStr
    parser_config_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    processing_task_fingerprint_id: ProcessingTaskFingerprintId
    input_blob_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    canonical_output_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    created_at: datetime = Field(default_factory=utc_now)


class TextView(DomainModel):
    id: TextViewId
    representation_id: DocumentRepresentationId
    kind: TextViewKind
    content_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    text: str
    normalization_policy: NonEmptyStr

    @model_validator(mode="after")
    def validate_content_digest(self) -> Self:
        actual_digest = hashlib.sha256(self.text.encode("utf-8")).hexdigest()
        if self.content_digest != actual_digest:
            raise ValueError("Text view content_digest must match its UTF-8 text.")
        return self


class PdfPreflightReport(DomainModel):
    """Immutable authoritative denominator for one PDF processing task."""

    id: PdfPreflightReportId
    document_id: DocumentId
    raw_blob_id: RawBlobId
    processing_task_fingerprint_id: ProcessingTaskFingerprintId
    processing_attempt_id: ProcessingAttemptId
    pdf_version: NonEmptyStr
    page_inventory_disposition: PdfPageInventoryDisposition
    page_count: Annotated[int, Field(ge=0)] | None
    encrypted: bool
    permissions: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    page_inventory_ids: tuple[PdfPageInventoryId, ...]
    page_extraction_status_ids: tuple[PdfPageExtractionStatusId, ...]
    transformation_artifact_ids: tuple[PdfTransformationArtifactId, ...] = Field(
        default_factory=tuple
    )
    global_issues: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    preflight_tool: NonEmptyStr
    tool_version: NonEmptyStr

    @model_validator(mode="after")
    def validate_page_denominator(self) -> Self:
        if self.page_inventory_disposition is PdfPageInventoryDisposition.UNAVAILABLE:
            if self.page_count is not None:
                raise ValueError("Unavailable PDF page inventory cannot claim a page count.")
            if self.page_inventory_ids or self.page_extraction_status_ids:
                raise ValueError("Unavailable PDF page inventory cannot enumerate page records.")
            if not self.global_issues:
                raise ValueError("Unavailable PDF page inventory requires an explicit issue.")
            return self
        if self.page_count is None:
            raise ValueError("Complete PDF page inventory requires a known page count.")
        if len(self.page_inventory_ids) != self.page_count:
            raise ValueError("PdfPreflightReport must enumerate every page inventory record.")
        if len(self.page_extraction_status_ids) != self.page_count:
            raise ValueError("PdfPreflightReport must enumerate one status for every page.")
        if len(set(self.page_inventory_ids)) != len(self.page_inventory_ids):
            raise ValueError("PdfPreflightReport page inventory IDs must be unique.")
        if len(set(self.page_extraction_status_ids)) != len(self.page_extraction_status_ids):
            raise ValueError("PdfPreflightReport page status IDs must be unique.")
        if len(set(self.transformation_artifact_ids)) != len(self.transformation_artifact_ids):
            raise ValueError("PdfPreflightReport transformation artifact IDs must be unique.")
        return self


class PdfPageInventory(DomainModel):
    id: PdfPageInventoryId
    preflight_report_id: PdfPreflightReportId
    page_index: Annotated[int, Field(ge=1)]
    media_width: Annotated[float, Field(gt=0)]
    media_height: Annotated[float, Field(gt=0)]
    crop_left: Annotated[float, Field(ge=0)]
    crop_top: Annotated[float, Field(ge=0)]
    crop_right: Annotated[float, Field(gt=0)]
    crop_bottom: Annotated[float, Field(gt=0)]
    rotation: Annotated[int, Field(ge=0, le=270, multiple_of=90)]
    embedded_text_character_count: Annotated[int, Field(ge=0)]
    image_coverage: Confidence
    suspicious_glyph_rate: Confidence
    glyph_issue_count: Annotated[int, Field(ge=0)]
    warnings: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def validate_geometry(self) -> Self:
        if (
            self.crop_right <= self.crop_left
            or self.crop_bottom <= self.crop_top
            or self.crop_right > self.media_width
            or self.crop_bottom > self.media_height
        ):
            raise ValueError("PdfPageInventory CropBox must lie within its MediaBox.")
        return self


class PdfPageExtractionStatus(DomainModel):
    id: PdfPageExtractionStatusId
    preflight_report_id: PdfPreflightReportId
    page_inventory_id: PdfPageInventoryId
    page_index: Annotated[int, Field(ge=1)]
    extraction_path: PdfExtractionPath
    status: PdfPageQualityStatus
    extracted_character_count: Annotated[int, Field(ge=0)]
    rotation_applied: Annotated[int, Field(ge=0, le=270, multiple_of=90)]
    warnings: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    policy_id: NonEmptyStr
    policy_version: NonEmptyStr
    policy_reasons: tuple[NonEmptyStr, ...]
    ocr_confidence: Confidence | None = None
    transformation_artifact_ids: tuple[PdfTransformationArtifactId, ...] = Field(
        default_factory=tuple
    )

    @model_validator(mode="after")
    def validate_terminal_status(self) -> Self:
        if not self.policy_reasons:
            raise ValueError("PdfPageExtractionStatus requires an explicit policy reason.")
        if self.extraction_path is PdfExtractionPath.INACCESSIBLE:
            if self.status is not PdfPageQualityStatus.BLOCKED:
                raise ValueError("An inaccessible PDF page must be blocked.")
            if self.extracted_character_count != 0:
                raise ValueError("An inaccessible PDF page cannot claim extracted output.")
        if self.extraction_path in {PdfExtractionPath.OCR, PdfExtractionPath.MIXED}:
            if not self.transformation_artifact_ids:
                raise ValueError("An OCR-derived PDF page requires a transformation artifact.")
            if self.ocr_confidence is None:
                raise ValueError("An OCR-derived PDF page requires OCR confidence.")
        if self.extraction_path is PdfExtractionPath.EMBEDDED and (
            self.transformation_artifact_ids
        ):
            raise ValueError("An embedded-only PDF page cannot claim a transformation artifact.")
        if self.extraction_path not in {PdfExtractionPath.OCR, PdfExtractionPath.MIXED} and (
            self.ocr_confidence is not None
        ):
            raise ValueError("A non-OCR PDF page cannot claim OCR confidence.")
        return self


class PdfTransformationArtifact(DomainModel):
    id: PdfTransformationArtifactId
    preflight_report_id: PdfPreflightReportId
    input_blob_id: RawBlobId
    output_blob_id: RawBlobId
    activity_type: PdfTransformationType
    tool_name: NonEmptyStr
    tool_version: NonEmptyStr
    model_name: NonEmptyStr
    model_version: NonEmptyStr
    model_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    configuration_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    page_scope: tuple[Annotated[int, Field(ge=1)], ...]
    language_set: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    confidence: Confidence | None = None

    @model_validator(mode="after")
    def validate_page_scope(self) -> Self:
        if self.output_blob_id == self.input_blob_id:
            raise ValueError("A PDF transformation output must differ from its source blob.")
        if len(set(self.page_scope)) != len(self.page_scope):
            raise ValueError("PdfTransformationArtifact requires a unique page scope.")
        if self.activity_type is not PdfTransformationType.REPAIR and not self.page_scope:
            raise ValueError("A page-derived PDF transformation requires a nonempty page scope.")
        if tuple(sorted(self.page_scope)) != self.page_scope:
            raise ValueError("PdfTransformationArtifact page scope must be sorted.")
        if self.activity_type is PdfTransformationType.OCR:
            if len(self.page_scope) != 1:
                raise ValueError("An OCR transformation must account for exactly one PDF page.")
            if not self.language_set:
                raise ValueError("An OCR transformation requires its language set.")
            if self.confidence is None:
                raise ValueError("An OCR transformation requires page confidence.")
        elif self.language_set or self.confidence is not None:
            raise ValueError("A non-OCR transformation cannot claim OCR language or confidence.")
        return self


def pdf_transformation_output_blob_ids(
    artifacts: tuple[PdfTransformationArtifact, ...],
) -> tuple[RawBlobId, ...]:
    """Content blobs in first-use order, distinct from transformation occurrences."""
    return tuple(dict.fromkeys(artifact.output_blob_id for artifact in artifacts))


class PdfPageAccountingBundle(DomainModel):
    """Complete authoritative PDF page accounting, validated as one commit unit."""

    preflight_report: PdfPreflightReport
    page_inventory: tuple[PdfPageInventory, ...]
    page_extraction_statuses: tuple[PdfPageExtractionStatus, ...]
    transformation_artifacts: tuple[PdfTransformationArtifact, ...] = Field(default_factory=tuple)
    transformation_blobs: tuple[RawBlob, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def validate_accounting(self) -> Self:
        report = self.preflight_report
        _require_unique_ids(self.page_inventory, "PdfPageInventory")
        _require_unique_ids(self.page_extraction_statuses, "PdfPageExtractionStatus")
        _require_unique_ids(self.transformation_artifacts, "PdfTransformationArtifact")
        _require_unique_ids(self.transformation_blobs, "PDF transformation RawBlob")
        if tuple(page.id for page in self.page_inventory) != report.page_inventory_ids:
            raise ValueError("PDF page inventory does not match the preflight denominator.")
        if (
            tuple(status.id for status in self.page_extraction_statuses)
            != report.page_extraction_status_ids
        ):
            raise ValueError("PDF page statuses do not match the preflight denominator.")
        if (
            tuple(artifact.id for artifact in self.transformation_artifacts)
            != report.transformation_artifact_ids
        ):
            raise ValueError("PDF transformations do not match the preflight report.")
        expected_page_indices = (
            tuple(range(1, report.page_count + 1)) if report.page_count is not None else ()
        )
        if tuple(page.page_index for page in self.page_inventory) != expected_page_indices:
            raise ValueError("PDF page inventory must be ordered and contiguous from page 1.")
        if (
            tuple(status.page_index for status in self.page_extraction_statuses)
            != expected_page_indices
        ):
            raise ValueError("PDF page statuses must be ordered and contiguous from page 1.")
        inventories_by_id = {page.id: page for page in self.page_inventory}
        transformations_by_id = {
            artifact.id: artifact for artifact in self.transformation_artifacts
        }
        transformation_blobs_by_id = {blob.id: blob for blob in self.transformation_blobs}
        if pdf_transformation_output_blob_ids(self.transformation_artifacts) != tuple(
            blob.id for blob in self.transformation_blobs
        ):
            raise ValueError("PDF transformation blobs must match artifact outputs in order.")
        for page in self.page_inventory:
            if page.preflight_report_id != report.id:
                raise ValueError("PdfPageInventory must belong to its preflight report.")
        for status in self.page_extraction_statuses:
            inventory = inventories_by_id.get(status.page_inventory_id)
            if status.preflight_report_id != report.id or inventory is None:
                raise ValueError("PdfPageExtractionStatus must belong to its page inventory.")
            if inventory.page_index != status.page_index:
                raise ValueError("PDF page status and inventory page index must agree.")
            if inventory.rotation != status.rotation_applied:
                raise ValueError("PDF page status and inventory rotation must agree.")
            for artifact_id in status.transformation_artifact_ids:
                artifact = transformations_by_id.get(artifact_id)
                if artifact is None or status.page_index not in artifact.page_scope:
                    raise ValueError("PDF page status references an unrelated transformation.")
            if status.extraction_path in {
                PdfExtractionPath.OCR,
                PdfExtractionPath.MIXED,
            }:
                ocr_artifacts = tuple(
                    transformations_by_id[artifact_id]
                    for artifact_id in status.transformation_artifact_ids
                    if transformations_by_id[artifact_id].activity_type is PdfTransformationType.OCR
                )
                if len(ocr_artifacts) != 1:
                    raise ValueError(
                        "An OCR-derived PDF page must reference exactly one OCR transformation."
                    )
                if status.ocr_confidence != ocr_artifacts[0].confidence:
                    raise ValueError("PDF page OCR confidence must match its OCR transformation.")
        # The source (and document-level derivatives) can supply every page.
        # Page-derived identical bytes are usable only for pages whose earlier
        # transformation occurrence actually produced them.
        available_inputs: dict[str, set[int] | None] = {report.raw_blob_id: None}
        occurrences: set[tuple[PdfTransformationType, str, str, tuple[int, ...]]] = set()
        for artifact in self.transformation_artifacts:
            if artifact.preflight_report_id != report.id:
                raise ValueError("PdfTransformationArtifact must belong to its preflight report.")
            if artifact.input_blob_id not in available_inputs:
                raise ValueError("PDF transformation input must be archived before its output.")
            input_pages = available_inputs[artifact.input_blob_id]
            if input_pages is not None and (
                not artifact.page_scope or not set(artifact.page_scope).issubset(input_pages)
            ):
                raise ValueError(
                    "PDF transformation input lacks an earlier occurrence for its page scope."
                )
            occurrence = (
                artifact.activity_type,
                artifact.input_blob_id,
                artifact.output_blob_id,
                artifact.page_scope,
            )
            if occurrence in occurrences:
                raise ValueError("PDF transformation occurrence must be unique.")
            occurrences.add(occurrence)
            if artifact.output_blob_id not in transformation_blobs_by_id:
                raise ValueError("PDF transformation output must be an archived RawBlob.")
            if report.page_count is None and artifact.page_scope:
                raise ValueError(
                    "Unavailable PDF page inventory cannot scope page transformations."
                )
            if report.page_count is not None and any(
                page > report.page_count for page in artifact.page_scope
            ):
                raise ValueError("PDF transformation page scope exceeds the page denominator.")
            output = artifact.output_blob_id
            if not artifact.page_scope:
                available_inputs[output] = None
            elif output not in available_inputs:
                available_inputs[output] = set(artifact.page_scope)
            else:
                output_pages = available_inputs[output]
                if output_pages is not None:
                    output_pages.update(artifact.page_scope)
        return self


class SourceRegion(DomainModel):
    id: SourceRegionId
    representation_id: DocumentRepresentationId
    coordinate_system: SourceCoordinateSystem
    page_number: Annotated[int, Field(ge=1)]
    page_width: Annotated[float, Field(gt=0)]
    page_height: Annotated[float, Field(gt=0)]
    left: Annotated[float, Field(ge=0)]
    top: Annotated[float, Field(ge=0)]
    right: Annotated[float, Field(ge=0)]
    bottom: Annotated[float, Field(ge=0)]
    rotation_applied: Annotated[int, Field(ge=0, le=270, multiple_of=90)]

    @model_validator(mode="after")
    def validate_bounds(self) -> Self:
        if self.right <= self.left or self.bottom <= self.top:
            raise ValueError("Source region must have positive width and height.")
        if self.right > self.page_width or self.bottom > self.page_height:
            raise ValueError("Source region must lie within its page bounds.")
        return self


class DocumentNode(DomainModel):
    id: DocumentNodeId
    representation_id: DocumentRepresentationId
    parent_node_id: DocumentNodeId | None = None
    node_type: NonEmptyStr
    order_index: Annotated[int, Field(ge=0)]
    structural_path: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    section_path: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    text_view_id: TextViewId
    start_char: Annotated[int, Field(ge=0)]
    end_char: Annotated[int, Field(ge=0)]
    source_region_ids: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    source_page_numbers: tuple[Annotated[int, Field(ge=1)], ...] = Field(default_factory=tuple)
    source_text_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None
    parser_confidence: Confidence | None = None
    extraction_path: PdfExtractionPath | None = None

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.end_char < self.start_char:
            raise ValueError("Document node end_char must not precede start_char.")
        if self.end_char == self.start_char and self.node_type != "document":
            raise ValueError("Only an empty document root may have an empty text range.")
        return self


class DocumentEdge(DomainModel):
    id: DocumentEdgeId
    representation_id: DocumentRepresentationId
    from_node_id: DocumentNodeId
    to_node_id: DocumentNodeId
    edge_type: NonEmptyStr
    provenance_kind: DocumentEdgeProvenanceKind
    provenance_id: NonEmptyStr


PDF_TAGGED_BLOCKQUOTE_EDGE = "pdf_tagged_blockquote"


def pdf_tagged_blockquote_edge(
    node: DocumentNode, *, object_id: str, mcids: tuple[int, ...], visible_sha256: str
) -> DocumentEdge:
    """Bind an already verified authored PDF BlockQuote to its source paragraph."""
    if (
        node.node_type != "paragraph"
        or node.parent_node_id is None
        or node.extraction_path is not PdfExtractionPath.EMBEDDED
        or len(node.source_page_numbers) != 1
        or len(node.source_region_ids) != 1
        or node.source_text_digest is None
        or re.fullmatch(r"[1-9][0-9]* [0-9]+", object_id) is None
        or not mcids
        or len(set(mcids)) != len(mcids)
        or min(mcids) < 0
        or re.fullmatch(r"[a-f0-9]{64}", visible_sha256) is None
    ):
        raise ValueError("Invalid authored BlockQuote source proof.")
    provenance = (
        f"docling_tagged_blockquote_v1:page_{node.source_page_numbers[0]}:object_{object_id}"
        f":mcids_{','.join(str(mcid) for mcid in mcids)}:visible_sha256_{visible_sha256}"
    )
    key = "\x1f".join(
        (
            node.id,
            node.parent_node_id,
            node.source_text_digest,
            node.source_region_ids[0],
            provenance,
        )
    )
    return DocumentEdge(
        id=f"deg_{hashlib.sha256(key.encode()).hexdigest()[:24]}",
        representation_id=node.representation_id,
        from_node_id=node.parent_node_id,
        to_node_id=node.id,
        edge_type=PDF_TAGGED_BLOCKQUOTE_EDGE,
        provenance_kind=DocumentEdgeProvenanceKind.PARSER,
        provenance_id=provenance,
    )


def validate_authored_blockquote_edge(edge: DocumentEdge, node: DocumentNode) -> tuple[int, str]:
    parsed = re.fullmatch(
        r"docling_tagged_blockquote_v1:page_([1-9][0-9]*):object_([1-9][0-9]* [0-9]+)"
        r":mcids_([0-9]+(?:,[0-9]+)*):visible_sha256_([a-f0-9]{64})",
        edge.provenance_id,
    )
    if parsed is None:
        raise ValueError("Invalid authored BlockQuote edge provenance.")
    page, object_id, raw_mcids, digest = parsed.groups()
    expected = pdf_tagged_blockquote_edge(
        node,
        object_id=object_id,
        mcids=tuple(int(x) for x in raw_mcids.split(",")),
        visible_sha256=digest,
    )
    if edge != expected:
        raise ValueError("The authored BlockQuote edge differs from its exact Source binding.")
    return int(page), object_id


PDF_LITERAL_URI_DISPLAY_EDGE = "pdf_literal_uri_display"
_LITERAL_URI_PROVENANCE = "docling_tagged_literal_uri_v1:"


class PdfLiteralUriDisplayEvidence(DomainModel):
    """One authored Link's exact rendered URI, not a descriptive hyperlink label."""

    source_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    page: Annotated[int, Field(gt=0)]
    object_id: Annotated[str, Field(pattern=r"^[1-9][0-9]* [0-9]+$")]
    mcids: tuple[int, ...]
    annotation_objects: tuple[str, ...]
    fragments: tuple[tuple[int, int], ...]
    uri: NonEmptyStr
    visible_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]

    @property
    def start_char(self) -> int:
        return self.fragments[0][0]

    @property
    def end_char(self) -> int:
        return self.fragments[-1][1]

    @model_validator(mode="after")
    def validate_membership(self) -> Self:
        if (
            not self.mcids
            or min(self.mcids) < 0
            or len(set(self.mcids)) != len(self.mcids)
            or not self.fragments
            or len(self.fragments) != len(self.annotation_objects)
            or len(set(self.annotation_objects)) != len(self.annotation_objects)
            or any(
                re.fullmatch(r"[1-9][0-9]* [0-9]+ R", ref) is None
                for ref in self.annotation_objects
            )
            or any(start < 0 or start >= end for start, end in self.fragments)
            or any(a[1] > b[0] for a, b in zip(self.fragments, self.fragments[1:], strict=False))
            or not supported_pdf_uri(self.uri)
        ):
            raise ValueError("Invalid literal URI display source proof.")
        return self


def pdf_literal_uri_display_edge(
    node: DocumentNode,
    text: str,
    proof: PdfLiteralUriDisplayEvidence,
    source_sha256: str,
) -> DocumentEdge:
    """Bind exact literal URI display to the canonical node and original source."""
    if (
        node.node_type not in {"paragraph", "list_item", "caption", "heading"}
        or node.parent_node_id is None
        or node.extraction_path is not PdfExtractionPath.EMBEDDED
        or node.source_page_numbers != (proof.page,)
        or len(node.source_region_ids) != 1
        or node.source_text_digest is None
        or source_sha256 != proof.source_sha256
        or not node.start_char <= proof.start_char < proof.end_char <= node.end_char
        or any(
            text[a[1] : b[0]].strip()
            for a, b in zip(proof.fragments, proof.fragments[1:], strict=False)
        )
        or "".join(text[start:end] for start, end in proof.fragments)
        not in {proof.uri, unquote(proof.uri)}
    ):
        raise ValueError("The literal URI display differs from its exact Source binding.")
    provenance = _LITERAL_URI_PROVENANCE + proof.model_dump_json()
    key = "\x1f".join(
        (
            node.id,
            node.parent_node_id,
            node.source_text_digest,
            node.source_region_ids[0],
            provenance,
        )
    )
    return DocumentEdge(
        id=f"deg_{hashlib.sha256(key.encode()).hexdigest()[:24]}",
        representation_id=node.representation_id,
        from_node_id=node.parent_node_id,
        to_node_id=node.id,
        edge_type=PDF_LITERAL_URI_DISPLAY_EDGE,
        provenance_kind=DocumentEdgeProvenanceKind.PARSER,
        provenance_id=provenance,
    )


def validate_literal_uri_display_edge(
    edge: DocumentEdge,
    node: DocumentNode,
    text: str,
    source_sha256: str,
) -> PdfLiteralUriDisplayEvidence:
    if not edge.provenance_id.startswith(_LITERAL_URI_PROVENANCE):
        raise ValueError("Invalid literal URI display provenance.")
    proof = PdfLiteralUriDisplayEvidence.model_validate_json(
        edge.provenance_id.removeprefix(_LITERAL_URI_PROVENANCE)
    )
    if edge != pdf_literal_uri_display_edge(node, text, proof, source_sha256):
        raise ValueError("The literal URI display edge differs from its exact Source binding.")
    return proof


class DocumentTable(DomainModel):
    """One logical table, potentially assembled from multiple page fragments."""

    id: DocumentTableId
    representation_id: DocumentRepresentationId
    fragment_ids: tuple[DocumentTableFragmentId, ...]
    row_ids: tuple[DocumentTableRowId, ...]
    cell_ids: tuple[DocumentTableCellId, ...]
    annotation_ids: tuple[DocumentTableAnnotationId, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def validate_membership(self) -> Self:
        for label, values in (
            ("fragment", self.fragment_ids),
            ("row", self.row_ids),
            ("cell", self.cell_ids),
            ("annotation", self.annotation_ids),
        ):
            if len(set(values)) != len(values):
                raise ValueError(f"DocumentTable {label} IDs must be unique.")
        if not self.fragment_ids or not self.row_ids or not self.cell_ids:
            raise ValueError("DocumentTable requires fragments, rows, and cells.")
        return self


class DocumentTableFragment(DomainModel):
    id: DocumentTableFragmentId
    representation_id: DocumentRepresentationId
    table_id: DocumentTableId
    fragment_index: Annotated[int, Field(ge=0)]
    page_numbers: tuple[Annotated[int, Field(ge=1)], ...]
    source_region_ids: tuple[SourceRegionId, ...]
    continued_from_fragment_id: DocumentTableFragmentId | None = None
    repeated_header_cell_ids: tuple[DocumentTableCellId, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def validate_fragment(self) -> Self:
        if not self.page_numbers or tuple(sorted(set(self.page_numbers))) != self.page_numbers:
            raise ValueError("DocumentTableFragment requires sorted unique pages.")
        if not self.source_region_ids or len(set(self.source_region_ids)) != len(
            self.source_region_ids
        ):
            raise ValueError("DocumentTableFragment requires unique source regions.")
        if len(set(self.repeated_header_cell_ids)) != len(self.repeated_header_cell_ids):
            raise ValueError("Repeated table-header cell IDs must be unique.")
        if self.continued_from_fragment_id == self.id:
            raise ValueError("DocumentTableFragment cannot continue from itself.")
        return self


class DocumentTableRow(DomainModel):
    id: DocumentTableRowId
    representation_id: DocumentRepresentationId
    table_id: DocumentTableId
    fragment_id: DocumentTableFragmentId
    row_index: Annotated[int, Field(ge=0)]
    fragment_row_index: Annotated[int, Field(ge=0)]
    cell_ids: tuple[DocumentTableCellId, ...]

    @model_validator(mode="after")
    def validate_cells(self) -> Self:
        if not self.cell_ids or len(set(self.cell_ids)) != len(self.cell_ids):
            raise ValueError("DocumentTableRow requires unique cells.")
        return self


class DocumentTableCell(DomainModel):
    id: DocumentTableCellId
    representation_id: DocumentRepresentationId
    table_id: DocumentTableId
    fragment_id: DocumentTableFragmentId
    row_id: DocumentTableRowId
    node_id: DocumentNodeId | None = None
    row_index: Annotated[int, Field(ge=0)]
    column_index: Annotated[int, Field(ge=0)]
    row_span: Annotated[int, Field(ge=1)]
    column_span: Annotated[int, Field(ge=1)]
    is_row_header: bool = False
    is_column_header: bool = False
    row_header_cell_ids: tuple[DocumentTableCellId, ...] = Field(default_factory=tuple)
    column_header_cell_ids: tuple[DocumentTableCellId, ...] = Field(default_factory=tuple)
    source_region_ids: tuple[SourceRegionId, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def validate_cell(self) -> Self:
        if self.id in self.row_header_cell_ids or self.id in self.column_header_cell_ids:
            raise ValueError("DocumentTableCell cannot be its own header ancestor.")
        if len(set(self.row_header_cell_ids)) != len(self.row_header_cell_ids) or len(
            set(self.column_header_cell_ids)
        ) != len(self.column_header_cell_ids):
            raise ValueError("DocumentTableCell header ancestry must be unique.")
        if len(set(self.source_region_ids)) != len(self.source_region_ids):
            raise ValueError("DocumentTableCell source regions must be unique.")
        if self.node_id is None and self.source_region_ids:
            raise ValueError("A table cell without text cannot claim text source regions.")
        return self


class DocumentTableAnnotation(DomainModel):
    id: DocumentTableAnnotationId
    representation_id: DocumentRepresentationId
    table_id: DocumentTableId
    fragment_id: DocumentTableFragmentId | None = None
    kind: TableAnnotationKind
    node_id: DocumentNodeId
    source_region_ids: tuple[SourceRegionId, ...]

    @model_validator(mode="after")
    def validate_regions(self) -> Self:
        if not self.source_region_ids or len(set(self.source_region_ids)) != len(
            self.source_region_ids
        ):
            raise ValueError("DocumentTableAnnotation requires unique source regions.")
        return self


def supported_pdf_uri(uri: str) -> bool:
    """Validate an authored web URI as inert evidence; never normalize or fetch it."""
    if not uri or any(
        character.isspace() or unicodedata.category(character) == "Cc" for character in uri
    ):
        return False
    try:
        parsed = urlsplit(uri)
        return (
            parsed.scheme in {"http", "https"}
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
        )
    except ValueError:
        return False


class PdfTargetUriEvidence(DomainModel):
    """One PDF-authored outgoing link and exact visible text in a citation target."""

    annotation_object: NonEmptyStr
    struct_parent: Annotated[int, Field(ge=0)] | None = None
    source_page_object: NonEmptyStr
    source_page_number: Annotated[int, Field(ge=1)]
    native_rectangle: tuple[float, float, float, float]
    source_region_id: SourceRegionId
    source_start_char: Annotated[int, Field(ge=0)]
    source_end_char: Annotated[int, Field(gt=0)]
    visible_text: NonEmptyStr
    uri: Annotated[str, Field(min_length=1)]

    @model_validator(mode="after")
    def validate_native_link(self) -> Self:
        left, bottom, right, top = self.native_rectangle
        if (
            not (0 <= left < right and 0 <= bottom < top)
            or not all(
                re.fullmatch(r"[1-9][0-9]* [0-9]+ R", ref)
                for ref in (self.annotation_object, self.source_page_object)
            )
            or self.source_end_char - self.source_start_char != len(self.visible_text)
            or not supported_pdf_uri(self.uri)
        ):
            raise ValueError("PDF target URI evidence is invalid.")
        return self


class PdfNamedReferenceEvidence(DomainModel):
    """Exact native marker and named/page/printed-label corroboration.

    Destination XYZ is raw authored metadata, not verified target-region geometry.
    """

    source_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    annotation_object: NonEmptyStr
    struct_parent: Annotated[int, Field(ge=0)] | None = None
    source_page_object: NonEmptyStr
    source_page_number: Annotated[int, Field(ge=1)]
    native_rectangle: tuple[float, float, float, float]
    marker_region_id: SourceRegionId
    destination_name: NonEmptyStr
    destination_page_object: NonEmptyStr
    destination_page_number: Annotated[int, Field(ge=1)]
    destination_xyz: tuple[float, float, float]
    target_label_start_char: Annotated[int, Field(ge=0)]
    target_label_end_char: Annotated[int, Field(gt=0)]
    target_label_text: NonEmptyStr
    target_uri_links: tuple[PdfTargetUriEvidence, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def validate_geometry(self) -> Self:
        left, bottom, right, top = self.native_rectangle
        if not (0 <= left < right and 0 <= bottom < top):
            raise ValueError("PDF native citation rectangle must have positive bounds.")
        if any(
            re.fullmatch(r"[1-9][0-9]* [0-9]+ R", ref) is None
            for ref in (
                self.annotation_object,
                self.source_page_object,
                self.destination_page_object,
            )
        ):
            raise ValueError("PDF native citation object identifiers are invalid.")
        if self.target_label_end_char - self.target_label_start_char != len(self.target_label_text):
            raise ValueError("PDF native citation destination label range is invalid.")
        links = self.target_uri_links
        if (
            links
            != tuple(
                sorted(
                    links,
                    key=lambda x: (x.source_start_char, x.source_end_char, x.annotation_object),
                )
            )
            or len({x.annotation_object for x in links}) != len(links)
            or any(
                x.source_end_char > y.source_start_char
                for x, y in zip(links, links[1:], strict=False)
            )
        ):
            raise ValueError(
                "PDF target URI annotations must be exact, ordered and non-overlapping."
            )
        return self


@dataclass(frozen=True)
class PdfCitationBinding:
    marker_node: DocumentNode
    marker_region: SourceRegion
    marker_start: int
    target_node: DocumentNode
    target_label: str


def pdf_native_text_binding(
    marker_text: str,
    page: int,
    rectangle: tuple[float, float, float, float],
    nodes: tuple[DocumentNode, ...],
    views: dict[str, str],
    regions: dict[str, SourceRegion],
) -> tuple[DocumentNode, SourceRegion, int] | None:
    """One exact native visible-text owner; neither nearest geometry nor repeated text is proof."""
    if not marker_text:
        return None
    left, bottom, right, top = rectangle
    candidates: list[tuple[DocumentNode, SourceRegion, int]] = []
    for node in nodes:
        if node.parent_node_id is None or node.node_type not in {
            "paragraph",
            "list_item",
            "caption",
            "heading",
        }:
            continue
        text = views[node.text_view_id][node.start_char : node.end_char]
        if text.count(marker_text) != 1:
            continue
        matching = [
            region
            for region_id in node.source_region_ids
            if (region := regions.get(region_id)) is not None
            and region.coordinate_system is SourceCoordinateSystem.PDF_POINTS_TOP_LEFT_V1
            and region.rotation_applied == 0
            and region.page_number == page
            and region.left <= left < right <= region.right
            and region.top
            <= region.page_height - top
            < region.page_height - bottom
            <= region.bottom
        ]
        if len(matching) == 1:
            candidates.append((node, matching[0], node.start_char + text.index(marker_text)))
    return candidates[0] if len(candidates) == 1 else None


def bind_pdf_named_citation(
    marker_text: str,
    destination_name: str,
    destination_page: int,
    marker_binding: tuple[DocumentNode, SourceRegion, int],
    nodes: tuple[DocumentNode, ...],
    views: dict[str, str],
) -> tuple[PdfCitationBinding | None, str]:
    """Corroborate the supported named reference format with its printed target."""
    # MediaWiki Cite AnchorFormatter emits an optional normalized reference
    # name followed by the *global* ID, not necessarily the displayed ordinal.
    # Support a conservative ASCII name subset; keep numeric name and
    # underscore normalization rules, and require independent printed evidence.
    # https://github.com/wikimedia/mediawiki-extensions-Cite/blob/master/src/AnchorFormatter.php
    anchor = re.fullmatch(
        r"/cite_note-(?:(?P<name>[A-Za-z0-9_.:-]+)-)?(?P<global_id>[1-9][0-9]*)",
        destination_name,
    )
    if anchor is None:
        return None, "named_destination_visible_marker_disagree"
    name, global_id = anchor.group("name", "global_id")
    if (name is not None and (name.isdecimal() or "__" in name)) or marker_text != f"[{global_id}]":
        return None, "named_destination_visible_marker_disagree"
    label = f"{global_id}."
    marker, region, start = marker_binding
    targets = [
        node
        for node in nodes
        if node.id != marker.id
        and node.node_type == "list_item"
        and node.section_path
        and node.section_path[-1].casefold() == "references"
        and destination_page in node.source_page_numbers
        and views[node.text_view_id][node.start_char : node.end_char].startswith(label + " ")
    ]
    if len(targets) != 1:
        return None, "destination_page_bibliography_label_not_unique"
    return PdfCitationBinding(marker, region, start, targets[0], label), ""


class DocumentReference(DomainModel):
    id: DocumentReferenceId
    representation_id: DocumentRepresentationId
    kind: DocumentReferenceKind
    marker_node_id: DocumentNodeId
    target_node_id: DocumentNodeId
    marker_start_char: Annotated[int, Field(ge=0)]
    marker_end_char: Annotated[int, Field(gt=0)]
    marker_text: NonEmptyStr
    pdf_native_evidence: PdfNamedReferenceEvidence | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def validate_reference(self) -> Self:
        if (self.kind is DocumentReferenceKind.CITATION) != (self.pdf_native_evidence is not None):
            raise ValueError("Citation DocumentReference requires native PDF evidence.")
        if self.marker_node_id == self.target_node_id:
            raise ValueError("DocumentReference marker and target must differ.")
        if self.marker_end_char <= self.marker_start_char:
            raise ValueError("DocumentReference marker range must be positive.")
        return self


class DocumentSourceSelector(DomainModel):
    id: DocumentSourceSelectorId
    representation_id: DocumentRepresentationId
    node_id: DocumentNodeId
    kind: DocumentSourceSelectorKind
    path: tuple[NonEmptyStr, ...]
    element_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]

    @model_validator(mode="after")
    def validate_path(self) -> Self:
        if not self.path:
            raise ValueError("DocumentSourceSelector requires a nonempty source path.")
        return self


class ParseQualityReport(DomainModel):
    id: ParseQualityReportId
    representation_id: DocumentRepresentationId
    metric_values: dict[str, JsonValue] = Field(default_factory=dict)
    issues: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    analyzability: RepresentationAnalyzability


class DocumentRepresentationBundle(DomainModel):
    """A complete parser output that can be validated without the parser runtime."""

    representation: DocumentRepresentation
    text_views: tuple[TextView, ...]
    nodes: tuple[DocumentNode, ...]
    edges: tuple[DocumentEdge, ...] = Field(default_factory=tuple)
    source_regions: tuple[SourceRegion, ...] = Field(default_factory=tuple)
    tables: tuple[DocumentTable, ...] = Field(default_factory=tuple)
    table_fragments: tuple[DocumentTableFragment, ...] = Field(default_factory=tuple)
    table_rows: tuple[DocumentTableRow, ...] = Field(default_factory=tuple)
    table_cells: tuple[DocumentTableCell, ...] = Field(default_factory=tuple)
    table_annotations: tuple[DocumentTableAnnotation, ...] = Field(default_factory=tuple)
    references: tuple[DocumentReference, ...] = Field(default_factory=tuple)
    source_selectors: tuple[DocumentSourceSelector, ...] = Field(default_factory=tuple)
    quality_report: ParseQualityReport

    @model_validator(mode="after")
    def validate_bundle(self) -> Self:
        representation_id = self.representation.id
        text_views = {view.id: view for view in self.text_views}
        nodes = {node.id: node for node in self.nodes}
        source_regions = {region.id: region for region in self.source_regions}
        _require_unique_ids(self.text_views, "TextView")
        _require_unique_ids(self.nodes, "DocumentNode")
        _require_unique_ids(self.edges, "DocumentEdge")
        _require_unique_ids(self.source_regions, "SourceRegion")
        _require_unique_ids(self.tables, "DocumentTable")
        _require_unique_ids(self.table_fragments, "DocumentTableFragment")
        _require_unique_ids(self.table_rows, "DocumentTableRow")
        _require_unique_ids(self.table_cells, "DocumentTableCell")
        _require_unique_ids(self.table_annotations, "DocumentTableAnnotation")
        _require_unique_ids(self.references, "DocumentReference")
        if any(
            r.pdf_native_evidence is not None
            and r.pdf_native_evidence.source_sha256 != self.representation.input_blob_digest
            for r in self.references
        ):
            raise ValueError("PDF native citation source digest differs from its representation.")

        _require_unique_ids(self.source_selectors, "DocumentSourceSelector")
        if not text_views:
            raise ValueError("Document representation must contain at least one TextView.")
        if len({view.kind for view in self.text_views}) != len(self.text_views):
            raise ValueError("Document representation TextView kinds must be unique.")
        logical_views = tuple(view for view in self.text_views if view.kind is TextViewKind.LOGICAL)
        if len(logical_views) != 1:
            raise ValueError("Document representation must contain exactly one logical TextView.")
        if self.quality_report.representation_id != representation_id:
            raise ValueError("Parse quality report must belong to the representation.")
        for view in self.text_views:
            if view.representation_id != representation_id:
                raise ValueError("TextView must belong to the representation.")
        for region in self.source_regions:
            if region.representation_id != representation_id:
                raise ValueError("SourceRegion must belong to the representation.")
        for node in self.nodes:
            if node.representation_id != representation_id:
                raise ValueError("DocumentNode must belong to the representation.")
            text_view = text_views.get(node.text_view_id)
            if text_view is None:
                raise ValueError("DocumentNode must reference a TextView in its representation.")
            if node.end_char > len(text_view.text):
                raise ValueError("DocumentNode range must lie within its TextView.")
            if node.parent_node_id is not None and node.parent_node_id not in nodes:
                raise ValueError("DocumentNode parent must exist in its representation.")
            if any(region_id not in source_regions for region_id in node.source_region_ids):
                raise ValueError("DocumentNode must reference SourceRegions in its representation.")
            referenced_regions = tuple(
                source_regions[region_id] for region_id in node.source_region_ids
            )
            expected_page_numbers = tuple(
                sorted({region.page_number for region in referenced_regions})
            )
            if node.source_page_numbers != expected_page_numbers:
                raise ValueError("DocumentNode source_page_numbers must match its SourceRegions.")
            expected_text_digest = hashlib.sha256(
                text_view.text[node.start_char : node.end_char].encode("utf-8")
            ).hexdigest()
            if referenced_regions and node.source_text_digest != expected_text_digest:
                raise ValueError("DocumentNode text range must agree with its SourceRegions.")
            if not referenced_regions and node.source_text_digest is not None:
                raise ValueError(
                    "DocumentNode without SourceRegions must not declare a source_text_digest."
                )
            if node.node_type == "furniture" and text_view.kind is TextViewKind.LOGICAL:
                raise ValueError("Furniture DocumentNodes must not enter the logical TextView.")
            region_geometries = {
                (
                    region.page_number,
                    region.left,
                    region.top,
                    region.right,
                    region.bottom,
                )
                for region in referenced_regions
            }
            if len(region_geometries) != len(referenced_regions):
                raise ValueError(
                    "DocumentNode must not reference duplicate contradictory SourceRegions."
                )
        _validate_document_node_tree(tuple(nodes.values()))
        quote_nodes: set[str] = set()
        quote_objects: set[tuple[int, str]] = set()
        uri_objects: set[tuple[int, str]] = set()
        uri_annotations: set[str] = set()
        uri_ranges: dict[str, list[tuple[int, int]]] = {}
        for edge in self.edges:
            if edge.representation_id != representation_id:
                raise ValueError("DocumentEdge must belong to the representation.")
            if edge.from_node_id not in nodes or edge.to_node_id not in nodes:
                raise ValueError("DocumentEdge endpoints must exist in its representation.")
            if edge.from_node_id == edge.to_node_id:
                raise ValueError("DocumentEdge must not be a self-edge.")
            if edge.edge_type == PDF_TAGGED_BLOCKQUOTE_EDGE:
                quote_node = nodes[edge.to_node_id]
                object_key = validate_authored_blockquote_edge(edge, quote_node)
                if (
                    quote_node.id in quote_nodes
                    or object_key in quote_objects
                    or text_views[quote_node.text_view_id].kind is not TextViewKind.LOGICAL
                ):
                    raise ValueError("Duplicate or foreign authored BlockQuote source proof.")
                quote_nodes.add(quote_node.id)
                quote_objects.add(object_key)
            elif edge.edge_type == PDF_LITERAL_URI_DISPLAY_EDGE:
                node = nodes[edge.to_node_id]
                view = text_views[node.text_view_id]
                proof = validate_literal_uri_display_edge(
                    edge, node, view.text, self.representation.input_blob_digest
                )
                object_key = (proof.page, proof.object_id)
                ranges = uri_ranges.setdefault(node.id, [])
                if (
                    view.kind is not TextViewKind.LOGICAL
                    or object_key in uri_objects
                    or not uri_annotations.isdisjoint(proof.annotation_objects)
                    or any(
                        start < proof.end_char and proof.start_char < end for start, end in ranges
                    )
                ):
                    raise ValueError("Duplicate or foreign literal URI display source proof.")
                uri_objects.add(object_key)
                uri_annotations.update(proof.annotation_objects)
                ranges.append((proof.start_char, proof.end_char))
        for selector in self.source_selectors:
            if selector.representation_id != representation_id:
                raise ValueError("DocumentSourceSelector must belong to the representation.")
            selected_node = nodes.get(selector.node_id)
            if selected_node is None:
                raise ValueError("DocumentSourceSelector node must exist in its representation.")
            selected_view = text_views[selected_node.text_view_id]
            selected_text = selected_view.text[selected_node.start_char : selected_node.end_char]
            if hashlib.sha256(selected_text.encode("utf-8")).hexdigest() != (
                selector.element_digest
            ):
                raise ValueError("DocumentSourceSelector digest must match its DocumentNode text.")
        selector_node_ids = tuple(selector.node_id for selector in self.source_selectors)
        if len(set(selector_node_ids)) != len(selector_node_ids):
            raise ValueError("A DocumentNode may have at most one source selector.")
        _validate_reading_order_edges(self.edges)
        _validate_document_table_structure(
            representation_id=representation_id,
            text_views=text_views,
            nodes=nodes,
            source_regions=source_regions,
            tables=self.tables,
            fragments=self.table_fragments,
            rows=self.table_rows,
            cells=self.table_cells,
            annotations=self.table_annotations,
            references=self.references,
        )
        actual_digest = canonical_representation_digest(
            self.representation,
            text_views=self.text_views,
            nodes=self.nodes,
            edges=self.edges,
            source_regions=self.source_regions,
            quality_report=self.quality_report,
            tables=self.tables,
            table_fragments=self.table_fragments,
            table_rows=self.table_rows,
            table_cells=self.table_cells,
            table_annotations=self.table_annotations,
            references=self.references,
            source_selectors=self.source_selectors,
        )
        if self.representation.canonical_output_digest != actual_digest:
            raise ValueError(
                "Document representation canonical_output_digest does not match output."
            )
        return self


def _require_unique_ids(
    records: tuple[
        TextView
        | DocumentNode
        | DocumentEdge
        | SourceRegion
        | PdfPageInventory
        | PdfPageExtractionStatus
        | PdfTransformationArtifact
        | RawBlob
        | DocumentTable
        | DocumentTableFragment
        | DocumentTableRow
        | DocumentTableCell
        | DocumentTableAnnotation
        | DocumentReference
        | DocumentSourceSelector,
        ...,
    ],
    record_name: str,
) -> None:
    if len({record.id for record in records}) != len(records):
        raise ValueError(f"{record_name} IDs must be unique within a representation.")


def _validate_document_node_tree(nodes: tuple[DocumentNode, ...]) -> None:
    nodes_by_id = {node.id: node for node in nodes}
    roots = [node for node in nodes if node.parent_node_id is None]
    if len(roots) != 1:
        raise ValueError("Document representation must contain exactly one root DocumentNode.")
    if roots[0].node_type != "document":
        raise ValueError("Document representation root DocumentNode must have type 'document'.")
    sibling_orders: set[tuple[str | None, int]] = set()
    for node in nodes:
        sibling_order = (node.parent_node_id, node.order_index)
        if sibling_order in sibling_orders:
            raise ValueError("DocumentNode sibling order_index values must be unique.")
        sibling_orders.add(sibling_order)
        ancestor_ids: set[str] = {node.id}
        parent_id = node.parent_node_id
        while parent_id is not None:
            if parent_id in ancestor_ids:
                raise ValueError("DocumentNode parentage must not contain a cycle.")
            ancestor_ids.add(parent_id)
            parent = nodes_by_id.get(parent_id)
            if parent is None:
                raise ValueError("DocumentNode parent_node_id must reference a node in its bundle.")
            parent_id = parent.parent_node_id


def _validate_reading_order_edges(edges: tuple[DocumentEdge, ...]) -> None:
    reading_order_edges = tuple(edge for edge in edges if edge.edge_type == "reading_order")
    successors: dict[str, tuple[str, ...]] = {}
    for edge in reading_order_edges:
        successors[edge.from_node_id] = (
            *successors.get(edge.from_node_id, ()),
            edge.to_node_id,
        )
    state: dict[str, int] = {}
    for start_node_id in successors:
        if state.get(start_node_id) == 2:
            continue
        stack: list[tuple[str, bool]] = [(start_node_id, False)]
        while stack:
            node_id, expanded = stack.pop()
            if expanded:
                state[node_id] = 2
                continue
            node_state = state.get(node_id, 0)
            if node_state == 1:
                raise ValueError("DocumentEdge reading order must not contain a cycle.")
            if node_state == 2:
                continue
            state[node_id] = 1
            stack.append((node_id, True))
            for successor in reversed(successors.get(node_id, ())):
                if state.get(successor) == 1:
                    raise ValueError("DocumentEdge reading order must not contain a cycle.")
                if state.get(successor, 0) == 0:
                    stack.append((successor, False))


def _validate_document_table_structure(
    *,
    representation_id: str,
    text_views: dict[str, TextView],
    nodes: dict[str, DocumentNode],
    source_regions: dict[str, SourceRegion],
    tables: tuple[DocumentTable, ...],
    fragments: tuple[DocumentTableFragment, ...],
    rows: tuple[DocumentTableRow, ...],
    cells: tuple[DocumentTableCell, ...],
    annotations: tuple[DocumentTableAnnotation, ...],
    references: tuple[DocumentReference, ...],
) -> None:
    tables_by_id = {table.id: table for table in tables}
    fragments_by_id = {fragment.id: fragment for fragment in fragments}
    rows_by_id = {row.id: row for row in rows}
    cells_by_id = {cell.id: cell for cell in cells}
    annotations_by_id = {annotation.id: annotation for annotation in annotations}
    for table in tables:
        if table.representation_id != representation_id:
            raise ValueError("DocumentTable must belong to its representation.")
        table_fragments = tuple(fragments_by_id.get(record_id) for record_id in table.fragment_ids)
        table_rows = tuple(rows_by_id.get(record_id) for record_id in table.row_ids)
        table_cells = tuple(cells_by_id.get(record_id) for record_id in table.cell_ids)
        table_annotations = tuple(
            annotations_by_id.get(record_id) for record_id in table.annotation_ids
        )
        if any(record is None for record in table_fragments):
            raise ValueError("DocumentTable references a missing fragment.")
        if any(record is None for record in table_rows):
            raise ValueError("DocumentTable references a missing row.")
        if any(record is None for record in table_cells):
            raise ValueError("DocumentTable references a missing cell.")
        if any(record is None for record in table_annotations):
            raise ValueError("DocumentTable references a missing annotation.")
        prior_fragment_id: str | None = None
        for index, fragment in enumerate(table_fragments):
            assert fragment is not None
            if (
                fragment.representation_id != representation_id
                or fragment.table_id != table.id
                or fragment.fragment_index != index
                or fragment.continued_from_fragment_id != prior_fragment_id
            ):
                raise ValueError("DocumentTable fragment continuation chain is invalid.")
            if any(region_id not in source_regions for region_id in fragment.source_region_ids):
                raise ValueError("DocumentTableFragment references a missing SourceRegion.")
            prior_fragment_id = fragment.id
        for row in table_rows:
            assert row is not None
            if (
                row.representation_id != representation_id
                or row.table_id != table.id
                or row.fragment_id not in table.fragment_ids
            ):
                raise ValueError("DocumentTableRow belongs to an unrelated table fragment.")
            if (
                tuple(cell.id for cell in table_cells if cell is not None and cell.row_id == row.id)
                != row.cell_ids
            ):
                raise ValueError("DocumentTableRow cell membership is not canonical.")
        occupied: set[tuple[int, int]] = set()
        for cell in table_cells:
            assert cell is not None
            if (
                cell.representation_id != representation_id
                or cell.table_id != table.id
                or cell.fragment_id not in table.fragment_ids
                or cell.row_id not in table.row_ids
            ):
                raise ValueError("DocumentTableCell belongs to an unrelated table row.")
            for coordinate in (
                (row, column)
                for row in range(cell.row_index, cell.row_index + cell.row_span)
                for column in range(cell.column_index, cell.column_index + cell.column_span)
            ):
                if coordinate in occupied:
                    raise ValueError("DocumentTableCell spans overlap.")
                occupied.add(coordinate)
            if cell.node_id is not None:
                node = nodes.get(cell.node_id)
                if node is None or node.node_type not in {
                    "table_cell",
                    "table_row_header",
                    "table_column_header",
                    "table_corner_header",
                }:
                    raise ValueError("DocumentTableCell requires a canonical table-cell node.")
                if cell.source_region_ids != node.source_region_ids:
                    raise ValueError("DocumentTableCell regions must match its text node.")
            for header_id in cell.row_header_cell_ids:
                header = cells_by_id.get(header_id)
                if header is None or header.table_id != table.id or not header.is_row_header:
                    raise ValueError("DocumentTableCell row-header ancestry is invalid.")
            for header_id in cell.column_header_cell_ids:
                header = cells_by_id.get(header_id)
                if header is None or header.table_id != table.id or not header.is_column_header:
                    raise ValueError("DocumentTableCell column-header ancestry is invalid.")
        for fragment in table_fragments:
            assert fragment is not None
            for header_id in fragment.repeated_header_cell_ids:
                header = cells_by_id.get(header_id)
                if header is None or not (header.is_row_header or header.is_column_header):
                    raise ValueError("DocumentTableFragment repeated header is invalid.")
        for annotation in table_annotations:
            assert annotation is not None
            node = nodes.get(annotation.node_id)
            if (
                annotation.representation_id != representation_id
                or annotation.table_id != table.id
                or (
                    annotation.fragment_id is not None
                    and annotation.fragment_id not in table.fragment_ids
                )
                or node is None
                or annotation.source_region_ids != node.source_region_ids
            ):
                raise ValueError("DocumentTableAnnotation is not grounded in its table.")
    if set(fragment.table_id for fragment in fragments) - set(tables_by_id):
        raise ValueError("Orphan DocumentTableFragment is forbidden.")
    if set(row.table_id for row in rows) - set(tables_by_id):
        raise ValueError("Orphan DocumentTableRow is forbidden.")
    if set(cell.table_id for cell in cells) - set(tables_by_id):
        raise ValueError("Orphan DocumentTableCell is forbidden.")
    if set(annotation.table_id for annotation in annotations) - set(tables_by_id):
        raise ValueError("Orphan DocumentTableAnnotation is forbidden.")
    native_markers: set[tuple[str, int, int]] = set()
    native_annotations: set[str] = set()
    uri_by_target: dict[str, tuple[PdfTargetUriEvidence, ...]] = {}
    uri_annotations: dict[str, tuple[str, PdfTargetUriEvidence]] = {}
    views = {view.id: view.text for view in text_views.values()}
    node_values = tuple(nodes.values())
    for reference in references:
        marker = nodes.get(reference.marker_node_id)
        target = nodes.get(reference.target_node_id)
        if reference.representation_id != representation_id or marker is None or target is None:
            raise ValueError("DocumentReference endpoints must belong to its representation.")
        if marker.text_view_id not in text_views:
            raise ValueError("DocumentReference marker TextView is missing.")
        if (
            reference.marker_start_char < marker.start_char
            or reference.marker_end_char > marker.end_char
        ):
            raise ValueError("DocumentReference marker range lies outside its marker node.")
        marker_view = text_views[marker.text_view_id]
        if (
            marker_view.text[reference.marker_start_char : reference.marker_end_char]
            != reference.marker_text
        ):
            raise ValueError("DocumentReference marker text does not match its TextView.")
        native = reference.pdf_native_evidence
        if native is not None:
            key = (reference.marker_node_id, reference.marker_start_char, reference.marker_end_char)
            if key in native_markers or native.annotation_object in native_annotations:
                raise ValueError("Duplicate PDF native citation evidence.")
            native_markers.add(key)
            native_annotations.add(native.annotation_object)
            marker_binding = pdf_native_text_binding(
                reference.marker_text,
                native.source_page_number,
                native.native_rectangle,
                node_values,
                views,
                source_regions,
            )
            if marker_binding is None:
                raise ValueError("PDF native citation marker geometry is not unique.")
            binding, reason = bind_pdf_named_citation(
                reference.marker_text,
                native.destination_name,
                native.destination_page_number,
                marker_binding,
                node_values,
                views,
            )
            if (
                binding is None
                or binding.marker_node.id != marker.id
                or binding.marker_region.id != native.marker_region_id
                or binding.marker_start != reference.marker_start_char
                or reference.marker_end_char != binding.marker_start + len(reference.marker_text)
                or binding.target_node.id != target.id
                or native.target_label_start_char != target.start_char
                or native.target_label_end_char != target.start_char + len(binding.target_label)
                or native.target_label_text != binding.target_label
            ):
                raise ValueError(f"PDF native citation exact binding differs from source: {reason}")
            uri_links = native.target_uri_links
            if uri_by_target.setdefault(target.id, uri_links) != uri_links:
                raise ValueError("PDF citation targets disagree on their authored URI evidence.")
            for uri in uri_links:
                exact = pdf_native_text_binding(
                    uri.visible_text,
                    uri.source_page_number,
                    uri.native_rectangle,
                    node_values,
                    views,
                    source_regions,
                )
                if (
                    exact is None
                    or exact[0].id != target.id
                    or exact[1].id != uri.source_region_id
                    or exact[2] != uri.source_start_char
                    or uri.source_end_char != exact[2] + len(uri.visible_text)
                    or uri_annotations.setdefault(uri.annotation_object, (target.id, uri))
                    != (target.id, uri)
                ):
                    raise ValueError("PDF target URI exact binding differs from source.")

        if reference.kind is DocumentReferenceKind.FOOTNOTE and target.node_type not in {
            "footnote",
            "table_note",
        }:
            raise ValueError("Footnote DocumentReference requires a footnote target.")

    if native_annotations & set(uri_annotations):
        raise ValueError("PDF link annotation cannot be both citation and target URI evidence.")


def canonical_representation_digest(
    representation: DocumentRepresentation,
    *,
    text_views: tuple[TextView, ...],
    nodes: tuple[DocumentNode, ...],
    edges: tuple[DocumentEdge, ...],
    source_regions: tuple[SourceRegion, ...],
    quality_report: ParseQualityReport,
    tables: tuple[DocumentTable, ...] = (),
    table_fragments: tuple[DocumentTableFragment, ...] = (),
    table_rows: tuple[DocumentTableRow, ...] = (),
    table_cells: tuple[DocumentTableCell, ...] = (),
    table_annotations: tuple[DocumentTableAnnotation, ...] = (),
    references: tuple[DocumentReference, ...] = (),
    source_selectors: tuple[DocumentSourceSelector, ...] = (),
) -> str:
    """Return the SHA-256 digest of a stable representation serialization."""

    representation_payload = _canonical_record_payload(representation)
    representation_payload.pop("canonical_output_digest")
    representation_payload.pop("created_at")
    payload = {
        "representation": representation_payload,
        "text_views": [
            _canonical_record_payload(view) for view in sorted(text_views, key=lambda view: view.id)
        ],
        "nodes": [
            _canonical_record_payload(node) for node in sorted(nodes, key=lambda node: node.id)
        ],
        "edges": [
            _canonical_record_payload(edge) for edge in sorted(edges, key=lambda edge: edge.id)
        ],
        "source_regions": [
            _canonical_record_payload(region)
            for region in sorted(source_regions, key=lambda region: region.id)
        ],
        "tables": [
            _canonical_record_payload(table) for table in sorted(tables, key=lambda x: x.id)
        ],
        "table_fragments": [
            _canonical_record_payload(fragment)
            for fragment in sorted(table_fragments, key=lambda x: x.id)
        ],
        "table_rows": [
            _canonical_record_payload(row) for row in sorted(table_rows, key=lambda x: x.id)
        ],
        "table_cells": [
            _canonical_record_payload(cell) for cell in sorted(table_cells, key=lambda x: x.id)
        ],
        "table_annotations": [
            _canonical_record_payload(annotation)
            for annotation in sorted(table_annotations, key=lambda x: x.id)
        ],
        "references": [
            reference.model_dump(mode="json")
            for reference in sorted(references, key=lambda x: x.id)
        ],
        "source_selectors": [
            _canonical_record_payload(selector)
            for selector in sorted(source_selectors, key=lambda x: x.id)
        ],
        "quality_report": _canonical_record_payload(quality_report),
    }
    canonical_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def _canonical_record_payload(record: DomainModel) -> dict[str, object]:
    """Map one flat authority record without Pydantic's recursive serializer."""

    return {field_name: getattr(record, field_name) for field_name in type(record).model_fields}


def _json_contains_forbidden_key(value: JsonValue, forbidden: set[str]) -> bool:
    if isinstance(value, dict):
        return any(
            key.casefold() in forbidden or _json_contains_forbidden_key(item, forbidden)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_json_contains_forbidden_key(item, forbidden) for item in value)
    return False


class TableEvidenceSelector(DomainModel):
    table_id: DocumentTableId
    cell_id: DocumentTableCellId
    row_header_cell_ids: tuple[DocumentTableCellId, ...]
    column_header_cell_ids: tuple[DocumentTableCellId, ...]

    @model_validator(mode="after")
    def validate_header_ancestry(self) -> Self:
        if not self.row_header_cell_ids or not self.column_header_cell_ids:
            raise ValueError("TableEvidenceSelector requires row and column header ancestry.")
        if len(set(self.row_header_cell_ids)) != len(self.row_header_cell_ids) or len(
            set(self.column_header_cell_ids)
        ) != len(self.column_header_cell_ids):
            raise ValueError("TableEvidenceSelector header ancestry must be unique.")
        return self


class EvidenceTarget(DomainModel):
    id: EvidenceTargetId
    source_id: SourceId
    document_id: DocumentId
    representation_id: DocumentRepresentationId
    text_view_id: TextViewId
    text_view_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    start_char: Annotated[int, Field(ge=0)]
    end_char: Annotated[int, Field(gt=0)]
    exact_text: Annotated[str, StringConstraints(min_length=1)]
    normalization_policy: NonEmptyStr
    prefix_text: str = ""
    suffix_text: str = ""
    node_ids: tuple[DocumentNodeId, ...] = Field(default_factory=tuple)
    pdf_region_ids: tuple[SourceRegionId, ...] = Field(default_factory=tuple)
    dom_selector: dict[str, JsonValue] | None = None
    table_selector: TableEvidenceSelector | None = None
    created_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def validate_target_shape(self) -> Self:
        if self.end_char <= self.start_char:
            raise ValueError("EvidenceTarget end_char must follow start_char.")
        if not (
            self.node_ids
            or self.pdf_region_ids
            or self.dom_selector is not None
            or self.table_selector is not None
        ):
            raise ValueError("EvidenceTarget requires a structural or occurrence selector.")
        return self


class IdentityOccurrenceKind(StrEnum):
    """The identity kind one accepted occurrence attributes."""

    ACTOR = "actor"
    ORGANIZATION = "organization"


class IdentityOccurrence(DomainModel):
    """One accepted source occurrence bound to one accepted Actor or Organization."""

    id: IdentityOccurrenceId
    identity_id: ActorId | OrganizationId
    identity_kind: IdentityOccurrenceKind
    evidence_target_id: EvidenceTargetId
    provenance_activity_id: ProvenanceActivityId
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def validate_occurrence(self) -> Self:
        if self.identity_kind is IdentityOccurrenceKind.ACTOR and not self.identity_id.startswith(
            "act_"
        ):
            raise ValueError("An actor identity occurrence requires an Actor ID.")
        if (
            self.identity_kind is IdentityOccurrenceKind.ORGANIZATION
            and not self.identity_id.startswith("org_")
        ):
            raise ValueError("An organization identity occurrence requires an Organization ID.")
        return self


class ReviewedSourceIdentity(DomainModel):
    """Exact source-local named occurrence and its retained HP9 identity proposal."""

    proposal_id: str
    record_id: str
    mention_id: str
    identity_kind: IdentityOccurrenceKind
    name: str
    start: int
    end: int
    exact_text: str


class ReviewedEventParticipant(DomainModel):
    """The accepted identity occurrence and its exact evidence for a named participant."""

    identity_id: ActorId | OrganizationId
    occurrence_id: IdentityOccurrenceId
    evidence_target_id: EvidenceTargetId


class ReviewedRecipient(ReviewedEventParticipant):
    """The named addressee and the separate object of this action."""

    exact_text: NonEmptyStr
    start: Annotated[int, Field(ge=0)]
    object_value: NonEmptyStr


def complete_action_predicate(phrase: str) -> str:
    """Canonical search key for the exact words of a reviewed action."""
    words = phrase.casefold().split()
    if len(words) < 2 or any(not re.fullmatch(r"[a-z]+", word) for word in words):
        raise ValueError("A complete action must contain multiple words.")
    return "_".join(words)


class EventConstructionReview(DomainModel):
    """One approved construction decision for one ingested Event.

    The record binds the decision to the exact ingestion run, paragraph, source text
    digest, and accepted identity occurrence, so a decision cannot apply to a
    different Event, paragraph, or source revision.
    """

    id: EventConstructionReviewId
    event_id: NonEmptyStr
    ingestion_run_id: IngestionRunId
    paragraph_node_id: NonEmptyStr
    representation_id: NonEmptyStr
    text_view_id: NonEmptyStr
    source_text_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    token_artifact_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    source_id: SourceId
    document_id: DocumentId
    evidence_target_id: EvidenceTargetId
    statement_evidence_target_id: EvidenceTargetId
    identity_occurrence_id: IdentityOccurrenceId | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    subject_identity_id: ActorId | OrganizationId | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    subject_identity_kind: IdentityOccurrenceKind | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    quoted_subject_value: NonEmptyStr | None = Field(default=None, exclude_if=lambda v: v is None)
    literal_subject_value: NonEmptyStr | None = Field(default=None, exclude_if=lambda v: v is None)
    quoted_reporter: ReviewedEventParticipant | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    additional_subjects: tuple[ReviewedEventParticipant, ...] = ()
    recipient: ReviewedRecipient | None = Field(default=None, exclude_if=lambda v: v is None)
    predicate_phrase: NonEmptyStr | None = Field(default=None, exclude_if=lambda v: v is None)
    reviewed_subject_reference_id: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    reviewed_object_title_id: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    reviewed_source_statement_only: bool = Field(default=False, exclude_if=lambda value: not value)
    reviewed_native_literal_id: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    reviewed_native_literal_participants: tuple[ReviewedSourceIdentity, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    reviewed_reporting_origin: ReviewedSourceIdentity | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    source_subject_option_id: Annotated[str, Field(pattern=r"^sro_[a-f0-9]{24}$")] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    predicate: NonEmptyStr
    assertion_type: AssertionType
    source_authority: SourceAuthority
    attribution_basis: AttributionBasis
    reviewer: NonEmptyStr
    review_status: ReviewStatus = ReviewStatus.APPROVED
    decision_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    provenance_activity_id: ProvenanceActivityId
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @property
    def subjects(self) -> tuple[ReviewedEventParticipant, ...]:
        if self.subject_identity_id is None or self.identity_occurrence_id is None:
            return ()
        return (
            ReviewedEventParticipant(
                identity_id=self.subject_identity_id,
                occurrence_id=self.identity_occurrence_id,
                evidence_target_id=self.evidence_target_id,
            ),
            *self.additional_subjects,
        )

    @property
    def participants(self) -> tuple[ReviewedEventParticipant, ...]:
        return (*self.subjects, self.recipient) if self.recipient else self.subjects

    @property
    def participant_actor_ids(self) -> tuple[str, ...]:
        return tuple(p.identity_id for p in self.participants if p.identity_id.startswith("act_"))

    @property
    def participant_organization_ids(self) -> tuple[str, ...]:
        return tuple(p.identity_id for p in self.participants if p.identity_id.startswith("org_"))

    @property
    def direct_single_statement(self) -> bool:
        return (
            self.reviewed_native_literal_id is None
            and self.source_subject_option_id is None
            and self.subject_identity_id is not None
            and self.quoted_subject_value is None
            and not self.additional_subjects
            and self.recipient is None
            and self.attribution_basis is AttributionBasis.DIRECT_DOCUMENT
            and self.assertion_type is AssertionType.REPORTED_OBSERVATION
        )

    @model_validator(mode="after")
    def validate_review(self) -> Self:
        identity = (
            self.subject_identity_id,
            self.identity_occurrence_id,
            self.subject_identity_kind,
        )
        if self.review_status is not ReviewStatus.APPROVED:
            raise ValueError("An event construction review must record an approved decision.")
        if self.reviewed_native_literal_participants and self.reviewed_native_literal_id is None:
            raise ValueError(
                "Native object participants require their reviewed complete source statement."
            )
        if self.reviewed_source_statement_only and (
            not self.direct_single_statement or self.token_artifact_sha256 is None
        ):
            raise ValueError("A source-statement-only review requires one exact direct statement.")
        title_or_reference = self.reviewed_subject_reference_id or self.reviewed_object_title_id
        reporting = self.reviewed_reporting_origin
        if reporting is not None and (
            self.reviewed_native_literal_id is None
            or self.literal_subject_value is None
            or reporting.identity_kind is not IdentityOccurrenceKind.ORGANIZATION
            or not reporting.record_id.startswith("org_")
            or self.source_authority is not SourceAuthority.SECONDARY
            or self.attribution_basis is not AttributionBasis.REPORTED_BY_SOURCE
            or self.assertion_type is not AssertionType.SOURCE_CLAIM
        ):
            raise ValueError(
                "Reviewed reporting origin requires one attributed literal source claim."
            )
        if self.reviewed_native_literal_id is not None and (
            title_or_reference is not None
            or self.source_subject_option_id is not None
            or self.token_artifact_sha256 is None
            or (self.subject_identity_id is None and self.literal_subject_value is None)
            or self.quoted_subject_value is not None
            or self.additional_subjects
            or self.recipient is not None
            or self.predicate_phrase is not None
            or (
                reporting is None
                and (
                    self.attribution_basis is not AttributionBasis.DIRECT_DOCUMENT
                    or self.assertion_type is not AssertionType.REPORTED_OBSERVATION
                )
            )
        ):
            raise ValueError("A reviewed native literal requires one exact source statement.")
        if self.source_subject_option_id is not None and (
            title_or_reference is not None
            or self.token_artifact_sha256 is None
            or self.subject_identity_kind is not IdentityOccurrenceKind.ACTOR
            or self.quoted_subject_value is not None
            or self.additional_subjects
            or self.recipient is not None
            or self.predicate_phrase is not None
            or self.attribution_basis is not AttributionBasis.DIRECT_DOCUMENT
            or self.assertion_type is not AssertionType.REPORTED_OBSERVATION
        ):
            raise ValueError("A source subject option requires one bound Actor in a direct report.")
        if title_or_reference:
            exact_direct_report = (
                self.token_artifact_sha256 is not None
                and self.quoted_subject_value is None
                and not self.additional_subjects
                and self.recipient is None
                and self.assertion_type is AssertionType.REPORTED_OBSERVATION
                and self.attribution_basis is AttributionBasis.DIRECT_DOCUMENT
            )
            if self.reviewed_subject_reference_id is not None and not exact_direct_report:
                raise ValueError(
                    "A reviewed subject reference requires one analysis-bound subject."
                )
            if self.reviewed_object_title_id is not None and (
                not exact_direct_report or self.predicate_phrase is not None
            ):
                raise ValueError(
                    "A reviewed object title requires a single, analysis-bound signing report."
                )
        if self.literal_subject_value is not None:
            if (
                any(item is not None for item in identity)
                or self.quoted_subject_value is not None
                or self.quoted_reporter is not None
                or self.reviewed_native_literal_id is None
                or self.reviewed_native_literal_participants
                or self.reviewed_source_statement_only
                or self.source_subject_option_id is not None
                or self.additional_subjects
                or self.recipient is not None
            ):
                raise ValueError(
                    "A literal subject requires one complete nonentity source statement."
                )
            return self
        if self.quoted_subject_value is not None:
            if (
                any(item is not None for item in identity)
                or self.additional_subjects
                or self.recipient
                or self.predicate_phrase
                or self.quoted_reporter is None
                or self.assertion_type is not AssertionType.REPORTED_OBSERVATION
                or self.attribution_basis is not AttributionBasis.QUOTED_STATEMENT
            ):
                raise ValueError(
                    "A quoted value requires its own evidence and an accepted reporter."
                )
            return self
        if (
            self.quoted_reporter is not None
            or self.subject_identity_kind is None
            or (self.subject_identity_id is None or self.identity_occurrence_id is None)
        ):
            raise ValueError("An identity subject requires its kind and accepted occurrence.")
        if self.recipient and (
            self.additional_subjects
            or self.predicate_phrase
            or self.assertion_type is not AssertionType.REPORTED_OBSERVATION
        ):
            raise ValueError("A recipient requires a single subject and a separate object.")
        if self.predicate_phrase is not None and (
            self.predicate != complete_action_predicate(self.predicate_phrase)
            or self.assertion_type is not AssertionType.REPORTED_OBSERVATION
        ):
            raise ValueError("A complete action requires its matching reported predicate.")
        if self.additional_subjects or self.recipient:
            subjects = self.participants
            if any(
                len(set(values)) != len(subjects)
                for values in (
                    [s.identity_id for s in subjects],
                    [s.occurrence_id for s in subjects],
                    [s.evidence_target_id for s in subjects],
                )
            ):
                raise ValueError(
                    "Event participants require distinct identities, occurrences and evidence."
                )
        if self.subject_identity_kind is IdentityOccurrenceKind.ACTOR and not (
            self.subject_identity_id.startswith("act_")
        ):
            raise ValueError("An actor subject requires an Actor ID.")
        if self.subject_identity_kind is IdentityOccurrenceKind.ORGANIZATION and not (
            self.subject_identity_id.startswith("org_")
        ):
            raise ValueError("An organization subject requires an Organization ID.")
        return self


class EvidenceValidationAttempt(DomainModel):
    id: EvidenceValidationAttemptId
    evidence_target_id: EvidenceTargetId
    target_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    validator_version: NonEmptyStr
    status: EvidenceValidationAttemptStatus
    error_message: str | None = None
    attempted_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def validate_result_shape(self) -> Self:
        if (
            self.status is EvidenceValidationAttemptStatus.SUCCEEDED
            and self.error_message is not None
        ):
            raise ValueError("Successful EvidenceValidationAttempt cannot have an error_message.")
        if self.status is EvidenceValidationAttemptStatus.FAILED and not self.error_message:
            raise ValueError("Failed EvidenceValidationAttempt requires an error_message.")
        return self


class ProcessingTaskFingerprint(DomainModel):
    id: ProcessingTaskFingerprintId
    task_kind: NonEmptyStr
    input_document_id: DocumentId
    input_blob_id: RawBlobId
    input_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    processor_name: NonEmptyStr
    processor_version: NonEmptyStr
    processor_config_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    build_identity: BuildIdentitySnapshot
    build_identity_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    policy_id: NonEmptyStr
    output_contract_version: NonEmptyStr
    fingerprint_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class ProcessingAttempt(DomainModel):
    id: ProcessingAttemptId
    task_fingerprint_id: ProcessingTaskFingerprintId
    started_at: datetime
    invocation_id: NonEmptyStr
    initiator: NonEmptyStr | None = None


class IngestionRun(DomainModel):
    """One durable user-admitted deposited-file ingestion attempt."""

    id: IngestionRunId
    requested_path: NonEmptyStr
    display_filename: NonEmptyStr
    requested_source_url: NonEmptyStr
    normalized_source_url: NonEmptyStr | None = None
    status: IngestionRunStatus
    started_at: datetime
    completed_at: datetime | None = None
    source_id: SourceId | None = None
    document_id: DocumentId | None = None
    representation_id: DocumentRepresentationId | None = None
    provenance_activity_id: ProvenanceActivityId | None = None
    analysis_run_id: AnalysisRunId | None = None
    ingestion_change_set_id: IngestionChangeSetId | None = None
    accepted_graph_base_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None
    document_reconciliation_policy_id: (
        Literal["committed_graph_identity_reconciliation_v1"] | None
    ) = Field(default=None, exclude_if=lambda value: value is None)
    failure_stage: IngestionFailureStage | None = None
    failure_code: IngestionFailureCode | None = None
    safe_failure_message: NonEmptyStr | None = None

    @model_validator(mode="after")
    def validate_lifecycle_shape(self) -> Self:
        canonical_links = (
            self.source_id,
            self.document_id,
            self.representation_id,
            self.provenance_activity_id,
        )
        failure_fields = (
            self.failure_stage,
            self.failure_code,
            self.safe_failure_message,
        )
        if self.status is IngestionRunStatus.RUNNING:
            if self.completed_at is not None or any(canonical_links) or any(failure_fields):
                raise ValueError("A running IngestionRun cannot contain terminal state.")
            return self
        if self.completed_at is None:
            raise ValueError("A terminal IngestionRun requires completed_at.")
        if self.completed_at < self.started_at:
            raise ValueError("IngestionRun cannot complete before it starts.")
        if self.status is IngestionRunStatus.CAPTURED:
            if not self.normalized_source_url or not all(canonical_links):
                raise ValueError("A captured IngestionRun requires canonical capture links.")
            if any(failure_fields):
                raise ValueError("A captured IngestionRun cannot contain failure details.")
            if (self.analysis_run_id is None) != (self.ingestion_change_set_id is None):
                raise ValueError(
                    "A captured IngestionRun requires both CIR-2 links or neither link."
                )
            return self
        if (
            self.failure_stage is None
            or self.failure_code is None
            or self.safe_failure_message is None
        ):
            raise ValueError("An error IngestionRun requires safe typed failure details.")
        if (self.failure_stage is IngestionFailureStage.INTERRUPTION) != (
            self.failure_code is IngestionFailureCode.USER_INTERRUPTED
        ):
            raise ValueError("User interruption requires its matching failure stage and code.")
        return self


class BuildIdentitySnapshot(DomainModel):
    package_version: NonEmptyStr
    source_revision: NonEmptyStr
    artifact_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    representation_policy_version: NonEmptyStr


class ProcessingArtifactRef(DomainModel):
    kind: ProcessingArtifactKind
    artifact_id: NonEmptyStr
    role: NonEmptyStr
    digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None


class ProcessingBlocker(DomainModel):
    code: NonEmptyStr
    stage: ProcessingStage
    safe_message: NonEmptyStr


class ProcessingFailure(DomainModel):
    code: NonEmptyStr
    failure_type: NonEmptyStr
    stage: ProcessingStage
    safe_message: NonEmptyStr
    retryable: bool
    diagnostic_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None


class ProcessingAttemptOutcome(DomainModel):
    id: ProcessingAttemptOutcomeId
    attempt_id: ProcessingAttemptId
    status: ProcessingAttemptStatus
    finished_at: datetime
    output_artifacts: tuple[ProcessingArtifactRef, ...] = Field(default_factory=tuple)
    output_disposition: OutputDisposition | None = None
    blocking_reasons: tuple[ProcessingBlocker, ...] = Field(default_factory=tuple)
    failure: ProcessingFailure | None = None
    cancellation_reason: NonEmptyStr | None = None
    interruption_basis: NonEmptyStr | None = None
    provenance_activity_id: ProvenanceActivityId | None = None
    reused_from_attempt_id: ProcessingAttemptId | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def validate_result_shape(self) -> Self:
        if self.reused_from_attempt_id is not None and (
            self.status is not ProcessingAttemptStatus.SUCCEEDED
            or self.output_disposition is not OutputDisposition.REUSED
            or self.reused_from_attempt_id == self.attempt_id
            or self.provenance_activity_id is not None
        ):
            raise ValueError(
                "A retained-result reuse must name its distinct prior successful attempt."
            )
        if self.status is ProcessingAttemptStatus.SUCCEEDED:
            if not self.output_artifacts or self.output_disposition is None:
                raise ValueError(
                    "Successful ProcessingAttemptOutcome requires outputs and disposition."
                )
            if (
                self.blocking_reasons
                or self.failure is not None
                or self.cancellation_reason is not None
                or self.interruption_basis is not None
            ):
                raise ValueError(
                    "Successful ProcessingAttemptOutcome cannot include terminal errors."
                )
        elif self.status is ProcessingAttemptStatus.BLOCKED:
            if not self.blocking_reasons:
                raise ValueError("Blocked ProcessingAttemptOutcome requires blockers.")
            if (
                self.output_disposition is not None
                or self.failure is not None
                or self.cancellation_reason is not None
                or self.interruption_basis is not None
            ):
                raise ValueError(
                    "Blocked ProcessingAttemptOutcome cannot include another terminal state."
                )
        elif self.status is ProcessingAttemptStatus.FAILED:
            if self.failure is None:
                raise ValueError("Failed ProcessingAttemptOutcome requires failure details.")
            if (
                self.output_disposition is not None
                or self.blocking_reasons
                or self.cancellation_reason is not None
                or self.interruption_basis is not None
            ):
                raise ValueError(
                    "Failed ProcessingAttemptOutcome cannot include another terminal state."
                )
        elif self.status is ProcessingAttemptStatus.CANCELLED:
            if self.cancellation_reason is None:
                raise ValueError("Cancelled ProcessingAttemptOutcome requires cancellation reason.")
            if (
                self.output_artifacts
                or self.output_disposition is not None
                or self.blocking_reasons
                or self.failure is not None
                or self.interruption_basis is not None
            ):
                raise ValueError(
                    "Cancelled ProcessingAttemptOutcome cannot include another terminal state."
                )
        elif self.status is ProcessingAttemptStatus.INTERRUPTED:
            if self.interruption_basis is None:
                raise ValueError(
                    "Interrupted ProcessingAttemptOutcome requires reconciliation basis."
                )
            if (
                self.output_artifacts
                or self.output_disposition is not None
                or self.blocking_reasons
                or self.failure is not None
                or self.cancellation_reason is not None
            ):
                raise ValueError(
                    "Interrupted ProcessingAttemptOutcome cannot include another terminal state."
                )
        return self


class AssertionEvidenceLink(DomainModel):
    id: AssertionEvidenceLinkId
    assertion_id: AssertionId
    evidence_target_id: EvidenceTargetId
    validation_attempt_id: EvidenceValidationAttemptId
    role: AssertionEvidenceRole
    polarity: EvidencePolarity
    necessity: EvidenceNecessity
    provenance_id: ProvenanceActivityId
    created_at: datetime = Field(default_factory=utc_now)


class EvidenceReanchoringRelation(DomainModel):
    id: EvidenceReanchoringRelationId
    earlier_evidence_target_id: EvidenceTargetId
    later_evidence_target_id: EvidenceTargetId
    provenance_id: ProvenanceActivityId
    basis: NonEmptyStr
    recorded_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def validate_evidence_targets(self) -> Self:
        if self.earlier_evidence_target_id == self.later_evidence_target_id:
            raise ValueError(
                "Evidence reanchoring relation cannot reference one EvidenceTarget twice."
            )
        return self


def canonical_evidence_target_digest(evidence_target: EvidenceTarget) -> str:
    """Return the SHA-256 digest of immutable, replayable evidence selectors."""

    payload = evidence_target.model_dump(mode="json")
    for field_name in ("created_at",):
        payload.pop(field_name)
    canonical_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


class AssertionRelationSource(DomainModel):
    """Exact absolute subspan of an Assertion's existing EvidenceTarget."""

    evidence_target_id: EvidenceTargetId
    start_char: Annotated[int, Field(ge=0)]
    end_char: Annotated[int, Field(gt=0)]
    exact_text: Annotated[str, Field(min_length=1)]

    @model_validator(mode="after")
    def validate_span(self) -> Self:
        if self.end_char - self.start_char != len(self.exact_text):
            raise ValueError("Assertion source relation range does not match its text.")
        return self

    def matches(self, target: EvidenceTarget) -> bool:
        return (
            self.evidence_target_id == target.id
            and target.start_char <= self.start_char < self.end_char <= target.end_char
            and target.exact_text[
                self.start_char - target.start_char : self.end_char - target.start_char
            ]
            == self.exact_text
        )


class AssertionObjectParticipant(AssertionRelationSource):
    """An independently resolved source role within a literal complement.

    A recipient is not the literal object or an independently asserted claim.
    """

    entity_id: ActorId | OrganizationId
    role: Literal["object", "recipient"] = Field(
        default="object", exclude_if=lambda value: value == "object"
    )


class Assertion(DomainModel):
    id: AssertionId
    assertion_type: AssertionType
    epistemic_scope: EpistemicScope
    subject_entity_id: EntityId | ActorId | OrganizationId | EventId | PlaceId | None = None
    subject_value: JsonValue = None
    subject_source: AssertionRelationSource | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    predicate: CanonicalPredicate | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    relation_label: NonEmptyStr | None = Field(default=None, exclude_if=lambda value: value is None)
    source_relation: AssertionRelationSource | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    object_entity_id: EntityId | ActorId | OrganizationId | EventId | PlaceId | None = None
    object_value: JsonValue = None
    literal_object_source: AssertionRelationSource | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    object_participants: tuple[AssertionObjectParticipant, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    status: AssertionStatus
    source_authority: SourceAuthority
    attribution_basis: AttributionBasis
    attributed_to_id: ActorId | OrganizationId | None = None
    source_report_confidence: Confidence | None = None
    extraction_confidence: Confidence | None = None
    world_truth_confidence: Confidence | None = None
    causal_confidence: Confidence | None = None
    qualifiers: dict[str, JsonValue] = Field(default_factory=dict)
    current_assessment: str = ""
    source_ids: tuple[SourceId, ...] = Field(default_factory=tuple)
    evidence_target_ids: tuple[EvidenceTargetId, ...] = Field(default_factory=tuple)
    supporting_assertion_ids: tuple[AssertionId, ...] = Field(default_factory=tuple)
    supersedes_assertion_id: AssertionId | None = None
    authority_source_ids: tuple[SourceId, ...] = Field(default_factory=tuple)
    authority_evidence_target_ids: tuple[EvidenceTargetId, ...] = Field(default_factory=tuple)
    provenance_activity_ids: tuple[ProvenanceActivityId, ...] = Field(default_factory=tuple)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @property
    def source_locator_items(self) -> tuple[tuple[str, AssertionRelationSource], ...]:
        """Keep each exact locator's source role available to shared validation."""
        locators: tuple[tuple[str, AssertionRelationSource | None], ...] = (
            ("subject", self.subject_source),
            ("relation", self.source_relation),
            ("literal object", self.literal_object_source),
            *(("object participant", span) for span in self.object_participants),
        )
        return tuple((role, span) for role, span in locators if span is not None)

    @property
    def source_locators(self) -> tuple[AssertionRelationSource, ...]:
        return tuple(span for _, span in self.source_locator_items)

    @property
    def relation_text(self) -> str:
        """Exact source expression, retained label, then historical classification."""
        if self.source_relation is not None:
            return self.source_relation.exact_text
        if self.relation_label is not None:
            return self.relation_label
        if self.predicate is None:
            raise ValueError("Assertion has no relation.")
        return self.predicate

    @property
    def qualified_event_id(self) -> str | None:
        """Existing Event qualifier, when certified by this source-qualified relation."""
        if self.source_relation is None:
            return None
        value = self.qualifiers.get("event_id")
        return value if isinstance(value, str) else None

    @model_validator(mode="after")
    def validate_assertion_rules(self) -> Self:
        if self.source_relation is not None and (
            self.relation_label is None
            or self.source_relation.evidence_target_id not in self.evidence_target_ids
            or (
                "event_id" in self.qualifiers
                and (
                    self.qualified_event_id is None
                    or not re.fullmatch(r"evt_[A-Za-z0-9][A-Za-z0-9_-]*", self.qualified_event_id)
                    or self.subject_entity_id is None
                    or not self.subject_entity_id.startswith(("act_", "org_"))
                )
            )
        ):
            raise ValueError(
                "Qualified source relation requires its exact evidence and typed optional Event."
            )
        if self.subject_source is not None and (
            self.subject_source.evidence_target_id not in self.evidence_target_ids
            or (
                self.subject_entity_id is None
                and self.subject_value != self.subject_source.exact_text
            )
        ):
            raise ValueError("Assertion requires its exact source subject.")
        if self.relation_label is None and self.predicate is None:
            raise ValueError("Assertion requires a source relation label or canonical predicate.")
        if self.relation_label is not None and (
            (self.relation_label == "role assignment") != ("role_title" in self.qualifiers)
        ):
            raise ValueError("A role assignment must retain its typed role title.")
        literal = self.literal_object_source
        if literal is not None and (
            self.object_entity_id is not None
            or self.object_value != literal.exact_text
            or literal.evidence_target_id not in self.evidence_target_ids
        ):
            raise ValueError("Literal object locator requires its exact literal source object.")
        if self.object_participants:
            recipients = tuple(p for p in self.object_participants if p.role == "recipient")
            if recipients and (
                len(recipients) != 1
                or self.subject_entity_id is None
                or not self.subject_entity_id.startswith(("act_", "org_"))
                or "recipient_id" in self.qualifiers
                or "subject_ids" in self.qualifiers
            ):
                raise ValueError("A source recipient requires one explicit named subject and role.")
            if (
                literal is None
                or self.source_relation is None
                or literal.evidence_target_id != self.source_relation.evidence_target_id
            ):
                raise ValueError("Object participants require their exact literal source object.")
            previous_end = literal.start_char
            for participant in self.object_participants:
                if (
                    participant.evidence_target_id != literal.evidence_target_id
                    or not previous_end
                    <= participant.start_char
                    < participant.end_char
                    <= literal.end_char
                    or participant.exact_text
                    != literal.exact_text[
                        participant.start_char - literal.start_char : participant.end_char
                        - literal.start_char
                    ]
                ):
                    raise ValueError(
                        "Object participant differs from its exact literal source span."
                    )
                previous_end = participant.end_char
        has_subject_entity = self.subject_entity_id is not None
        has_subject_value = self.subject_value is not None
        if has_subject_entity == has_subject_value:
            raise ValueError("Assertion must have exactly one subject entity or subject value.")

        has_object_entity = self.object_entity_id is not None
        has_object_value = self.object_value is not None
        if "role_title" in self.qualifiers:
            title = self.qualifiers["role_title"]
            if (
                not isinstance(title, str)
                or not title.strip()
                or not self.subject_entity_id
                or not str(self.subject_entity_id).startswith("act_")
                or (
                    self.object_entity_id is not None
                    and not str(self.object_entity_id).startswith("org_")
                )
                or (self.object_entity_id is None and self.object_value != title)
                or self.assertion_type is not AssertionType.SOURCE_CLAIM
                or self.epistemic_scope is not EpistemicScope.SOURCE_REPORT
                or not self.source_ids
                or not self.evidence_target_ids
            ):
                raise ValueError(
                    "A role assignment requires a person, literal title and exact source."
                )
        if any(key.startswith("recipient_") for key in self.qualifiers):
            q = self.qualifiers
            start = q.get("recipient_start")
            if (
                not self.subject_entity_id
                or not self.object_value
                or self.subject_entity_id == q.get("recipient_id")
                or "subject_ids" in q
                or "predicate_review_id" in q
                or not isinstance(q.get("recipient_text"), str)
                or not str(q["recipient_text"]).strip()
                or type(start) is not int
                or start < 0
                or any(
                    not isinstance(q.get(key), str) or not re.fullmatch(pattern, str(q[key]))
                    for key, pattern in (
                        ("recipient_id", r"(act|org)_[A-Za-z0-9][A-Za-z0-9_-]*"),
                        ("recipient_review_id", r"ecr_[A-Za-z0-9][A-Za-z0-9_-]*"),
                        ("event_id", r"evt_[A-Za-z0-9][A-Za-z0-9_-]*"),
                    )
                )
                or self.assertion_type is not AssertionType.REPORTED_OBSERVATION
                or self.epistemic_scope is not EpistemicScope.SOURCE_REPORT
                or len(self.source_ids) != 1
                or len(self.evidence_target_ids) != 1
                or q.get("polarity") != "affirmed"
                or q.get("modality") != "actual"
            ):
                raise ValueError(
                    "A recipient needs a distinct identity, exact name, object, Event and review."
                )
        if "predicate_review_id" in self.qualifiers:
            review_id = self.qualifiers["predicate_review_id"]
            phrase = self.qualifiers.get("predicate_phrase")
            if (
                has_object_entity
                or has_object_value
                or not isinstance(review_id, str)
                or not re.fullmatch(r"ecr_[A-Za-z0-9][A-Za-z0-9_-]*", review_id)
                or not isinstance(phrase, str)
                or self.predicate != complete_action_predicate(phrase)
                or self.assertion_type is not AssertionType.REPORTED_OBSERVATION
                or self.epistemic_scope is not EpistemicScope.SOURCE_REPORT
                or len(self.source_ids) != 1
                or len(self.evidence_target_ids) != 1
                or self.qualifiers.get("polarity") != "affirmed"
                or self.qualifiers.get("modality") != "actual"
            ):
                raise ValueError(
                    "A complete action requires its predicate, review and evidence, no object."
                )
        elif has_object_entity == has_object_value:
            raise ValueError("Assertion must have exactly one object entity or object value.")

        if is_accepted_status(self.status) and not self.provenance_activity_ids:
            raise ValueError("Accepted Assertion must reference a ProvenanceActivity.")

        if (
            self.assertion_type is AssertionType.ANALYTIC_INFERENCE
            and self.epistemic_scope is not EpistemicScope.ANALYTIC_INFERENCE
        ):
            raise ValueError("Analytic inference must use epistemic_scope analytic_inference.")

        if (
            self.epistemic_scope is EpistemicScope.ANALYTIC_INFERENCE
            and self.assertion_type is not AssertionType.ANALYTIC_INFERENCE
        ):
            raise ValueError("epistemic_scope analytic_inference must use analytic_inference.")

        if self.source_ids and self.source_authority is SourceAuthority.NOT_APPLICABLE:
            raise ValueError("Source-backed Assertion must declare source_authority.")

        if not self.source_ids and self.source_authority is not SourceAuthority.NOT_APPLICABLE:
            raise ValueError(
                "Non-source-backed Assertion must use source_authority not_applicable."
            )

        if self.assertion_type is AssertionType.ANALYTIC_INFERENCE:
            if not self.supporting_assertion_ids:
                raise ValueError("Analytic Inference must reference supporting Assertions.")
            if len(set(self.supporting_assertion_ids)) != len(self.supporting_assertion_ids):
                raise ValueError("Analytic Inference supporting Assertion IDs must be unique.")
            if self.id in self.supporting_assertion_ids:
                raise ValueError("Analytic Inference cannot support itself.")
            if self.source_ids or self.evidence_target_ids:
                raise ValueError("Analytic Inference cannot directly reference source evidence.")
            if self.authority_source_ids or self.authority_evidence_target_ids:
                raise ValueError("Analytic Inference cannot declare authority evidence.")
            if self.source_authority is not SourceAuthority.NOT_APPLICABLE:
                raise ValueError("Analytic Inference must use source_authority not_applicable.")
            if self.attribution_basis is not AttributionBasis.NOT_APPLICABLE:
                raise ValueError("Analytic Inference must use attribution_basis not_applicable.")
        else:
            if not self.source_ids or not self.evidence_target_ids:
                raise ValueError(
                    "Direct Assertion must reference Source and EvidenceTarget records."
                )
            if self.supporting_assertion_ids:
                raise ValueError("Direct Assertion cannot reference supporting Assertions.")

        if (
            self.epistemic_scope is EpistemicScope.ATTRIBUTED_STATEMENT
            and self.attributed_to_id is None
        ):
            raise ValueError("Attributed statement Assertion must include attributed_to_id.")

        if self.source_authority is SourceAuthority.PRIMARY and (
            not self.authority_source_ids or not self.authority_evidence_target_ids
        ):
            raise ValueError("Primary source_authority must reference authority evidence.")

        if not set(self.authority_source_ids).issubset(self.source_ids):
            raise ValueError("authority_source_ids must be a subset of source_ids.")

        if not set(self.authority_evidence_target_ids).issubset(self.evidence_target_ids):
            raise ValueError(
                "authority_evidence_target_ids must be a subset of evidence_target_ids."
            )

        if (
            self.epistemic_scope is EpistemicScope.ANALYTIC_INFERENCE
            and not self.source_ids
            and self.attribution_basis is not AttributionBasis.NOT_APPLICABLE
        ):
            raise ValueError(
                "Non-source-backed analytic inference must use attribution_basis not_applicable."
            )

        if self.qualifiers.get("causal") is True and self.causal_confidence is None:
            raise ValueError("Causal analytic inference must include causal_confidence.")

        if self.qualifiers.get("causal") is True and (
            self.assertion_type is not AssertionType.ANALYTIC_INFERENCE
        ):
            raise ValueError("Causal inference must use assertion_type analytic_inference.")

        return self


class ProposedAssertion(DomainModel):
    """A source-backed proposed Assertion, independent of optional canonical classification."""

    id: AssertionId
    assertion_type: AssertionType
    epistemic_scope: EpistemicScope
    subject_entity_id: EntityId | ActorId | OrganizationId | EventId | PlaceId | None = None
    subject_value: JsonValue = None
    relation_label: NonEmptyStr
    object_entity_id: EntityId | ActorId | OrganizationId | EventId | PlaceId | None = None
    object_value: JsonValue = None
    source_authority: SourceAuthority
    attribution_basis: AttributionBasis
    attributed_to_id: ActorId | OrganizationId | None = None
    source_report_confidence: Confidence | None = None
    extraction_confidence: Confidence | None = None
    world_truth_confidence: Confidence | None = None
    causal_confidence: Confidence | None = None
    qualifiers: dict[str, JsonValue] = Field(default_factory=dict)
    current_assessment: str = ""
    source_ids: tuple[SourceId, ...] = Field(default_factory=tuple)
    evidence_target_ids: tuple[EvidenceTargetId, ...] = Field(default_factory=tuple)
    supporting_assertion_ids: tuple[AssertionId, ...] = Field(default_factory=tuple)
    supersedes_assertion_id: AssertionId | None = None
    authority_source_ids: tuple[SourceId, ...] = Field(default_factory=tuple)
    authority_evidence_target_ids: tuple[EvidenceTargetId, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def validate_proposed_assertion_rules(self) -> Self:
        """Apply Assertion's intrinsic rules without inventing accepted-state metadata."""

        Assertion(
            id=self.id,
            assertion_type=self.assertion_type,
            epistemic_scope=self.epistemic_scope,
            subject_entity_id=self.subject_entity_id,
            subject_value=self.subject_value,
            relation_label=self.relation_label,
            predicate=self.relation_label if "predicate_review_id" in self.qualifiers else None,
            object_entity_id=self.object_entity_id,
            object_value=self.object_value,
            status=AssertionStatus.PROPOSED,
            source_authority=self.source_authority,
            attribution_basis=self.attribution_basis,
            attributed_to_id=self.attributed_to_id,
            source_report_confidence=self.source_report_confidence,
            extraction_confidence=self.extraction_confidence,
            world_truth_confidence=self.world_truth_confidence,
            causal_confidence=self.causal_confidence,
            qualifiers=self.qualifiers,
            current_assessment=self.current_assessment,
            source_ids=self.source_ids,
            evidence_target_ids=self.evidence_target_ids,
            supporting_assertion_ids=self.supporting_assertion_ids,
            supersedes_assertion_id=self.supersedes_assertion_id,
            authority_source_ids=self.authority_source_ids,
            authority_evidence_target_ids=self.authority_evidence_target_ids,
        )
        return self


class Relationship(DomainModel):
    id: RelationshipId
    subject_id: EntityId | ActorId | OrganizationId | EventId | PlaceId
    predicate: NonEmptyStr
    object_id: EntityId | ActorId | OrganizationId | EventId | PlaceId
    assertion_ids: tuple[AssertionId, ...] = Field(default_factory=tuple)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def validate_assertion_basis(self) -> Self:
        if not self.assertion_ids:
            raise ValueError("Relationship must reference one or more Assertions.")
        if len(set(self.assertion_ids)) != len(self.assertion_ids):
            raise ValueError("Relationship Assertion IDs must be unique.")
        return self


class Outcome(DomainModel):
    id: OutcomeId
    description: NonEmptyStr
    actor_ids: tuple[ActorId, ...] = Field(default_factory=tuple)
    organization_ids: tuple[OrganizationId, ...] = Field(default_factory=tuple)
    event_ids: tuple[EventId, ...] = Field(default_factory=tuple)
    assertion_ids: tuple[AssertionId, ...] = Field(default_factory=tuple)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def validate_assertion_basis(self) -> Self:
        if not self.assertion_ids:
            raise ValueError("Outcome must reference one or more Assertions.")
        if len(set(self.assertion_ids)) != len(self.assertion_ids):
            raise ValueError("Outcome Assertion IDs must be unique.")
        return self


class ArgumentEdge(DomainModel):
    id: ArgumentEdgeId
    from_assertion_id: AssertionId
    to_assertion_id: AssertionId
    relation: ArgumentEdgeRelation
    rationale: NonEmptyStr
    evidence_target_ids: tuple[EvidenceTargetId, ...] = Field(default_factory=tuple)
    confidence: Confidence
    created_at: datetime = Field(default_factory=utc_now)


class ProvenanceActivity(DomainModel):
    id: ProvenanceActivityId
    activity_type: NonEmptyStr
    agent: NonEmptyStr
    input_ids: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    output_ids: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    occurred_at: datetime = Field(default_factory=utc_now)


class ExtractionTask(DomainModel):
    """The immutable, fully pinned semantic task presented to one model run."""

    id: ExtractionTaskId
    task_type: NonEmptyStr
    context_manifest_id: NonEmptyStr
    context_manifest_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    context_manifest_payload: dict[str, JsonValue]
    input_candidate_ids: tuple[NonEmptyStr, ...] = Field(default_factory=tuple)
    prompt_id: NonEmptyStr
    schema_id: NonEmptyStr
    model_profile_id: NonEmptyStr
    execution_spec_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    task_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    created_at: datetime | None = None


class ModelInputAdmissionStatus(StrEnum):
    READY = "ready"
    CONTEXT_BUDGET_BLOCKED = "context_budget_blocked"


class ModelInputAdmission(DomainModel):
    """Application-owned admission decision for one complete model request."""

    id: ModelInputAdmissionId
    extraction_task_id: ExtractionTaskId
    model_profile_id: NonEmptyStr
    model_identity_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    runtime_identity: NonEmptyStr
    model_instance_id: NonEmptyStr
    tokenizer_id: NonEmptyStr
    prompt_template_identity: NonEmptyStr
    logical_input_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    formatted_input_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    configured_context_limit: Annotated[int, Field(gt=0)]
    loaded_context_limit: Annotated[int, Field(gt=0)]
    effective_context_limit: Annotated[int, Field(gt=0)]
    formatted_input_token_count: Annotated[int, Field(ge=0)]
    reserved_output_tokens: Annotated[int, Field(ge=0)]
    safety_margin_tokens: Annotated[int, Field(ge=0)]
    required_capacity: Annotated[int, Field(ge=0)]
    status: ModelInputAdmissionStatus
    blocked_reason: NonEmptyStr | None = None

    @model_validator(mode="after")
    def validate_capacity(self) -> Self:
        expected_effective = min(self.configured_context_limit, self.loaded_context_limit)
        if self.effective_context_limit != expected_effective:
            raise ValueError("ModelInputAdmission effective limit is inconsistent.")
        expected_required = (
            self.formatted_input_token_count
            + self.reserved_output_tokens
            + self.safety_margin_tokens
        )
        if self.required_capacity != expected_required:
            raise ValueError("ModelInputAdmission required capacity is inconsistent.")
        fits = self.required_capacity <= self.effective_context_limit
        if self.status is ModelInputAdmissionStatus.READY:
            if not fits or self.blocked_reason is not None:
                raise ValueError("Ready ModelInputAdmission must fit without a blocked reason.")
        elif fits or self.blocked_reason != "complete_request_exceeds_context_budget":
            raise ValueError(
                "Blocked ModelInputAdmission must exceed capacity with the canonical reason."
            )
        return self


class ContextManifestArtifact(DomainModel):
    """The immutable authoritative record of one finalized context manifest."""

    id: ContextManifestId
    analysis_unit_id: NonEmptyStr
    representation_id: DocumentRepresentationId
    manifest_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    payload: dict[str, JsonValue]
    created_at: datetime | None = None


class AnalysisUnitArtifact(DomainModel):
    """The immutable authoritative record of one planned analysis unit."""

    id: AnalysisUnitId
    representation_id: DocumentRepresentationId
    unit_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    payload: dict[str, JsonValue]
    created_at: datetime | None = None


class AnalysisPlanArtifact(DomainModel):
    """The immutable frozen scope of one document analysis run."""

    id: AnalysisPlanId
    representation_id: DocumentRepresentationId
    plan_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    payload: dict[str, JsonValue]
    created_at: datetime | None = None


class AnalysisRunState(StrEnum):
    RUNNING = "running"
    COMPLETE = "complete"
    COMPLETE_WITH_GAPS = "complete_with_gaps"
    INCOMPLETE = "incomplete"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AnalysisRun(DomainModel):
    id: AnalysisRunId
    document_id: DocumentId
    representation_id: DocumentRepresentationId
    frozen_analysis_plan_id: AnalysisPlanId
    coverage_policy_id: NonEmptyStr
    state: AnalysisRunState
    started_at: datetime
    completed_at: datetime | None = None

    @model_validator(mode="after")
    def validate_completion(self) -> Self:
        if self.state is AnalysisRunState.RUNNING and self.completed_at is not None:
            raise ValueError("A running AnalysisRun cannot have completed_at.")
        if self.state is not AnalysisRunState.RUNNING and self.completed_at is None:
            raise ValueError("A terminal AnalysisRun requires completed_at.")
        if self.completed_at is not None and self.completed_at < self.started_at:
            raise ValueError("AnalysisRun cannot complete before it starts.")
        return self


class IngestionChangeSet(DomainModel):
    """The immutable pending proposal set selected for one user ingestion."""

    id: IngestionChangeSetId
    ingestion_run_id: IngestionRunId
    analysis_run_id: AnalysisRunId
    representation_id: DocumentRepresentationId
    coverage_report_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    proposed_change_ids: tuple[ProposedChangeId, ...] = Field(default_factory=tuple)
    analysis_origin: IngestionChangeSetOrigin
    closed_at: datetime
    change_set_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]

    @model_validator(mode="after")
    def validate_shape(self) -> Self:
        if tuple(sorted(set(self.proposed_change_ids))) != self.proposed_change_ids:
            raise ValueError("IngestionChangeSet ProposedChange IDs must be ordered and distinct.")
        return self


class PlannedAnalysisItem(DomainModel):
    id: PlannedAnalysisItemId
    analysis_run_id: AnalysisRunId
    analysis_unit_id: AnalysisUnitId
    task_type: NonEmptyStr
    required: bool
    dependencies: tuple[PlannedAnalysisItemId, ...] = Field(default_factory=tuple)
    expected_manifest_id: ContextManifestId | None = None
    input_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class AnalysisItemAttempt(DomainModel):
    id: AnalysisItemAttemptId
    planned_item_id: PlannedAnalysisItemId
    execution_role: NonEmptyStr
    processing_attempt_id: ProcessingAttemptId | None = None
    model_run_id: ModelRunId | None = None

    @model_validator(mode="after")
    def validate_execution_reference(self) -> Self:
        if (self.processing_attempt_id is None) == (self.model_run_id is None):
            raise ValueError("AnalysisItemAttempt must reference exactly one execution record.")
        return self


def _validate_model_token_probability(probability: dict[str, JsonValue]) -> None:
    token = probability["token"]
    log_probability = probability["log_probability"]
    token_bytes = probability["token_bytes"]
    alternatives = probability["alternatives"]
    if not isinstance(token, str) or not token:
        raise ValueError("ModelRun output token probability token is invalid.")
    if (
        not isinstance(log_probability, (int, float))
        or isinstance(log_probability, bool)
        or not math.isfinite(log_probability)
        or log_probability > 0
    ):
        raise ValueError("ModelRun output token probability value is invalid.")
    if not isinstance(token_bytes, list) or any(
        not isinstance(value, int) or isinstance(value, bool) or value < 0 or value > 255
        for value in token_bytes
    ):
        raise ValueError("ModelRun output token probability bytes are invalid.")
    typed_token_bytes = tuple(cast(list[int], token_bytes))
    if not isinstance(alternatives, list) or not alternatives:
        raise ValueError("ModelRun output token probability alternatives are invalid.")
    seen: set[tuple[str, tuple[int, ...]]] = set()
    ordering: list[tuple[float, str, tuple[int, ...]]] = []
    chosen_seen = False
    chosen_log_probability: float | None = None
    for raw_alternative in alternatives:
        if not isinstance(raw_alternative, dict) or set(raw_alternative) != {
            "token",
            "log_probability",
            "token_bytes",
        }:
            raise ValueError("ModelRun output token alternative has an invalid shape.")
        alternative_token = raw_alternative["token"]
        alternative_log_probability = raw_alternative["log_probability"]
        alternative_bytes = raw_alternative["token_bytes"]
        if not isinstance(alternative_token, str) or not alternative_token:
            raise ValueError("ModelRun output token alternative token is invalid.")
        if (
            not isinstance(alternative_log_probability, (int, float))
            or isinstance(alternative_log_probability, bool)
            or not math.isfinite(alternative_log_probability)
            or alternative_log_probability > 0
        ):
            raise ValueError("ModelRun output token alternative probability is invalid.")
        if not isinstance(alternative_bytes, list) or any(
            not isinstance(value, int) or isinstance(value, bool) or value < 0 or value > 255
            for value in alternative_bytes
        ):
            raise ValueError("ModelRun output token alternative bytes are invalid.")
        typed_alternative_bytes = tuple(cast(list[int], alternative_bytes))
        identity = (alternative_token, typed_alternative_bytes)
        if identity in seen:
            raise ValueError("ModelRun output token alternatives must be distinct.")
        seen.add(identity)
        probability_value = float(alternative_log_probability)
        ordering.append((-probability_value, alternative_token, typed_alternative_bytes))
        if identity == (token, typed_token_bytes):
            chosen_seen = True
            chosen_log_probability = probability_value
    if ordering != sorted(ordering):
        raise ValueError("ModelRun output token alternatives are not canonically ordered.")
    if not chosen_seen:
        raise ValueError("ModelRun emitted token is absent from its alternatives.")
    if chosen_log_probability != float(log_probability):
        raise ValueError("ModelRun emitted token probability differs from its alternative.")


class ModelRun(DomainModel):
    """An immutable execution attempt, including preflight and response failures."""

    id: ModelRunId
    extraction_task_id: ExtractionTaskId
    task_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    model_identity: dict[str, JsonValue]
    runtime_identity: NonEmptyStr
    tokenizer_id: NonEmptyStr
    prompt_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    schema_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    execution_spec_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    generation_parameters: dict[str, JsonValue]
    input_admission: ModelInputAdmission | None = None
    runtime_invoked: bool = True
    raw_output_artifact_id: NonEmptyStr | None = None
    output_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None
    status: ModelRunStatus
    abstention_reason: NonEmptyStr | None = None
    error_code: str | None = None
    error_message: str | None = None
    started_at: datetime
    completed_at: datetime
    execution_diagnostics: dict[str, JsonValue]
    execution_receipt: dict[str, JsonValue] | None = None
    task_metadata: dict[str, JsonValue] = Field(default_factory=dict)
    outcome_metadata: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_output_state(self) -> Self:
        has_artifact = self.raw_output_artifact_id is not None
        has_digest = self.output_digest is not None
        if has_artifact != has_digest:
            raise ValueError("ModelRun raw output artifact and digest must be recorded together.")
        if self.status in {ModelRunStatus.SUCCEEDED, ModelRunStatus.ABSTAINED} and not has_artifact:
            raise ValueError("Successful or abstained ModelRun requires archived raw output.")
        if self.status is ModelRunStatus.ABSTAINED and self.abstention_reason is None:
            raise ValueError("Abstained ModelRun requires an abstention reason.")
        if self.status is not ModelRunStatus.ABSTAINED and self.abstention_reason is not None:
            raise ValueError("Only an abstained ModelRun may have an abstention reason.")
        if self.status is ModelRunStatus.INPUT_BLOCKED:
            if self.runtime_invoked:
                raise ValueError("Input-blocked ModelRun cannot invoke the runtime.")
            if (
                self.input_admission is None
                or self.input_admission.status
                is not ModelInputAdmissionStatus.CONTEXT_BUDGET_BLOCKED
            ):
                raise ValueError("Input-blocked ModelRun requires a blocked input admission.")
            if has_artifact or self.execution_receipt is not None:
                raise ValueError("Input-blocked ModelRun cannot contain model response evidence.")
        elif not self.runtime_invoked and self.status is not ModelRunStatus.RUNTIME_FAILED:
            raise ValueError("Only blocked or pre-dispatch failed ModelRuns may skip invocation.")
        elif self.input_admission is not None:
            if self.input_admission.status is not ModelInputAdmissionStatus.READY:
                raise ValueError("Invoked ModelRun requires a ready input admission.")
            if self.input_admission.extraction_task_id != self.extraction_task_id:
                raise ValueError("ModelRun input admission belongs to another ExtractionTask.")
        response_statuses = {
            ModelRunStatus.SUCCEEDED,
            ModelRunStatus.ABSTAINED,
            ModelRunStatus.INVALID_OUTPUT,
            ModelRunStatus.OUTPUT_ARCHIVE_FAILED,
            ModelRunStatus.PUBLISH_FAILED,
        }
        if self.status in response_statuses and self.execution_receipt is None:
            raise ValueError("ModelRun with a runtime response requires its execution receipt.")
        expected_diagnostic_keys = {
            "elapsed_milliseconds",
            "deadline_milliseconds",
            "first_response_event_milliseconds",
        }
        diagnostic_keys = set(self.execution_diagnostics)
        if (
            not expected_diagnostic_keys
            <= diagnostic_keys
            <= (expected_diagnostic_keys | {"observed_wall_completed_at"})
        ):
            raise ValueError("ModelRun execution diagnostics have an invalid shape.")
        elapsed_milliseconds = self.execution_diagnostics["elapsed_milliseconds"]
        deadline_milliseconds = self.execution_diagnostics["deadline_milliseconds"]
        first_response_event_milliseconds = self.execution_diagnostics[
            "first_response_event_milliseconds"
        ]
        if (
            not isinstance(elapsed_milliseconds, int)
            or isinstance(elapsed_milliseconds, bool)
            or elapsed_milliseconds < 0
        ):
            raise ValueError("ModelRun execution diagnostics elapsed time is invalid.")
        if (
            not isinstance(deadline_milliseconds, int)
            or isinstance(deadline_milliseconds, bool)
            or deadline_milliseconds <= 0
        ):
            raise ValueError("ModelRun execution diagnostics deadline is invalid.")
        if first_response_event_milliseconds is not None and (
            not isinstance(first_response_event_milliseconds, int)
            or isinstance(first_response_event_milliseconds, bool)
            or first_response_event_milliseconds < 0
            or first_response_event_milliseconds > elapsed_milliseconds
        ):
            raise ValueError("ModelRun execution diagnostics first response event is invalid.")
        if self.execution_receipt is not None:
            expected_keys = {
                "model_identity_digest",
                "generation_parameters_digest",
                "rendered_input_digest",
                "input_token_count",
                "output_token_count",
                "output_token_probabilities",
            }
            if set(self.execution_receipt) != expected_keys:
                raise ValueError("ModelRun execution receipt has an invalid shape.")
            for key in (
                "model_identity_digest",
                "generation_parameters_digest",
                "rendered_input_digest",
            ):
                value = self.execution_receipt[key]
                if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
                    raise ValueError("ModelRun execution receipt has an invalid digest.")
            input_token_count = self.execution_receipt["input_token_count"]
            output_token_count = self.execution_receipt["output_token_count"]
            if (
                not isinstance(input_token_count, int)
                or isinstance(input_token_count, bool)
                or input_token_count < 0
            ):
                raise ValueError("ModelRun execution receipt input token count is invalid.")
            if output_token_count is not None and (
                not isinstance(output_token_count, int)
                or isinstance(output_token_count, bool)
                or output_token_count < 0
            ):
                raise ValueError("ModelRun execution receipt output token count is invalid.")
            probabilities = self.execution_receipt["output_token_probabilities"]
            if not isinstance(probabilities, list):
                raise ValueError(
                    "ModelRun execution receipt output token probabilities must be a list."
                )
            for position, raw_probability in enumerate(probabilities):
                if not isinstance(raw_probability, dict):
                    raise ValueError(
                        "ModelRun execution receipt output token probability is invalid."
                    )
                probability = raw_probability
                if set(probability) != {
                    "position",
                    "token",
                    "log_probability",
                    "token_bytes",
                    "alternatives",
                }:
                    raise ValueError(
                        "ModelRun execution receipt output token probability has an invalid shape."
                    )
                if probability["position"] != position:
                    raise ValueError(
                        "ModelRun execution receipt output token positions must be contiguous."
                    )
                _validate_model_token_probability(probability)
            validated_receipt_statuses = {
                ModelRunStatus.SUCCEEDED,
                ModelRunStatus.ABSTAINED,
                ModelRunStatus.PUBLISH_FAILED,
            }
            if (
                self.input_admission is not None
                and self.status in validated_receipt_statuses
                and self.execution_receipt["rendered_input_digest"]
                != self.input_admission.logical_input_digest
            ):
                raise ValueError("ModelRun execution receipt does not match input admission.")
        if self.completed_at < self.started_at:
            raise ValueError("ModelRun completed_at must not precede started_at.")
        if "observed_wall_completed_at" in self.execution_diagnostics:
            observed = self.execution_diagnostics["observed_wall_completed_at"]
            if not isinstance(observed, str):
                raise ValueError("ModelRun clock-adjustment receipt requires a UTC timestamp.")
            try:
                wall_completed_at = datetime.fromisoformat(observed)
            except ValueError as error:
                raise ValueError(
                    "ModelRun clock-adjustment receipt requires a UTC timestamp."
                ) from error
            if (
                wall_completed_at.utcoffset() != timedelta(0)
                or self.started_at.utcoffset() is None
                or self.completed_at.utcoffset() is None
                or wall_completed_at >= self.started_at
                or self.completed_at
                != self.started_at + timedelta(milliseconds=elapsed_milliseconds)
            ):
                raise ValueError("ModelRun clock-adjustment receipt is inconsistent.")
        return self


class ProposedChange(DomainModel):
    id: ProposedChangeId
    review_status: ReviewStatus = ReviewStatus.PENDING
    proposed_json: dict[str, JsonValue]
    original_proposed_json: dict[str, JsonValue] | None = None
    accepted_json: dict[str, JsonValue] | None = None
    source_id: SourceId | None = None
    document_id: DocumentId | None = None
    model_name: NonEmptyStr | None = None
    prompt_id: NonEmptyStr | None = None
    provenance_activity_id: ProvenanceActivityId | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def validate_review_rules(self) -> Self:
        if self.review_status is ReviewStatus.EDITED and self.original_proposed_json is None:
            raise ValueError("Edited ProposedChange must store original proposed JSON.")
        if self.review_status is ReviewStatus.EDITED and self.accepted_json is None:
            raise ValueError("Edited ProposedChange must store accepted JSON.")
        return self


class Briefing(DomainModel):
    id: BriefingId
    title: NonEmptyStr
    previous_briefing_id: BriefingId | None = None
    entity_ids: tuple[EntityId, ...] = Field(default_factory=tuple)
    actor_ids: tuple[ActorId, ...] = Field(default_factory=tuple)
    organization_ids: tuple[OrganizationId, ...] = Field(default_factory=tuple)
    place_ids: tuple[PlaceId, ...] = Field(default_factory=tuple)
    event_ids: tuple[EventId, ...] = Field(default_factory=tuple)
    document_ids: tuple[DocumentId, ...] = Field(default_factory=tuple)
    assertion_ids: tuple[AssertionId, ...] = Field(default_factory=tuple)
    relationship_ids: tuple[RelationshipId, ...] = Field(default_factory=tuple)
    argument_edge_ids: tuple[ArgumentEdgeId, ...] = Field(default_factory=tuple)
    outcome_ids: tuple[OutcomeId, ...] = Field(default_factory=tuple)
    source_ids: tuple[SourceId, ...] = Field(default_factory=tuple)
    evidence_target_ids: tuple[EvidenceTargetId, ...] = Field(default_factory=tuple)
    analytic_inference_assertion_ids: tuple[AssertionId, ...] = Field(default_factory=tuple)
    provenance_activity_id: ProvenanceActivityId
    markdown_path: NonEmptyStr | None = None
    generated_at: datetime = Field(default_factory=utc_now)


class RetrievalPlane(StrEnum):
    """The authoritative universe a derived retrieval projection searches."""

    DOCUMENT = "document"
    LEDGER = "ledger"
    KNOWLEDGE_GRAPH = "knowledge_graph"


class RetrievalChannel(StrEnum):
    """The derived search mechanism that produced an observation."""

    EXACT = "exact"
    LEXICAL = "lexical"
    SEMANTIC = "semantic"
    STRUCTURED_FILTER = "structured_filter"
    GRAPH_TRAVERSAL = "graph_traversal"


class LedgerRetrievalRecordType(StrEnum):
    ASSERTION = "assertion"
    RELATIONSHIP = "relationship"
    OUTCOME = "outcome"


class LedgerRetrievalUnit(DomainModel):
    retrieval_unit_id: NonEmptyStr
    plane: RetrievalPlane = RetrievalPlane.LEDGER
    source_record_id: NonEmptyStr
    record_type: LedgerRetrievalRecordType
    evidence_assertion_ids: tuple[AssertionId, ...]
    assertion_status: AssertionStatus | None = None
    subject_id: str | None = None
    predicate: str | None = None
    updated_at: datetime
    source_snapshot_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    source_order: int = Field(ge=0)
    unit_policy_id: NonEmptyStr
    unit_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]

    @model_validator(mode="after")
    def validate_unit(self) -> Self:
        if not self.evidence_assertion_ids:
            raise ValueError("Ledger RetrievalUnit requires evidence Assertion IDs.")
        if len(set(self.evidence_assertion_ids)) != len(self.evidence_assertion_ids):
            raise ValueError("Ledger RetrievalUnit evidence Assertion IDs must be unique.")
        return self


class LedgerExactLexicalRepresentation(DomainModel):
    retrieval_representation_id: NonEmptyStr
    retrieval_unit_id: NonEmptyStr
    plane: RetrievalPlane = RetrievalPlane.LEDGER
    source_snapshot_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    projection_policy_id: NonEmptyStr
    projection_builder_version: NonEmptyStr
    exact_text: str
    lexical_text: str
    representation_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class LedgerRetrievalHit(DomainModel):
    retrieval_unit_id: NonEmptyStr
    plane: RetrievalPlane = RetrievalPlane.LEDGER
    source_record_id: NonEmptyStr
    record_type: LedgerRetrievalRecordType
    terminal_evidence_target_ids: tuple[EvidenceTargetId, ...]
    channel_observations: tuple[RetrievalChannelObservation, ...]
    lineage_predecessor_id: AssertionId | None = None
    lineage_successor_id: AssertionId | None = None
    final_rank: int = Field(ge=1)
    selected: bool
    selection_reason: NonEmptyStr

    @model_validator(mode="after")
    def validate_hit(self) -> Self:
        if not self.terminal_evidence_target_ids:
            raise ValueError("Ledger RetrievalHit requires terminal EvidenceTarget IDs.")
        if not self.channel_observations:
            raise ValueError("Ledger RetrievalHit requires channel observations.")
        if len({item.channel for item in self.channel_observations}) != len(
            self.channel_observations
        ):
            raise ValueError("Ledger RetrievalHit channel observations must be unique.")
        return self


class LedgerContextResult(DomainModel):
    representation_id: DocumentRepresentationId
    focus_node_ids: tuple[DocumentNodeId, ...]
    analysis_unit_id: NonEmptyStr | None = None
    context_manifest_id: NonEmptyStr | None = None
    status: NonEmptyStr
    blocked_reason: str | None = None


class LedgerRetrievalQueryRecord(DomainModel):
    retrieval_query_id: NonEmptyStr
    source_snapshot_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    query_text: str
    normalized_query_text: str
    query_policy_id: NonEmptyStr
    index_manifest_id: NonEmptyStr
    record_type: LedgerRetrievalRecordType | None = None
    record_id: str | None = None
    assertion_statuses: tuple[AssertionStatus, ...] = ()
    subject_id: str | None = None
    predicate: str | None = None
    candidate_hits: tuple[LedgerRetrievalHit, ...] = ()
    selected_record_ids: tuple[NonEmptyStr, ...] = ()
    context_results: tuple[LedgerContextResult, ...] = ()
    failure_code: str | None = None
    created_at: datetime = Field(default_factory=utc_now)


class LedgerRetrievalIndexManifest(DomainModel):
    index_manifest_id: NonEmptyStr
    plane: RetrievalPlane = RetrievalPlane.LEDGER
    channels: tuple[RetrievalChannel, ...]
    source_snapshot_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    unit_policy_id: NonEmptyStr
    projection_policy_id: NonEmptyStr
    query_policy_compatibility: NonEmptyStr
    adapter_identity: NonEmptyStr
    adapter_configuration_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    unit_count: int = Field(ge=0)
    representation_count: int = Field(ge=0)
    content_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    publication_status: NonEmptyStr
    created_at: datetime = Field(default_factory=utc_now)
    published_at: datetime | None = None

    @model_validator(mode="after")
    def validate_manifest(self) -> Self:
        if self.channels != (
            RetrievalChannel.EXACT,
            RetrievalChannel.LEXICAL,
            RetrievalChannel.STRUCTURED_FILTER,
        ):
            raise ValueError(
                "Ledger index manifests require exact, lexical, and structured channels."
            )
        if self.representation_count != self.unit_count:
            raise ValueError("Ledger retrieval has one representation per unit.")
        if self.publication_status == "complete" and self.published_at is None:
            raise ValueError("A complete LedgerRetrievalIndexManifest requires published_at.")
        if self.publication_status != "complete" and self.published_at is not None:
            raise ValueError("Only a complete LedgerRetrievalIndexManifest may be published.")
        return self


class KnowledgeGraphNode(DomainModel):
    """A derived searchable node in the Knowledge-Graph retrieval plane."""

    node_id: NonEmptyStr
    node_type: NonEmptyStr
    label: NonEmptyStr
    normalized_label: NonEmptyStr
    source_order: int = Field(ge=0)


class KnowledgeGraphEdge(DomainModel):
    """A derived, evidence-linked navigation edge."""

    edge_id: NonEmptyStr
    source_node_id: NonEmptyStr
    target_node_id: NonEmptyStr
    edge_type: NonEmptyStr
    source_record_id: NonEmptyStr
    evidence_assertion_ids: tuple[AssertionId, ...]

    @model_validator(mode="after")
    def validate_evidence_basis(self) -> Self:
        if not self.evidence_assertion_ids:
            raise ValueError("KnowledgeGraphEdge requires accepted Assertion support.")
        if len(set(self.evidence_assertion_ids)) != len(self.evidence_assertion_ids):
            raise ValueError("KnowledgeGraphEdge Assertion support must be unique.")
        return self


class KnowledgeGraphTraversalPath(DomainModel):
    """One deterministic route through derived graph edges."""

    node_ids: tuple[NonEmptyStr, ...]
    edge_ids: tuple[NonEmptyStr, ...]
    edge_directions: tuple[NonEmptyStr, ...]

    @model_validator(mode="after")
    def validate_path(self) -> Self:
        if len(self.node_ids) != len(self.edge_ids) + 1:
            raise ValueError("KnowledgeGraphTraversalPath nodes must bound its edges.")
        if len(self.edge_ids) != len(self.edge_directions):
            raise ValueError("KnowledgeGraphTraversalPath directions must match its edges.")
        if any(direction not in {"forward", "reverse"} for direction in self.edge_directions):
            raise ValueError("KnowledgeGraphTraversalPath directions must be forward or reverse.")
        return self


class KnowledgeGraphSeedCandidate(DomainModel):
    node_id: NonEmptyStr
    node_type: NonEmptyStr
    label: NonEmptyStr
    channel_observation: RetrievalChannelObservation


class KnowledgeGraphRetrievalUnit(DomainModel):
    retrieval_unit_id: NonEmptyStr
    plane: RetrievalPlane = RetrievalPlane.KNOWLEDGE_GRAPH
    source_record_id: NonEmptyStr
    record_type: LedgerRetrievalRecordType
    evidence_assertion_ids: tuple[AssertionId, ...]
    source_snapshot_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    source_order: int = Field(ge=0)
    unit_policy_id: NonEmptyStr
    unit_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]

    @model_validator(mode="after")
    def validate_unit(self) -> Self:
        if not self.evidence_assertion_ids:
            raise ValueError("KnowledgeGraphRetrievalUnit requires evidence Assertion IDs.")
        if len(set(self.evidence_assertion_ids)) != len(self.evidence_assertion_ids):
            raise ValueError("KnowledgeGraphRetrievalUnit Assertion IDs must be unique.")
        return self


class KnowledgeGraphRetrievalHit(DomainModel):
    retrieval_unit_id: NonEmptyStr
    plane: RetrievalPlane = RetrievalPlane.KNOWLEDGE_GRAPH
    source_record_id: NonEmptyStr
    record_type: LedgerRetrievalRecordType
    terminal_evidence_target_ids: tuple[EvidenceTargetId, ...]
    traversal_path: KnowledgeGraphTraversalPath
    channel_observations: tuple[RetrievalChannelObservation, ...]
    final_rank: int = Field(ge=1)
    selected: bool
    selection_reason: NonEmptyStr

    @model_validator(mode="after")
    def validate_hit(self) -> Self:
        if not self.terminal_evidence_target_ids:
            raise ValueError("KnowledgeGraphRetrievalHit requires terminal EvidenceTarget IDs.")
        if (
            len(self.channel_observations) != 1
            or self.channel_observations[0].channel is not RetrievalChannel.GRAPH_TRAVERSAL
        ):
            raise ValueError("KnowledgeGraphRetrievalHit requires one graph traversal observation.")
        return self


class KnowledgeGraphRetrievalQueryRecord(DomainModel):
    retrieval_query_id: NonEmptyStr
    source_snapshot_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    seed_text: str
    seed_assertion_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    normalized_seed_text: str
    query_policy_id: NonEmptyStr
    index_manifest_id: NonEmptyStr
    maximum_hops: int = Field(ge=1, le=2)
    seed_candidates: tuple[KnowledgeGraphSeedCandidate, ...] = ()
    candidate_hits: tuple[KnowledgeGraphRetrievalHit, ...] = ()
    selected_record_ids: tuple[NonEmptyStr, ...] = ()
    context_results: tuple[LedgerContextResult, ...] = ()
    failure_code: str | None = None
    created_at: datetime = Field(default_factory=utc_now)


class KnowledgeGraphRetrievalIndexManifest(DomainModel):
    index_manifest_id: NonEmptyStr
    plane: RetrievalPlane = RetrievalPlane.KNOWLEDGE_GRAPH
    channels: tuple[RetrievalChannel, ...]
    source_snapshot_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    unit_policy_id: NonEmptyStr
    projection_policy_id: NonEmptyStr
    query_policy_compatibility: NonEmptyStr
    adapter_identity: NonEmptyStr
    adapter_configuration_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    unit_count: int = Field(ge=0)
    node_count: int = Field(ge=0)
    edge_count: int = Field(ge=0)
    content_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    publication_status: NonEmptyStr
    created_at: datetime = Field(default_factory=utc_now)
    published_at: datetime | None = None

    @model_validator(mode="after")
    def validate_manifest(self) -> Self:
        if self.channels != (
            RetrievalChannel.EXACT,
            RetrievalChannel.LEXICAL,
            RetrievalChannel.GRAPH_TRAVERSAL,
        ):
            raise ValueError("Knowledge graph manifests require label and traversal channels.")
        if self.publication_status == "complete" and self.published_at is None:
            raise ValueError(
                "A complete KnowledgeGraphRetrievalIndexManifest requires published_at."
            )
        if self.publication_status != "complete" and self.published_at is not None:
            raise ValueError(
                "Only a complete KnowledgeGraphRetrievalIndexManifest may be published."
            )
        return self


class EvidenceGraphContribution(DomainModel):
    """One accepted Assertion contribution to a derived Relationship edge."""

    contribution_id: NonEmptyStr
    evidence_graph_edge_id: NonEmptyStr
    relationship_id: RelationshipId
    supporting_assertion_id: AssertionId
    terminal_assertion_ids: tuple[AssertionId, ...]
    assertion_evidence_link_ids: tuple[AssertionEvidenceLinkId, ...]
    validation_attempt_ids: tuple[EvidenceValidationAttemptId, ...]
    evidence_target_ids: tuple[EvidenceTargetId, ...]
    source_document_ids: tuple[DocumentId, ...]
    lineage_memberships: tuple[EvidenceGraphLineageMembership, ...]
    assertion_status: AssertionStatus
    source_authorities: tuple[SourceAuthority, ...]
    evidence_polarities: tuple[EvidencePolarity, ...]
    evidence_necessities: tuple[EvidenceNecessity, ...]

    @model_validator(mode="after")
    def validate_evidence_basis(self) -> Self:
        if not self.terminal_assertion_ids:
            raise ValueError("EvidenceGraphContribution requires terminal Assertions.")
        if not self.assertion_evidence_link_ids:
            raise ValueError("EvidenceGraphContribution requires AssertionEvidenceLinks.")
        if not self.validation_attempt_ids:
            raise ValueError("EvidenceGraphContribution requires validation attempts.")
        if not self.evidence_target_ids:
            raise ValueError("EvidenceGraphContribution requires EvidenceTargets.")
        if tuple(sorted(set(self.source_document_ids))) != self.source_document_ids:
            raise ValueError(
                "EvidenceGraphContribution source Document IDs must be unique and ordered."
            )
        membership_document_ids = tuple(item.document_id for item in self.lineage_memberships)
        if membership_document_ids != self.source_document_ids:
            raise ValueError(
                "EvidenceGraphContribution lineage memberships must cover its Documents."
            )
        return self


class EvidenceGraphDimension(DomainModel):
    """One derived, inspectable evidence assessment input."""

    dimension_id: NonEmptyStr
    projection_manifest_id: NonEmptyStr
    relationship_id: RelationshipId
    name: EvidenceGraphDimensionName
    value: EvidenceGraphDimensionValue
    policy_id: NonEmptyStr
    input_ids: tuple[NonEmptyStr, ...]

    @model_validator(mode="after")
    def validate_value(self) -> Self:
        allowed = {
            EvidenceGraphDimensionName.VALIDATED_EVIDENCE: {
                EvidenceGraphDimensionValue.PRESENT,
            },
            EvidenceGraphDimensionName.CONTRADICTION: {
                EvidenceGraphDimensionValue.PRESENT,
                EvidenceGraphDimensionValue.ABSENT,
            },
            EvidenceGraphDimensionName.SUPPORT: {
                EvidenceGraphDimensionValue.PRESENT,
                EvidenceGraphDimensionValue.ABSENT,
            },
            EvidenceGraphDimensionName.SOURCE_LINEAGE: {
                EvidenceGraphDimensionValue.UNKNOWN,
                EvidenceGraphDimensionValue.RECORDED_RELATION,
            },
        }
        if self.value not in allowed[self.name]:
            raise ValueError("EvidenceGraphDimension value does not match its name.")
        if not self.input_ids or tuple(sorted(set(self.input_ids))) != self.input_ids:
            raise ValueError("EvidenceGraphDimension input IDs must be unique and ordered.")
        return self


class EvidenceGraphScore(DomainModel):
    """One derived ordinal assessment under a named evidence policy."""

    score_id: NonEmptyStr
    projection_manifest_id: NonEmptyStr
    relationship_id: RelationshipId
    policy_id: NonEmptyStr
    value: EvidenceGraphScoreValue
    dimension_ids: tuple[NonEmptyStr, ...]

    @model_validator(mode="after")
    def validate_dimensions(self) -> Self:
        if not self.dimension_ids or tuple(sorted(set(self.dimension_ids))) != self.dimension_ids:
            raise ValueError("EvidenceGraphScore Dimension IDs must be unique and ordered.")
        return self


class EvidenceGraphLineageCluster(DomainModel):
    """A derived, rebuildable cluster of source Documents for graph evidence."""

    lineage_cluster_id: NonEmptyStr
    document_ids: tuple[DocumentId, ...]
    source_lineage_relation_ids: tuple[SourceLineageRelationId, ...] = ()
    cross_source_relation_state: CrossSourceRelationState
    source_snapshot_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    policy_id: NonEmptyStr
    cluster_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]

    @model_validator(mode="after")
    def validate_cluster(self) -> Self:
        if not self.document_ids:
            raise ValueError("EvidenceGraphLineageCluster requires Documents.")
        if tuple(sorted(set(self.document_ids))) != self.document_ids:
            raise ValueError("EvidenceGraphLineageCluster Document IDs must be unique and ordered.")
        if tuple(sorted(set(self.source_lineage_relation_ids))) != self.source_lineage_relation_ids:
            raise ValueError("EvidenceGraphLineageCluster relation IDs must be unique and ordered.")
        if self.cross_source_relation_state is CrossSourceRelationState.RECORDED_RELATION:
            if not self.source_lineage_relation_ids:
                raise ValueError("Recorded lineage clusters require accepted relations.")
        elif self.source_lineage_relation_ids:
            raise ValueError("Unlinked lineage clusters cannot carry accepted relations.")
        return self


class EvidenceGraphLineageMembership(DomainModel):
    document_id: DocumentId
    lineage_cluster_id: NonEmptyStr
    cross_source_relation_state: CrossSourceRelationState


class EvidenceGraphEdge(DomainModel):
    """A derived semantic edge for one current accepted Relationship."""

    evidence_graph_edge_id: NonEmptyStr
    relationship_id: RelationshipId
    subject_id: EntityId | ActorId | OrganizationId | EventId | PlaceId
    predicate: NonEmptyStr
    object_id: EntityId | ActorId | OrganizationId | EventId | PlaceId
    contribution_ids: tuple[NonEmptyStr, ...]

    @model_validator(mode="after")
    def validate_contributions(self) -> Self:
        if not self.contribution_ids:
            raise ValueError("EvidenceGraphEdge requires one or more contributions.")
        if len(set(self.contribution_ids)) != len(self.contribution_ids):
            raise ValueError("EvidenceGraphEdge contribution IDs must be unique.")
        return self


class EvidenceGraphProjectionManifest(DomainModel):
    """One complete derived evidence graph projection."""

    projection_manifest_id: NonEmptyStr
    source_snapshot_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    projection_policy_id: NonEmptyStr
    view_kind: EvidenceGraphViewKind = EvidenceGraphViewKind.CURRENT
    as_of: datetime | None = None
    builder_version: NonEmptyStr
    adapter_identity: NonEmptyStr
    adapter_configuration_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    edge_count: int = Field(ge=0)
    contribution_count: int = Field(ge=0)
    lineage_cluster_count: int = Field(ge=0)
    dimension_count: int = Field(default=0, ge=0)
    score_count: int = Field(default=0, ge=0)
    content_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    publication_status: NonEmptyStr
    created_at: datetime = Field(default_factory=utc_now)
    published_at: datetime | None = None

    @model_validator(mode="after")
    def validate_publication(self) -> Self:
        _validate_evidence_graph_view(self.view_kind, self.as_of)
        if self.publication_status == "complete" and self.published_at is None:
            raise ValueError("A complete EvidenceGraphProjectionManifest requires published_at.")
        if self.publication_status != "complete" and self.published_at is not None:
            raise ValueError("Only a complete EvidenceGraphProjectionManifest may be published.")
        return self


class EvidenceGraphExplanationRecord(DomainModel):
    """Inspectable result of explaining one derived evidence graph edge."""

    explanation_id: NonEmptyStr
    projection_manifest_id: NonEmptyStr
    source_snapshot_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    relationship_id: RelationshipId
    view_kind: EvidenceGraphViewKind = EvidenceGraphViewKind.CURRENT
    as_of: datetime | None = None
    evidence_graph_edge_id: NonEmptyStr | None = None
    contribution_ids: tuple[NonEmptyStr, ...] = ()
    source_document_ids: tuple[DocumentId, ...] = ()
    lineage_cluster_ids: tuple[NonEmptyStr, ...] = ()
    dimension_ids: tuple[NonEmptyStr, ...] = ()
    score_id: NonEmptyStr | None = None
    context_results: tuple[LedgerContextResult, ...] = ()
    failure_code: str | None = None
    created_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def validate_outcome(self) -> Self:
        _validate_evidence_graph_view(self.view_kind, self.as_of)
        if self.failure_code is None and self.evidence_graph_edge_id is None:
            raise ValueError("A successful EvidenceGraphExplanationRecord requires an edge ID.")
        if self.failure_code is None and not self.contribution_ids:
            raise ValueError("A successful EvidenceGraphExplanationRecord requires contributions.")
        if self.failure_code is None and (not self.dimension_ids or self.score_id is None):
            raise ValueError(
                "A successful EvidenceGraphExplanationRecord requires assessment records."
            )
        return self


def _validate_evidence_graph_view(view_kind: EvidenceGraphViewKind, as_of: datetime | None) -> None:
    if view_kind is EvidenceGraphViewKind.CURRENT and as_of is not None:
        raise ValueError("A current EvidenceGraph view cannot define as_of.")
    if view_kind is EvidenceGraphViewKind.AS_OF:
        if as_of is None:
            raise ValueError("An as_of EvidenceGraph view requires as_of.")
        if as_of.tzinfo is None or as_of.utcoffset() != UTC.utcoffset(as_of):
            raise ValueError("EvidenceGraph as_of must use UTC.")


class DocumentRetrievalUnit(DomainModel):
    retrieval_unit_id: str
    plane: RetrievalPlane = RetrievalPlane.DOCUMENT
    source_snapshot_id: NonEmptyStr
    representation_id: DocumentRepresentationId
    node_ids: tuple[DocumentNodeId, ...]
    parent_node_id: DocumentNodeId
    ancestor_node_ids: tuple[DocumentNodeId, ...]
    source_order: int = Field(ge=0)
    structural_role: NonEmptyStr
    section_path: tuple[str, ...] = ()
    source_page_numbers: tuple[int, ...] = ()
    original_text_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    unit_policy_id: NonEmptyStr = "document_node_hierarchy_unit_v2"
    unit_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]

    @model_validator(mode="after")
    def validate_single_node(self) -> Self:
        if len(self.node_ids) != 1:
            raise ValueError("DocumentRetrievalUnit requires exactly one focal node.")
        if not self.ancestor_node_ids:
            raise ValueError("DocumentRetrievalUnit requires an ancestor chain.")
        if len(set(self.ancestor_node_ids)) != len(self.ancestor_node_ids):
            raise ValueError("DocumentRetrievalUnit ancestor chain must not repeat a node.")
        if self.node_ids[0] in self.ancestor_node_ids:
            raise ValueError("DocumentRetrievalUnit ancestor chain must exclude its focal node.")
        if self.ancestor_node_ids[-1] != self.parent_node_id:
            raise ValueError("DocumentRetrievalUnit direct parent must end its ancestor chain.")
        expected_fingerprint = document_retrieval_unit_fingerprint(
            source_snapshot_id=self.source_snapshot_id,
            representation_id=self.representation_id,
            node_ids=self.node_ids,
            parent_node_id=self.parent_node_id,
            ancestor_node_ids=self.ancestor_node_ids,
            source_order=self.source_order,
            structural_role=self.structural_role,
            section_path=self.section_path,
            source_page_numbers=self.source_page_numbers,
            original_text_digest=self.original_text_digest,
            unit_policy_id=self.unit_policy_id,
        )
        if self.unit_fingerprint != expected_fingerprint:
            raise ValueError("DocumentRetrievalUnit fingerprint must use canonical unit fields.")
        if self.retrieval_unit_id != deterministic_document_retrieval_unit_id(expected_fingerprint):
            raise ValueError("DocumentRetrievalUnit ID must derive from its fingerprint.")
        return self


class DocumentExactLexicalRepresentation(DomainModel):
    retrieval_representation_id: str
    retrieval_unit_id: NonEmptyStr
    plane: RetrievalPlane = RetrievalPlane.DOCUMENT
    source_snapshot_id: NonEmptyStr
    source_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    projection_policy_id: NonEmptyStr = "document_exact_lexical_projection_v1"
    projection_builder_version: NonEmptyStr
    exact_fields: dict[str, str]
    lexical_fields: dict[str, str]
    field_digests: dict[str, str]
    representation_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        expected_digests = {
            name: hashlib.sha256(value.encode("utf-8")).hexdigest()
            for name, value in {**self.exact_fields, **self.lexical_fields}.items()
        }
        if self.field_digests != expected_digests:
            raise ValueError("Retrieval representation field digests must match fields.")
        expected_fingerprint = document_exact_lexical_representation_fingerprint(
            retrieval_unit_id=self.retrieval_unit_id,
            source_snapshot_id=self.source_snapshot_id,
            source_fingerprint=self.source_fingerprint,
            projection_policy_id=self.projection_policy_id,
            projection_builder_version=self.projection_builder_version,
            exact_fields=self.exact_fields,
            lexical_fields=self.lexical_fields,
            field_digests=self.field_digests,
        )
        if self.representation_fingerprint != expected_fingerprint:
            raise ValueError("Retrieval representation fingerprint must use canonical fields.")
        if self.retrieval_representation_id != deterministic_retrieval_representation_id(
            expected_fingerprint
        ):
            raise ValueError("Retrieval representation ID must derive from its fingerprint.")
        return self


class EmbeddingModelIdentity(DomainModel):
    """Pinned identity returned by an embedding Adapter for derived state."""

    adapter_id: NonEmptyStr
    model_id: NonEmptyStr
    model_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    vector_dimension: int = Field(gt=0)
    configuration_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class DocumentSemanticRepresentation(DomainModel):
    """A reproducible semantic projection recipe, without text or vector payloads."""

    retrieval_representation_id: str
    retrieval_unit_id: NonEmptyStr
    plane: RetrievalPlane = RetrievalPlane.DOCUMENT
    source_snapshot_id: NonEmptyStr
    source_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    projection_policy_id: NonEmptyStr = "document_semantic_projection_v1"
    projection_builder_version: NonEmptyStr
    renderer_policy_id: NonEmptyStr
    embedding_input_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    representation_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        expected_fingerprint = document_semantic_representation_fingerprint(
            retrieval_unit_id=self.retrieval_unit_id,
            source_snapshot_id=self.source_snapshot_id,
            source_fingerprint=self.source_fingerprint,
            projection_policy_id=self.projection_policy_id,
            projection_builder_version=self.projection_builder_version,
            renderer_policy_id=self.renderer_policy_id,
            embedding_input_digest=self.embedding_input_digest,
        )
        if self.representation_fingerprint != expected_fingerprint:
            raise ValueError(
                "Semantic retrieval representation fingerprint must use canonical fields."
            )
        if self.retrieval_representation_id != deterministic_retrieval_representation_id(
            expected_fingerprint
        ):
            raise ValueError(
                "Semantic retrieval representation ID must derive from its fingerprint."
            )
        return self


class RetrievalChannelObservation(DomainModel):
    channel: RetrievalChannel
    index_manifest_id: NonEmptyStr
    channel_rank: int = Field(ge=1)
    raw_score: float | None = None
    matched_field: str | None = None
    matched_literal_digest: Annotated[str | None, Field(pattern=r"^[a-f0-9]{64}$")] = None


class RetrievalHit(DomainModel):
    retrieval_unit_id: NonEmptyStr
    plane: RetrievalPlane = RetrievalPlane.DOCUMENT
    authoritative_node_ids: tuple[DocumentNodeId, ...]
    original_text_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    channel_observations: tuple[RetrievalChannelObservation, ...]
    final_rank: int = Field(ge=1)
    selected: bool
    selection_reason: NonEmptyStr
    fusion_score: float | None = None

    @model_validator(mode="after")
    def validate_hit(self) -> Self:
        if not self.authoritative_node_ids:
            raise ValueError("RetrievalHit requires authoritative node IDs.")
        if not self.channel_observations:
            raise ValueError("RetrievalHit requires at least one channel observation.")
        if len({observation.channel for observation in self.channel_observations}) != len(
            self.channel_observations
        ):
            raise ValueError("RetrievalHit channel observations must be unique by channel.")
        if self.fusion_score is not None and not math.isfinite(self.fusion_score):
            raise ValueError("RetrievalHit fusion score must be finite.")
        if self.selection_reason == "rrf60_fusion" and self.fusion_score is None:
            raise ValueError("RRF retrieval hits require a fusion score.")
        if self.selection_reason == "unique_exact_guard" and self.fusion_score is not None:
            raise ValueError("Exact guard retrieval hits cannot have a fusion score.")
        return self


class RetrievalQueryRecord(DomainModel):
    """Inspectable derived provenance for one document retrieval operation."""

    retrieval_query_id: NonEmptyStr
    representation_id: DocumentRepresentationId
    source_snapshot_id: NonEmptyStr
    query_text: str
    normalized_query_text: str
    query_policy_id: NonEmptyStr
    index_manifest_ids: tuple[NonEmptyStr, ...]
    consulted_channels: tuple[RetrievalChannel, ...] = ()
    embedding_profile_id: NonEmptyStr | None = None
    embedding_model_identity: EmbeddingModelIdentity | None = None
    candidate_hits: tuple[RetrievalHit, ...] = ()
    selected_node_ids: tuple[DocumentNodeId, ...] = ()
    analysis_unit_id: NonEmptyStr | None = None
    context_manifest_id: NonEmptyStr | None = None
    failure_code: str | None = None
    created_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def validate_completion(self) -> Self:
        has_context = self.context_manifest_id is not None
        has_analysis_unit = self.analysis_unit_id is not None
        if has_context != has_analysis_unit:
            raise ValueError("A retrieval query context requires its AnalysisUnit identity.")
        if self.failure_code is None and not self.index_manifest_ids:
            raise ValueError("A successful retrieval query requires an index manifest.")
        if (self.embedding_profile_id is None) != (self.embedding_model_identity is None):
            raise ValueError("Embedding query provenance requires both profile and model identity.")
        return self


class CrossPlaneQueryPhase(StrEnum):
    LEDGER_DISCOVERY = "ledger_discovery"
    GRAPH_EXPANSION = "graph_expansion"
    DOCUMENT_EVIDENCE = "document_evidence"
    CONTEXT_PLANNING = "context_planning"


class CrossPlaneTransition(DomainModel):
    phase: CrossPlaneQueryPhase
    plane: RetrievalPlane | None = None
    status: NonEmptyStr
    local_query_record_id: NonEmptyStr | None = None
    index_manifest_id: NonEmptyStr | None = None
    selected_record_ids: tuple[NonEmptyStr, ...] = ()
    terminal_evidence_target_ids: tuple[EvidenceTargetId, ...] = ()
    failure_code: str | None = None


class CrossPlaneQueryRecord(DomainModel):
    """Inspectable provenance for one role-aware Cross-plane retrieval query."""

    cross_plane_query_id: NonEmptyStr
    query_text: str
    normalized_query_text: str
    policy_id: NonEmptyStr
    transitions: tuple[CrossPlaneTransition, ...]
    selected_record_ids: tuple[NonEmptyStr, ...] = ()
    terminal_evidence_target_ids: tuple[EvidenceTargetId, ...] = ()
    context_results: tuple[LedgerContextResult, ...] = ()
    failure_code: str | None = None
    created_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def validate_transitions(self) -> Self:
        if not self.transitions:
            raise ValueError("A CrossPlaneQueryRecord requires at least one transition.")
        if self.transitions[0].phase is not CrossPlaneQueryPhase.LEDGER_DISCOVERY:
            raise ValueError("A CrossPlaneQueryRecord starts with Ledger discovery.")
        if len({item.phase for item in self.transitions}) != len(self.transitions):
            raise ValueError("Cross-plane transition phases must be unique.")
        return self


class RetrievalIndexManifest(DomainModel):
    index_manifest_id: NonEmptyStr
    plane: RetrievalPlane = RetrievalPlane.DOCUMENT
    channels: tuple[RetrievalChannel, ...]
    source_snapshot_id: NonEmptyStr
    representation_id: DocumentRepresentationId
    representation_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    unit_policy_id: NonEmptyStr
    projection_policy_id: NonEmptyStr
    query_policy_compatibility: NonEmptyStr
    adapter_identity: NonEmptyStr
    adapter_configuration_digest: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    embedding_profile_id: NonEmptyStr | None = None
    embedding_model_identity: EmbeddingModelIdentity | None = None
    unit_count: int = Field(ge=0)
    representation_count: int = Field(ge=0)
    content_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    publication_status: NonEmptyStr
    created_at: datetime = Field(default_factory=utc_now)
    published_at: datetime | None = None

    @model_validator(mode="after")
    def validate_manifest(self) -> Self:
        exact_lexical = (RetrievalChannel.EXACT, RetrievalChannel.LEXICAL)
        semantic = (RetrievalChannel.SEMANTIC,)
        if self.channels not in {exact_lexical, semantic}:
            raise ValueError("Document index manifests require exact/lexical or semantic channels.")
        has_embedding = (
            self.embedding_model_identity is not None and self.embedding_profile_id is not None
        )
        if self.channels == semantic and not has_embedding:
            raise ValueError("A semantic index manifest requires an embedding profile and model.")
        if self.channels != semantic and (
            self.embedding_model_identity is not None or self.embedding_profile_id is not None
        ):
            raise ValueError("Only a semantic index manifest may carry embedding provenance.")
        if self.representation_count != self.unit_count:
            raise ValueError("DR-1 has one retrieval representation per unit.")
        if self.publication_status == "complete" and self.published_at is None:
            raise ValueError("A complete RetrievalIndexManifest requires published_at.")
        if self.publication_status != "complete" and self.published_at is not None:
            raise ValueError("Only a complete RetrievalIndexManifest may be published.")
        return self


def _retrieval_digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def document_retrieval_unit_fingerprint(
    *,
    source_snapshot_id: str,
    representation_id: str,
    node_ids: tuple[str, ...],
    parent_node_id: str,
    ancestor_node_ids: tuple[str, ...],
    source_order: int,
    structural_role: str,
    section_path: tuple[str, ...],
    source_page_numbers: tuple[int, ...],
    original_text_digest: str,
    unit_policy_id: str,
) -> str:
    """Return the stable identity of one document retrieval unit."""
    return _retrieval_digest(
        {
            "source_snapshot_id": source_snapshot_id,
            "representation_id": representation_id,
            "node_ids": node_ids,
            "parent_node_id": parent_node_id,
            "ancestor_node_ids": ancestor_node_ids,
            "source_order": source_order,
            "structural_role": structural_role,
            "section_path": section_path,
            "source_page_numbers": source_page_numbers,
            "original_text_digest": original_text_digest,
            "unit_policy_id": unit_policy_id,
        }
    )


def deterministic_document_retrieval_unit_id(fingerprint: str) -> str:
    return f"dru_{fingerprint[:24]}"


def document_exact_lexical_representation_fingerprint(
    *,
    retrieval_unit_id: str,
    source_snapshot_id: str,
    source_fingerprint: str,
    projection_policy_id: str,
    projection_builder_version: str,
    exact_fields: dict[str, str],
    lexical_fields: dict[str, str],
    field_digests: dict[str, str],
) -> str:
    """Return the stable identity of one exact-plus-lexical projection."""
    return _retrieval_digest(
        {
            "retrieval_unit_id": retrieval_unit_id,
            "source_snapshot_id": source_snapshot_id,
            "source_fingerprint": source_fingerprint,
            "projection_policy_id": projection_policy_id,
            "projection_builder_version": projection_builder_version,
            "exact_fields": exact_fields,
            "lexical_fields": lexical_fields,
            "field_digests": field_digests,
        }
    )


def document_semantic_representation_fingerprint(
    *,
    retrieval_unit_id: str,
    source_snapshot_id: str,
    source_fingerprint: str,
    projection_policy_id: str,
    projection_builder_version: str,
    renderer_policy_id: str,
    embedding_input_digest: str,
) -> str:
    """Return the stable identity of one semantic projection recipe."""
    return _retrieval_digest(
        {
            "retrieval_unit_id": retrieval_unit_id,
            "source_snapshot_id": source_snapshot_id,
            "source_fingerprint": source_fingerprint,
            "projection_policy_id": projection_policy_id,
            "projection_builder_version": projection_builder_version,
            "renderer_policy_id": renderer_policy_id,
            "embedding_input_digest": embedding_input_digest,
        }
    )


def deterministic_retrieval_representation_id(fingerprint: str) -> str:
    return f"drp_{fingerprint[:24]}"
