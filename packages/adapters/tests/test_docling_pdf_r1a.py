import hashlib
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from kotekomi_adapters import (
    LocalArchiveStore,
    SQLiteLedgerInitializer,
    SQLiteLedgerRepository,
    sqlite_ledger_transaction,
)
from kotekomi_adapters.docling_pdf_parser import DoclingPdfParser, DoclingPdfParserConfig
from kotekomi_application import (
    LATEST_COMPLETED_VALID_ATTEMPT_POLICY_ID,
    AnalysisCoverageState,
    AnalysisRunInput,
    AnalysisRunItemInput,
    AnalysisUnitPlanningInput,
    BoundedExtractionInput,
    BoundedExtractionOutcome,
    BuildIdentity,
    CaptureRequest,
    ContextManifest,
    ContextManifestInput,
    ContextManifestStatus,
    ContextModelProfile,
    CoveragePolicyDecision,
    ExecutionSetting,
    GroundedAssertionCandidate,
    GroundedCandidateBatchInput,
    GroundedCandidateContext,
    GroundedCandidateContextInput,
    GroundedEvidenceCandidate,
    GroundedLiteralObject,
    GroundedOrganizationCandidate,
    ModelExecutionReceipt,
    ModelExecutionSpec,
    ModelIdentitySnapshot,
    ModelInputInspectionRequest,
    ModelInputMeasurement,
    ModelTaskRequest,
    ModelTaskResponse,
    PdfIngestInput,
    PdfPagePreflight,
    PdfParseInput,
    PdfParseResult,
    PdfProcessorIdentity,
    ReviewProposedChangeInput,
    SemanticDraftTaskSchemaRegistry,
    SourceIdentityHint,
    StableSourceIdentityPolicy,
    Uuid4ModelRunIdFactory,
    Uuid4ProcessingAttemptIdFactory,
    approve_proposed_change,
    build_context_manifest,
    build_coverage_report,
    build_grounded_candidate_context,
    capture_identity,
    capture_source,
    freeze_analysis_plan,
    generation_parameters_digest,
    ingest_pdf,
    load_context_manifest,
    load_split_analysis_units,
    model_identity_snapshot_digest,
    plan_analysis_units,
    record_analysis_item_attempt,
    render_context,
    run_bounded_extraction,
    semantic_draft_text_schema_bytes,
    start_analysis_run,
    submit_grounded_candidate_batch,
    verify_evidence_target,
)
from kotekomi_domain import (
    AssertionEvidenceRole,
    DocumentNode,
    DocumentRepresentationBundle,
    DocumentVersionKind,
    ModelRunStatus,
    RepresentationAnalyzability,
    ReviewStatus,
    SourceType,
    TextViewKind,
)

from .pdf_page_accounting_assertions import (
    assert_equivalent_pdf_page_accounting,
    assert_retained_pdf_accounting,
)
from .pdf_press_release_capture import press_release_capture

FIXTURE_PATH = (
    Path(__file__).parent
    / "fixtures"
    / "pdf"
    / "2025-community-health-improvement-plan-press-release.pdf"
)
RAW_PDF = FIXTURE_PATH.read_bytes()
RAW_PDF_DIGEST = "510e8700c0afde7206599f9d0ebd8374b1034204f02e36066aec57d8054b43b7"
NOW = datetime(2026, 7, 12, 12, 0, tzinfo=UTC)
BUILD_IDENTITY = BuildIdentity("r1a-pdf", "r1a-pdf", "a" * 64, "1")
POLICY_ID = "r1a_born_digital_pdf_v1"
PRIORITY_SUFFIX = " These priorities reflect HealthyJoCo's shared vision"


class RecordingDoclingParser:
    def __init__(self) -> None:
        self._parser = DoclingPdfParser(DoclingPdfParserConfig())
        self.results: list[PdfParseResult] = []

    def processing_identity(self, policy_id: str) -> PdfProcessorIdentity:
        return self._parser.processing_identity(policy_id)

    def parse(self, parse_input: PdfParseInput) -> PdfParseResult:
        result = self._parser.parse(parse_input)
        self.results.append(result)
        return result


class FixtureProcessingClock:
    def now(self) -> datetime:
        return NOW


def _priority_paragraph(bundle: DocumentRepresentationBundle) -> DocumentNode:
    sentence = press_release_capture(bundle.representation.parser_version).priority_sentence
    views_by_id = {view.id: view.text for view in bundle.text_views}
    (paragraph,) = (
        node
        for node in bundle.nodes
        if node.node_type == "paragraph"
        and views_by_id[node.text_view_id][node.start_char : node.end_char].startswith(sentence)
    )
    return paragraph


class FixtureExactTokenizer:
    tokenizer_id = "r1c_fixture_whitespace_v1"

    def count_tokens(self, rendered_input: bytes) -> int:
        return len(rendered_input.decode("utf-8").split())


def _fixture_model_identity() -> ModelIdentitySnapshot:
    return ModelIdentitySnapshot(
        "r1d_fixture_model",
        "b" * 64,
        "fixture-runtime-v1",
        FixtureExactTokenizer.tokenizer_id,
        (ExecutionSetting("seed", 7), ExecutionSetting("temperature", 0)),
    )


def _fixture_execution_spec(manifest: ContextManifest) -> ModelExecutionSpec:
    return ModelExecutionSpec(
        model_profile_id=manifest.model_profile_id,
        model_identity=_fixture_model_identity(),
        generation_parameters=(ExecutionSetting("seed", 7), ExecutionSetting("temperature", 0)),
        prompt_id=manifest.prompt_id,
        prompt_digest=manifest.prompt_digest,
        schema_id=manifest.schema_id,
        schema_digest=manifest.schema_digest,
        context_manifest_id=manifest.id,
        context_manifest_digest=manifest.manifest_digest,
        rendered_input_digest=manifest.rendered_input_digest,
        output_contract_version="semantic_draft_text_v1",
    )


