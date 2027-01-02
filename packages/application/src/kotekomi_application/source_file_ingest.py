"""Local file Source ingest use case."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit

from kotekomi_domain import (
    Document,
    DocumentNode,
    DocumentRepresentation,
    DocumentRepresentationBundle,
    DocumentRevisionRelation,
    DocumentRevisionType,
    DocumentVersionKind,
    IngestionRun,
    IngestionRunStatus,
    OutputDisposition,
    ParseQualityReport,
    ProcessingArtifactKind,
    ProcessingArtifactRef,
    ProcessingAttempt,
    ProcessingAttemptStatus,
    ProcessingFailure,
    ProcessingStage,
    ProcessingTaskFingerprint,
    ProvenanceActivity,
    RepresentationAnalyzability,
    SourceCapture,
    SourceType,
    TextView,
    TextViewKind,
    canonical_representation_digest,
)
from kotekomi_domain.models import JsonValue

from kotekomi_application.pdf_ingest import (
    PdfDocumentParser,
    PdfIngestInput,
    PdfIngestLedger,
    PdfIngestOutcome,
    PdfProcessingError,
    PdfTransformationArchive,
    deterministic_pdf_ingest_activity_id,
    ingest_pdf,
)
from kotekomi_application.ports import ArchiveStore
from kotekomi_application.processing import (
    BuildIdentity,
    ProcessingAttemptIdFactory,
    ProcessingClock,
    ProcessingLedger,
    UtcProcessingClock,
    Uuid4ProcessingAttemptIdFactory,
    execute_processing_task,
    processing_attempt_outcome,
    processing_task_fingerprint,
)
from kotekomi_application.representation_identity import (
    DocumentRepresentationBundleLedger,
    deterministic_representation_id,
)
from kotekomi_application.source_capture import (
    CaptureIdentity,
    CaptureLedger,
    CaptureOutcome,
    CaptureRequest,
    SourceIdentityHint,
    StableSourceIdentityPolicy,
    capture_identity,
    capture_source,
)

SUPPORTED_TEXT_SUFFIXES = frozenset({".md", ".txt"})
HASH_ID_LENGTH = 24
MONTHS = {
    "January": 1,
    "February": 2,
    "March": 3,
    "April": 4,
    "May": 5,
    "June": 6,
    "July": 7,
    "August": 8,
    "September": 9,
    "October": 10,
    "November": 11,
    "December": 12,
}


class SourceFileLedger(
    CaptureLedger, DocumentRepresentationBundleLedger, ProcessingLedger, Protocol
):
    def get_provenance_activity(self, record_id: str) -> ProvenanceActivity | None: ...
    def save_provenance_activity(self, record: ProvenanceActivity) -> None: ...
    def get_document_representation_bundle(
        self, record_id: str
    ) -> DocumentRepresentationBundle | None: ...
    def list_document_revision_relations_to(
        self, document_id: str
    ) -> tuple[DocumentRevisionRelation, ...]: ...


class PdfSourceFileLedger(SourceFileLedger, PdfIngestLedger, Protocol):
    """Ledger contract for a captured PDF and its authoritative representation."""


class PdfSourceFileArchive(ArchiveStore, PdfTransformationArchive, Protocol):
    """Archive contract for deposited PDF bytes and recorded transformations."""


@dataclass(frozen=True)
class AuthoritativeCaptureRequest:
    local_file_path: str
    filename: str
    raw_bytes: bytes
    ingested_at: datetime
    build_identity: BuildIdentity
    source_identity_key: str | None = None
    idempotency_key: str | None = None
    source_url: str | None = None


@dataclass(frozen=True)
class AuthoritativeCaptureOutcome:
    source_id: str
    document_id: str
    representation_id: str
    provenance_activity_id: str
    raw_path: str
    created: bool


@dataclass(frozen=True)
class AuthoritativePdfCaptureRequest:
    local_file_path: str
    filename: str
    raw_bytes: bytes
    source_url: str
    ingested_at: datetime
    build_identity: BuildIdentity
    policy_id: str = "pdf_document_v1"


@dataclass(frozen=True)
class AuthoritativePdfCaptureOutcome:
    source_id: str
    document_id: str
    raw_path: str
    representation_id: str | None
    provenance_activity_id: str | None
    blocking_reasons: tuple[str, ...]
    failed: bool
    created: bool
    parser_diagnostic: str | None = None


def _text_paragraph_ranges(text: str) -> tuple[tuple[int, int], ...]:
    """Blank-line delimited source blocks, retaining original in-block characters."""
    ranges: list[tuple[int, int]] = []
    start: int | None = None
    end = offset = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        if body.strip():
            if start is None:
                start = offset
            end = offset + len(body)
        elif start is not None:
            ranges.append((start, end))
            start = None
        offset += len(line)
    if start is not None:
        ranges.append((start, end))
    return tuple(ranges)


def commit_authoritative_capture(
    ingest_input: AuthoritativeCaptureRequest,
    archive_store: ArchiveStore,
    ledger_repository: SourceFileLedger,
    attempt_id_factory: ProcessingAttemptIdFactory | None = None,
    clock: ProcessingClock | None = None,
    *,
    ingestion_run: IngestionRun | None = None,
) -> AuthoritativeCaptureOutcome:
    suffix = Path(ingest_input.filename).suffix.lower()
    if suffix not in SUPPORTED_TEXT_SUFFIXES:
        supported = ", ".join(sorted(SUPPORTED_TEXT_SUFFIXES))
        raise ValueError(
            f"Unsupported Source file suffix {suffix!r}; supported suffixes: {supported}"
        )

    ingest_input.build_identity.snapshot()
    resolved_attempt_id_factory = attempt_id_factory or Uuid4ProcessingAttemptIdFactory()
    processing_clock = clock or UtcProcessingClock()
    source_url = (
        normalize_source_url(ingest_input.source_url)
        if ingest_input.source_url is not None
        else None
    )
    canonical_local_file_path = _canonical_local_file_path(ingest_input.local_file_path)
    extracted_text = ingest_input.raw_bytes.decode("utf-8")
    source_type = infer_source_type(extracted_text)
    source_title = extract_source_title(ingest_input.filename, extracted_text)
    published_at = parse_dateline_date(extracted_text)
    content_sha256 = hashlib.sha256(ingest_input.raw_bytes).hexdigest()
    source_key = source_url or ingest_input.source_identity_key or canonical_local_file_path
    idempotency_key = ingest_input.idempotency_key or (
        _deposited_request_fingerprint(source_key, content_sha256)
        if source_url is not None
        else _local_file_request_fingerprint(source_key, content_sha256)
    )
    request = CaptureRequest(
        identity_hint=SourceIdentityHint(
            source_type=SourceType.ARTICLE if source_url is not None else source_type,
            title=source_title,
            stable_key=source_key,
            uri=source_url or canonical_local_file_path,
        ),
        payload=ingest_input.raw_bytes,
        media_type="text/markdown" if suffix == ".md" else "text/plain",
        storage_locator="pending",
        idempotency_key=idempotency_key,
        retrieval_method="user_deposited_file" if source_url is not None else "local_file",
        requested_uri=source_url or canonical_local_file_path,
        canonical_uri=source_url or canonical_local_file_path,
        provider_item_id=None,
        provider_version=None,
        version_kind=DocumentVersionKind.ORIGINAL,
        publication_time=published_at,
        provider_update_time=None,
        captured_at=ingest_input.ingested_at,
        transaction_time=ingest_input.ingested_at,
        rights_profile_id=None,
        embargo_until=None,
        request_metadata=_deposited_request_metadata(
            local_file_path=canonical_local_file_path,
            filename=ingest_input.filename,
            source_url=source_url,
        ),
        response_metadata={},
    )
    identity_policy = StableSourceIdentityPolicy()
    identity = capture_identity(request, identity_policy)
    prior_documents = ledger_repository.list_documents_for_source(identity.source_id)
    existing_document = ledger_repository.get_document(identity.document_id)
    if existing_document is None and prior_documents:
        if source_url is None:
            raise ValueError(
                "UNCLASSIFIED_REVISION: changed local-file bytes require "
                "an explicit revision decision."
            )
        prior_document = _latest_document(prior_documents)
        request = replace(
            request,
            version_kind=DocumentVersionKind.UPDATE,
            revision_of_document_id=prior_document.id,
            revision_type=DocumentRevisionType.UPDATES,
        )
    request = replace(
        request,
        storage_locator=f"sources/raw/{identity.raw_blob_id}.bin",
    )
    task = processing_task_fingerprint(
        task_kind="local_file_document_representation",
        document_id=identity.document_id,
        blob_id=identity.raw_blob_id,
        input_digest=content_sha256,
        processor_name="local_file",
        processor_version="2",
        processor_config_digest=hashlib.sha256(
            b"utf8_identity_v1_blank_line_paragraphs_v1"
        ).hexdigest(),
        build_identity=ingest_input.build_identity,
        policy_id="local_file_v2",
        output_contract_version="2",
    )
    representation_id = deterministic_representation_id(task.id)
    representation_provenance_activity_id = _representation_provenance_activity_id(
        task.id,
        representation_id,
    )
    representation_key = representation_id.removeprefix("rep_")
    text_view_id = f"tvw_{representation_key}_logical"
    document_node_id = f"nod_{representation_key}_document"
    quality_report_id = f"pqr_{representation_key}_quality_v1"
    existing_capture = ledger_repository.get_source_capture(identity.source_capture_id)
    existing_representation = ledger_repository.get_document_representation_bundle(
        representation_id
    )
    if (
        existing_capture is not None
        and existing_document is not None
        and existing_representation is not None
    ):
        outcome = _reconcile_committed_source_capture(
            ingest_input=ingest_input,
            request=request,
            identity=identity,
            identity_policy=identity_policy,
            source_url=source_url,
            canonical_local_file_path=canonical_local_file_path,
            existing_capture=existing_capture,
            document=existing_document,
            ledger_repository=ledger_repository,
            ingestion_run=ingestion_run,
        )
        attempt, _ = execute_processing_task(
            task=task,
            ledger=ledger_repository,
            attempt_id_factory=resolved_attempt_id_factory,
            clock=processing_clock,
            invocation_id=f"source_file:{identity.document_id}:{idempotency_key}",
            operation=lambda _attempt: _require_complete_existing_closure(
                archive_store=archive_store,
                ledger_repository=ledger_repository,
                raw_blob_id=identity.raw_blob_id,
                raw_bytes=ingest_input.raw_bytes,
                task=task,
                representation_id=representation_id,
                representation_provenance_activity_id=representation_provenance_activity_id,
            ),
            failure_for_exception=lambda exc: ProcessingFailure(
                code="incomplete_closure",
                failure_type=type(exc).__name__,
                stage=ProcessingStage.RECONCILIATION,
                safe_message="Existing processing closure is incomplete.",
                retryable=False,
            ),
        )
        ledger_repository.append_processing_attempt_outcome(
            processing_attempt_outcome(
                attempt=attempt,
                status=ProcessingAttemptStatus.SUCCEEDED,
                finished_at=processing_clock.now(),
                output_disposition=OutputDisposition.REUSED,
                output_artifacts=(
                    ProcessingArtifactRef(
                        kind=ProcessingArtifactKind.DOCUMENT_REPRESENTATION,
                        artifact_id=representation_id,
                        role="canonical_document_representation",
                    ),
                ),
            )
        )
        return AuthoritativeCaptureOutcome(
            source_id=outcome.source.id,
            document_id=outcome.document.id,
            representation_id=representation_id,
            provenance_activity_id=representation_provenance_activity_id,
            raw_path=f"sources/raw/{outcome.raw_blob.id}.bin",
            created=False,
        )

    try:
        archive_store.put_if_absent_or_identical(
            identity.raw_blob_id,
            ingest_input.raw_bytes,
            content_sha256,
        )
        outcome = capture_source(request, ledger_repository, identity_policy)
        ledger_repository.save_provenance_activity(
            _capture_provenance_activity(
                capture=outcome,
                local_file_path=canonical_local_file_path,
                source_url=source_url,
            )
        )
        document = outcome.document

        def commit_representation(attempt: ProcessingAttempt) -> None:
            if existing_document is not None:
                _require_repairable_capture_closure(
                    archive_store=archive_store,
                    ledger_repository=ledger_repository,
                    raw_blob_id=identity.raw_blob_id,
                    raw_bytes=ingest_input.raw_bytes,
                    representation_id=representation_id,
                )
            text_digest = hashlib.sha256(extracted_text.encode("utf-8")).hexdigest()
            text_view = TextView(
                id=text_view_id,
                representation_id=representation_id,
                kind=TextViewKind.LOGICAL,
                content_digest=text_digest,
                text=extracted_text,
                normalization_policy="utf8_identity_v1",
            )
            document_node = DocumentNode(
                id=document_node_id,
                representation_id=representation_id,
                node_type="document",
                order_index=0,
                text_view_id=text_view_id,
                start_char=0,
                end_char=len(extracted_text),
            )
            paragraphs = tuple(
                DocumentNode(
                    id=f"nod_{representation_key}_paragraph_{ordinal:06d}",
                    representation_id=representation_id,
                    parent_node_id=document_node.id,
                    node_type="paragraph",
                    order_index=ordinal,
                    text_view_id=text_view.id,
                    start_char=start,
                    end_char=end,
                )
                for ordinal, (start, end) in enumerate(_text_paragraph_ranges(extracted_text), 1)
            )
            nodes = (document_node, *paragraphs)
            quality_report = ParseQualityReport(
                id=quality_report_id,
                representation_id=representation_id,
                metric_values={"text_char_count": len(extracted_text)},
                issues=("empty_text",) if not paragraphs else (),
                analyzability=(
                    RepresentationAnalyzability.BLOCKED
                    if not paragraphs
                    else RepresentationAnalyzability.ACCEPTABLE
                ),
            )
            representation_template = DocumentRepresentation(
                id=representation_id,
                document_id=document.id,
                parser_name="local_file",
                parser_version=task.processor_version,
                parser_config_digest=task.processor_config_digest,
                processing_task_fingerprint_id=task.id,
                input_blob_digest=content_sha256,
                canonical_output_digest="0" * 64,
                created_at=ingest_input.ingested_at,
            )
            representation = representation_template.model_copy(
                update={
                    "canonical_output_digest": canonical_representation_digest(
                        representation_template,
                        text_views=(text_view,),
                        nodes=nodes,
                        edges=(),
                        source_regions=(),
                        quality_report=quality_report,
                    )
                }
            )
            representation_bundle = DocumentRepresentationBundle(
                representation=representation,
                text_views=(text_view,),
                nodes=nodes,
                quality_report=quality_report,
            )
            provenance_activity = ProvenanceActivity(
                id=representation_provenance_activity_id,
                activity_type="source_file_representation",
                agent="kotekomi",
                input_ids=(document.id, task.id),
                output_ids=(
                    representation_id,
                    text_view_id,
                    *(node.id for node in nodes),
                    quality_report_id,
                ),
                occurred_at=ingest_input.ingested_at,
            )
            ledger_repository.commit_document_representation_processing(
                expected_task_fingerprint_id=task.id,
                bundle=representation_bundle,
                created_provenance_activity=provenance_activity,
                created_outcome=processing_attempt_outcome(
                    attempt=attempt,
                    status=ProcessingAttemptStatus.SUCCEEDED,
                    finished_at=processing_clock.now(),
                    output_disposition=OutputDisposition.CREATED,
                    output_artifacts=(
                        ProcessingArtifactRef(
                            kind=ProcessingArtifactKind.DOCUMENT_REPRESENTATION,
                            artifact_id=representation_id,
                            role="canonical_document_representation",
                        ),
                        ProcessingArtifactRef(
                            kind=ProcessingArtifactKind.QUALITY_REPORT,
                            artifact_id=quality_report_id,
                            role="quality_report",
                        ),
                        ProcessingArtifactRef(
                            kind=ProcessingArtifactKind.PROVENANCE_ACTIVITY,
                            artifact_id=provenance_activity.id,
                            role="production_provenance",
                        ),
                    ),
                    provenance_activity_id=provenance_activity.id,
                ),
                reused_outcome=processing_attempt_outcome(
                    attempt=attempt,
                    status=ProcessingAttemptStatus.SUCCEEDED,
                    finished_at=processing_clock.now(),
                    output_disposition=OutputDisposition.REUSED,
                    output_artifacts=(
                        ProcessingArtifactRef(
                            kind=ProcessingArtifactKind.DOCUMENT_REPRESENTATION,
                            artifact_id=representation_id,
                            role="canonical_document_representation",
                        ),
                        ProcessingArtifactRef(
                            kind=ProcessingArtifactKind.QUALITY_REPORT,
                            artifact_id=quality_report_id,
                            role="quality_report",
                        ),
                    ),
                ),
            )

        execute_processing_task(
            task=task,
            ledger=ledger_repository,
            attempt_id_factory=resolved_attempt_id_factory,
            clock=processing_clock,
            invocation_id=f"source_file:{identity.document_id}:{idempotency_key}",
            operation=commit_representation,
            failure_for_exception=lambda exc: ProcessingFailure(
                code="local_file_processing_failure",
                failure_type=type(exc).__name__,
                stage=ProcessingStage.PERSISTENCE,
                safe_message=(
                    "Local-file processing failed before a complete closure was committed."
                ),
                retryable=False,
            ),
        )
    except Exception:
        raise

    return AuthoritativeCaptureOutcome(
        source_id=outcome.source.id,
        document_id=document.id,
        representation_id=representation_id,
        provenance_activity_id=representation_provenance_activity_id,
        raw_path=f"sources/raw/{outcome.raw_blob.id}.bin",
        created=outcome.created,
    )


def commit_authoritative_pdf_capture(
    ingest_input: AuthoritativePdfCaptureRequest,
    archive_store: PdfSourceFileArchive,
    ledger_repository: PdfSourceFileLedger,
    parser: PdfDocumentParser,
    attempt_id_factory: ProcessingAttemptIdFactory | None = None,
    clock: ProcessingClock | None = None,
    *,
    ingestion_run: IngestionRun | None = None,
) -> AuthoritativePdfCaptureOutcome:
    """Capture deposited PDF bytes, then create their authoritative PDF representation."""
    if Path(ingest_input.filename).suffix.lower() != ".pdf":
        raise ValueError("Authoritative PDF capture requires a .pdf filename.")
    ingest_input.build_identity.snapshot()
    source_url = normalize_source_url(ingest_input.source_url)
    canonical_local_file_path = _canonical_local_file_path(ingest_input.local_file_path)
    processing_clock = clock or UtcProcessingClock()
    source_key = source_url
    content_sha256 = hashlib.sha256(ingest_input.raw_bytes).hexdigest()
    idempotency_key = _deposited_request_fingerprint(source_key, content_sha256)
    request = CaptureRequest(
        identity_hint=SourceIdentityHint(
            source_type=SourceType.ARTICLE,
            title=Path(ingest_input.filename).stem,
            stable_key=source_key,
            uri=source_url,
        ),
        payload=ingest_input.raw_bytes,
        media_type="application/pdf",
        storage_locator="pending",
        idempotency_key=idempotency_key,
        retrieval_method="user_deposited_file",
        requested_uri=source_url,
        canonical_uri=source_url,
        provider_item_id=None,
        provider_version=None,
        version_kind=DocumentVersionKind.ORIGINAL,
        publication_time=None,
        provider_update_time=None,
        captured_at=ingest_input.ingested_at,
        transaction_time=ingest_input.ingested_at,
        rights_profile_id=None,
        embargo_until=None,
        request_metadata=_deposited_request_metadata(
            local_file_path=canonical_local_file_path,
            filename=ingest_input.filename,
            source_url=source_url,
        ),
        response_metadata={},
    )
    identity_policy = StableSourceIdentityPolicy()
    identity = capture_identity(request, identity_policy)
    existing_document = ledger_repository.get_document(identity.document_id)
    prior_documents = ledger_repository.list_documents_for_source(identity.source_id)
    if existing_document is None and prior_documents:
        request = replace(
            request,
            version_kind=DocumentVersionKind.UPDATE,
            revision_of_document_id=_latest_document(prior_documents).id,
            revision_type=DocumentRevisionType.UPDATES,
        )
    request = replace(request, storage_locator=f"sources/raw/{identity.raw_blob_id}.bin")
    archive_store.put_if_absent_or_identical(
        identity.raw_blob_id,
        ingest_input.raw_bytes,
        content_sha256,
    )
    existing_capture = ledger_repository.get_source_capture(identity.source_capture_id)
    if existing_capture is not None and existing_document is not None:
        capture = _reconcile_committed_source_capture(
            ingest_input=ingest_input,
            request=request,
            identity=identity,
            identity_policy=identity_policy,
            source_url=source_url,
            canonical_local_file_path=canonical_local_file_path,
            existing_capture=existing_capture,
            document=existing_document,
            ledger_repository=ledger_repository,
            ingestion_run=ingestion_run,
        )
    else:
        capture = capture_source(request, ledger_repository, identity_policy)
        ledger_repository.save_provenance_activity(
            _capture_provenance_activity(
                capture=capture,
                local_file_path=canonical_local_file_path,
                source_url=source_url,
            )
        )
    archived_bytes = archive_store.read_raw_source(capture.raw_blob.id)
    try:
        pdf_outcome = ingest_pdf(
            PdfIngestInput(
                document_id=capture.document.id,
                raw_bytes=archived_bytes,
                policy_id=ingest_input.policy_id,
                ingested_at=ingest_input.ingested_at,
                raw_blob_id=capture.raw_blob.id,
                build_identity=ingest_input.build_identity,
            ),
            ledger_repository,
            parser,
            attempt_id_factory or Uuid4ProcessingAttemptIdFactory(),
            processing_clock,
            transformation_archive=archive_store,
        )
    except PdfProcessingError as error:
        return AuthoritativePdfCaptureOutcome(
            source_id=capture.source.id,
            document_id=capture.document.id,
            raw_path=capture.raw_blob.storage_locator,
            representation_id=None,
            provenance_activity_id=None,
            blocking_reasons=(error.code,),
            failed=True,
            created=capture.created,
            parser_diagnostic=error.classification(),
        )
    return AuthoritativePdfCaptureOutcome(
        source_id=capture.source.id,
        document_id=capture.document.id,
        raw_path=capture.raw_blob.storage_locator,
        representation_id=pdf_outcome.representation_id,
        provenance_activity_id=_pdf_capture_provenance_activity_id(
            pdf_outcome=pdf_outcome,
            document_id=capture.document.id,
            policy_id=ingest_input.policy_id,
        ),
        blocking_reasons=pdf_outcome.blocking_reasons,
        failed=False,
        created=(
            capture.created
            or (
                pdf_outcome.representation_id is not None
                and pdf_outcome.provenance_activity_id is not None
            )
        ),
    )


def _pdf_capture_provenance_activity_id(
    *,
    pdf_outcome: PdfIngestOutcome,
    document_id: str,
    policy_id: str,
) -> str | None:
    if pdf_outcome.representation_id is None:
        return None
    return pdf_outcome.provenance_activity_id or deterministic_pdf_ingest_activity_id(
        document_id,
        pdf_outcome.representation_id,
        policy_id,
    )


def _reconcile_committed_source_capture(
    *,
    ingest_input: AuthoritativeCaptureRequest | AuthoritativePdfCaptureRequest,
    request: CaptureRequest,
    identity: CaptureIdentity,
    identity_policy: StableSourceIdentityPolicy,
    source_url: str | None,
    canonical_local_file_path: str,
    existing_capture: SourceCapture,
    document: Document,
    ledger_repository: SourceFileLedger,
    ingestion_run: IngestionRun | None,
) -> CaptureOutcome:
    """Reuse immutable deposited capture identity only for the matching admitted Run."""
    capture_request = request
    capture_path = canonical_local_file_path
    committed_update = None
    location_changed = request.request_metadata != existing_capture.request_metadata
    is_update = document.version_kind is DocumentVersionKind.UPDATE
    if (
        ingestion_run is not None
        and source_url is not None
        and (
            not isinstance(ingest_input, AuthoritativeCaptureRequest)
            or ingest_input.idempotency_key is None
        )
        and (location_changed or is_update)
    ):
        if (
            ingestion_run.status is not IngestionRunStatus.RUNNING
            or ingestion_run.requested_path != ingest_input.local_file_path
            or ingestion_run.display_filename != ingest_input.filename
            or normalize_source_url(ingestion_run.requested_source_url) != source_url
        ):
            raise ValueError("Capture idempotency conflict.")
        if is_update:
            committed_update = _committed_deposited_update(
                ledger_repository, identity, existing_capture, document
            )
            capture_request = replace(
                capture_request,
                version_kind=DocumentVersionKind.UPDATE,
                revision_of_document_id=committed_update.earlier_document_id,
                revision_type=committed_update.relation_type,
            )
        if location_changed:
            original_path = existing_capture.request_metadata.get("local_file_path")
            original_filename = existing_capture.request_metadata.get("filename")
            if (
                not isinstance(original_path, str)
                or not Path(original_path).is_absolute()
                or not isinstance(original_filename, str)
                or not original_filename
            ):
                raise ValueError("Capture idempotency conflict.")
            capture_path = original_path
            capture_request = replace(
                capture_request,
                request_metadata={
                    "local_file_path": capture_path,
                    "filename": original_filename,
                },
            )
    outcome = capture_source(capture_request, ledger_repository, identity_policy)
    if outcome.revision_relation != committed_update:
        raise ValueError("INCOMPLETE_CLOSURE: committed update lineage disagrees.")
    capture_provenance = _capture_provenance_activity(
        capture=outcome, local_file_path=capture_path, source_url=source_url
    )
    if capture_request is request:
        ledger_repository.save_provenance_activity(capture_provenance)
    elif ledger_repository.get_provenance_activity(capture_provenance.id) != capture_provenance:
        raise ValueError("INCOMPLETE_CLOSURE: original capture provenance disagrees.")
    return outcome


def _committed_deposited_update(
    ledger: SourceFileLedger, identity: CaptureIdentity, capture: SourceCapture, document: Document
) -> DocumentRevisionRelation:
    if (
        capture.id != identity.source_capture_id
        or capture.source_id != identity.source_id
        or capture.blob_id != identity.raw_blob_id
        or document.id != identity.document_id
        or document.source_id != identity.source_id
        or document.created_at != capture.transaction_time
        or ledger.get_capture_document_resolution(identity.document_resolution_id) is None
    ):
        raise ValueError("INCOMPLETE_CLOSURE: committed update capture disagrees.")
    relations = ledger.list_document_revision_relations_to(document.id)
    if len(relations) != 1:
        raise ValueError("INCOMPLETE_CLOSURE: committed update requires one parent.")
    (relation,) = relations
    earlier = ledger.get_document(relation.earlier_document_id)
    if (
        relation.later_document_id != document.id
        or relation.relation_type is not DocumentRevisionType.UPDATES
        or relation.recorded_at != capture.transaction_time
        or earlier is None
        or earlier.id != relation.earlier_document_id
        or earlier.source_id != identity.source_id
        or earlier.content_sha256 == identity.content_digest
        or earlier.created_at > document.created_at
    ):
        raise ValueError("INCOMPLETE_CLOSURE: committed update parent disagrees.")
    return relation


def _require_complete_existing_closure(
    *,
    archive_store: ArchiveStore,
    ledger_repository: SourceFileLedger,
    raw_blob_id: str,
    raw_bytes: bytes,
    task: ProcessingTaskFingerprint,
    representation_id: str,
    representation_provenance_activity_id: str,
) -> None:
    try:
        archived_raw = archive_store.read_raw_source(raw_blob_id)
    except FileNotFoundError as exc:
        raise ValueError("INCOMPLETE_CLOSURE: required archive object is missing.") from exc
    if archived_raw != raw_bytes:
        raise ValueError("INCOMPLETE_CLOSURE: archived raw bytes disagree with capture input.")
    bundle = ledger_repository.get_document_representation_bundle(representation_id)
    if bundle is None:
        raise ValueError("INCOMPLETE_CLOSURE: DocumentRepresentationBundle is missing.")
    representation = bundle.representation
    if (
        representation.id != representation_id
        or representation.document_id != task.input_document_id
        or representation.processing_task_fingerprint_id != task.id
        or representation.input_blob_digest != task.input_digest
    ):
        raise ValueError("INCOMPLETE_CLOSURE: representation does not match its processing task.")
    provenance_activity = ledger_repository.get_provenance_activity(
        representation_provenance_activity_id
    )
    if (
        provenance_activity is None
        or provenance_activity.activity_type != "source_file_representation"
        or representation_id not in provenance_activity.output_ids
    ):
        raise ValueError(
            "INCOMPLETE_CLOSURE: representation production ProvenanceActivity is missing."
        )
    text_view = next(
        (view for view in bundle.text_views if view.kind is TextViewKind.LOGICAL), None
    )
    if text_view is None or text_view.text != raw_bytes.decode("utf-8"):
        raise ValueError("INCOMPLETE_CLOSURE: logical TextView disagrees with source bytes.")


def _require_repairable_capture_closure(
    *,
    archive_store: ArchiveStore,
    ledger_repository: SourceFileLedger,
    raw_blob_id: str,
    raw_bytes: bytes,
    representation_id: str,
) -> None:
    try:
        archived_raw = archive_store.read_raw_source(raw_blob_id)
    except FileNotFoundError as exc:
        raise ValueError("INCOMPLETE_CLOSURE: required archive object is missing.") from exc
    if archived_raw != raw_bytes:
        raise ValueError("INCOMPLETE_CLOSURE: archived raw bytes disagree with capture input.")
    if ledger_repository.get_document_representation_bundle(representation_id) is not None:
        raise ValueError(
            "INCOMPLETE_CLOSURE: representation exists without its production provenance."
        )


def _local_file_request_fingerprint(source_key: str, content_sha256: str) -> str:
    return hashlib.sha256(f"local_file_v1:{source_key}:{content_sha256}".encode()).hexdigest()


def _deposited_request_fingerprint(source_url: str, content_sha256: str) -> str:
    value = f"deposited_source_v1:{source_url}:{content_sha256}"
    return hashlib.sha256(value.encode()).hexdigest()


def _capture_provenance_activity_id(source_capture_id: str) -> str:
    return f"prv_{source_capture_id.removeprefix('cap_')}"


def _representation_provenance_activity_id(
    processing_task_fingerprint_id: str,
    representation_id: str,
) -> str:
    value = (
        f"{processing_task_fingerprint_id}:{representation_id}:canonical_document_representation"
    )
    return f"prv_{hashlib.sha256(value.encode()).hexdigest()[:HASH_ID_LENGTH]}"


def _capture_provenance_activity(
    *,
    capture: CaptureOutcome,
    local_file_path: str,
    source_url: str | None,
) -> ProvenanceActivity:
    source = capture.source
    raw_blob = capture.raw_blob
    source_capture = capture.source_capture
    document = capture.document
    return ProvenanceActivity(
        id=_capture_provenance_activity_id(source_capture.id),
        activity_type=(
            "deposited_source_capture" if source_url is not None else "source_file_capture"
        ),
        agent="kotekomi",
        input_ids=(source_url, local_file_path) if source_url is not None else (local_file_path,),
        output_ids=(source.id, raw_blob.id, source_capture.id, document.id),
        occurred_at=source_capture.transaction_time,
    )


def _deposited_request_metadata(
    *,
    local_file_path: str,
    filename: str,
    source_url: str | None,
) -> dict[str, JsonValue]:
    if source_url is None:
        return {}
    return {
        "local_file_path": local_file_path,
        "filename": filename,
    }


def _canonical_local_file_path(local_file_path: str) -> str:
    """Return one filesystem identity for equivalent caller path spellings."""

    return str(Path(local_file_path).resolve())


def _latest_document(documents: tuple[Document, ...]) -> Document:
    if not documents:
        raise ValueError("A Document revision requires an earlier Document.")
    return max(documents, key=lambda document: (document.created_at, document.id))


def normalize_source_url(source_url: str) -> str:
    parsed = urlsplit(source_url.strip())
    if parsed.scheme.lower() != "https" or parsed.hostname is None:
        raise ValueError("Source URL must be an absolute HTTPS URL with a host.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Source URL must not include user credentials.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Source URL has an invalid port.") from exc
    host = parsed.hostname.lower()
    netloc = host if port is None else f"{host}:{port}"
    return urlunsplit(("https", netloc, parsed.path or "/", parsed.query, ""))


def extract_source_title(filename: str, extracted_text: str) -> str:
    for line in extracted_text.splitlines():
        if line.startswith("# "):
            title = line.removeprefix("# ").strip()
            if title:
                return title
    return Path(filename).stem


def infer_source_type(extracted_text: str) -> SourceType:
    for line in extracted_text.splitlines():
        if line.strip().lower() == "source type: synthetic news fixture":
            return SourceType.ARTICLE
    return SourceType.MANUAL_FILE


def parse_dateline_date(extracted_text: str) -> datetime | None:
    for line in extracted_text.splitlines():
        if not line.startswith("Dateline: "):
            continue
        _, _, dateline = line.partition(": ")
        _, separator, date_text = dateline.partition(", ")
        if not separator:
            raise ValueError("Dateline must include a location followed by a comma.")
        parts = date_text.split()
        if len(parts) != 3:
            raise ValueError("Dateline date must use 'Month D, YYYY' format.")
        month_name, day_text, year_text = parts
        month = MONTHS.get(month_name)
        if month is None:
            raise ValueError(f"Dateline month is not recognized: {month_name}")
        try:
            day = int(day_text.rstrip(","))
            year = int(year_text)
        except ValueError as exc:
            raise ValueError("Dateline day and year must be numeric.") from exc
        return datetime(year, month, day, tzinfo=UTC)
    return None
