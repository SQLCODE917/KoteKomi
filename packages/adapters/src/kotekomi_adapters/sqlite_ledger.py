"""SQLite implementation of the LedgerRepository Port."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import TypeVar

from kotekomi_application import (
    AcceptedCanonicalRecord,
    AcceptedGraphRecord,
    BundleCommitDisposition,
    BundleCommitOutcome,
    LedgerInitResult,
    ProcessingTaskDisposition,
)
from kotekomi_application.accepted_graph_base import AcceptedGraphBase, build_accepted_graph_base
from kotekomi_application.graph_patch_review_commit import ReviewPatchDecisionReceipt
from kotekomi_application.grounded_candidates import GroundedCandidateBatchCommit
from kotekomi_application.hybrid_document_orchestration import IngestionParagraphCheckpoint
from kotekomi_application.proposed_change_review import PendingProposalSupersession
from kotekomi_application.record_serialization import canonical_record_json
from kotekomi_application.representation_identity import deterministic_representation_id
from kotekomi_domain import (
    Actor,
    AnalysisItemAttempt,
    AnalysisPlanArtifact,
    AnalysisRun,
    AnalysisUnitArtifact,
    ArgumentEdge,
    Assertion,
    AssertionEvidenceLink,
    AssertionStatus,
    Briefing,
    CaptureDocumentResolution,
    ContextManifestArtifact,
    Document,
    DocumentEdge,
    DocumentNode,
    DocumentReference,
    DocumentRepresentation,
    DocumentRepresentationBundle,
    DocumentRevisionRelation,
    DocumentSourceSelector,
    DocumentTable,
    DocumentTableAnnotation,
    DocumentTableCell,
    DocumentTableFragment,
    DocumentTableRow,
    Entity,
    Event,
    EventConstructionReview,
    EvidenceReanchoringRelation,
    EvidenceTarget,
    EvidenceValidationAttempt,
    ExtractionTask,
    IdentityOccurrence,
    IngestionChangeSet,
    IngestionRun,
    ModelRun,
    NewsDeliveryEnvelopeArtifact,
    NewsRepresentationMetadata,
    NewsRevisionClassification,
    NewsRightsProfile,
    Organization,
    Outcome,
    OutputDisposition,
    ParseQualityReport,
    PdfPageAccountingBundle,
    PdfPageExtractionStatus,
    PdfPageInventory,
    PdfPreflightReport,
    PdfTransformationArtifact,
    Place,
    PlannedAnalysisItem,
    ProcessingArtifactKind,
    ProcessingAttempt,
    ProcessingAttemptOutcome,
    ProcessingAttemptStatus,
    ProcessingTaskFingerprint,
    ProposedChange,
    ProvenanceActivity,
    RawBlob,
    Relationship,
    Source,
    SourceCapture,
    SourceLineageRelation,
    SourceRegion,
    TextView,
    pdf_transformation_output_blob_ids,
)
from pydantic import BaseModel

DomainRecord = TypeVar("DomainRecord", bound=BaseModel)


# Immutable generic records and processing-task fingerprints share the same
# application-level created/reused contract.  Keeping the alias preserves the
# repository's explicit name without giving SQLite a competing identity API.
ImmutableCommitDisposition = ProcessingTaskDisposition


@dataclass
class ImmutableRecordConflict(Exception):
    record_type: str
    record_id: str
    existing_digest: str
    incoming_digest: str


@dataclass
class NonDeterministicParserOutputConflict(Exception):
    representation_id: str
    existing_output_digest: str
    incoming_output_digest: str


IMMUTABLE_TABLES = frozenset(
    {
        "raw_blobs",
        "source_captures",
        "capture_document_resolutions",
        "documents",
        "document_revision_relations",
        "document_representations",
        "text_views",
        "document_nodes",
        "document_edges",
        "source_regions",
        "document_tables",
        "document_table_fragments",
        "document_table_rows",
        "document_table_cells",
        "document_table_annotations",
        "document_references",
        "document_source_selectors",
        "parse_quality_reports",
        "pdf_preflight_reports",
        "pdf_page_inventories",
        "pdf_page_extraction_statuses",
        "pdf_transformation_artifacts",
        "provenance_activities",
        "review_patch_decision_receipts",
        "evidence_targets",
        "evidence_validation_attempts",
        "processing_task_fingerprints",
        "processing_attempts",
        "processing_attempt_outcomes",
        "assertion_evidence_links",
        "evidence_reanchoring_relations",
        "context_manifest_artifacts",
        "analysis_unit_artifacts",
        "analysis_plan_artifacts",
        "analysis_runs",
        "planned_analysis_items",
        "analysis_item_attempts",
        "extraction_tasks",
        "model_runs",
        "news_rights_profiles",
        "news_delivery_envelope_artifacts",
        "news_revision_classifications",
        "news_representation_metadata",
    }
)

RELATIONAL_OWNERSHIP_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "source_captures": (("source_id", "source_id"), ("blob_id", "blob_id")),
    "capture_document_resolutions": (
        ("capture_id", "capture_id"),
        ("document_id", "document_id"),
    ),
    "documents": (("source_id", "source_id"), ("provider_version", "provider_version")),
    "document_revision_relations": (
        ("earlier_document_id", "earlier_document_id"),
        ("later_document_id", "later_document_id"),
    ),
    "document_representations": (
        ("document_id", "document_id"),
        ("processing_task_fingerprint_id", "processing_task_fingerprint_id"),
    ),
    "text_views": (("representation_id", "representation_id"),),
    "document_nodes": (
        ("representation_id", "representation_id"),
        ("parent_node_id", "parent_node_id"),
    ),
    "document_edges": (("representation_id", "representation_id"),),
    "source_regions": (("representation_id", "representation_id"),),
    "document_tables": (("representation_id", "representation_id"),),
    "document_table_fragments": (
        ("representation_id", "representation_id"),
        ("table_id", "table_id"),
    ),
    "document_table_rows": (
        ("representation_id", "representation_id"),
        ("table_id", "table_id"),
        ("fragment_id", "fragment_id"),
    ),
    "document_table_cells": (
        ("representation_id", "representation_id"),
        ("table_id", "table_id"),
        ("fragment_id", "fragment_id"),
        ("row_id", "row_id"),
        ("node_id", "node_id"),
    ),
    "document_table_annotations": (
        ("representation_id", "representation_id"),
        ("table_id", "table_id"),
        ("fragment_id", "fragment_id"),
        ("node_id", "node_id"),
    ),
    "document_references": (
        ("representation_id", "representation_id"),
        ("marker_node_id", "marker_node_id"),
        ("target_node_id", "target_node_id"),
    ),
    "document_source_selectors": (
        ("representation_id", "representation_id"),
        ("node_id", "node_id"),
    ),
    "news_rights_profiles": (
        ("provider_namespace", "provider_namespace"),
        ("policy_id", "policy_id"),
    ),
    "news_delivery_envelope_artifacts": (
        ("capture_id", "capture_id"),
        ("blob_id", "blob_id"),
    ),
    "news_revision_classifications": (
        ("document_id", "document_id"),
        ("source_id", "source_id"),
        ("provider_namespace", "provider_namespace"),
        ("provider_item_id", "provider_item_id"),
        ("provider_version", "provider_version"),
        ("normalized_version_key", "normalized_version_key"),
        ("rights_profile_id", "rights_profile_id"),
    ),
    "news_representation_metadata": (
        ("representation_id", "representation_id"),
        ("document_id", "document_id"),
        ("revision_classification_id", "revision_classification_id"),
        ("rights_profile_id", "rights_profile_id"),
    ),
    "parse_quality_reports": (("representation_id", "representation_id"),),
    "pdf_preflight_reports": (
        ("document_id", "document_id"),
        ("raw_blob_id", "raw_blob_id"),
        ("processing_task_fingerprint_id", "processing_task_fingerprint_id"),
        ("processing_attempt_id", "processing_attempt_id"),
    ),
    "pdf_page_inventories": (
        ("preflight_report_id", "preflight_report_id"),
        ("page_index", "page_index"),
    ),
    "pdf_page_extraction_statuses": (
        ("preflight_report_id", "preflight_report_id"),
        ("page_inventory_id", "page_inventory_id"),
        ("page_index", "page_index"),
    ),
    "pdf_transformation_artifacts": (
        ("preflight_report_id", "preflight_report_id"),
        ("input_blob_id", "input_blob_id"),
        ("output_blob_id", "output_blob_id"),
    ),
    "context_manifest_artifacts": (
        ("representation_id", "representation_id"),
        ("manifest_digest", "manifest_digest"),
    ),
    "analysis_unit_artifacts": (
        ("representation_id", "representation_id"),
        ("unit_fingerprint", "unit_fingerprint"),
    ),
    "analysis_plan_artifacts": (
        ("representation_id", "representation_id"),
        ("plan_digest", "plan_digest"),
    ),
    "analysis_runs": (
        ("document_id", "document_id"),
        ("representation_id", "representation_id"),
        ("frozen_analysis_plan_id", "frozen_analysis_plan_id"),
        ("coverage_policy_id", "coverage_policy_id"),
        ("state", "state"),
        ("started_at", "started_at"),
        ("completed_at", "completed_at"),
    ),
    "planned_analysis_items": (
        ("analysis_run_id", "analysis_run_id"),
        ("analysis_unit_id", "analysis_unit_id"),
        ("task_type", "task_type"),
        ("required", "required"),
        ("expected_manifest_id", "expected_manifest_id"),
        ("input_fingerprint", "input_fingerprint"),
    ),
    "analysis_item_attempts": (
        ("planned_item_id", "planned_item_id"),
        ("processing_attempt_id", "processing_attempt_id"),
        ("model_run_id", "model_run_id"),
        ("execution_role", "execution_role"),
    ),
    "extraction_tasks": (
        ("context_manifest_id", "context_manifest_id"),
        ("task_fingerprint", "task_fingerprint"),
    ),
    "model_runs": (
        ("extraction_task_id", "extraction_task_id"),
        ("task_fingerprint", "task_fingerprint"),
        ("started_at", "started_at"),
        ("completed_at", "completed_at"),
    ),
}


@dataclass(frozen=True)
class RecordSpec[DomainRecord]:
    table_name: str
    model_type: type[DomainRecord]


ENTITY_SPEC = RecordSpec("entities", Entity)
ACTOR_SPEC = RecordSpec("actors", Actor)
ORGANIZATION_SPEC = RecordSpec("organizations", Organization)
PLACE_SPEC = RecordSpec("places", Place)
EVENT_SPEC = RecordSpec("events", Event)
SOURCE_SPEC = RecordSpec("sources", Source)
DOCUMENT_SPEC = RecordSpec("documents", Document)
DOCUMENT_REPRESENTATION_SPEC = RecordSpec("document_representations", DocumentRepresentation)
TEXT_VIEW_SPEC = RecordSpec("text_views", TextView)
DOCUMENT_NODE_SPEC = RecordSpec("document_nodes", DocumentNode)
DOCUMENT_EDGE_SPEC = RecordSpec("document_edges", DocumentEdge)
SOURCE_REGION_SPEC = RecordSpec("source_regions", SourceRegion)
DOCUMENT_TABLE_SPEC = RecordSpec("document_tables", DocumentTable)
DOCUMENT_TABLE_FRAGMENT_SPEC = RecordSpec("document_table_fragments", DocumentTableFragment)
DOCUMENT_TABLE_ROW_SPEC = RecordSpec("document_table_rows", DocumentTableRow)
DOCUMENT_TABLE_CELL_SPEC = RecordSpec("document_table_cells", DocumentTableCell)
DOCUMENT_TABLE_ANNOTATION_SPEC = RecordSpec("document_table_annotations", DocumentTableAnnotation)
DOCUMENT_REFERENCE_SPEC = RecordSpec("document_references", DocumentReference)
DOCUMENT_SOURCE_SELECTOR_SPEC = RecordSpec("document_source_selectors", DocumentSourceSelector)
PARSE_QUALITY_REPORT_SPEC = RecordSpec("parse_quality_reports", ParseQualityReport)
PDF_PREFLIGHT_REPORT_SPEC = RecordSpec("pdf_preflight_reports", PdfPreflightReport)
PDF_PAGE_INVENTORY_SPEC = RecordSpec("pdf_page_inventories", PdfPageInventory)
PDF_PAGE_EXTRACTION_STATUS_SPEC = RecordSpec(
    "pdf_page_extraction_statuses", PdfPageExtractionStatus
)
PDF_TRANSFORMATION_ARTIFACT_SPEC = RecordSpec(
    "pdf_transformation_artifacts", PdfTransformationArtifact
)
DOCUMENT_REVISION_RELATION_SPEC = RecordSpec(
    "document_revision_relations",
    DocumentRevisionRelation,
)
SOURCE_LINEAGE_RELATION_SPEC = RecordSpec("source_lineage_relations", SourceLineageRelation)
RAW_BLOB_SPEC = RecordSpec("raw_blobs", RawBlob)
SOURCE_CAPTURE_SPEC = RecordSpec("source_captures", SourceCapture)
CAPTURE_DOCUMENT_RESOLUTION_SPEC = RecordSpec(
    "capture_document_resolutions", CaptureDocumentResolution
)
EVIDENCE_TARGET_SPEC = RecordSpec("evidence_targets", EvidenceTarget)
IDENTITY_OCCURRENCE_SPEC = RecordSpec("identity_occurrences", IdentityOccurrence)
EVENT_CONSTRUCTION_REVIEW_SPEC = RecordSpec("event_construction_reviews", EventConstructionReview)
EVIDENCE_VALIDATION_ATTEMPT_SPEC = RecordSpec(
    "evidence_validation_attempts", EvidenceValidationAttempt
)
PROCESSING_TASK_FINGERPRINT_SPEC = RecordSpec(
    "processing_task_fingerprints", ProcessingTaskFingerprint
)
PROCESSING_ATTEMPT_SPEC = RecordSpec("processing_attempts", ProcessingAttempt)
PROCESSING_ATTEMPT_OUTCOME_SPEC = RecordSpec(
    "processing_attempt_outcomes", ProcessingAttemptOutcome
)
ASSERTION_EVIDENCE_LINK_SPEC = RecordSpec("assertion_evidence_links", AssertionEvidenceLink)
EVIDENCE_REANCHORING_RELATION_SPEC = RecordSpec(
    "evidence_reanchoring_relations",
    EvidenceReanchoringRelation,
)
CONTEXT_MANIFEST_ARTIFACT_SPEC = RecordSpec("context_manifest_artifacts", ContextManifestArtifact)
ANALYSIS_UNIT_ARTIFACT_SPEC = RecordSpec("analysis_unit_artifacts", AnalysisUnitArtifact)
ANALYSIS_PLAN_ARTIFACT_SPEC = RecordSpec("analysis_plan_artifacts", AnalysisPlanArtifact)
ANALYSIS_RUN_SPEC = RecordSpec("analysis_runs", AnalysisRun)
PLANNED_ANALYSIS_ITEM_SPEC = RecordSpec("planned_analysis_items", PlannedAnalysisItem)
ANALYSIS_ITEM_ATTEMPT_SPEC = RecordSpec("analysis_item_attempts", AnalysisItemAttempt)
EXTRACTION_TASK_SPEC = RecordSpec("extraction_tasks", ExtractionTask)
MODEL_RUN_SPEC = RecordSpec("model_runs", ModelRun)
NEWS_RIGHTS_PROFILE_SPEC = RecordSpec("news_rights_profiles", NewsRightsProfile)
NEWS_DELIVERY_ENVELOPE_ARTIFACT_SPEC = RecordSpec(
    "news_delivery_envelope_artifacts", NewsDeliveryEnvelopeArtifact
)
NEWS_REVISION_CLASSIFICATION_SPEC = RecordSpec(
    "news_revision_classifications", NewsRevisionClassification
)
NEWS_REPRESENTATION_METADATA_SPEC = RecordSpec(
    "news_representation_metadata", NewsRepresentationMetadata
)
ASSERTION_SPEC = RecordSpec("assertions", Assertion)
RELATIONSHIP_SPEC = RecordSpec("relationships", Relationship)
OUTCOME_SPEC = RecordSpec("outcomes", Outcome)
ARGUMENT_EDGE_SPEC = RecordSpec("argument_edges", ArgumentEdge)
PROVENANCE_ACTIVITY_SPEC = RecordSpec("provenance_activities", ProvenanceActivity)
REVIEW_PATCH_DECISION_SPEC = RecordSpec(
    "review_patch_decision_receipts", ReviewPatchDecisionReceipt
)
PROPOSED_CHANGE_SPEC = RecordSpec("proposed_changes", ProposedChange)
BRIEFING_SPEC = RecordSpec("briefings", Briefing)

ACCEPTED_GRAPH_RECORD_SPECS = (
    ENTITY_SPEC,
    ACTOR_SPEC,
    ORGANIZATION_SPEC,
    PLACE_SPEC,
    EVENT_SPEC,
    ASSERTION_SPEC,
    RELATIONSHIP_SPEC,
    OUTCOME_SPEC,
    ARGUMENT_EDGE_SPEC,
)
ACCEPTED_CANONICAL_RECORD_SPECS = (
    *ACCEPTED_GRAPH_RECORD_SPECS,
    SOURCE_SPEC,
    DOCUMENT_SPEC,
    SOURCE_LINEAGE_RELATION_SPEC,
    EVIDENCE_TARGET_SPEC,
)

REQUIRED_LEDGER_TABLES = (
    "ledger_migrations",
    "entities",
    "actors",
    "organizations",
    "places",
    "events",
    "sources",
    "documents",
    "document_representations",
    "text_views",
    "document_nodes",
    "document_edges",
    "source_regions",
    "document_tables",
    "document_table_fragments",
    "document_table_rows",
    "document_table_cells",
    "document_table_annotations",
    "document_references",
    "document_source_selectors",
    "parse_quality_reports",
    "pdf_preflight_reports",
    "pdf_page_inventories",
    "pdf_page_extraction_statuses",
    "pdf_transformation_artifacts",
    "document_revision_relations",
    "source_lineage_relations",
    "evidence_targets",
    "identity_occurrences",
    "event_construction_reviews",
    "evidence_validation_attempts",
    "processing_task_fingerprints",
    "processing_attempts",
    "processing_attempt_outcomes",
    "assertion_evidence_links",
    "evidence_reanchoring_relations",
    "context_manifest_artifacts",
    "analysis_unit_artifacts",
    "analysis_plan_artifacts",
    "analysis_runs",
    "planned_analysis_items",
    "analysis_item_attempts",
    "model_run_proposed_changes",
    "extraction_tasks",
    "model_runs",
    "news_rights_profiles",
    "news_delivery_envelope_artifacts",
    "news_revision_classifications",
    "news_representation_metadata",
    "assertions",
    "relationships",
    "outcomes",
    "argument_edges",
    "provenance_activities",
    "review_patch_decision_receipts",
    "proposed_changes",
    "raw_blobs",
    "source_captures",
    "capture_document_resolutions",
    "briefings",
    "ingestion_runs",
    "ingestion_change_sets",
    "ingestion_paragraph_checkpoints",
)

_INGESTION_RUN_HISTORY_ORDER = "ORDER BY started_at DESC, id DESC"


def _connect(ledger_path: Path, *, create: bool = True) -> sqlite3.Connection:
    if create:
        connection = sqlite3.connect(ledger_path)
    else:
        connection = sqlite3.connect(f"{ledger_path.absolute().as_uri()}?mode=rw", uri=True)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _migration_files() -> tuple[tuple[str, str, str], ...]:
    migration_root = files("kotekomi_adapters.migrations")
    migrations: list[tuple[str, str, str]] = []
    for path in sorted(migration_root.iterdir(), key=lambda item: item.name):
        if not path.name.endswith(".sql"):
            continue
        version, _, remainder = path.name.partition("_")
        name = remainder.removesuffix(".sql")
        migrations.append((version, name, path.read_text()))
    return tuple(migrations)


class SQLiteLedgerInitializer:
    def __init__(self, ledger_path: Path) -> None:
        self.ledger_path = ledger_path

    def initialize(self) -> LedgerInitResult:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        applied_migrations: list[str] = []
        connection = _connect(self.ledger_path)
        try:
            connection.execute("BEGIN")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS ledger_migrations (
                  version TEXT PRIMARY KEY,
                  name TEXT NOT NULL,
                  applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            applied_versions = {
                row[0] for row in connection.execute("SELECT version FROM ledger_migrations")
            }
            for version, name, sql in _migration_files():
                if version in applied_versions:
                    continue
                connection.executescript(sql)
                connection.execute(
                    "INSERT INTO ledger_migrations(version, name) VALUES (?, ?)",
                    (version, name),
                )
                applied_migrations.append(version)
            self._verify_required_tables(connection)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        return LedgerInitResult(
            ledger_path=self.ledger_path,
            applied_migrations=tuple(applied_migrations),
        )

    def _verify_required_tables(self, connection: sqlite3.Connection) -> None:
        existing_tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        missing_tables = sorted(set(REQUIRED_LEDGER_TABLES) - existing_tables)
        if missing_tables:
            raise RuntimeError(f"Ledger is missing required tables: {', '.join(missing_tables)}")


@contextmanager
def sqlite_ledger_transaction(
    ledger_path: Path, *, create: bool = True, immediate: bool = False, rollback_only: bool = False
) -> Generator[SQLiteLedgerRepository]:
    connection = _connect(ledger_path, create=create)
    try:
        connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        yield SQLiteLedgerRepository(connection)
        if rollback_only:
            connection.rollback()
        else:
            connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _isolated_verified_representation(
    bundle: DocumentRepresentationBundle,
) -> DocumentRepresentationBundle:
    # All other source records are frozen models with immutable field types.
    # ParseQualityReport.metric_values is arbitrary nested JSON; the adapter
    # contract test guards this shape and verifies isolation of that mapping.
    return bundle.model_copy(update={"quality_report": bundle.quality_report.model_copy(deep=True)})


@dataclass
class _VerifiedRepresentationReadScope:
    total_changes: int
    data_version: int
    bundles: dict[str, DocumentRepresentationBundle]
    disabled: bool = False


class SQLiteLedgerRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self._has_graph_delta_column: bool | None = None
        self._verified_representation_reads: _VerifiedRepresentationReadScope | None = None

    @contextmanager
    def preview_event_construction(self) -> Generator[None]:
        """Run the existing construction effects provisionally; always roll them back."""
        if not self._connection.in_transaction:
            raise RuntimeError("Event preview requires an owned transaction.")
        self._connection.execute("SAVEPOINT event_construction_preview")
        try:
            yield
        finally:
            self._connection.execute("ROLLBACK TO SAVEPOINT event_construction_preview")
            self._connection.execute("RELEASE SAVEPOINT event_construction_preview")

    @contextmanager
    def reuse_verified_document_representation_bundles(self) -> Generator[None]:
        """Reuse full, validated source bundles only within one owned SQLite snapshot."""
        if not self._connection.in_transaction:
            raise RuntimeError("Verified representation reuse requires an owned transaction.")
        if self._verified_representation_reads is not None:
            raise RuntimeError("Verified representation reuse scope is already active.")
        self._verified_representation_reads = _VerifiedRepresentationReadScope(
            self._connection.total_changes, self._data_version(), {}
        )
        try:
            yield
        finally:
            self._verified_representation_reads = None

    def _data_version(self) -> int:
        return int(self._connection.execute("PRAGMA data_version").fetchone()[0])

    def _save(self, spec: RecordSpec[DomainRecord], record: DomainRecord) -> None:
        if spec.table_name in IMMUTABLE_TABLES:
            self._insert_immutable(spec, record)
            return
        self._upsert_mutable(spec, record)

    def _upsert_mutable(self, spec: RecordSpec[DomainRecord], record: DomainRecord) -> None:
        payload = record.model_dump(mode="json")
        self._connection.execute(
            f"""
            INSERT INTO {spec.table_name} (
              id,
              created_at,
              updated_at,
              status,
              review_status,
              payload_json
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              created_at = excluded.created_at,
              updated_at = excluded.updated_at,
              status = excluded.status,
              review_status = excluded.review_status,
              payload_json = excluded.payload_json
            """,
            (
                str(payload["id"]),
                _optional_text(payload.get("created_at") or payload.get("occurred_at")),
                _optional_text(payload.get("updated_at") or payload.get("generated_at")),
                _optional_text(payload.get("status")),
                _optional_text(payload.get("review_status")),
                canonical_record_json(record),
            ),
        )

    def _insert_immutable(
        self, spec: RecordSpec[DomainRecord], record: DomainRecord
    ) -> ImmutableCommitDisposition:
        payload = record.model_dump(mode="json")
        incoming_json = canonical_record_json(record)
        ownership_columns = RELATIONAL_OWNERSHIP_COLUMNS.get(spec.table_name, ())
        column_names = (
            "id",
            "created_at",
            "updated_at",
            "status",
            "review_status",
            *(column_name for column_name, _ in ownership_columns),
            "payload_json",
        )
        values = (
            str(payload["id"]),
            _optional_text(payload.get("created_at") or payload.get("occurred_at")),
            _optional_text(payload.get("updated_at") or payload.get("generated_at")),
            _optional_text(payload.get("status")),
            _optional_text(payload.get("review_status")),
            *(_optional_text(payload.get(field_name)) for _, field_name in ownership_columns),
            incoming_json,
        )
        columns_sql = ", ".join(column_names)
        placeholders = ", ".join("?" for _ in column_names)
        cursor = self._connection.execute(
            f"INSERT INTO {spec.table_name} ({columns_sql}) VALUES ({placeholders}) "
            "ON CONFLICT(id) DO NOTHING",
            values,
        )
        if cursor.rowcount == 1:
            return ImmutableCommitDisposition.CREATED
        row = self._connection.execute(
            f"SELECT payload_json FROM {spec.table_name} WHERE id = ?", (str(payload["id"]),)
        ).fetchone()
        if row is not None and canonical_json_text(str(row[0])) == incoming_json:
            return ImmutableCommitDisposition.REUSED
        existing_digest = hashlib.sha256(str(row[0]).encode()).hexdigest() if row else "missing"
        incoming_digest = hashlib.sha256(incoming_json.encode()).hexdigest()
        raise ImmutableRecordConflict(
            record_type=spec.model_type.__name__,
            record_id=str(payload["id"]),
            existing_digest=existing_digest,
            incoming_digest=incoming_digest,
        )

    def _get(self, spec: RecordSpec[DomainRecord], record_id: str) -> DomainRecord | None:
        row = self._connection.execute(
            f"SELECT payload_json FROM {spec.table_name} WHERE id = ?",
            (record_id,),
        ).fetchone()
        if row is None:
            return None
        return spec.model_type.model_validate_json(str(row[0]))

    def _list(self, spec: RecordSpec[DomainRecord]) -> tuple[DomainRecord, ...]:
        rows = self._connection.execute(
            f"SELECT payload_json FROM {spec.table_name} ORDER BY id"
        ).fetchall()
        return tuple(spec.model_type.model_validate_json(str(row[0])) for row in rows)

    def _list_for_owner(
        self, spec: RecordSpec[DomainRecord], owner_column: str, owner_id: str
    ) -> tuple[DomainRecord, ...]:
        rows = self._connection.execute(
            f"SELECT payload_json FROM {spec.table_name} WHERE {owner_column} = ? ORDER BY id",
            (owner_id,),
        ).fetchall()
        return tuple(spec.model_type.model_validate_json(str(row[0])) for row in rows)

    def _get_by_ids(
        self, spec: RecordSpec[DomainRecord], record_ids: tuple[str, ...]
    ) -> tuple[DomainRecord, ...]:
        """Load only explicitly named immutable records.

        Coverage reconciliation must never discover its scope by scanning a
        representation or the corpus.  This helper deliberately has no
        fallback to ``_list``.
        """
        if not record_ids:
            return ()
        placeholders = ", ".join("?" for _ in record_ids)
        rows = self._connection.execute(
            f"SELECT payload_json FROM {spec.table_name} WHERE id IN ({placeholders}) ORDER BY id",
            record_ids,
        ).fetchall()
        return tuple(spec.model_type.model_validate_json(str(row[0])) for row in rows)

    def _list_by_ids(
        self,
        spec: RecordSpec[DomainRecord],
        owner_column: str,
        owner_ids: tuple[str, ...],
    ) -> tuple[DomainRecord, ...]:
        """Load children for an explicit parent-ID set only."""
        if not owner_ids:
            return ()
        placeholders = ", ".join("?" for _ in owner_ids)
        rows = self._connection.execute(
            f"SELECT payload_json FROM {spec.table_name} "
            f"WHERE {owner_column} IN ({placeholders}) ORDER BY {owner_column}, id",
            owner_ids,
        ).fetchall()
        return tuple(spec.model_type.model_validate_json(str(row[0])) for row in rows)

    def list_accepted_graph_records(self) -> tuple[AcceptedGraphRecord, ...]:
        records: list[AcceptedGraphRecord] = []
        for spec in ACCEPTED_GRAPH_RECORD_SPECS:
            records.extend(self._list(spec))
        return tuple(
            sorted(
                (
                    record
                    for record in records
                    if not isinstance(record, Assertion)
                    or record.status is not AssertionStatus.PROPOSED
                ),
                key=lambda record: record.id,
            )
        )

    def read_current_accepted_graph_base(self) -> AcceptedGraphBase:
        """Translate storage read errors; leave the Application's one proof owner intact."""
        try:
            return build_accepted_graph_base(self)
        except sqlite3.Error as error:
            raise OSError("Current accepted graph storage is unavailable.") from error

    def list_accepted_canonical_records(self) -> tuple[AcceptedCanonicalRecord, ...]:
        records: list[AcceptedCanonicalRecord] = []
        for spec in ACCEPTED_CANONICAL_RECORD_SPECS:
            records.extend(self._list(spec))
        return tuple(sorted(records, key=lambda record: record.id))

    def create_ingestion_run(self, record: IngestionRun) -> None:
        self._validate_ingestion_run_references(record)
        payload = canonical_record_json(record)
        self._connection.execute(
            """
            INSERT INTO ingestion_runs (
              id, started_at, completed_at, status, source_id, document_id,
              representation_id, provenance_activity_id, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            _ingestion_run_row(record, payload),
        )

    def get_ingestion_run(self, record_id: str) -> IngestionRun | None:
        row = self._connection.execute(
            "SELECT payload_json FROM ingestion_runs WHERE id = ?", (record_id,)
        ).fetchone()
        return IngestionRun.model_validate_json(str(row[0])) if row is not None else None

    def save_ingestion_paragraph_checkpoint(
        self, checkpoint: IngestionParagraphCheckpoint, *, representation_id: str
    ) -> None:
        cursor = self._connection.execute(
            """
            INSERT INTO ingestion_paragraph_checkpoints (
              ingestion_run_id, ordinal, paragraph_node_id, receipt_id, receipt_sha256,
              graph_delta_sha256
            )
            SELECT run.id, ?, node.id, ?, ?, ?
            FROM ingestion_runs AS run, document_nodes AS node
            WHERE run.id = ? AND run.status = 'running'
              AND node.id = ? AND node.representation_id = ?
              AND (
                (? IS NULL AND
                 json_extract(run.payload_json, '$.accepted_graph_base_sha256') IS NULL)
                OR (
                  ? IS NOT NULL AND
                  json_extract(run.payload_json, '$.accepted_graph_base_sha256') IS NOT NULL
                  AND ? = (
                    SELECT COALESCE(MAX(previous.ordinal) + 1, 0)
                    FROM ingestion_paragraph_checkpoints AS previous
                    WHERE previous.ingestion_run_id = run.id
                  )
                  AND (? = 0 OR EXISTS (
                    SELECT 1 FROM ingestion_paragraph_checkpoints AS previous
                    WHERE previous.ingestion_run_id = run.id AND previous.ordinal = ? - 1
                      AND previous.graph_delta_sha256 IS NOT NULL
                  ))
                )
              )
            ON CONFLICT (ingestion_run_id, ordinal) DO NOTHING
            """,
            (
                checkpoint.ordinal,
                checkpoint.receipt_id,
                checkpoint.receipt_sha256,
                checkpoint.graph_delta_sha256,
                checkpoint.ingestion_run_id,
                checkpoint.paragraph_node_id,
                representation_id,
                checkpoint.graph_delta_sha256,
                checkpoint.graph_delta_sha256,
                checkpoint.ordinal,
                checkpoint.ordinal,
                checkpoint.ordinal,
            ),
        )
        if cursor.rowcount != 1:
            existing = self.get_ingestion_paragraph_checkpoint(
                checkpoint.ingestion_run_id, ordinal=checkpoint.ordinal, paragraph_node_id=None
            )
            node = self.get_document_node(checkpoint.paragraph_node_id)
            if (
                checkpoint.graph_delta_sha256 is not None
                and existing == checkpoint
                and node is not None
                and node.representation_id == representation_id
            ):
                return
            raise ValueError("Cannot bind a paragraph receipt without its running Run and Source.")

    def get_ingestion_paragraph_checkpoint(
        self, ingestion_run_id: str, *, ordinal: int | None, paragraph_node_id: str | None
    ) -> IngestionParagraphCheckpoint | None:
        checkpoints = self.list_ingestion_paragraph_checkpoints(
            ingestion_run_id, ordinal=ordinal, paragraph_node_id=paragraph_node_id
        )
        return checkpoints[0] if checkpoints else None

    def list_ingestion_paragraph_checkpoints(
        self,
        ingestion_run_id: str,
        *,
        ordinal: int | None = None,
        paragraph_node_id: str | None = None,
    ) -> tuple[IngestionParagraphCheckpoint, ...]:
        if self._has_graph_delta_column is None:
            self._has_graph_delta_column = any(
                row[1] == "graph_delta_sha256"
                for row in self._connection.execute(
                    "PRAGMA table_info(ingestion_paragraph_checkpoints)"
                )
            )
        delta_column = "graph_delta_sha256" if self._has_graph_delta_column else "NULL"
        rows = self._connection.execute(
            f"""
            SELECT ingestion_run_id, ordinal, paragraph_node_id, receipt_id, receipt_sha256,
                   {delta_column}
            FROM ingestion_paragraph_checkpoints
            WHERE ingestion_run_id = ? AND (? IS NULL OR ordinal = ?)
              AND (? IS NULL OR paragraph_node_id = ?)
            ORDER BY ordinal
            """,
            (ingestion_run_id, ordinal, ordinal, paragraph_node_id, paragraph_node_id),
        ).fetchall()
        return tuple(IngestionParagraphCheckpoint(*row) for row in rows)

    def save_ingestion_change_set(self, record: IngestionChangeSet) -> None:
        if self.get_ingestion_run(record.ingestion_run_id) is None:
            raise ValueError("IngestionChangeSet references missing IngestionRun")
        analysis_run = self.get_analysis_run(record.analysis_run_id)
        if analysis_run is None:
            raise ValueError("IngestionChangeSet references missing AnalysisRun")
        if analysis_run.representation_id != record.representation_id:
            raise ValueError("IngestionChangeSet AnalysisRun representation does not match.")
        missing = [
            record_id
            for record_id in record.proposed_change_ids
            if self.get_proposed_change(record_id) is None
        ]
        if missing:
            raise ValueError("IngestionChangeSet references missing ProposedChange")
        payload = canonical_record_json(record)
        self._connection.execute(
            """
            INSERT INTO ingestion_change_sets (
              id, ingestion_run_id, analysis_run_id, representation_id, closed_at, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                record.id,
                record.ingestion_run_id,
                record.analysis_run_id,
                record.representation_id,
                _optional_text(record.closed_at),
                payload,
            ),
        )

    def get_ingestion_change_set(self, record_id: str) -> IngestionChangeSet | None:
        row = self._connection.execute(
            "SELECT payload_json FROM ingestion_change_sets WHERE id = ?", (record_id,)
        ).fetchone()
        return IngestionChangeSet.model_validate_json(str(row[0])) if row is not None else None

    def complete_ingestion_run_if_running(self, record: IngestionRun) -> bool:
        current = self.get_ingestion_run(record.id)
        if (
            current is not None
            and current.accepted_graph_base_sha256 != record.accepted_graph_base_sha256
        ):
            raise ValueError("An IngestionRun cannot change its accepted graph base pin.")
        if (
            current is not None
            and current.document_reconciliation_policy_id
            != record.document_reconciliation_policy_id
        ):
            raise ValueError(
                "An IngestionRun cannot change its document reconciliation policy pin."
            )
        self._validate_ingestion_run_references(record)
        payload = canonical_record_json(record)
        cursor = self._connection.execute(
            """
            UPDATE ingestion_runs
            SET completed_at = ?, status = ?, source_id = ?, document_id = ?,
                representation_id = ?, provenance_activity_id = ?, payload_json = ?
            WHERE id = ? AND status = 'running'
            """,
            (
                _optional_text(record.completed_at),
                record.status.value,
                record.source_id,
                record.document_id,
                record.representation_id,
                record.provenance_activity_id,
                payload,
                record.id,
            ),
        )
        return cursor.rowcount == 1

    def list_ingestion_runs(self) -> tuple[IngestionRun, ...]:
        rows = self._connection.execute(
            f"SELECT payload_json FROM ingestion_runs {_INGESTION_RUN_HISTORY_ORDER}"
        ).fetchall()
        return tuple(IngestionRun.model_validate_json(str(row[0])) for row in rows)

    def latest_ingestion_run_id(self) -> str | None:
        """Select the first Ledger history key without decoding unrelated Runs."""
        row = self._connection.execute(
            f"SELECT id FROM ingestion_runs {_INGESTION_RUN_HISTORY_ORDER} LIMIT 1"
        ).fetchone()
        return str(row[0]) if row is not None else None

    def _validate_ingestion_run_references(self, record: IngestionRun) -> None:
        references = (
            (record.source_id, self.get_source, "Source"),
            (record.document_id, self.get_document, "Document"),
            (record.representation_id, self.get_document_representation, "DocumentRepresentation"),
            (
                record.provenance_activity_id,
                self.get_provenance_activity,
                "ProvenanceActivity",
            ),
            (record.analysis_run_id, self.get_analysis_run, "AnalysisRun"),
            (
                record.ingestion_change_set_id,
                self.get_ingestion_change_set,
                "IngestionChangeSet",
            ),
        )
        for record_id, loader, record_type in references:
            if record_id is not None and loader(record_id) is None:
                raise ValueError(f"IngestionRun references missing {record_type}: {record_id}")
        if record.ingestion_change_set_id is not None:
            change_set = self.get_ingestion_change_set(record.ingestion_change_set_id)
            if change_set is None or change_set.ingestion_run_id != record.id:
                raise ValueError("IngestionRun must reference its own IngestionChangeSet.")
            if change_set.analysis_run_id != record.analysis_run_id:
                raise ValueError("IngestionRun AnalysisRun does not match IngestionChangeSet.")

    def save_entity(self, record: Entity) -> None:
        self._save(ENTITY_SPEC, record)

    def get_entity(self, record_id: str) -> Entity | None:
        return self._get(ENTITY_SPEC, record_id)

    def list_entities(self) -> tuple[Entity, ...]:
        return self._list(ENTITY_SPEC)

    def save_actor(self, record: Actor) -> None:
        self._save(ACTOR_SPEC, record)

    def get_actor(self, record_id: str) -> Actor | None:
        return self._get(ACTOR_SPEC, record_id)

    def list_actors(self) -> tuple[Actor, ...]:
        return self._list(ACTOR_SPEC)

    def save_organization(self, record: Organization) -> None:
        self._save(ORGANIZATION_SPEC, record)

    def get_organization(self, record_id: str) -> Organization | None:
        return self._get(ORGANIZATION_SPEC, record_id)

    def list_organizations(self) -> tuple[Organization, ...]:
        return self._list(ORGANIZATION_SPEC)

    def save_place(self, record: Place) -> None:
        self._save(PLACE_SPEC, record)

    def get_place(self, record_id: str) -> Place | None:
        return self._get(PLACE_SPEC, record_id)

    def list_places(self) -> tuple[Place, ...]:
        return self._list(PLACE_SPEC)

    def save_event(self, record: Event) -> None:
        self._save(EVENT_SPEC, record)

    def get_event(self, record_id: str) -> Event | None:
        return self._get(EVENT_SPEC, record_id)

    def list_events(self) -> tuple[Event, ...]:
        return self._list(EVENT_SPEC)

    def save_source(self, record: Source) -> None:
        self._save(SOURCE_SPEC, record)

    def get_source(self, record_id: str) -> Source | None:
        return self._get(SOURCE_SPEC, record_id)

    def list_sources(self) -> tuple[Source, ...]:
        return self._list(SOURCE_SPEC)

    def save_document(self, record: Document) -> None:
        self._save(DOCUMENT_SPEC, record)

    def get_document(self, record_id: str) -> Document | None:
        return self._get(DOCUMENT_SPEC, record_id)

    def list_documents(self) -> tuple[Document, ...]:
        return self._list(DOCUMENT_SPEC)

    def list_documents_for_source(self, source_id: str) -> tuple[Document, ...]:
        return self._list_for_owner(DOCUMENT_SPEC, "source_id", source_id)

    def find_document_by_provider_version(
        self, source_id: str, provider_version: str
    ) -> Document | None:
        row = self._connection.execute(
            "SELECT payload_json FROM documents WHERE source_id = ? AND provider_version = ?",
            (source_id, provider_version),
        ).fetchone()
        return Document.model_validate_json(str(row[0])) if row is not None else None

    def save_document_representation(self, record: DocumentRepresentation) -> None:
        self._save(DOCUMENT_REPRESENTATION_SPEC, record)

    def get_document_representation(self, record_id: str) -> DocumentRepresentation | None:
        return self._get(DOCUMENT_REPRESENTATION_SPEC, record_id)

    def list_document_representations(self) -> tuple[DocumentRepresentation, ...]:
        return self._list(DOCUMENT_REPRESENTATION_SPEC)

    def get_document_representation_bundle(
        self, record_id: str
    ) -> DocumentRepresentationBundle | None:
        scope = self._verified_representation_reads
        if scope is None or scope.disabled:
            return self._read_document_representation_bundle(record_id)
        if not self._connection.in_transaction:
            raise RuntimeError("Verified representation reuse requires an owned transaction.")
        if (
            self._connection.total_changes != scope.total_changes
            or self._data_version() != scope.data_version
        ):
            # Stay uncached for the rest of this scope. A subsequent savepoint
            # rollback does not change total_changes, so recaching is unsafe.
            scope.bundles.clear()
            scope.disabled = True
            return self._read_document_representation_bundle(record_id)
        cached = scope.bundles.get(record_id)
        if cached is not None:
            return _isolated_verified_representation(cached)
        bundle = self._read_document_representation_bundle(record_id)
        if bundle is not None:
            # Frozen DomainModels can contain nested mutable JSON values.
            # Never expose the retained, already validated typed value itself.
            scope.bundles[record_id] = _isolated_verified_representation(bundle)
        return bundle

    def _read_document_representation_bundle(
        self, record_id: str
    ) -> DocumentRepresentationBundle | None:
        representation = self.get_document_representation(record_id)
        if representation is None:
            return None
        text_views = self.list_text_views_for_representation(representation.id)
        nodes = self.list_document_nodes_for_representation(representation.id)
        edges = self.list_document_edges_for_representation(representation.id)
        source_regions = self.list_source_regions_for_representation(representation.id)
        tables = self.list_document_tables_for_representation(representation.id)
        table_fragments = self.list_document_table_fragments_for_representation(representation.id)
        table_rows = self.list_document_table_rows_for_representation(representation.id)
        table_cells = self.list_document_table_cells_for_representation(representation.id)
        table_annotations = self.list_document_table_annotations_for_representation(
            representation.id
        )
        references = self.list_document_references_for_representation(representation.id)
        source_selectors = self.list_document_source_selectors_for_representation(representation.id)
        quality_reports = self.list_parse_quality_reports_for_representation(representation.id)
        if len(quality_reports) != 1:
            raise RuntimeError("Document representation must have exactly one ParseQualityReport.")
        return DocumentRepresentationBundle(
            representation=representation,
            text_views=text_views,
            nodes=nodes,
            edges=edges,
            source_regions=source_regions,
            tables=tables,
            table_fragments=table_fragments,
            table_rows=table_rows,
            table_cells=table_cells,
            table_annotations=table_annotations,
            references=references,
            source_selectors=source_selectors,
            quality_report=quality_reports[0],
        )

    def commit_document_representation_bundle(
        self, bundle: DocumentRepresentationBundle
    ) -> BundleCommitOutcome:
        validated_bundle = DocumentRepresentationBundle.model_validate(bundle.model_dump())
        self._connection.execute("SAVEPOINT document_representation_bundle_commit")
        try:
            outcome = self._commit_validated_document_representation_bundle(validated_bundle)
        except Exception:
            self._connection.execute("ROLLBACK TO SAVEPOINT document_representation_bundle_commit")
            self._connection.execute("RELEASE SAVEPOINT document_representation_bundle_commit")
            raise
        self._connection.execute("RELEASE SAVEPOINT document_representation_bundle_commit")
        return outcome

    def commit_document_representation_processing(
        self,
        *,
        expected_task_fingerprint_id: str,
        bundle: DocumentRepresentationBundle,
        created_provenance_activity: ProvenanceActivity,
        created_outcome: ProcessingAttemptOutcome,
        reused_outcome: ProcessingAttemptOutcome,
    ) -> BundleCommitOutcome:
        """Commit task-bound output, provenance, and one attempt outcome together."""
        self._connection.execute("SAVEPOINT document_representation_processing")
        try:
            self._validate_processing_task_binding(
                expected_task_fingerprint_id=expected_task_fingerprint_id,
                bundle=bundle,
                created_outcome=created_outcome,
                reused_outcome=reused_outcome,
            )
            outcome = self.commit_document_representation_bundle(bundle)
            if outcome.disposition is BundleCommitDisposition.CREATED:
                self.save_provenance_activity(created_provenance_activity)
                self.append_processing_attempt_outcome(created_outcome)
            else:
                self.append_processing_attempt_outcome(reused_outcome)
        except Exception:
            self._connection.execute("ROLLBACK TO SAVEPOINT document_representation_processing")
            self._connection.execute("RELEASE SAVEPOINT document_representation_processing")
            raise
        self._connection.execute("RELEASE SAVEPOINT document_representation_processing")
        return outcome

    def commit_news_representation_processing(
        self,
        *,
        expected_task_fingerprint_id: str,
        bundle: DocumentRepresentationBundle,
        metadata: NewsRepresentationMetadata,
        created_provenance_activity: ProvenanceActivity,
        created_outcome: ProcessingAttemptOutcome,
        reused_outcome: ProcessingAttemptOutcome,
    ) -> BundleCommitOutcome:
        """Atomically publish one task-bound news representation and its metadata."""
        if metadata.representation_id != bundle.representation.id:
            raise ValueError("News metadata does not belong to its representation bundle.")
        if metadata.document_id != bundle.representation.document_id:
            raise ValueError("News metadata and representation must belong to one Document.")
        classification = self.get_news_revision_classification(metadata.revision_classification_id)
        if classification is None or classification.document_id != metadata.document_id:
            raise ValueError("News metadata references a mismatched revision classification.")
        if classification.rights_profile_id != metadata.rights_profile_id:
            raise ValueError("News metadata and revision classification disagree on rights.")
        if classification.provider_status != metadata.provider_status:
            raise ValueError("News metadata and revision classification disagree on status.")
        if self.get_news_rights_profile(metadata.rights_profile_id) is None:
            raise ValueError("News metadata references a missing rights profile.")
        for outcome in (created_outcome, reused_outcome):
            metadata_artifacts = tuple(
                artifact
                for artifact in outcome.output_artifacts
                if artifact.kind is ProcessingArtifactKind.NEWS_REPRESENTATION_METADATA
            )
            if len(metadata_artifacts) != 1 or metadata_artifacts[0].artifact_id != metadata.id:
                raise ValueError("Processing outcome news metadata does not match the bundle.")
        self._connection.execute("SAVEPOINT news_representation_processing")
        try:
            self._validate_processing_task_binding(
                expected_task_fingerprint_id=expected_task_fingerprint_id,
                bundle=bundle,
                created_outcome=created_outcome,
                reused_outcome=reused_outcome,
            )
            outcome = self.commit_document_representation_bundle(bundle)
            self.save_news_representation_metadata(metadata)
            if outcome.disposition is BundleCommitDisposition.CREATED:
                self.save_provenance_activity(created_provenance_activity)
                self.append_processing_attempt_outcome(created_outcome)
            else:
                self.append_processing_attempt_outcome(reused_outcome)
        except Exception:
            self._connection.execute("ROLLBACK TO SAVEPOINT news_representation_processing")
            self._connection.execute("RELEASE SAVEPOINT news_representation_processing")
            raise
        self._connection.execute("RELEASE SAVEPOINT news_representation_processing")
        return outcome

    def _validate_processing_task_binding(
        self,
        *,
        expected_task_fingerprint_id: str,
        bundle: DocumentRepresentationBundle,
        created_outcome: ProcessingAttemptOutcome,
        reused_outcome: ProcessingAttemptOutcome,
    ) -> None:
        representation = bundle.representation
        if created_outcome.attempt_id != reused_outcome.attempt_id:
            raise ValueError("Created and reused outcomes must belong to the same attempt.")
        if representation.processing_task_fingerprint_id != expected_task_fingerprint_id:
            raise ValueError("Representation does not belong to the expected processing task.")
        if representation.id != deterministic_representation_id(expected_task_fingerprint_id):
            raise ValueError(
                "Representation ID is not deterministic for the expected processing task."
            )
        for outcome in (created_outcome, reused_outcome):
            attempt = self.get_processing_attempt(outcome.attempt_id)
            if attempt is None or attempt.task_fingerprint_id != expected_task_fingerprint_id:
                raise ValueError("Processing outcome attempt does not belong to the expected task.")
            representation_artifacts = tuple(
                artifact
                for artifact in outcome.output_artifacts
                if artifact.kind.value == "document_representation"
            )
            if len(representation_artifacts) != 1 or (
                representation_artifacts[0].artifact_id != representation.id
            ):
                raise ValueError(
                    "Processing outcome representation artifact does not match the bundle."
                )

    def _commit_validated_document_representation_bundle(
        self, bundle: DocumentRepresentationBundle
    ) -> BundleCommitOutcome:
        existing_representation = self.get_document_representation(bundle.representation.id)
        if existing_representation is not None:
            try:
                existing_bundle = self.get_document_representation_bundle(bundle.representation.id)
            except RuntimeError as exc:
                raise ImmutableRecordConflict(
                    "DocumentRepresentationBundle",
                    bundle.representation.id,
                    "partial",
                    _bundle_digest(bundle),
                ) from exc
            if existing_bundle is None:
                raise RuntimeError(
                    "Existing DocumentRepresentation disappeared during bundle commit."
                )
            if _same_representation_bundle(existing_bundle, bundle):
                return BundleCommitOutcome(BundleCommitDisposition.REUSED, bundle.representation.id)
            if (
                existing_bundle.representation.canonical_output_digest
                != bundle.representation.canonical_output_digest
            ):
                raise NonDeterministicParserOutputConflict(
                    bundle.representation.id,
                    existing_bundle.representation.canonical_output_digest,
                    bundle.representation.canonical_output_digest,
                )
            raise ImmutableRecordConflict(
                "DocumentRepresentationBundle",
                bundle.representation.id,
                _bundle_digest(existing_bundle),
                _bundle_digest(bundle),
            )
        if self._representation_children_exist(bundle.representation.id):
            raise ImmutableRecordConflict(
                "DocumentRepresentationBundle",
                bundle.representation.id,
                "partial",
                _bundle_digest(bundle),
            )
        self.save_document_representation(bundle.representation)
        for view in bundle.text_views:
            self.save_text_view(view)
        for node in bundle.nodes:
            self.save_document_node(node)
        for region in bundle.source_regions:
            self.save_source_region(region)
        for edge in bundle.edges:
            self.save_document_edge(edge)
        for table in bundle.tables:
            self.save_document_table(table)
        for fragment in bundle.table_fragments:
            self.save_document_table_fragment(fragment)
        for row in bundle.table_rows:
            self.save_document_table_row(row)
        for cell in bundle.table_cells:
            self.save_document_table_cell(cell)
        for annotation in bundle.table_annotations:
            self.save_document_table_annotation(annotation)
        for reference in bundle.references:
            self.save_document_reference(reference)
        for selector in bundle.source_selectors:
            self.save_document_source_selector(selector)
        self.save_parse_quality_report(bundle.quality_report)
        return BundleCommitOutcome(BundleCommitDisposition.CREATED, bundle.representation.id)

    def _representation_children_exist(self, representation_id: str) -> bool:
        return any(
            (
                self.list_text_views_for_representation(representation_id),
                self.list_document_nodes_for_representation(representation_id),
                self.list_document_edges_for_representation(representation_id),
                self.list_source_regions_for_representation(representation_id),
                self.list_document_tables_for_representation(representation_id),
                self.list_document_table_fragments_for_representation(representation_id),
                self.list_document_table_rows_for_representation(representation_id),
                self.list_document_table_cells_for_representation(representation_id),
                self.list_document_table_annotations_for_representation(representation_id),
                self.list_document_references_for_representation(representation_id),
                self.list_document_source_selectors_for_representation(representation_id),
                self.list_parse_quality_reports_for_representation(representation_id),
            )
        )

    def save_text_view(self, record: TextView) -> None:
        self._save(TEXT_VIEW_SPEC, record)

    def get_text_view(self, record_id: str) -> TextView | None:
        return self._get(TEXT_VIEW_SPEC, record_id)

    def list_text_views(self) -> tuple[TextView, ...]:
        return self._list(TEXT_VIEW_SPEC)

    def list_text_views_for_representation(self, representation_id: str) -> tuple[TextView, ...]:
        return self._list_for_owner(TEXT_VIEW_SPEC, "representation_id", representation_id)

    def save_document_node(self, record: DocumentNode) -> None:
        self._save(DOCUMENT_NODE_SPEC, record)

    def get_document_node(self, record_id: str) -> DocumentNode | None:
        return self._get(DOCUMENT_NODE_SPEC, record_id)

    def list_document_nodes(self) -> tuple[DocumentNode, ...]:
        return self._list(DOCUMENT_NODE_SPEC)

    def list_document_nodes_for_representation(
        self, representation_id: str
    ) -> tuple[DocumentNode, ...]:
        return self._list_for_owner(DOCUMENT_NODE_SPEC, "representation_id", representation_id)

    def save_document_edge(self, record: DocumentEdge) -> None:
        self._save(DOCUMENT_EDGE_SPEC, record)

    def get_document_edge(self, record_id: str) -> DocumentEdge | None:
        return self._get(DOCUMENT_EDGE_SPEC, record_id)

    def list_document_edges(self) -> tuple[DocumentEdge, ...]:
        return self._list(DOCUMENT_EDGE_SPEC)

    def list_document_edges_for_representation(
        self, representation_id: str
    ) -> tuple[DocumentEdge, ...]:
        return self._list_for_owner(DOCUMENT_EDGE_SPEC, "representation_id", representation_id)

    def save_source_region(self, record: SourceRegion) -> None:
        self._save(SOURCE_REGION_SPEC, record)

    def get_source_region(self, record_id: str) -> SourceRegion | None:
        return self._get(SOURCE_REGION_SPEC, record_id)

    def list_source_regions(self) -> tuple[SourceRegion, ...]:
        return self._list(SOURCE_REGION_SPEC)

    def list_source_regions_for_representation(
        self, representation_id: str
    ) -> tuple[SourceRegion, ...]:
        return self._list_for_owner(SOURCE_REGION_SPEC, "representation_id", representation_id)

    def save_document_table(self, record: DocumentTable) -> None:
        self._save(DOCUMENT_TABLE_SPEC, record)

    def list_document_tables_for_representation(
        self, representation_id: str
    ) -> tuple[DocumentTable, ...]:
        return self._list_for_owner(DOCUMENT_TABLE_SPEC, "representation_id", representation_id)

    def save_document_table_fragment(self, record: DocumentTableFragment) -> None:
        self._save(DOCUMENT_TABLE_FRAGMENT_SPEC, record)

    def list_document_table_fragments_for_representation(
        self, representation_id: str
    ) -> tuple[DocumentTableFragment, ...]:
        return self._list_for_owner(
            DOCUMENT_TABLE_FRAGMENT_SPEC, "representation_id", representation_id
        )

    def save_document_table_row(self, record: DocumentTableRow) -> None:
        self._save(DOCUMENT_TABLE_ROW_SPEC, record)

    def list_document_table_rows_for_representation(
        self, representation_id: str
    ) -> tuple[DocumentTableRow, ...]:
        return self._list_for_owner(DOCUMENT_TABLE_ROW_SPEC, "representation_id", representation_id)

    def save_document_table_cell(self, record: DocumentTableCell) -> None:
        self._save(DOCUMENT_TABLE_CELL_SPEC, record)

    def list_document_table_cells_for_representation(
        self, representation_id: str
    ) -> tuple[DocumentTableCell, ...]:
        return self._list_for_owner(
            DOCUMENT_TABLE_CELL_SPEC, "representation_id", representation_id
        )

    def save_document_table_annotation(self, record: DocumentTableAnnotation) -> None:
        self._save(DOCUMENT_TABLE_ANNOTATION_SPEC, record)

    def list_document_table_annotations_for_representation(
        self, representation_id: str
    ) -> tuple[DocumentTableAnnotation, ...]:
        return self._list_for_owner(
            DOCUMENT_TABLE_ANNOTATION_SPEC, "representation_id", representation_id
        )

    def save_document_reference(self, record: DocumentReference) -> None:
        self._save(DOCUMENT_REFERENCE_SPEC, record)

    def list_document_references_for_representation(
        self, representation_id: str
    ) -> tuple[DocumentReference, ...]:
        return self._list_for_owner(DOCUMENT_REFERENCE_SPEC, "representation_id", representation_id)

    def save_document_source_selector(self, record: DocumentSourceSelector) -> None:
        self._save(DOCUMENT_SOURCE_SELECTOR_SPEC, record)

    def list_document_source_selectors_for_representation(
        self, representation_id: str
    ) -> tuple[DocumentSourceSelector, ...]:
        return self._list_for_owner(
            DOCUMENT_SOURCE_SELECTOR_SPEC, "representation_id", representation_id
        )

    def save_parse_quality_report(self, record: ParseQualityReport) -> None:
        self._save(PARSE_QUALITY_REPORT_SPEC, record)

    def get_parse_quality_report(self, record_id: str) -> ParseQualityReport | None:
        return self._get(PARSE_QUALITY_REPORT_SPEC, record_id)

    def list_parse_quality_reports(self) -> tuple[ParseQualityReport, ...]:
        return self._list(PARSE_QUALITY_REPORT_SPEC)

    def list_parse_quality_reports_for_representation(
        self, representation_id: str
    ) -> tuple[ParseQualityReport, ...]:
        return self._list_for_owner(
            PARSE_QUALITY_REPORT_SPEC, "representation_id", representation_id
        )

    def get_pdf_preflight_report(self, record_id: str) -> PdfPreflightReport | None:
        return self._get(PDF_PREFLIGHT_REPORT_SPEC, record_id)

    def find_latest_complete_pdf_preflight_report_for_task(
        self, task_fingerprint_id: str
    ) -> PdfPreflightReport | None:
        row = self._connection.execute(
            """
            SELECT reports.payload_json
            FROM pdf_preflight_reports AS reports
            JOIN processing_attempts AS attempts
              ON attempts.id = reports.processing_attempt_id
            WHERE reports.processing_task_fingerprint_id = ?
              AND json_extract(
                    reports.payload_json,
                    '$.page_inventory_disposition'
                  ) = 'complete'
            ORDER BY attempts.started_at DESC, attempts.id DESC
            LIMIT 1
            """,
            (task_fingerprint_id,),
        ).fetchone()
        return PdfPreflightReport.model_validate_json(str(row[0])) if row is not None else None

    def list_pdf_page_inventory_for_report(
        self, preflight_report_id: str
    ) -> tuple[PdfPageInventory, ...]:
        records = self._list_for_owner(
            PDF_PAGE_INVENTORY_SPEC, "preflight_report_id", preflight_report_id
        )
        return tuple(sorted(records, key=lambda record: record.page_index))

    def list_pdf_page_extraction_statuses_for_report(
        self, preflight_report_id: str
    ) -> tuple[PdfPageExtractionStatus, ...]:
        records = self._list_for_owner(
            PDF_PAGE_EXTRACTION_STATUS_SPEC,
            "preflight_report_id",
            preflight_report_id,
        )
        return tuple(sorted(records, key=lambda record: record.page_index))

    def list_pdf_transformation_artifacts_for_report(
        self, preflight_report_id: str
    ) -> tuple[PdfTransformationArtifact, ...]:
        records = self._list_for_owner(
            PDF_TRANSFORMATION_ARTIFACT_SPEC,
            "preflight_report_id",
            preflight_report_id,
        )
        by_id = {record.id: record for record in records}
        report = self.get_pdf_preflight_report(preflight_report_id)
        if report is None:
            return ()
        return tuple(by_id[record_id] for record_id in report.transformation_artifact_ids)

    def get_pdf_page_accounting_bundle(
        self, preflight_report_id: str
    ) -> PdfPageAccountingBundle | None:
        report = self.get_pdf_preflight_report(preflight_report_id)
        if report is None:
            return None
        transformations = self.list_pdf_transformation_artifacts_for_report(report.id)
        output_blob_ids = pdf_transformation_output_blob_ids(transformations)
        transformation_blobs = tuple(
            blob for blob_id in output_blob_ids if (blob := self.get_raw_blob(blob_id)) is not None
        )
        if len(transformation_blobs) != len(output_blob_ids):
            raise RuntimeError("PDF transformation artifact output RawBlob is missing.")
        return PdfPageAccountingBundle(
            preflight_report=report,
            page_inventory=self.list_pdf_page_inventory_for_report(report.id),
            page_extraction_statuses=self.list_pdf_page_extraction_statuses_for_report(report.id),
            transformation_artifacts=transformations,
            transformation_blobs=transformation_blobs,
        )

    def commit_pdf_document_processing(
        self,
        *,
        expected_task_fingerprint_id: str,
        bundle: DocumentRepresentationBundle,
        page_accounting: PdfPageAccountingBundle,
        created_provenance_activity: ProvenanceActivity,
        created_outcome: ProcessingAttemptOutcome,
        reused_outcome: ProcessingAttemptOutcome,
    ) -> BundleCommitOutcome:
        self._connection.execute("SAVEPOINT pdf_document_processing")
        try:
            self._validate_pdf_page_accounting_binding(
                expected_task_fingerprint_id=expected_task_fingerprint_id,
                representation_id=bundle.representation.id,
                page_accounting=page_accounting,
                created_outcome=created_outcome,
                reused_outcome=reused_outcome,
            )
            self._validate_processing_task_binding(
                expected_task_fingerprint_id=expected_task_fingerprint_id,
                bundle=bundle,
                created_outcome=created_outcome,
                reused_outcome=reused_outcome,
            )
            representation_outcome = self.commit_document_representation_bundle(bundle)
            self._require_committed_pdf_page_accounting(page_accounting)
            if representation_outcome.disposition is BundleCommitDisposition.CREATED:
                self.save_provenance_activity(created_provenance_activity)
                self.append_processing_attempt_outcome(created_outcome)
            else:
                self.append_processing_attempt_outcome(reused_outcome)
        except Exception:
            self._connection.execute("ROLLBACK TO SAVEPOINT pdf_document_processing")
            self._connection.execute("RELEASE SAVEPOINT pdf_document_processing")
            raise
        self._connection.execute("RELEASE SAVEPOINT pdf_document_processing")
        return representation_outcome

    def commit_blocked_pdf_processing(
        self,
        *,
        expected_task_fingerprint_id: str,
        page_accounting: PdfPageAccountingBundle,
        created_provenance_activity: ProvenanceActivity,
        created_outcome: ProcessingAttemptOutcome,
        reused_outcome: ProcessingAttemptOutcome,
    ) -> BundleCommitDisposition:
        self._connection.execute("SAVEPOINT blocked_pdf_processing")
        try:
            self._validate_pdf_page_accounting_binding(
                expected_task_fingerprint_id=expected_task_fingerprint_id,
                representation_id=None,
                page_accounting=page_accounting,
                created_outcome=created_outcome,
                reused_outcome=reused_outcome,
            )
            self._require_committed_pdf_page_accounting(page_accounting)
            if self.get_provenance_activity(created_provenance_activity.id) is None:
                self.save_provenance_activity(created_provenance_activity)
                self.append_processing_attempt_outcome(created_outcome)
                disposition = BundleCommitDisposition.CREATED
            else:
                self.append_processing_attempt_outcome(reused_outcome)
                disposition = BundleCommitDisposition.REUSED
        except Exception:
            self._connection.execute("ROLLBACK TO SAVEPOINT blocked_pdf_processing")
            self._connection.execute("RELEASE SAVEPOINT blocked_pdf_processing")
            raise
        self._connection.execute("RELEASE SAVEPOINT blocked_pdf_processing")
        return disposition

    def commit_pdf_page_accounting(
        self, page_accounting: PdfPageAccountingBundle
    ) -> tuple[BundleCommitDisposition, PdfPageAccountingBundle]:
        """Durably preserve the source-page denominator before representation publication."""
        result = self._commit_pdf_page_accounting(page_accounting)
        self._connection.commit()
        return result

    def _require_committed_pdf_page_accounting(
        self, page_accounting: PdfPageAccountingBundle
    ) -> None:
        existing = self.get_pdf_page_accounting_bundle(page_accounting.preflight_report.id)
        if existing is None:
            raise ValueError("PDF representation commit requires durable page accounting.")
        if existing != page_accounting:
            raise ImmutableRecordConflict(
                "PdfPageAccountingBundle",
                page_accounting.preflight_report.id,
                hashlib.sha256(canonical_record_json(existing).encode()).hexdigest(),
                hashlib.sha256(canonical_record_json(page_accounting).encode()).hexdigest(),
            )

    def _commit_pdf_page_accounting(
        self, page_accounting: PdfPageAccountingBundle
    ) -> tuple[BundleCommitDisposition, PdfPageAccountingBundle]:
        validated = PdfPageAccountingBundle.model_validate(page_accounting.model_dump())
        existing = self.get_pdf_page_accounting_bundle(validated.preflight_report.id)
        if existing is not None:
            if existing == validated:
                return BundleCommitDisposition.REUSED, existing
            raise ImmutableRecordConflict(
                "PdfPageAccountingBundle",
                validated.preflight_report.id,
                hashlib.sha256(canonical_record_json(existing).encode()).hexdigest(),
                hashlib.sha256(canonical_record_json(validated).encode()).hexdigest(),
            )
        self._save(PDF_PREFLIGHT_REPORT_SPEC, validated.preflight_report)
        for page in validated.page_inventory:
            self._save(PDF_PAGE_INVENTORY_SPEC, page)
        committed_blobs: list[RawBlob] = []
        for blob in validated.transformation_blobs:
            # The report insert already acquired the SQLite writer. Preserve the
            # first publication time and compare all other fields in the immutable save.
            existing_blob = self.get_raw_blob(blob.id)
            if existing_blob is not None:
                blob = blob.model_copy(update={"created_at": existing_blob.created_at})
            self.save_raw_blob(blob)
            committed_blobs.append(blob)
        for artifact in validated.transformation_artifacts:
            self._save(PDF_TRANSFORMATION_ARTIFACT_SPEC, artifact)
        for status in validated.page_extraction_statuses:
            self._save(PDF_PAGE_EXTRACTION_STATUS_SPEC, status)
        return BundleCommitDisposition.CREATED, validated.model_copy(
            update={"transformation_blobs": tuple(committed_blobs)}
        )

    def _validate_pdf_page_accounting_binding(
        self,
        *,
        expected_task_fingerprint_id: str,
        representation_id: str | None,
        page_accounting: PdfPageAccountingBundle,
        created_outcome: ProcessingAttemptOutcome,
        reused_outcome: ProcessingAttemptOutcome,
    ) -> None:
        report = page_accounting.preflight_report
        if report.processing_task_fingerprint_id != expected_task_fingerprint_id:
            raise ValueError("PDF preflight report does not belong to the expected task.")
        if created_outcome.attempt_id != reused_outcome.attempt_id:
            raise ValueError("Created and reused PDF outcomes must belong to one attempt.")
        attempt = self.get_processing_attempt(created_outcome.attempt_id)
        if attempt is None or attempt.task_fingerprint_id != expected_task_fingerprint_id:
            raise ValueError("PDF processing outcome attempt does not belong to the task.")
        if report.processing_attempt_id != attempt.id:
            raise ValueError("PDF preflight report does not belong to the processing attempt.")
        for outcome in (created_outcome, reused_outcome):
            report_refs = tuple(
                artifact
                for artifact in outcome.output_artifacts
                if artifact.kind.value == "pdf_preflight_report"
            )
            if len(report_refs) != 1 or report_refs[0].artifact_id != report.id:
                raise ValueError("PDF processing outcome must reference its preflight report.")
        del representation_id

    def save_raw_blob(self, record: RawBlob) -> None:
        self._save(RAW_BLOB_SPEC, record)

    def get_raw_blob(self, record_id: str) -> RawBlob | None:
        return self._get(RAW_BLOB_SPEC, record_id)

    def list_raw_blobs(self) -> tuple[RawBlob, ...]:
        return self._list(RAW_BLOB_SPEC)

    def save_source_capture(self, record: SourceCapture) -> None:
        self._save(SOURCE_CAPTURE_SPEC, record)

    def get_source_capture(self, record_id: str) -> SourceCapture | None:
        return self._get(SOURCE_CAPTURE_SPEC, record_id)

    def list_source_captures(self) -> tuple[SourceCapture, ...]:
        return self._list(SOURCE_CAPTURE_SPEC)

    def save_capture_document_resolution(self, record: CaptureDocumentResolution) -> None:
        self._save(CAPTURE_DOCUMENT_RESOLUTION_SPEC, record)

    def get_capture_document_resolution(self, record_id: str) -> CaptureDocumentResolution | None:
        return self._get(CAPTURE_DOCUMENT_RESOLUTION_SPEC, record_id)

    def list_capture_document_resolutions(self) -> tuple[CaptureDocumentResolution, ...]:
        return self._list(CAPTURE_DOCUMENT_RESOLUTION_SPEC)

    def save_document_revision_relation(self, record: DocumentRevisionRelation) -> None:
        self._save(DOCUMENT_REVISION_RELATION_SPEC, record)

    def get_document_revision_relation(self, record_id: str) -> DocumentRevisionRelation | None:
        return self._get(DOCUMENT_REVISION_RELATION_SPEC, record_id)

    def list_document_revision_relations(self) -> tuple[DocumentRevisionRelation, ...]:
        return self._list(DOCUMENT_REVISION_RELATION_SPEC)

    def save_source_lineage_relation(self, record: SourceLineageRelation) -> None:
        self._save(SOURCE_LINEAGE_RELATION_SPEC, record)

    def get_source_lineage_relation(self, record_id: str) -> SourceLineageRelation | None:
        return self._get(SOURCE_LINEAGE_RELATION_SPEC, record_id)

    def list_source_lineage_relations(self) -> tuple[SourceLineageRelation, ...]:
        return self._list(SOURCE_LINEAGE_RELATION_SPEC)

    def list_document_revision_relations_from(
        self, document_id: str
    ) -> tuple[DocumentRevisionRelation, ...]:
        return self._list_for_owner(
            DOCUMENT_REVISION_RELATION_SPEC, "earlier_document_id", document_id
        )

    def list_document_revision_relations_to(
        self, document_id: str
    ) -> tuple[DocumentRevisionRelation, ...]:
        return self._list_for_owner(
            DOCUMENT_REVISION_RELATION_SPEC, "later_document_id", document_id
        )

    def save_news_rights_profile(self, record: NewsRightsProfile) -> None:
        self._save(NEWS_RIGHTS_PROFILE_SPEC, record)

    def get_news_rights_profile(self, record_id: str) -> NewsRightsProfile | None:
        return self._get(NEWS_RIGHTS_PROFILE_SPEC, record_id)

    def save_news_delivery_envelope_artifact(self, record: NewsDeliveryEnvelopeArtifact) -> None:
        capture = self.get_source_capture(record.capture_id)
        blob = self.get_raw_blob(record.blob_id)
        if capture is None or blob is None or blob.digest != record.envelope_digest:
            raise ValueError("News delivery envelope references mismatched capture or blob state.")
        self._save(NEWS_DELIVERY_ENVELOPE_ARTIFACT_SPEC, record)

    def get_news_delivery_envelope_for_capture(
        self, capture_id: str
    ) -> NewsDeliveryEnvelopeArtifact | None:
        records = self._list_for_owner(
            NEWS_DELIVERY_ENVELOPE_ARTIFACT_SPEC, "capture_id", capture_id
        )
        if len(records) > 1:
            raise RuntimeError("SourceCapture has multiple news delivery envelopes.")
        return records[0] if records else None

    def save_news_revision_classification(self, record: NewsRevisionClassification) -> None:
        document = self.get_document(record.document_id)
        source = self.get_source(record.source_id)
        profile = self.get_news_rights_profile(record.rights_profile_id)
        if document is None or source is None or profile is None:
            raise ValueError("News revision references missing authoritative records.")
        if document.source_id != source.id or document.content_sha256 != record.content_digest:
            raise ValueError("News revision disagrees with its Document or Source.")
        if document.version_kind is not record.generic_kind:
            raise ValueError("News revision kind disagrees with its Document.")
        if (
            source.provider_namespace != record.provider_namespace
            or source.provider_item_id != record.provider_item_id
            or profile.provider_namespace != record.provider_namespace
        ):
            raise ValueError("News revision provider identity is inconsistent.")
        if record.previous_document_id is not None:
            previous = self.get_document(record.previous_document_id)
            if previous is None or previous.source_id != source.id:
                raise ValueError("News revision predecessor does not belong to its Source.")
        self._save(NEWS_REVISION_CLASSIFICATION_SPEC, record)

    def get_news_revision_classification(self, record_id: str) -> NewsRevisionClassification | None:
        return self._get(NEWS_REVISION_CLASSIFICATION_SPEC, record_id)

    def find_news_revision(
        self, provider_namespace: str, provider_item_id: str, provider_version: str
    ) -> NewsRevisionClassification | None:
        row = self._connection.execute(
            """
            SELECT payload_json FROM news_revision_classifications
            WHERE provider_namespace = ? AND provider_item_id = ? AND provider_version = ?
            """,
            (provider_namespace, provider_item_id, provider_version),
        ).fetchone()
        return (
            NewsRevisionClassification.model_validate_json(str(row[0])) if row is not None else None
        )

    def list_news_revisions_for_source(
        self, source_id: str
    ) -> tuple[NewsRevisionClassification, ...]:
        records = self._list_for_owner(NEWS_REVISION_CLASSIFICATION_SPEC, "source_id", source_id)
        return tuple(sorted(records, key=lambda item: (item.normalized_version_key, item.id)))

    def save_news_representation_metadata(self, record: NewsRepresentationMetadata) -> None:
        representation = self.get_document_representation(record.representation_id)
        classification = self.get_news_revision_classification(record.revision_classification_id)
        if representation is None or classification is None:
            raise ValueError("News representation metadata references missing authority.")
        if (
            representation.document_id != record.document_id
            or classification.document_id != record.document_id
            or classification.rights_profile_id != record.rights_profile_id
            or classification.provider_status != record.provider_status
            or representation.parser_name != record.adapter_name
            or representation.parser_version != record.adapter_version
        ):
            raise ValueError("News representation metadata disagrees with authoritative records.")
        self._save(NEWS_REPRESENTATION_METADATA_SPEC, record)

    def get_news_representation_metadata(
        self, representation_id: str
    ) -> NewsRepresentationMetadata | None:
        records = self._list_for_owner(
            NEWS_REPRESENTATION_METADATA_SPEC, "representation_id", representation_id
        )
        if len(records) > 1:
            raise RuntimeError("DocumentRepresentation has multiple news metadata records.")
        return records[0] if records else None

    def save_evidence_target(self, record: EvidenceTarget) -> None:
        self._save(EVIDENCE_TARGET_SPEC, record)

    def get_evidence_target(self, record_id: str) -> EvidenceTarget | None:
        return self._get(EVIDENCE_TARGET_SPEC, record_id)

    def list_evidence_targets(self) -> tuple[EvidenceTarget, ...]:
        return self._list(EVIDENCE_TARGET_SPEC)

    def save_identity_occurrence(self, record: IdentityOccurrence) -> None:
        self._save(IDENTITY_OCCURRENCE_SPEC, record)

    def get_identity_occurrence(self, record_id: str) -> IdentityOccurrence | None:
        return self._get(IDENTITY_OCCURRENCE_SPEC, record_id)

    def list_identity_occurrences(self) -> tuple[IdentityOccurrence, ...]:
        return self._list(IDENTITY_OCCURRENCE_SPEC)

    def list_identity_occurrences_for_evidence(
        self, evidence_target_id: str
    ) -> tuple[IdentityOccurrence, ...]:
        rows = self._connection.execute(
            "SELECT payload_json FROM identity_occurrences "
            "WHERE json_extract(payload_json, '$.evidence_target_id') = ? ORDER BY id",
            (evidence_target_id,),
        )
        return tuple(IdentityOccurrence.model_validate_json(row[0]) for row in rows)

    def save_event_construction_review(self, record: EventConstructionReview) -> None:
        self._save(EVENT_CONSTRUCTION_REVIEW_SPEC, record)

    def get_event_construction_review(self, record_id: str) -> EventConstructionReview | None:
        return self._get(EVENT_CONSTRUCTION_REVIEW_SPEC, record_id)

    def list_event_construction_reviews(self) -> tuple[EventConstructionReview, ...]:
        return self._list(EVENT_CONSTRUCTION_REVIEW_SPEC)

    def get_event_construction_review_for_event(
        self, event_id: str
    ) -> EventConstructionReview | None:
        matches = [
            record
            for record in self._list(EVENT_CONSTRUCTION_REVIEW_SPEC)
            if record.event_id == event_id
        ]
        # An explicit renewal leaves the legacy review available by ID.
        return max(
            matches,
            key=lambda review: (
                review.reviewed_object_title_id is not None,
                review.token_artifact_sha256 is not None,
                review.id,
            ),
            default=None,
        )

    def list_identity_occurrences_for_identity(
        self, identity_id: str
    ) -> tuple[IdentityOccurrence, ...]:
        return tuple(
            record
            for record in self._list(IDENTITY_OCCURRENCE_SPEC)
            if record.identity_id == identity_id
        )

    def save_evidence_validation_attempt(self, record: EvidenceValidationAttempt) -> None:
        self._save(EVIDENCE_VALIDATION_ATTEMPT_SPEC, record)

    def get_evidence_validation_attempt(self, record_id: str) -> EvidenceValidationAttempt | None:
        return self._get(EVIDENCE_VALIDATION_ATTEMPT_SPEC, record_id)

    def list_evidence_validation_attempts(self) -> tuple[EvidenceValidationAttempt, ...]:
        return self._list(EVIDENCE_VALIDATION_ATTEMPT_SPEC)

    def save_context_manifest_artifact(self, record: ContextManifestArtifact) -> None:
        self._save(CONTEXT_MANIFEST_ARTIFACT_SPEC, record)

    def get_context_manifest_artifact(self, record_id: str) -> ContextManifestArtifact | None:
        return self._get(CONTEXT_MANIFEST_ARTIFACT_SPEC, record_id)

    def list_context_manifest_artifacts_for_representation(
        self, representation_id: str
    ) -> tuple[ContextManifestArtifact, ...]:
        return self._list_for_owner(
            CONTEXT_MANIFEST_ARTIFACT_SPEC, "representation_id", representation_id
        )

    def save_analysis_unit_artifact(self, record: AnalysisUnitArtifact) -> None:
        self._save(ANALYSIS_UNIT_ARTIFACT_SPEC, record)

    def get_analysis_unit_artifact(self, record_id: str) -> AnalysisUnitArtifact | None:
        return self._get(ANALYSIS_UNIT_ARTIFACT_SPEC, record_id)

    def save_analysis_plan_artifact(self, record: AnalysisPlanArtifact) -> None:
        self._save(ANALYSIS_PLAN_ARTIFACT_SPEC, record)

    def get_analysis_plan_artifact(self, record_id: str) -> AnalysisPlanArtifact | None:
        return self._get(ANALYSIS_PLAN_ARTIFACT_SPEC, record_id)

    def save_analysis_run(self, record: AnalysisRun) -> None:
        self._save(ANALYSIS_RUN_SPEC, record)

    def get_analysis_run(self, record_id: str) -> AnalysisRun | None:
        return self._get(ANALYSIS_RUN_SPEC, record_id)

    def commit_analysis_run_scope(
        self,
        *,
        analysis_run: AnalysisRun,
        planned_items: tuple[PlannedAnalysisItem, ...],
    ) -> None:
        """Publish one immutable AnalysisRun and its complete planned scope atomically."""
        self._connection.execute("SAVEPOINT analysis_run_scope")
        try:
            self.save_analysis_run(analysis_run)
            for record in planned_items:
                self.save_planned_analysis_item(record)
        except Exception:
            self._connection.execute("ROLLBACK TO SAVEPOINT analysis_run_scope")
            self._connection.execute("RELEASE SAVEPOINT analysis_run_scope")
            raise
        self._connection.execute("RELEASE SAVEPOINT analysis_run_scope")

    def save_planned_analysis_item(self, record: PlannedAnalysisItem) -> None:
        self._save(PLANNED_ANALYSIS_ITEM_SPEC, record)

    def list_planned_items_for_analysis_run(
        self, analysis_run_id: str
    ) -> tuple[PlannedAnalysisItem, ...]:
        return self._list_for_owner(PLANNED_ANALYSIS_ITEM_SPEC, "analysis_run_id", analysis_run_id)

    def save_analysis_item_attempt(self, record: AnalysisItemAttempt) -> None:
        self._save(ANALYSIS_ITEM_ATTEMPT_SPEC, record)

    def list_analysis_item_attempts_for_items(
        self, item_ids: tuple[str, ...]
    ) -> tuple[AnalysisItemAttempt, ...]:
        return self._list_by_ids(ANALYSIS_ITEM_ATTEMPT_SPEC, "planned_item_id", item_ids)

    def list_context_manifests_by_ids(
        self, record_ids: tuple[str, ...]
    ) -> tuple[ContextManifestArtifact, ...]:
        return self._get_by_ids(CONTEXT_MANIFEST_ARTIFACT_SPEC, record_ids)

    def list_extraction_tasks_by_ids(
        self, record_ids: tuple[str, ...]
    ) -> tuple[ExtractionTask, ...]:
        return self._get_by_ids(EXTRACTION_TASK_SPEC, record_ids)

    def list_extraction_tasks_for_manifest_ids(
        self, manifest_ids: tuple[str, ...]
    ) -> tuple[ExtractionTask, ...]:
        return self._list_by_ids(EXTRACTION_TASK_SPEC, "context_manifest_id", manifest_ids)

    def list_model_runs_by_ids(self, record_ids: tuple[str, ...]) -> tuple[ModelRun, ...]:
        return self._get_by_ids(MODEL_RUN_SPEC, record_ids)

    def list_processing_attempts_by_ids(
        self, record_ids: tuple[str, ...]
    ) -> tuple[ProcessingAttempt, ...]:
        return self._get_by_ids(PROCESSING_ATTEMPT_SPEC, record_ids)

    def commit_context_planning_outcome(
        self,
        *,
        manifest: ContextManifestArtifact,
        child_analysis_units: tuple[AnalysisUnitArtifact, ...],
    ) -> None:
        """Atomically publish a planning outcome and every split child it names."""
        self._connection.execute("SAVEPOINT context_planning_outcome")
        try:
            for child in child_analysis_units:
                self.save_analysis_unit_artifact(child)
            self.save_context_manifest_artifact(manifest)
        except Exception:
            self._connection.execute("ROLLBACK TO SAVEPOINT context_planning_outcome")
            self._connection.execute("RELEASE SAVEPOINT context_planning_outcome")
            raise
        self._connection.execute("RELEASE SAVEPOINT context_planning_outcome")

    def save_extraction_task(self, record: ExtractionTask) -> None:
        self._save(EXTRACTION_TASK_SPEC, record)

    def get_extraction_task(self, record_id: str) -> ExtractionTask | None:
        return self._get(EXTRACTION_TASK_SPEC, record_id)

    def list_extraction_tasks(self) -> tuple[ExtractionTask, ...]:
        return self._list(EXTRACTION_TASK_SPEC)

    def save_model_run(self, record: ModelRun) -> None:
        self._save(MODEL_RUN_SPEC, record)

    def get_model_run(self, record_id: str) -> ModelRun | None:
        return self._get(MODEL_RUN_SPEC, record_id)

    def list_model_runs_for_task(self, extraction_task_id: str) -> tuple[ModelRun, ...]:
        return self._list_for_owner(MODEL_RUN_SPEC, "extraction_task_id", extraction_task_id)

    def list_model_runs(self) -> tuple[ModelRun, ...]:
        return self._list(MODEL_RUN_SPEC)

    def commit_grounded_candidate_batch(
        self,
        *,
        evidence_targets: tuple[EvidenceTarget, ...],
        validation_attempts: tuple[EvidenceValidationAttempt, ...],
        provenance_activity: ProvenanceActivity,
        proposed_changes: tuple[ProposedChange, ...],
    ) -> None:
        """Commit a fully replayed candidate batch without partial publication."""
        self._connection.execute("SAVEPOINT grounded_candidate_batch")
        try:
            self._save_grounded_candidate_batch_records(
                evidence_targets=evidence_targets,
                validation_attempts=validation_attempts,
                provenance_activity=provenance_activity,
                proposed_changes=proposed_changes,
            )
        except Exception:
            self._connection.execute("ROLLBACK TO SAVEPOINT grounded_candidate_batch")
            self._connection.execute("RELEASE SAVEPOINT grounded_candidate_batch")
            raise
        self._connection.execute("RELEASE SAVEPOINT grounded_candidate_batch")

    def commit_hybrid_proposal_batch(
        self,
        *,
        provenance_activity: ProvenanceActivity,
        proposed_changes: tuple[ProposedChange, ...],
        supersessions: tuple[PendingProposalSupersession, ...] = (),
    ) -> None:
        """Commit one proposal graph and its exact replay transitions atomically."""
        self._connection.execute("SAVEPOINT hybrid_proposal_batch")
        try:
            self.save_provenance_activity(provenance_activity)
            for proposed_change in proposed_changes:
                self.save_proposed_change(proposed_change)
            for supersession in supersessions:
                if (
                    self.get_proposed_change(supersession.pending.id) != supersession.pending
                    or self.get_proposed_change(supersession.replacement.id)
                    != supersession.replacement
                ):
                    raise ValueError(
                        "Proposal replay supersession no longer matches pending/history authority."
                    )
                self.save_provenance_activity(supersession.provenance)
                self.save_proposed_change(supersession.transition)
        except Exception:
            self._connection.execute("ROLLBACK TO SAVEPOINT hybrid_proposal_batch")
            self._connection.execute("RELEASE SAVEPOINT hybrid_proposal_batch")
            raise
        self._connection.execute("RELEASE SAVEPOINT hybrid_proposal_batch")

    def commit_successful_model_run_and_candidate_batch(
        self,
        *,
        model_run: ModelRun,
        batch: GroundedCandidateBatchCommit,
    ) -> None:
        """Publish a successful run and all of its reviewable descendants as one unit."""
        self._connection.execute("SAVEPOINT successful_model_run_and_candidate_batch")
        try:
            self._save_grounded_candidate_batch_records(
                evidence_targets=batch.evidence_targets,
                validation_attempts=batch.validation_attempts,
                provenance_activity=batch.provenance_activity,
                proposed_changes=batch.proposed_changes,
                checkpoint=self._successful_model_run_publication_checkpoint,
            )
            self._successful_model_run_publication_checkpoint("BEFORE_SUCCESSFUL_MODEL_RUN")
            self.save_model_run(model_run)
            for proposed_change in batch.proposed_changes:
                self._connection.execute(
                    """
                    INSERT INTO model_run_proposed_changes (model_run_id, proposed_change_id)
                    VALUES (?, ?)
                    ON CONFLICT(model_run_id, proposed_change_id) DO NOTHING
                    """,
                    (model_run.id, proposed_change.id),
                )
            self._successful_model_run_publication_checkpoint("AFTER_SUCCESSFUL_MODEL_RUN")
            self._successful_model_run_publication_checkpoint("BEFORE_SAVEPOINT_RELEASE")
        except Exception:
            self._connection.execute(
                "ROLLBACK TO SAVEPOINT successful_model_run_and_candidate_batch"
            )
            self._connection.execute("RELEASE SAVEPOINT successful_model_run_and_candidate_batch")
            raise
        self._connection.execute("RELEASE SAVEPOINT successful_model_run_and_candidate_batch")

    def _save_grounded_candidate_batch_records(
        self,
        *,
        evidence_targets: tuple[EvidenceTarget, ...],
        validation_attempts: tuple[EvidenceValidationAttempt, ...],
        provenance_activity: ProvenanceActivity,
        proposed_changes: tuple[ProposedChange, ...],
        checkpoint: Callable[[str], None] | None = None,
    ) -> None:
        self.save_provenance_activity(provenance_activity)
        self._invoke_publication_checkpoint(checkpoint, "AFTER_PROVENANCE")
        for evidence_target in evidence_targets:
            self.save_evidence_target(evidence_target)
        self._invoke_publication_checkpoint(checkpoint, "AFTER_EVIDENCE_TARGET")
        for validation_attempt in validation_attempts:
            self.save_evidence_validation_attempt(validation_attempt)
        self._invoke_publication_checkpoint(checkpoint, "AFTER_VALIDATION_ATTEMPT")
        for proposed_change in proposed_changes:
            self.save_proposed_change(proposed_change)
            record_type = proposed_change.proposed_json.get("record_type")
            if record_type == "Organization":
                self._invoke_publication_checkpoint(checkpoint, "AFTER_ORGANIZATION_PROPOSAL")
            elif record_type == "Assertion":
                self._invoke_publication_checkpoint(checkpoint, "AFTER_ASSERTION_PROPOSAL")

    @staticmethod
    def _invoke_publication_checkpoint(checkpoint: Callable[[str], None] | None, name: str) -> None:
        if checkpoint is not None:
            checkpoint(name)

    def _successful_model_run_publication_checkpoint(self, name: str) -> None:
        """Adapter-private seam for SQLite publication-fault proofs."""

    def ensure_processing_task_fingerprint(
        self, record: ProcessingTaskFingerprint
    ) -> ImmutableCommitDisposition:
        incoming_json = canonical_record_json(record)
        cursor = self._connection.execute(
            """
            INSERT INTO processing_task_fingerprints (
              id, task_kind, document_id, blob_id, fingerprint_digest,
              build_identity_digest, processor_name, processor_version,
              processor_config_digest, policy_id, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO NOTHING
            """,
            (
                record.id,
                record.task_kind,
                record.input_document_id,
                record.input_blob_id,
                record.fingerprint_digest,
                record.build_identity_digest,
                record.processor_name,
                record.processor_version,
                record.processor_config_digest,
                record.policy_id,
                incoming_json,
            ),
        )
        if cursor.rowcount == 1:
            return ImmutableCommitDisposition.CREATED
        existing = self.get_processing_task_fingerprint(record.id)
        if existing == record:
            return ImmutableCommitDisposition.REUSED
        raise ImmutableRecordConflict(
            "ProcessingTaskFingerprint",
            record.id,
            hashlib.sha256(canonical_record_json(existing).encode()).hexdigest()
            if existing is not None
            else "missing",
            hashlib.sha256(incoming_json.encode()).hexdigest(),
        )

    def get_processing_task_fingerprint(self, record_id: str) -> ProcessingTaskFingerprint | None:
        return self._get(PROCESSING_TASK_FINGERPRINT_SPEC, record_id)

    def append_processing_attempt(self, record: ProcessingAttempt) -> None:
        self._connection.execute(
            """
            INSERT INTO processing_attempts (id, task_fingerprint_id, started_at, payload_json)
            VALUES (?, ?, ?, ?)
            """,
            (
                record.id,
                record.task_fingerprint_id,
                record.started_at.isoformat(),
                canonical_record_json(record),
            ),
        )

    def get_processing_attempt(self, record_id: str) -> ProcessingAttempt | None:
        return self._get(PROCESSING_ATTEMPT_SPEC, record_id)

    def append_processing_attempt_outcome(self, record: ProcessingAttemptOutcome) -> None:
        attempt = self.get_processing_attempt(record.attempt_id)
        if attempt is None:
            raise ValueError(f"ProcessingAttempt not found: {record.attempt_id}")
        if record.finished_at < attempt.started_at:
            raise ValueError("ProcessingAttemptOutcome cannot finish before its attempt starts.")
        if record.reused_from_attempt_id is not None:
            prior_attempt = self.get_processing_attempt(record.reused_from_attempt_id)
            prior_outcome = self.get_processing_attempt_outcome(record.reused_from_attempt_id)
            if (
                prior_attempt is None
                or prior_outcome is None
                or prior_attempt.task_fingerprint_id != attempt.task_fingerprint_id
                or prior_outcome.attempt_id != prior_attempt.id
                or prior_outcome.status is not ProcessingAttemptStatus.SUCCEEDED
                or prior_outcome.output_disposition is not OutputDisposition.CREATED
                or prior_outcome.output_artifacts != record.output_artifacts
            ):
                raise ValueError("Retained-result reuse differs from its exact prior task outcome.")
        self._validate_processing_output_references(record)
        self._connection.execute(
            """
            INSERT INTO processing_attempt_outcomes (
              id, attempt_id, status, finished_at, payload_json
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                record.id,
                record.attempt_id,
                record.status.value,
                record.finished_at.isoformat(),
                canonical_record_json(record),
            ),
        )

    def _validate_processing_output_references(self, record: ProcessingAttemptOutcome) -> None:
        table_by_kind = {
            "document_representation": "document_representations",
            "text_view": "text_views",
            "document_node": "document_nodes",
            "document_edge": "document_edges",
            "source_region": "source_regions",
            "quality_report": "parse_quality_reports",
            "provenance_activity": "provenance_activities",
            "pdf_preflight_report": "pdf_preflight_reports",
            "pdf_page_inventory": "pdf_page_inventories",
            "pdf_page_extraction_status": "pdf_page_extraction_statuses",
            "pdf_transformation_artifact": "pdf_transformation_artifacts",
            "pdf_transformation_blob": "raw_blobs",
            "news_delivery_envelope": "news_delivery_envelope_artifacts",
            "news_rights_profile": "news_rights_profiles",
            "news_revision_classification": "news_revision_classifications",
            "news_representation_metadata": "news_representation_metadata",
        }
        for artifact in record.output_artifacts:
            table_name = table_by_kind[artifact.kind.value]
            row = self._connection.execute(
                f"SELECT 1 FROM {table_name} WHERE id = ?", (artifact.artifact_id,)
            ).fetchone()
            if row is None:
                raise ValueError(
                    "ProcessingAttemptOutcome references missing output artifact: "
                    f"{artifact.kind.value}:{artifact.artifact_id}"
                )
        if record.provenance_activity_id is not None:
            provenance = self.get_provenance_activity(record.provenance_activity_id)
            if provenance is None:
                raise ValueError(
                    "ProcessingAttemptOutcome references missing ProvenanceActivity: "
                    f"{record.provenance_activity_id}"
                )

    def commit_processing_attempt_start(self) -> None:
        """Durably expose an attempt before any processor work begins."""
        self._connection.commit()

    def record_failed_processing_attempt_outcome(self, record: ProcessingAttemptOutcome) -> None:
        """Discard uncommitted output work, then durably close the attempt."""
        self._connection.rollback()
        self.append_processing_attempt_outcome(record)
        self._connection.commit()

    def get_processing_attempt_outcome(self, attempt_id: str) -> ProcessingAttemptOutcome | None:
        row = self._connection.execute(
            "SELECT payload_json FROM processing_attempt_outcomes WHERE attempt_id = ?",
            (attempt_id,),
        ).fetchone()
        return (
            ProcessingAttemptOutcome.model_validate_json(str(row[0])) if row is not None else None
        )

    def list_processing_attempts(
        self,
        fingerprint_id: str,
        *,
        after: str | None = None,
        limit: int = 100,
    ) -> tuple[ProcessingAttempt, ...]:
        if limit <= 0:
            raise ValueError("Processing attempt page limit must be positive.")
        after_attempt = self.get_processing_attempt(after) if after is not None else None
        if after is not None and after_attempt is None:
            raise ValueError(f"Processing attempt cursor not found: {after}")
        if after_attempt is not None and after_attempt.task_fingerprint_id != fingerprint_id:
            raise ValueError("Processing attempt cursor belongs to a different task fingerprint.")
        rows = self._connection.execute(
            """
            SELECT payload_json FROM processing_attempts
            WHERE task_fingerprint_id = ?
              AND (
                ? IS NULL
                OR started_at > ?
                OR (started_at = ? AND id > ?)
              )
            ORDER BY started_at, id LIMIT ?
            """,
            (
                fingerprint_id,
                after,
                after_attempt.started_at.isoformat() if after_attempt is not None else None,
                after_attempt.started_at.isoformat() if after_attempt is not None else None,
                after,
                limit,
            ),
        ).fetchall()
        return tuple(ProcessingAttempt.model_validate_json(str(row[0])) for row in rows)

    def list_open_processing_attempts(
        self,
        fingerprint_id: str,
        *,
        after: str | None = None,
        limit: int = 100,
    ) -> tuple[ProcessingAttempt, ...]:
        if limit <= 0:
            raise ValueError("Processing attempt page limit must be positive.")
        after_attempt = self.get_processing_attempt(after) if after is not None else None
        if after is not None and after_attempt is None:
            raise ValueError(f"Processing attempt cursor not found: {after}")
        if after_attempt is not None and after_attempt.task_fingerprint_id != fingerprint_id:
            raise ValueError("Processing attempt cursor belongs to a different task fingerprint.")
        rows = self._connection.execute(
            """
            SELECT attempts.payload_json FROM processing_attempts AS attempts
            LEFT JOIN processing_attempt_outcomes AS outcomes
              ON outcomes.attempt_id = attempts.id
            WHERE attempts.task_fingerprint_id = ?
              AND outcomes.attempt_id IS NULL
              AND (
                ? IS NULL
                OR attempts.started_at > ?
                OR (attempts.started_at = ? AND attempts.id > ?)
              )
            ORDER BY attempts.started_at, attempts.id LIMIT ?
            """,
            (
                fingerprint_id,
                after,
                after_attempt.started_at.isoformat() if after_attempt is not None else None,
                after_attempt.started_at.isoformat() if after_attempt is not None else None,
                after,
                limit,
            ),
        ).fetchall()
        return tuple(ProcessingAttempt.model_validate_json(str(row[0])) for row in rows)

    def _save_assertion_evidence_link(self, record: AssertionEvidenceLink) -> None:
        self._save(ASSERTION_EVIDENCE_LINK_SPEC, record)

    def get_assertion_evidence_link(self, record_id: str) -> AssertionEvidenceLink | None:
        return self._get(ASSERTION_EVIDENCE_LINK_SPEC, record_id)

    def list_assertion_evidence_links(self) -> tuple[AssertionEvidenceLink, ...]:
        return self._list(ASSERTION_EVIDENCE_LINK_SPEC)

    def save_evidence_reanchoring_relation(self, record: EvidenceReanchoringRelation) -> None:
        self._save(EVIDENCE_REANCHORING_RELATION_SPEC, record)

    def get_evidence_reanchoring_relation(
        self, record_id: str
    ) -> EvidenceReanchoringRelation | None:
        return self._get(EVIDENCE_REANCHORING_RELATION_SPEC, record_id)

    def list_evidence_reanchoring_relations(
        self,
    ) -> tuple[EvidenceReanchoringRelation, ...]:
        return self._list(EVIDENCE_REANCHORING_RELATION_SPEC)

    def save_assertion(self, record: Assertion) -> None:
        self._save(ASSERTION_SPEC, record)

    def commit_reviewed_assertion_acceptance(
        self,
        *,
        assertion: Assertion,
        evidence_links: tuple[AssertionEvidenceLink, ...],
        review_provenance: ProvenanceActivity,
        proposed_change_transition: ProposedChange,
        superseded_assertion: Assertion | None = None,
    ) -> None:
        self._connection.execute("SAVEPOINT accepted_assertion_with_evidence")
        try:
            self.save_provenance_activity(review_provenance)
            self.save_assertion(assertion)
            if superseded_assertion is not None:
                self.save_assertion(superseded_assertion)
            for evidence_link in evidence_links:
                self._save_assertion_evidence_link(evidence_link)
            self.save_proposed_change(proposed_change_transition)
        except Exception:
            self._connection.execute("ROLLBACK TO SAVEPOINT accepted_assertion_with_evidence")
            self._connection.execute("RELEASE SAVEPOINT accepted_assertion_with_evidence")
            raise
        self._connection.execute("RELEASE SAVEPOINT accepted_assertion_with_evidence")

    def get_assertion(self, record_id: str) -> Assertion | None:
        return self._get(ASSERTION_SPEC, record_id)

    def list_assertions(self) -> tuple[Assertion, ...]:
        return self._list(ASSERTION_SPEC)

    def save_relationship(self, record: Relationship) -> None:
        self._save(RELATIONSHIP_SPEC, record)

    def get_relationship(self, record_id: str) -> Relationship | None:
        return self._get(RELATIONSHIP_SPEC, record_id)

    def list_relationships(self) -> tuple[Relationship, ...]:
        return self._list(RELATIONSHIP_SPEC)

    def save_outcome(self, record: Outcome) -> None:
        self._save(OUTCOME_SPEC, record)

    def get_outcome(self, record_id: str) -> Outcome | None:
        return self._get(OUTCOME_SPEC, record_id)

    def list_outcomes(self) -> tuple[Outcome, ...]:
        return self._list(OUTCOME_SPEC)

    def save_argument_edge(self, record: ArgumentEdge) -> None:
        self._save(ARGUMENT_EDGE_SPEC, record)

    def get_argument_edge(self, record_id: str) -> ArgumentEdge | None:
        return self._get(ARGUMENT_EDGE_SPEC, record_id)

    def list_argument_edges(self) -> tuple[ArgumentEdge, ...]:
        return self._list(ARGUMENT_EDGE_SPEC)

    def save_provenance_activity(self, record: ProvenanceActivity) -> None:
        self._save(PROVENANCE_ACTIVITY_SPEC, record)

    def get_provenance_activity(self, record_id: str) -> ProvenanceActivity | None:
        return self._get(PROVENANCE_ACTIVITY_SPEC, record_id)

    def list_provenance_activities(self) -> tuple[ProvenanceActivity, ...]:
        return self._list(PROVENANCE_ACTIVITY_SPEC)

    def list_provenance_activities_for_input(
        self, record_id: str
    ) -> tuple[ProvenanceActivity, ...]:
        """Read only activities explicitly naming this record as an input."""
        rows = self._connection.execute(
            """
            SELECT activity.payload_json FROM provenance_activities AS activity
            WHERE EXISTS (
                SELECT 1 FROM json_each(activity.payload_json, '$.input_ids')
                WHERE value = ?
            )
            ORDER BY activity.id
            """,
            (record_id,),
        ).fetchall()
        return tuple(ProvenanceActivity.model_validate_json(str(row[0])) for row in rows)

    def list_provenance_activities_by_ids(
        self, record_ids: tuple[str, ...]
    ) -> tuple[ProvenanceActivity, ...]:
        return self._get_by_ids(PROVENANCE_ACTIVITY_SPEC, record_ids)

    def get_review_patch_decision_receipt(
        self, record_id: str
    ) -> ReviewPatchDecisionReceipt | None:
        try:
            return self._get(REVIEW_PATCH_DECISION_SPEC, record_id)
        except sqlite3.OperationalError as error:
            if "no such table: review_patch_decision_receipts" in str(error):
                raise ValueError(
                    "Review commit requires Ledger migration 016; run ledger init."
                ) from error
            raise

    def save_review_patch_decision_receipt(self, receipt: ReviewPatchDecisionReceipt) -> None:
        self._save(REVIEW_PATCH_DECISION_SPEC, receipt)

    def list_review_patch_decision_receipts(self) -> tuple[ReviewPatchDecisionReceipt, ...]:
        return self._list(REVIEW_PATCH_DECISION_SPEC)

    def save_proposed_change(self, record: ProposedChange) -> None:
        self._save(PROPOSED_CHANGE_SPEC, record)

    def get_proposed_change(self, record_id: str) -> ProposedChange | None:
        return self._get(PROPOSED_CHANGE_SPEC, record_id)

    def list_proposed_changes(self) -> tuple[ProposedChange, ...]:
        return self._list(PROPOSED_CHANGE_SPEC)

    def list_proposed_changes_for_stable_labels(
        self, stable_labels: tuple[str, ...]
    ) -> tuple[ProposedChange, ...]:
        """Load proposals with the requested labels in their current proposed bodies."""
        if not stable_labels:
            return ()
        rows = self._connection.execute(
            """
            SELECT payload_json FROM proposed_changes
            WHERE json_extract(payload_json, '$.proposed_json.stable_label')
                  IN (SELECT value FROM json_each(?))
            ORDER BY id
            """,
            (json.dumps(stable_labels),),
        ).fetchall()
        return tuple(ProposedChange.model_validate_json(str(row[0])) for row in rows)

    def list_proposed_changes_for_event_mentions(
        self, event_mention_ids: tuple[str, ...]
    ) -> tuple[ProposedChange, ...]:
        """Load only proposals for exact source EventMention occurrences, never by name."""
        if not event_mention_ids:
            return ()
        rows = self._connection.execute(
            """
            SELECT payload_json FROM proposed_changes
            WHERE json_extract(payload_json, '$.proposed_json.record_type') = 'Event'
              AND json_array_length(
                  json_extract(payload_json, '$.proposed_json.record.mentions')
              ) = 1
              AND json_extract(payload_json, '$.proposed_json.record.mentions[0].id')
                  IN (SELECT value FROM json_each(?))
            ORDER BY id
            """,
            (json.dumps(event_mention_ids),),
        ).fetchall()
        return tuple(ProposedChange.model_validate_json(str(row[0])) for row in rows)

    def list_proposed_changes_for_quoted_review(self, review_id: str) -> tuple[ProposedChange, ...]:
        """Find quoted Assertion proposals even when recomposition changes the Assertion ID."""
        rows = self._connection.execute(
            """
            SELECT payload_json FROM proposed_changes
            WHERE json_extract(payload_json, '$.proposed_json.record_type') = 'Assertion'
                AND json_extract(
                    payload_json, '$.proposed_json.record.qualifiers.quoted_value_review_id'
                ) = ?
            ORDER BY id
            """,
            (review_id,),
        )
        return tuple(ProposedChange.model_validate_json(str(row[0])) for row in rows)

    def list_proposed_changes_for_model_run(self, model_run_id: str) -> tuple[ProposedChange, ...]:
        """Return proposals whose creating activity explicitly names one run.

        The immutable relation is created atomically with successful model-run
        publication.  This keeps the reconciliation read index-targeted.
        """
        rows = self._connection.execute(
            """
            SELECT proposed.payload_json
            FROM model_run_proposed_changes AS link
            JOIN proposed_changes AS proposed ON proposed.id = link.proposed_change_id
            WHERE link.model_run_id = ?
            ORDER BY link.proposed_change_id
            """,
            (model_run_id,),
        ).fetchall()
        return tuple(ProposedChange.model_validate_json(str(row[0])) for row in rows)

    def save_briefing(self, record: Briefing) -> None:
        self._save(BRIEFING_SPEC, record)

    def get_briefing(self, record_id: str) -> Briefing | None:
        return self._get(BRIEFING_SPEC, record_id)

    def list_briefings(self) -> tuple[Briefing, ...]:
        return self._list(BRIEFING_SPEC)


def _optional_text(value: object) -> str | int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    return str(value)


def _ingestion_run_row(record: IngestionRun, payload_json: str) -> tuple[object, ...]:
    return (
        record.id,
        _optional_text(record.started_at),
        _optional_text(record.completed_at),
        record.status.value,
        record.source_id,
        record.document_id,
        record.representation_id,
        record.provenance_activity_id,
        payload_json,
    )


def _same_representation_bundle(
    existing: DocumentRepresentationBundle,
    incoming: DocumentRepresentationBundle,
) -> bool:
    return (
        existing.representation.canonical_output_digest
        == incoming.representation.canonical_output_digest
    )


def _bundle_digest(bundle: DocumentRepresentationBundle) -> str:
    return hashlib.sha256(canonical_record_json(bundle).encode()).hexdigest()


def canonical_json_text(payload_json: str) -> str:
    return json.dumps(
        json.loads(payload_json), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