class FixtureModelTaskRuntime:
    def __init__(self, raw_output: bytes) -> None:
        self.raw_output = raw_output
        self.requests: list[ModelTaskRequest] = []

    @property
    def configured_identity(self) -> ModelIdentitySnapshot:
        return _fixture_model_identity()

    @property
    def task_deadline_seconds(self) -> float:
        return 300.0

    @property
    def tokenizer_id(self) -> str:
        return self.configured_identity.tokenizer_id

    def count_tokens(self, rendered_input: bytes) -> int:
        return len(rendered_input.decode("utf-8").split())

    def inspect_model_input(self, request: ModelInputInspectionRequest) -> ModelInputMeasurement:
        return ModelInputMeasurement(
            model_identity_digest=model_identity_snapshot_digest(request.model_identity),
            runtime_identity=self.configured_identity.runtime,
            model_instance_id=self.configured_identity.name,
            tokenizer_id=self.tokenizer_id,
            prompt_template_identity="fixture_no_prompt_template_v1",
            logical_input_digest=request.logical_input_digest,
            formatted_input_digest=request.logical_input_digest,
            formatted_input_token_count=self.count_tokens(request.logical_input),
            loaded_context_limit=65_536,
        )

    def run_model_task(self, task: ModelTaskRequest) -> ModelTaskResponse:
        self.requests.append(task)
        return ModelTaskResponse(
            self.raw_output,
            ModelExecutionReceipt(
                model_identity_digest=model_identity_snapshot_digest(
                    task.execution_spec.model_identity
                ),
                generation_parameters_digest=generation_parameters_digest(
                    task.execution_spec.generation_parameters
                ),
                rendered_input_digest=task.rendered_input_digest,
                input_token_count=task.input_admission.formatted_input_token_count,
                output_token_count=None,
            ),
        )


def _capture_request() -> CaptureRequest:
    return CaptureRequest(
        identity_hint=SourceIdentityHint(
            source_type=SourceType.PDF,
            title="2025 Community Health Improvement Plan Press Release",
            stable_key="johnson-county-2025-community-health-improvement-plan-press-release",
            uri="fixture://2025-community-health-improvement-plan-press-release.pdf",
        ),
        payload=RAW_PDF,
        media_type="application/pdf",
        storage_locator=f"sources/raw/blb_{RAW_PDF_DIGEST}.bin",
        idempotency_key="r1a-community-health-press-release-v1",
        retrieval_method="fixture",
        requested_uri="fixture://2025-community-health-improvement-plan-press-release.pdf",
        canonical_uri="fixture://2025-community-health-improvement-plan-press-release.pdf",
        provider_item_id=None,
        provider_version="2025-03-18",
        version_kind=DocumentVersionKind.ORIGINAL,
        publication_time=None,
        provider_update_time=None,
        captured_at=NOW,
        transaction_time=NOW,
        rights_profile_id=None,
        embargo_until=None,
        request_metadata={},
        response_metadata={},
    )


def _ingest_input(document_id: str, raw_blob_id: str) -> PdfIngestInput:
    return PdfIngestInput(
        document_id=document_id,
        raw_bytes=RAW_PDF,
        policy_id=POLICY_ID,
        ingested_at=NOW,
        raw_blob_id=raw_blob_id,
        build_identity=BUILD_IDENTITY,
    )


def test_docling_r1a_ingests_the_press_release_as_an_analyzeable_representation(
    tmp_path: Path,
) -> None:
    assert hashlib.sha256(RAW_PDF).hexdigest() == RAW_PDF_DIGEST
    ledger_path = tmp_path / "ledger.db"
    archive = LocalArchiveStore(tmp_path / "archive")
    archive.initialize()
    SQLiteLedgerInitializer(ledger_path).initialize()
    request = _capture_request()
    identity_policy = StableSourceIdentityPolicy()
    capture_identity_result = capture_identity(request, identity_policy)
    archive.put_if_absent_or_identical(
        capture_identity_result.raw_blob_id,
        RAW_PDF,
        RAW_PDF_DIGEST,
    )
    with sqlite_ledger_transaction(ledger_path) as repository:
        capture = capture_source(request, repository, identity_policy)

    independent_path = tmp_path / "independent.db"
    SQLiteLedgerInitializer(independent_path).initialize()
    with sqlite_ledger_transaction(independent_path) as repository:
        independent_capture = capture_source(request, repository, identity_policy)
    assert independent_capture == capture

    parser = RecordingDoclingParser()
    with sqlite_ledger_transaction(ledger_path) as repository:
        first = ingest_pdf(
            _ingest_input(capture.document.id, capture.raw_blob.id),
            repository,
            parser,
            Uuid4ProcessingAttemptIdFactory(),
            FixtureProcessingClock(),
        )
        assert first.representation_id is not None
        stored_bundle = repository.get_document_representation_bundle(first.representation_id)
        first_accounting = repository.get_pdf_page_accounting_bundle(first.preflight_report_id)

    with sqlite_ledger_transaction(independent_path) as repository:
        second = ingest_pdf(
            _ingest_input(capture.document.id, capture.raw_blob.id),
            repository,
            parser,
            Uuid4ProcessingAttemptIdFactory(),
            FixtureProcessingClock(),
        )
        assert second.representation_id is not None
        replayed_bundle = repository.get_document_representation_bundle(second.representation_id)
        second_accounting = repository.get_pdf_page_accounting_bundle(second.preflight_report_id)

    assert archive.read_raw_source(capture.raw_blob.id) == RAW_PDF
    assert first.representation_id == second.representation_id
    assert first.provenance_activity_id is not None
    assert second.provenance_activity_id == first.provenance_activity_id
    assert len(parser.results) == 2
    first_result, second_result = parser.results
    assert first_result.preflight == second_result.preflight
    assert first_result.representation_bundle is not None
    assert first_result.representation_bundle == second_result.representation_bundle
    assert stored_bundle is not None
    assert replayed_bundle is not None
    assert first_accounting is not None
    assert second_accounting is not None
    assert first.preflight_report_id != second.preflight_report_id
    assert_equivalent_pdf_page_accounting(first_accounting, second_accounting)
    with sqlite_ledger_transaction(ledger_path) as repository:
        retry = ingest_pdf(
            _ingest_input(capture.document.id, capture.raw_blob.id),
            repository,
            parser,
            Uuid4ProcessingAttemptIdFactory(),
            FixtureProcessingClock(),
        )
        assert retry.representation_id == first.representation_id
        assert retry.preflight_report_id == first.preflight_report_id
        assert retry.provenance_activity_id is None
        retry_accounting = repository.get_pdf_page_accounting_bundle(retry.preflight_report_id)
        assert retry_accounting is not None
        assert_retained_pdf_accounting(first_accounting, retry_accounting, repository)
    assert len(parser.results) == 2
    assert first_accounting.preflight_report.pdf_version == "1.7"
    assert first_accounting.preflight_report.page_count == 1
    assert len(first_accounting.page_inventory) == 1
    assert first_accounting.page_inventory[0].image_coverage > 0
    assert first_accounting.page_inventory[0].suspicious_glyph_rate > 0
    assert first_accounting.page_inventory[0].glyph_issue_count > 0
    assert len(first_accounting.page_extraction_statuses) == 1
    assert first_accounting.page_extraction_statuses[0].status.value == "acceptable"
    _assert_persisted_bundle(first_result.representation_bundle, stored_bundle)
    _assert_persisted_bundle(first_result.representation_bundle, replayed_bundle)

    _assert_r1a_representation(first_result.representation_bundle, first_result)


def test_docling_r1b_replays_the_priority_sentence_after_review_and_restart(
    tmp_path: Path,
) -> None:
    ledger_path = tmp_path / "ledger.db"
    archive_path = tmp_path / "archive"
    archive = LocalArchiveStore(archive_path)
    archive.initialize()
    SQLiteLedgerInitializer(ledger_path).initialize()
    request = _capture_request()
    identity_policy = StableSourceIdentityPolicy()
    capture_identity_result = capture_identity(request, identity_policy)
    archive.put_if_absent_or_identical(
        capture_identity_result.raw_blob_id,
        RAW_PDF,
        RAW_PDF_DIGEST,
    )
    with sqlite_ledger_transaction(ledger_path) as repository:
        capture = capture_source(request, repository, identity_policy)
        ingest_outcome = ingest_pdf(
            _ingest_input(capture.document.id, capture.raw_blob.id),
            repository,
            DoclingPdfParser(DoclingPdfParserConfig()),
            Uuid4ProcessingAttemptIdFactory(),
            FixtureProcessingClock(),
        )
        assert ingest_outcome.representation_id is not None
        bundle = repository.get_document_representation_bundle(ingest_outcome.representation_id)
        assert bundle is not None
        priority_node = _priority_paragraph(bundle)
        manifest = build_grounded_candidate_context(
            GroundedCandidateContextInput(
                source_id=capture.source.id,
                document_id=capture.document.id,
                representation_id=bundle.representation.id,
                node_ids=(priority_node.id,),
            ),
            repository,
        )
        snapshot = press_release_capture(bundle.representation.parser_version)
        batch = submit_grounded_candidate_batch(
            _priority_sentence_batch(
                capture.source.id, capture.document.id, manifest, snapshot.priority_sentence
            ),
            repository,
        )
        approve_proposed_change(
            ReviewProposedChangeInput(
                batch.proposed_change_ids_by_local_id["healthy_joco"], "reviewer", NOW
            ),
            repository,
        )
        review = approve_proposed_change(
            ReviewProposedChangeInput(
                batch.proposed_change_ids_by_local_id["priority_claim"],
                "reviewer",
                NOW,
                canonical_predicate="identified_community_health_priorities",
            ),
            repository,
        )
        assert review.accepted_record_id is not None

    reopened_archive = LocalArchiveStore(archive_path)
    with sqlite_ledger_transaction(ledger_path) as repository:
        evidence_target_id = batch.evidence_target_ids_by_local_id["priority_sentence"]
        evidence = repository.get_evidence_target(evidence_target_id)
        assertion = repository.get_assertion(review.accepted_record_id)
        link = repository.get_assertion_evidence_link(review.assertion_evidence_link_ids[0])
        assert evidence is not None
        assert assertion is not None
        assert link is not None
        assert link.role is AssertionEvidenceRole.DIRECT_SUPPORT
        validation_attempt = repository.get_evidence_validation_attempt(link.validation_attempt_id)
        assert validation_attempt is not None
        assert verify_evidence_target(evidence, validation_attempt, repository).valid
        replayed_manifest = build_grounded_candidate_context(
            GroundedCandidateContextInput(
                evidence.source_id,
                evidence.document_id,
                evidence.representation_id,
                evidence.node_ids,
            ),
            repository,
        )
        assert replayed_manifest == manifest
        bundle = repository.get_document_representation_bundle(evidence.representation_id)
        assert bundle is not None
        text_view = next(view for view in bundle.text_views if view.id == evidence.text_view_id)
        priority_node = next(node for node in bundle.nodes if node.id == evidence.node_ids[0])
        priority_region = next(
            region for region in bundle.source_regions if region.id == evidence.pdf_region_ids[0]
        )

    assert reopened_archive.read_raw_source(capture.raw_blob.id) == RAW_PDF
    assert assertion.id == review.accepted_record_id
    assert evidence.exact_text == snapshot.priority_sentence
    assert text_view.text.count(snapshot.priority_sentence) == 1
    assert text_view.text[evidence.start_char : evidence.end_char] == snapshot.priority_sentence
    assert (
        priority_node.start_char
        <= evidence.start_char
        < evidence.end_char
        <= priority_node.end_char
    )
    assert evidence.pdf_region_ids == priority_node.source_region_ids
    assert priority_region.page_number == 1
    assert (priority_region.page_width, priority_region.page_height) == (612.0, 792.0)
    assert abs(priority_region.left - 72.024) < 0.000001
    assert abs(priority_region.top - 344.09288) < 0.000001
    assert abs(priority_region.right - snapshot.priority_right) < 0.000001
    assert abs(priority_region.bottom - 404.6349670718232) < 0.000001


def test_docling_r1c_includes_chip_definition_and_excludes_furniture_deterministically(
    tmp_path: Path,
) -> None:
    ledger_path = tmp_path / "ledger.db"
    archive = LocalArchiveStore(tmp_path / "archive")
    archive.initialize()
    SQLiteLedgerInitializer(ledger_path).initialize()
    request = _capture_request()
    identity_policy = StableSourceIdentityPolicy()
    capture_identity_result = capture_identity(request, identity_policy)
    archive.put_if_absent_or_identical(
        capture_identity_result.raw_blob_id,
        RAW_PDF,
        RAW_PDF_DIGEST,
    )
    with sqlite_ledger_transaction(ledger_path) as repository:
        capture = capture_source(request, repository, identity_policy)
        ingest_outcome = ingest_pdf(
            _ingest_input(capture.document.id, capture.raw_blob.id),
            repository,
            DoclingPdfParser(DoclingPdfParserConfig()),
            Uuid4ProcessingAttemptIdFactory(),
            FixtureProcessingClock(),
        )
        assert ingest_outcome.representation_id is not None
        bundle = repository.get_document_representation_bundle(ingest_outcome.representation_id)
        assert bundle is not None
        plan = plan_analysis_units(
            AnalysisUnitPlanningInput(bundle.representation.id, "r1c_pdf_v1", "extract"),
            repository,
        )
        priority_node = _priority_paragraph(bundle)
        focus_unit = next(unit for unit in plan.units if unit.focus_node_ids == (priority_node.id,))
        manifest_input = ContextManifestInput(
            analysis_unit=focus_unit,
            model_profile=ContextModelProfile("r1c_fixture_model", 512, 64, 16),
            prompt_id="r1c_fixture_prompt",
            prompt_bytes=b"Extract a grounded source claim.",
            schema_id="r1c_fixture_schema",
            schema_bytes=b'{"type":"object"}',
            renderer_version="r1c_renderer_v1",
        )
        tokenizer = FixtureExactTokenizer()
        first = build_context_manifest(manifest_input, repository, tokenizer)
        second = build_context_manifest(manifest_input, repository, tokenizer)
        blocked = build_context_manifest(
            ContextManifestInput(
                analysis_unit=focus_unit,
                model_profile=ContextModelProfile("r1c_fixture_model", 8, 4, 2),
                prompt_id=manifest_input.prompt_id,
                prompt_bytes=manifest_input.prompt_bytes,
                schema_id=manifest_input.schema_id,
                schema_bytes=manifest_input.schema_bytes,
                renderer_version=manifest_input.renderer_version,
            ),
            repository,
            tokenizer,
        )
        grouped_plan = plan_analysis_units(
            AnalysisUnitPlanningInput(
                bundle.representation.id,
                "r1c_paragraph_group_v1",
                "extract",
                max_focus_nodes_per_unit=100,
            ),
            repository,
        )
        split_unit = next(
            unit for unit in grouped_plan.units if priority_node.id in unit.focus_node_ids
        )
        assert len(split_unit.focus_node_ids) > 1
        split = build_context_manifest(
            ContextManifestInput(
                analysis_unit=split_unit,
                model_profile=ContextModelProfile("r1c_fixture_model", 8, 4, 2),
                prompt_id=manifest_input.prompt_id,
                prompt_bytes=manifest_input.prompt_bytes,
                schema_id=manifest_input.schema_id,
                schema_bytes=manifest_input.schema_bytes,
                renderer_version=manifest_input.renderer_version,
            ),
            repository,
            tokenizer,
        )

    assert first == second
    assert first.manifest.status is ContextManifestStatus.READY
    selected = first.manifest.selected_candidates
    assert tuple(candidate.role.value for candidate in selected) == (
        "focus",
        "heading",
        "definition",
    )
    definition_node = next(node for node in bundle.nodes if node.id == selected[2].node_id)
    definition_view = next(
        view for view in bundle.text_views if view.id == definition_node.text_view_id
    )
    assert (
        "Community Health Improvement Plan (CHIP)"
        in definition_view.text[definition_node.start_char : definition_node.end_char]
    )
    assert all(candidate.required for candidate in selected)
    assert all(
        item.reason_code == "furniture_excluded" for item in first.manifest.excluded_candidates
    )
    assert len(first.manifest.excluded_candidates) == 2
    assert b"A community where all can achieve optimal health." not in first.manifest.rendered_input
    assert b"855 S. DUBUQUE STREET" not in first.manifest.rendered_input
    assert tokenizer.count_tokens(first.manifest.rendered_input) == first.manifest.input_token_count
    assert blocked.manifest.status is ContextManifestStatus.CONTEXT_BUDGET_BLOCKED
    assert blocked.blocked_reason == "required_context_exceeds_budget"
    assert split.manifest.status is ContextManifestStatus.SPLIT
    assert split.manifest.split_strategy_id == "paragraph_focus_split_v1"
    assert split.manifest.child_analysis_unit_ids == tuple(unit.id for unit in split.split_units)

    with sqlite_ledger_transaction(ledger_path) as repository:
        persisted_split = load_context_manifest(split.manifest.id, repository)
        restarted_children = load_split_analysis_units(persisted_split.id, repository)
        assert persisted_split == split.manifest
        assert tuple(child.id for child in restarted_children) == (
            persisted_split.child_analysis_unit_ids
        )
        assert tuple(child.focus_node_ids for child in restarted_children) == tuple(
            (node_id,) for node_id in split_unit.focus_node_ids
        )
        child_outcomes = tuple(
            build_context_manifest(
                ContextManifestInput(
                    analysis_unit=child,
                    model_profile=ContextModelProfile("r1c_fixture_model", 512, 64, 16),
                    prompt_id=manifest_input.prompt_id,
                    prompt_bytes=manifest_input.prompt_bytes,
                    schema_id=manifest_input.schema_id,
                    schema_bytes=manifest_input.schema_bytes,
                    renderer_version=manifest_input.renderer_version,
                ),
                repository,
                tokenizer,
            )
            for child in restarted_children
        )

    assert all(
        outcome.manifest.status
        in {ContextManifestStatus.READY, ContextManifestStatus.CONTEXT_BUDGET_BLOCKED}
        for outcome in child_outcomes
    )


def test_docling_r1d_staged_extraction_publishes_one_task_local_candidate(
    tmp_path: Path,
) -> None:
    ledger_path = tmp_path / "ledger.db"
    archive_path = tmp_path / "archive"
    archive = LocalArchiveStore(archive_path)
    archive.initialize()
    SQLiteLedgerInitializer(ledger_path).initialize()
    request = _capture_request()
    identity_policy = StableSourceIdentityPolicy()
    capture_identity_result = capture_identity(request, identity_policy)
    archive.put_if_absent_or_identical(
        capture_identity_result.raw_blob_id,
        RAW_PDF,
        RAW_PDF_DIGEST,
    )
    with sqlite_ledger_transaction(ledger_path) as repository:
        capture = capture_source(request, repository, identity_policy)
        ingest_outcome = ingest_pdf(
            _ingest_input(capture.document.id, capture.raw_blob.id),
            repository,
            DoclingPdfParser(DoclingPdfParserConfig()),
            Uuid4ProcessingAttemptIdFactory(),
            FixtureProcessingClock(),
        )
        assert ingest_outcome.representation_id is not None
        bundle = repository.get_document_representation_bundle(ingest_outcome.representation_id)
        assert bundle is not None
        priority_node = _priority_paragraph(bundle)
        analysis_plan = plan_analysis_units(
            AnalysisUnitPlanningInput(bundle.representation.id, "r1d_pdf_v1", "claim_extraction"),
            repository,
        )
        frozen_analysis_plan = freeze_analysis_plan(analysis_plan, repository)
        focus_unit = next(
            unit for unit in analysis_plan.units if unit.focus_node_ids == (priority_node.id,)
        )
        manifest = build_context_manifest(
            ContextManifestInput(
                analysis_unit=focus_unit,
                model_profile=ContextModelProfile("r1d_fixture_model", 512, 64, 16),
                prompt_id="r1d_claim_extraction",
                prompt_bytes=b"Extract one grounded source claim.",
                schema_id="semantic_draft_text_v1",
                schema_bytes=semantic_draft_text_schema_bytes(),
                renderer_version="r1d_renderer_v1",
                evidence_selection_policy_id="direct_prose_evidence_v1",
            ),
            repository,
            FixtureExactTokenizer(),
        ).manifest
        fixture_output = (
            b"outcome: claim\n"
            b"subject: HealthyJoCo\n"
            b"relation: identified community health priorities\n"
            b"object_kind: literal\n"
            b"object: healthcare access, mental health, housing, and food security\n"
        )
        runtime = FixtureModelTaskRuntime(fixture_output)
        outcome = run_bounded_extraction(
            BoundedExtractionInput(
                source_id=capture.source.id,
                document_id=capture.document.id,
                representation_id=bundle.representation.id,
                context_manifest_id=manifest.id,
                prompt_bytes=b"Extract one grounded source claim.",
                execution_spec=_fixture_execution_spec(manifest),
                validator_version="r1d-evidence-validator-v1",
            ),
            repository,
            archive,
            runtime,
            Uuid4ModelRunIdFactory(),
            FixtureExactTokenizer(),
            SemanticDraftTaskSchemaRegistry(),
        )
        assert outcome.model_run.status is ModelRunStatus.SUCCEEDED, outcome.model_run.error_message
        assert outcome.proposed_change_batch is not None
        assertion_change = repository.get_proposed_change(
            outcome.proposed_change_batch.proposed_change_ids_by_local_id["assertion_01"]
        )
        assert assertion_change is not None
        assert assertion_change.proposed_json["stable_label"] != "model_claim"
        assert outcome.model_run.extraction_task_id == outcome.extraction_task.id
        assert repository.get_extraction_task(outcome.extraction_task.id) == outcome.extraction_task
        assert repository.get_model_run(outcome.model_run.id) == outcome.model_run
        reviewed_change = assertion_change.model_copy(
            update={
                "review_status": ReviewStatus.REJECTED,
                "updated_at": NOW + timedelta(minutes=1),
            }
        )
        repository.save_proposed_change(reviewed_change)
        retry_outcome = run_bounded_extraction(
            BoundedExtractionInput(
                source_id=capture.source.id,
                document_id=capture.document.id,
                representation_id=bundle.representation.id,
                context_manifest_id=manifest.id,
                prompt_bytes=b"Extract one grounded source claim.",
                execution_spec=_fixture_execution_spec(manifest),
                validator_version="r1d-evidence-validator-v1",
            ),
            repository,
            archive,
            runtime,
            Uuid4ModelRunIdFactory(),
            FixtureExactTokenizer(),
            SemanticDraftTaskSchemaRegistry(),
        )
        assert retry_outcome.model_run.status is ModelRunStatus.SUCCEEDED
        assert retry_outcome.model_run.id != outcome.model_run.id
        assert retry_outcome.extraction_task == outcome.extraction_task
        assert retry_outcome.proposed_change_batch is not None
        assert (
            retry_outcome.proposed_change_batch.evidence_target_ids_by_local_id
            == outcome.proposed_change_batch.evidence_target_ids_by_local_id
        )
        assert (
            retry_outcome.proposed_change_batch.validation_attempt_ids_by_evidence_local_id
            != outcome.proposed_change_batch.validation_attempt_ids_by_evidence_local_id
        )
        assert repository.get_proposed_change(assertion_change.id) == reviewed_change
        assertion_change_id = assertion_change.id
        alternate_output = fixture_output.replace(
            b"relation: identified community health priorities",
            b"relation: reported community health priorities",
        )
        alternate_runtime = FixtureModelTaskRuntime(alternate_output)
        alternate_outcome = run_bounded_extraction(
            BoundedExtractionInput(
                source_id=capture.source.id,
                document_id=capture.document.id,
                representation_id=bundle.representation.id,
                context_manifest_id=manifest.id,
                prompt_bytes=b"Extract one grounded source claim.",
                execution_spec=_fixture_execution_spec(manifest),
                validator_version="r1d-evidence-validator-v1",
            ),
            repository,
            archive,
            alternate_runtime,
            Uuid4ModelRunIdFactory(),
            FixtureExactTokenizer(),
            SemanticDraftTaskSchemaRegistry(),
        )
        assert alternate_outcome.model_run.status is ModelRunStatus.SUCCEEDED
        assert alternate_outcome.model_run.output_digest != outcome.model_run.output_digest
        assert alternate_outcome.proposed_change_batch is not None
        alternate_assertion_change_id = (
            alternate_outcome.proposed_change_batch.proposed_change_ids_by_local_id["assertion_01"]
        )
        assert alternate_assertion_change_id != assertion_change.id
        assert repository.get_proposed_change(assertion_change.id) == reviewed_change
        analysis_run = start_analysis_run(
            AnalysisRunInput(
                document_id=capture.document.id,
                frozen_plan_id=frozen_analysis_plan.id,
                coverage_policy_id=LATEST_COMPLETED_VALID_ATTEMPT_POLICY_ID,
                started_at=NOW,
                items=tuple(
                    AnalysisRunItemInput(
                        analysis_unit_id=unit.id,
                        task_type=unit.task_type,
                        input_fingerprint=(
                            outcome.extraction_task.task_fingerprint
                            if unit.id == focus_unit.id
                            else hashlib.sha256(unit.id.encode()).hexdigest()
                        ),
                        expected_manifest_id=(manifest.id if unit.id == focus_unit.id else None),
                    )
                    for unit in analysis_plan.units
                ),
            ),
            repository,
        )
        record_analysis_item_attempt(
            analysis_run_id=analysis_run.id,
            analysis_unit_id=focus_unit.id,
            model_run_id=outcome.model_run.id,
            ledger_repository=repository,
        )
        incomplete_coverage = build_coverage_report(analysis_run.id, repository)
        assert incomplete_coverage.state is AnalysisCoverageState.INCOMPLETE
        assert incomplete_coverage.integrity_failure_reasons == ()
        assert incomplete_coverage.total_pages == 1
        assert incomplete_coverage.represented_page_numbers == (1,)
        focus_coverage = next(
            coverage
            for coverage in incomplete_coverage.coverage_records
            if coverage.analysis_unit_id == focus_unit.id
        )
        assert focus_coverage.selected_model_run_id == outcome.model_run.id
        assert focus_coverage.all_model_run_ids == (outcome.model_run.id,)
        assert focus_coverage.policy_decision is (
            CoveragePolicyDecision.SELECTED_LATEST_COMPLETED_VALID_ATTEMPT
        )
        assert any(
            coverage.blocking_reason == "missing_manifest"
            for coverage in incomplete_coverage.coverage_records
        )
        alternate_analysis_run = start_analysis_run(
            AnalysisRunInput(
                document_id=capture.document.id,
                frozen_plan_id=frozen_analysis_plan.id,
                coverage_policy_id=LATEST_COMPLETED_VALID_ATTEMPT_POLICY_ID,
                started_at=NOW + timedelta(minutes=4),
                items=tuple(
                    AnalysisRunItemInput(
                        analysis_unit_id=unit.id,
                        task_type=unit.task_type,
                        input_fingerprint=(
                            outcome.extraction_task.task_fingerprint
                            if unit.id == focus_unit.id
                            else hashlib.sha256(unit.id.encode()).hexdigest()
                        ),
                        expected_manifest_id=(manifest.id if unit.id == focus_unit.id else None),
                    )
                    for unit in analysis_plan.units
                ),
            ),
            repository,
        )
        record_analysis_item_attempt(
            analysis_run_id=alternate_analysis_run.id,
            analysis_unit_id=focus_unit.id,
            model_run_id=alternate_outcome.model_run.id,
            ledger_repository=repository,
        )
        alternate_coverage = build_coverage_report(alternate_analysis_run.id, repository)
        alternate_focus_coverage = next(
            coverage
            for coverage in alternate_coverage.coverage_records
            if coverage.analysis_unit_id == focus_unit.id
        )
        assert alternate_focus_coverage.selected_model_run_id == alternate_outcome.model_run.id
        assert alternate_focus_coverage.all_model_run_ids == (alternate_outcome.model_run.id,)

    reopened_archive = LocalArchiveStore(archive_path)
    with sqlite_ledger_transaction(ledger_path) as repository:
        replayed_task = repository.get_extraction_task(outcome.extraction_task.id)
        replayed_run = repository.get_model_run(outcome.model_run.id)
        replayed_change = repository.get_proposed_change(assertion_change_id)
        replayed_alternate_change = repository.get_proposed_change(alternate_assertion_change_id)
        assert replayed_task is not None
        assert replayed_run is not None
        assert replayed_change is not None
        assert replayed_alternate_change is not None
        assert replayed_task.context_manifest_id == manifest.id
        assert replayed_run.extraction_task_id == replayed_task.id
        assert replayed_run.execution_receipt is not None
        assert replayed_run.execution_receipt["input_token_count"] == manifest.input_token_count
        assert replayed_run.execution_diagnostics["deadline_milliseconds"] == 300000
        assert replayed_run.execution_diagnostics["first_response_event_milliseconds"] is None
        elapsed_milliseconds = replayed_run.execution_diagnostics["elapsed_milliseconds"]
        assert isinstance(elapsed_milliseconds, int)
        assert elapsed_milliseconds >= 0
        assert (
            render_context(
                manifest.id,
                repository,
                FixtureExactTokenizer(),
                b"Extract one grounded source claim.",
                semantic_draft_text_schema_bytes(),
            )
            == runtime.requests[0].rendered_input
        )
        evidence_links = replayed_change.proposed_json["evidence_links"]
        assert isinstance(evidence_links, list)
        assert isinstance(evidence_links[0], dict)
        evidence_target_id = evidence_links[0]["evidence_target_id"]
        assert isinstance(evidence_target_id, str)
        evidence = repository.get_evidence_target(evidence_target_id)
        assert evidence is not None
        assert evidence.node_ids == (priority_node.id,)
        runs = repository.list_model_runs_for_task(replayed_task.id)
        assert len(runs) == 3
        assert {run.output_digest for run in runs} == {
            outcome.model_run.output_digest,
            alternate_outcome.model_run.output_digest,
        }
        first_provenance = repository.get_provenance_activity(
            outcome.proposed_change_batch.provenance_activity_id
        )
        alternate_provenance = repository.get_provenance_activity(
            alternate_outcome.proposed_change_batch.provenance_activity_id
        )
        assert first_provenance is not None
        assert alternate_provenance is not None
        assert first_provenance != alternate_provenance
        restarted_coverage = build_coverage_report(analysis_run.id, repository)
        assert restarted_coverage == incomplete_coverage
        assert build_coverage_report(alternate_analysis_run.id, repository) == alternate_coverage

    assert len(runtime.requests) == 2
    assert runtime.requests[0].context_manifest_id == manifest.id
    assert runtime.requests[0].execution_spec.model_profile_id == manifest.model_profile_id
    assert runtime.requests[0].execution_spec.model_identity.tokenizer_id == manifest.tokenizer_id
    assert runtime.requests[0].execution_spec.context_manifest_digest == manifest.manifest_digest
    assert outcome.extraction_task.execution_spec_digest == outcome.model_run.execution_spec_digest
    assert reopened_archive.read_model_run_output(outcome.model_run.id) == fixture_output
    assert reopened_archive.read_model_run_output(retry_outcome.model_run.id) == fixture_output
    assert (
        reopened_archive.read_model_run_output(alternate_outcome.model_run.id) == alternate_output
    )


def _r1d_output(*, organization_name: str, relation_label: str) -> bytes:
    return (
        b"outcome: claim\n"
        + f"subject: {organization_name}\n".encode()
        + f"relation: {relation_label}\n".encode()
        + b"object_kind: literal\n"
        + b"object: healthcare access, mental health, housing, and food security\n"
    )


def test_sqlite_model_run_publication_fault_matrix_is_atomic_and_retryable(tmp_path: Path) -> None:
    ledger_path = tmp_path / "ledger.db"
    archive = LocalArchiveStore(tmp_path / "archive")
    archive.initialize()
    SQLiteLedgerInitializer(ledger_path).initialize()
    request = _capture_request()
    identity_policy = StableSourceIdentityPolicy()
    capture_identity_result = capture_identity(request, identity_policy)
    archive.put_if_absent_or_identical(
        capture_identity_result.raw_blob_id,
        RAW_PDF,
        RAW_PDF_DIGEST,
    )
    with sqlite_ledger_transaction(ledger_path) as repository:
        capture = capture_source(request, repository, identity_policy)
        ingest_outcome = ingest_pdf(
            _ingest_input(capture.document.id, capture.raw_blob.id),
            repository,
            DoclingPdfParser(DoclingPdfParserConfig()),
            Uuid4ProcessingAttemptIdFactory(),
            FixtureProcessingClock(),
        )
        assert ingest_outcome.representation_id is not None
        bundle = repository.get_document_representation_bundle(ingest_outcome.representation_id)
        assert bundle is not None
        priority_node = _priority_paragraph(bundle)
        focus_unit = next(
            unit
            for unit in plan_analysis_units(
                AnalysisUnitPlanningInput(
                    bundle.representation.id, "r1d_fault_matrix_v1", "claim_extraction"
                ),
                repository,
            ).units
            if unit.focus_node_ids == (priority_node.id,)
        )
        manifest = build_context_manifest(
            ContextManifestInput(
                analysis_unit=focus_unit,
                model_profile=ContextModelProfile("r1d_fixture_model", 512, 64, 16),
                prompt_id="r1d_claim_extraction",
                prompt_bytes=b"Extract one grounded source claim.",
                schema_id="semantic_draft_text_v1",
                schema_bytes=semantic_draft_text_schema_bytes(),
                renderer_version="r1d_renderer_v1",
                evidence_selection_policy_id="focus_node_evidence_v1",
            ),
            repository,
            FixtureExactTokenizer(),
        ).manifest
        baseline_output = _r1d_output(
            organization_name="HealthyJoCo",
            relation_label="identified community health priorities",
        )
        baseline_outcome = run_bounded_extraction(
            BoundedExtractionInput(
                source_id=capture.source.id,
                document_id=capture.document.id,
                representation_id=bundle.representation.id,
                context_manifest_id=manifest.id,
                prompt_bytes=b"Extract one grounded source claim.",
                execution_spec=_fixture_execution_spec(manifest),
                validator_version="r1d-fault-validator-v1",
            ),
            repository,
            archive,
            FixtureModelTaskRuntime(baseline_output),
            Uuid4ModelRunIdFactory(),
            FixtureExactTokenizer(),
            SemanticDraftTaskSchemaRegistry(),
        )
        assert baseline_outcome.proposed_change_batch is not None
        baseline_assertion_id = (
            baseline_outcome.proposed_change_batch.proposed_change_ids_by_local_id["assertion_01"]
        )
        baseline_assertion = repository.get_proposed_change(baseline_assertion_id)
        assert baseline_assertion is not None
        reviewed_assertion = baseline_assertion.model_copy(
            update={
                "review_status": ReviewStatus.REJECTED,
                "updated_at": NOW + timedelta(seconds=1),
            }
        )
        repository.save_proposed_change(reviewed_assertion)

    def publication_state(repository: SQLiteLedgerRepository) -> tuple[object, ...]:
        return (
            repository.list_provenance_activities(),
            repository.list_evidence_targets(),
            repository.list_evidence_validation_attempts(),
            repository.list_proposed_changes(),
        )

    fault_points = (
        "AFTER_PROVENANCE",
        "AFTER_EVIDENCE_TARGET",
        "AFTER_VALIDATION_ATTEMPT",
        "AFTER_ASSERTION_PROPOSAL",
        "BEFORE_SUCCESSFUL_MODEL_RUN",
        "AFTER_SUCCESSFUL_MODEL_RUN",
        "BEFORE_SAVEPOINT_RELEASE",
    )

    class FaultingRepository(SQLiteLedgerRepository):
        def __init__(self, connection: sqlite3.Connection, fault_point: str) -> None:
            super().__init__(connection)
            self._fault_point = fault_point

        def _successful_model_run_publication_checkpoint(self, name: str) -> None:
            if name == self._fault_point:
                raise OSError(f"injected {self._fault_point}")

    failed_outcomes: list[BoundedExtractionOutcome] = []
    retry_outcomes: list[BoundedExtractionOutcome] = []
    for index, fault_point in enumerate(fault_points, start=1):
        output = _r1d_output(
            organization_name="HealthyJoCo",
            relation_label=f"reported community health priorities {index}",
        )
        with sqlite3.connect(ledger_path) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN")

            repository = FaultingRepository(connection, fault_point)
            before = publication_state(repository)
            failed = run_bounded_extraction(
                BoundedExtractionInput(
                    source_id=capture.source.id,
                    document_id=capture.document.id,
                    representation_id=bundle.representation.id,
                    context_manifest_id=manifest.id,
                    prompt_bytes=b"Extract one grounded source claim.",
                    execution_spec=_fixture_execution_spec(manifest),
                    validator_version="r1d-fault-validator-v1",
                ),
                repository,
                archive,
                FixtureModelTaskRuntime(output),
                Uuid4ModelRunIdFactory(),
                FixtureExactTokenizer(),
                SemanticDraftTaskSchemaRegistry(),
            )
            assert failed.model_run.status is ModelRunStatus.PUBLISH_FAILED
            assert publication_state(repository) == before
            assert repository.get_proposed_change(baseline_assertion_id) == reviewed_assertion
            connection.commit()
        assert archive.read_model_run_output(failed.model_run.id) == output
        failed_outcomes.append(failed)

        with sqlite_ledger_transaction(ledger_path) as repository:
            retried = run_bounded_extraction(
                BoundedExtractionInput(
                    source_id=capture.source.id,
                    document_id=capture.document.id,
                    representation_id=bundle.representation.id,
                    context_manifest_id=manifest.id,
                    prompt_bytes=b"Extract one grounded source claim.",
                    execution_spec=_fixture_execution_spec(manifest),
                    validator_version="r1d-fault-validator-v1",
                ),
                repository,
                archive,
                FixtureModelTaskRuntime(output),
                Uuid4ModelRunIdFactory(),
                FixtureExactTokenizer(),
                SemanticDraftTaskSchemaRegistry(),
            )
            assert retried.model_run.status is ModelRunStatus.SUCCEEDED
            assert repository.get_proposed_change(baseline_assertion_id) == reviewed_assertion
            retry_outcomes.append(retried)

    reopened_archive = LocalArchiveStore(archive.archive_root)
    with sqlite_ledger_transaction(ledger_path) as repository:
        runs = repository.list_model_runs_for_task(baseline_outcome.extraction_task.id)
        assert len(runs) == 1 + 2 * len(fault_points)
        assert sum(run.status is ModelRunStatus.PUBLISH_FAILED for run in runs) == len(fault_points)
        assert sum(run.status is ModelRunStatus.SUCCEEDED for run in runs) == 1 + len(fault_points)
        assert repository.get_proposed_change(baseline_assertion_id) == reviewed_assertion
    for outcome in (*failed_outcomes, *retry_outcomes):
        assert reopened_archive.read_model_run_output(outcome.model_run.id)


def _priority_sentence_batch(
    source_id: str,
    document_id: str,
    manifest: GroundedCandidateContext,
    sentence: str,
) -> GroundedCandidateBatchInput:
    assert len(manifest.text_views) == 1
    assert len(manifest.nodes) == 1
    text_view = manifest.text_views[0]
    priority_node = manifest.nodes[0]
    start_char = text_view.text.index(sentence)
    end_char = start_char + len(sentence)
    return GroundedCandidateBatchInput(
        task_fingerprint="d" * 64,
        source_id=source_id,
        document_id=document_id,
        representation_id=manifest.representation_id,
        model_name="r1b-bounded-fixture-producer",
        prompt_id="r1b-priority-sentence",
        validator_version="r1b-v1",
        submitted_at=NOW,
        organizations=(GroundedOrganizationCandidate("healthy_joco", "HealthyJoCo"),),
        evidence=(
            GroundedEvidenceCandidate(
                local_id="priority_sentence",
                text_view_id=text_view.id,
                start_char=start_char,
                end_char=end_char,
                exact_text=sentence,
                node_ids=(priority_node.id,),
                pdf_region_ids=priority_node.source_region_ids,
                suffix_text=PRIORITY_SUFFIX,
            ),
        ),
        assertions=(
            GroundedAssertionCandidate(
                local_id="priority_claim",
                subject_organization_local_id="healthy_joco",
                evidence_local_id="priority_sentence",
                relation_label="identified community health priorities",
                object=GroundedLiteralObject(
                    "healthcare access, mental health, housing, and food security"
                ),
            ),
        ),
    )


def _assert_persisted_bundle(
    expected: DocumentRepresentationBundle,
    actual: DocumentRepresentationBundle,
) -> None:
    assert actual.representation == expected.representation
    assert actual.text_views == tuple(sorted(expected.text_views, key=lambda view: view.id))
    assert actual.nodes == tuple(sorted(expected.nodes, key=lambda node: node.id))
    assert actual.edges == tuple(sorted(expected.edges, key=lambda edge: edge.id))
    assert actual.source_regions == tuple(
        sorted(expected.source_regions, key=lambda region: region.id)
    )
    assert actual.quality_report == expected.quality_report


def _release_region_receipt(bundle: DocumentRepresentationBundle) -> str:
    """Expose the exact public fixture's node boundaries if its shape changes."""
    views = {view.id: view.text for view in bundle.text_views}
    regions = {
        region.id: (region.page_number, region.left, region.top, region.right, region.bottom)
        for region in bundle.source_regions
    }
    lines: list[str] = []
    for node in bundle.nodes:
        if node.node_type == "document":
            continue
        text = views[node.text_view_id][node.start_char : node.end_char]
        boxes = [regions[ref] for ref in node.source_region_ids]
        lines.append(
            f"{node.order_index} {node.node_type} [{node.start_char}:{node.end_char}] "
            f"{boxes} {text!r}"
        )
    return "\n".join(lines)


def _assert_r1a_representation(
    bundle: DocumentRepresentationBundle,
    parse_result: PdfParseResult,
) -> None:
    preflight = parse_result.preflight
    assert preflight.page_count == 1
    assert preflight.warnings == ()
    assert preflight.pages == (
        PdfPagePreflight(
            page_index=1,
            width=612.0,
            height=792.0,
            rotation=0,
            embedded_text_character_count=2484,
            crop_right=612.0,
            crop_bottom=792.0,
            image_coverage=0.010242698477992595,
            suspicious_glyph_rate=0.0012077294685990338,
            glyph_issue_count=3,
        ),
    )
    assert parse_result.blocking_reasons == ()

    assert bundle.quality_report.analyzability is RepresentationAnalyzability.ACCEPTABLE
    assert bundle.quality_report.issues == ()
    snapshot = press_release_capture(bundle.representation.parser_version)
    assert bundle.quality_report.metric_values == {
        **snapshot.metrics,
        "page_count": 1,
        "covered_page_count": 1,
        "list_item_node_count": 0,
        "furniture_node_count": 2,
        "ocr_node_count": 0,
        "table_count": 0,
        "table_cell_count": 0,
        "table_fragment_count": 0,
    }, _release_region_receipt(bundle)
    assert len(bundle.text_views) == 2
    views_by_kind = {view.kind: view for view in bundle.text_views}
    assert set(views_by_kind) == {TextViewKind.LOGICAL, TextViewKind.DISPLAY}
    text_view = views_by_kind[TextViewKind.LOGICAL]
    display_view = views_by_kind[TextViewKind.DISPLAY]
    assert text_view.text.startswith("Danielle Pettit-Majewski, Director\nPRESS RELEASE\n")
    assert "A community where all can achieve optimal health." not in text_view.text
    assert "A community where all can achieve optimal health." in display_view.text
    assert "PRESS RELEASE" in display_view.text

    root, *content_nodes = bundle.nodes
    assert root.node_type == "document"
    assert (root.start_char, root.end_char) == (0, len(text_view.text))
    assert tuple(node.order_index for node in bundle.nodes) == tuple(range(len(bundle.nodes)))
    assert {node.node_type for node in content_nodes} == {"furniture", "heading", "paragraph"}
    views_by_id = {view.id: view for view in bundle.text_views}
    assert all(
        views_by_id[node.text_view_id].text[node.start_char : node.end_char]
        for node in content_nodes
    )
    assert all(node.source_region_ids for node in content_nodes)
    if bundle.representation.parser_version == "2.153.0":
        headings = tuple(
            views_by_id[node.text_view_id].text[node.start_char : node.end_char]
            for node in content_nodes
            if node.node_type == "heading"
        )
        assert headings == (
            "PRESS RELEASE",
            "For Immediate Release",
            "Johnson County Public Health's HealthyJoCo Releases Community Health Improvement Plan",
        ), _release_region_receipt(bundle)
    contains_edges = tuple(edge for edge in bundle.edges if edge.edge_type == "contains")
    assert tuple(edge.to_node_id for edge in contains_edges) == tuple(
        node.id for node in content_nodes
    )
    reading_edges = tuple(edge for edge in bundle.edges if edge.edge_type == "reading_order")
    logical_nodes = tuple(node for node in content_nodes if node.node_type != "furniture")
    assert len(reading_edges) == len(logical_nodes) - 1

    preflight_pages = {page.page_index: page for page in preflight.pages}
    assert {region.page_number for region in bundle.source_regions} == set(preflight_pages)
    for region in bundle.source_regions:
        page = preflight_pages[region.page_number]
        assert region.coordinate_system == "pdf_points_top_left_v1"
        assert (region.page_width, region.page_height) == (page.width, page.height)
        assert 0 <= region.left < region.right <= page.width
        assert 0 <= region.top < region.bottom <= page.height

    (selected_paragraph,) = (
        node
        for node in content_nodes
        if node.node_type == "paragraph"
        and node.text_view_id == text_view.id
        and hashlib.sha256(text_view.text[node.start_char : node.end_char].encode()).hexdigest()
        == snapshot.iowa_paragraph_sha256
    )
    selected_region = next(
        region
        for region in bundle.source_regions
        if region.id == selected_paragraph.source_region_ids[0]
    )
    assert selected_region.page_number == 1
    assert abs(selected_region.left - 72.024) < 0.000001
    assert abs(selected_region.top - 268.25288) < 0.000001
    assert abs(selected_region.right - snapshot.iowa_right) < 0.000001
    assert abs(selected_region.bottom - 328.67496707182323) < 0.000001
