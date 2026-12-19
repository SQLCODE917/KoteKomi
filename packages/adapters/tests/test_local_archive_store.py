import hashlib
import json
from pathlib import Path

import pytest
from kotekomi_adapters import LocalArchiveStore
from kotekomi_application import (
    ArchivePutDisposition,
    DocumentEntityReconciliationPreview,
    HybridDocumentCoverageReport,
    HybridDocumentCoverageStatus,
    HybridEntityGroundingStatus,
    HybridEventSemanticsStatus,
    HybridEventTriggerStatus,
    HybridPipelinePolicyManifest,
    HybridPreviewStatus,
    ReconciledDocumentProposalPlan,
    StagedArchiveObject,
    StandingFactPlan,
    build_hybrid_entity_grounding_preview_record,
    build_hybrid_event_semantics_preview,
    build_hybrid_event_trigger_preview,
    build_hybrid_extraction_preview,
    build_hybrid_proposal_plan_record,
    build_hybrid_reference_preview_record,
    canonical_document_entity_reconciliation_preview_bytes,
    canonical_hybrid_document_coverage_report_bytes,
    canonical_hybrid_entity_grounding_preview_bytes,
    canonical_hybrid_event_semantics_preview_bytes,
    canonical_hybrid_event_trigger_preview_bytes,
    canonical_hybrid_extraction_preview_bytes,
    canonical_hybrid_pipeline_policy_manifest_bytes,
    canonical_hybrid_proposal_plan_bytes,
    canonical_hybrid_reference_preview_bytes,
    canonical_reconciled_document_proposal_plan_bytes,
    canonical_standing_fact_plan_bytes,
    hybrid_entity_grounding_preview_sha256,
    hybrid_event_semantics_preview_sha256,
    hybrid_extraction_preview_sha256,
    hybrid_reference_preview_sha256,
)
from kotekomi_domain import hybrid_event_semantics_profile_sha256


def test_initialize_creates_archive_directories(tmp_path: Path) -> None:
    store = LocalArchiveStore(tmp_path)

    store.initialize()

    assert (tmp_path / "sources" / "raw").is_dir()
    assert not (tmp_path / "documents" / "extracted").exists()
    assert (tmp_path / "attachments").is_dir()
    assert (tmp_path / "briefings" / "daily").is_dir()
    assert (tmp_path / "extraction" / "previews").is_dir()
    assert (tmp_path / "extraction" / "reference-previews").is_dir()
    assert (tmp_path / "extraction" / "entity-grounding-previews").is_dir()
    assert (tmp_path / "extraction" / "entity-reconciliation-previews").is_dir()
    assert (tmp_path / "extraction" / "document-proposal-plans").is_dir()
    assert (tmp_path / "extraction" / "event-trigger-previews").is_dir()
    assert (tmp_path / "extraction" / "event-semantic-previews").is_dir()
    assert (tmp_path / "extraction" / "proposal-plans").is_dir()
    assert (tmp_path / "extraction" / "standing-fact-plans").is_dir()
    assert (tmp_path / "extraction" / "document-policies").is_dir()
    assert (tmp_path / "extraction" / "paragraph-receipts").is_dir()
    assert (tmp_path / "extraction" / "document-coverage").is_dir()
    assert (tmp_path / "transformations").is_dir()


def test_put_reuse_restart_and_corruption_rejection_for_hybrid_document_evidence(
    tmp_path: Path,
) -> None:
    store = LocalArchiveStore(tmp_path)
    store.initialize()
    manifest, report = _empty_hybrid_document_evidence()
    manifest_bytes = canonical_hybrid_pipeline_policy_manifest_bytes(manifest)
    report_bytes = canonical_hybrid_document_coverage_report_bytes(report)

    first_manifest = store.put_hybrid_pipeline_policy_manifest(
        manifest,
        manifest_bytes,
        hashlib.sha256(manifest_bytes).hexdigest(),
    )
    second_manifest = store.put_hybrid_pipeline_policy_manifest(
        manifest,
        manifest_bytes,
        hashlib.sha256(manifest_bytes).hexdigest(),
    )
    first_report = store.put_hybrid_document_coverage_report(
        report,
        report_bytes,
        hashlib.sha256(report_bytes).hexdigest(),
    )
    second_report = store.put_hybrid_document_coverage_report(
        report,
        report_bytes,
        hashlib.sha256(report_bytes).hexdigest(),
    )

    assert first_manifest.disposition is ArchivePutDisposition.CREATED
    assert second_manifest.disposition is ArchivePutDisposition.REUSED
    assert first_report.disposition is ArchivePutDisposition.CREATED
    assert second_report.disposition is ArchivePutDisposition.REUSED
    restarted = LocalArchiveStore(tmp_path)
    assert restarted.read_hybrid_pipeline_policy_manifest(manifest.id) == manifest_bytes
    assert restarted.read_hybrid_document_coverage_report(report.id) == report_bytes
    assert (
        restarted.find_hybrid_document_coverage_report_by_sha256(
            hashlib.sha256(report_bytes).hexdigest()
        )
        == report.id
    )
    assert restarted.find_hybrid_document_coverage_report_by_sha256("0" * 64) is None

    report_path = tmp_path / "extraction" / "document-coverage" / f"{report.id}.json"
    for payload, error in (
        (b"{}\n", "contract validation"),
        (b" " + report_bytes, "does not use canonical encoding"),
    ):
        report_path.write_bytes(payload)
        with pytest.raises(ValueError, match=error):
            restarted.read_hybrid_document_coverage_report(report.id)
        with pytest.raises(ValueError, match=error):
            restarted.find_hybrid_document_coverage_report_by_sha256(
                hashlib.sha256(payload).hexdigest()
            )


def test_ingestion_evidence_paths_are_adapter_owned() -> None:
    store = LocalArchiveStore(Path("unused"))

    assert (
        store.ingestion_evidence_path("hp4_event_triggers", "htp_fixture")
        == "extraction/event-trigger-previews/htp_fixture.json"
    )
    with pytest.raises(ValueError, match="Unsupported ingestion evidence type"):
        store.ingestion_evidence_path("unknown", "record")


def test_put_and_read_raw_source(tmp_path: Path) -> None:
    store = LocalArchiveStore(tmp_path)
    content = b"raw source bytes"

    outcome = store.put_if_absent_or_identical(
        "src_article_a", content, hashlib.sha256(content).hexdigest()
    )
    archive_object = outcome.object

    assert archive_object.relative_path == "sources/raw/src_article_a.bin"
    assert archive_object.size_bytes == len(b"raw source bytes")
    assert not Path(archive_object.relative_path).is_absolute()
    assert ".." not in Path(archive_object.relative_path).parts
    assert store.read_raw_source("src_article_a") == b"raw source bytes"


def test_put_and_read_model_run_output(tmp_path: Path) -> None:
    store = LocalArchiveStore(tmp_path)
    content = b"outcome: abstain\nreason: ambiguous\n"

    outcome = store.put_model_run_output(
        "mrn_fixture_output",
        content,
        hashlib.sha256(content).hexdigest(),
    )

    assert outcome.object.relative_path == "model-runs/mrn_fixture_output.json"
    assert store.read_model_run_output("mrn_fixture_output") == content


def test_put_reuse_and_restart_hybrid_extraction_preview(tmp_path: Path) -> None:
    store = LocalArchiveStore(tmp_path)
    store.initialize()
    preview = build_hybrid_extraction_preview(
        representation_id="rep_fixture",
        paragraph_node_id="nod_fixture",
        context_manifest_id="ctx_fixture",
        ontology_card_sha256="a" * 64,
        terminal_status=HybridPreviewStatus.COMPLETE,
    )
    payload = canonical_hybrid_extraction_preview_bytes(preview)
    digest = hybrid_extraction_preview_sha256(preview)

    created = store.put_hybrid_extraction_preview(preview, payload, digest)
    reused = store.put_hybrid_extraction_preview(preview, payload, digest)
    reopened = LocalArchiveStore(tmp_path)

    assert created.disposition is ArchivePutDisposition.CREATED
    expected_path = f"extraction/previews/{preview.id}.json"
    assert created.object.relative_path == expected_path
    assert store.ingestion_evidence_path("hp1_mentions", preview.id) == expected_path
    assert reused.disposition is ArchivePutDisposition.REUSED
    assert reopened.read_hybrid_extraction_preview(preview.id) == payload


def test_hybrid_extraction_preview_rejects_immutable_identity_conflict(
    tmp_path: Path,
) -> None:
    store = LocalArchiveStore(tmp_path)
    store.initialize()
    preview = build_hybrid_extraction_preview(
        representation_id="rep_fixture",
        paragraph_node_id="nod_fixture",
        context_manifest_id="ctx_fixture",
        ontology_card_sha256="a" * 64,
        terminal_status=HybridPreviewStatus.COMPLETE,
    )
    payload = canonical_hybrid_extraction_preview_bytes(preview)
    digest = hybrid_extraction_preview_sha256(preview)
    store.put_hybrid_extraction_preview(preview, payload, digest)
    stored_path = tmp_path / "extraction" / "previews" / f"{preview.id}.json"
    stored_path.write_bytes(b"different bytes")

    with pytest.raises(ValueError, match="immutable identity"):
        store.put_hybrid_extraction_preview(preview, payload, digest)


def test_put_reuse_and_restart_hybrid_reference_preview(tmp_path: Path) -> None:
    store = LocalArchiveStore(tmp_path)
    store.initialize()
    parent = build_hybrid_extraction_preview(
        representation_id="rep_fixture",
        paragraph_node_id="nod_fixture",
        context_manifest_id="ctx_fixture",
        ontology_card_sha256="a" * 64,
        terminal_status=HybridPreviewStatus.COMPLETE,
    )
    preview = build_hybrid_reference_preview_record(
        parent_preview_id=parent.id,
        parent_preview_sha256=hybrid_extraction_preview_sha256(parent),
        representation_id="rep_fixture",
        alias_declarations=(),
        reference_decisions=(),
        traces=(),
    )
    payload = canonical_hybrid_reference_preview_bytes(preview)
    digest = hybrid_reference_preview_sha256(preview)

    created = store.put_hybrid_reference_preview(preview, payload, digest)
    reused = store.put_hybrid_reference_preview(preview, payload, digest)
    reopened = LocalArchiveStore(tmp_path)

    assert created.disposition is ArchivePutDisposition.CREATED
    expected_path = f"extraction/reference-previews/{preview.id}.json"
    assert created.object.relative_path == expected_path
    assert store.ingestion_evidence_path("hp2_references", preview.id) == expected_path
    assert reused.disposition is ArchivePutDisposition.REUSED
    assert reopened.read_hybrid_reference_preview(preview.id) == payload


def test_hybrid_reference_preview_rejects_tampered_stored_bytes(tmp_path: Path) -> None:
    store = LocalArchiveStore(tmp_path)
    store.initialize()
    parent = build_hybrid_extraction_preview(
        representation_id="rep_fixture",
        paragraph_node_id="nod_fixture",
        context_manifest_id="ctx_fixture",
        ontology_card_sha256="a" * 64,
        terminal_status=HybridPreviewStatus.COMPLETE,
    )
    preview = build_hybrid_reference_preview_record(
        parent_preview_id=parent.id,
        parent_preview_sha256=hybrid_extraction_preview_sha256(parent),
        representation_id="rep_fixture",
        alias_declarations=(),
        reference_decisions=(),
        traces=(),
    )
    payload = canonical_hybrid_reference_preview_bytes(preview)
    store.put_hybrid_reference_preview(
        preview,
        payload,
        hybrid_reference_preview_sha256(preview),
    )
    stored = tmp_path / "extraction" / "reference-previews" / f"{preview.id}.json"
    stored.write_bytes(b"different bytes")

    with pytest.raises(ValueError):
        store.read_hybrid_reference_preview(preview.id)


def test_put_reuse_and_restart_hybrid_entity_grounding_preview(tmp_path: Path) -> None:
    store = LocalArchiveStore(tmp_path)
    store.initialize()
    preview = build_hybrid_entity_grounding_preview_record(
        parent_preview_id="hrp_" + "1" * 24,
        parent_preview_sha256="a" * 64,
        mention_preview_id="hxp_" + "2" * 24,
        mention_preview_sha256="b" * 64,
        representation_id="rep_fixture",
        eligibility=(),
        link_evidence=(),
        extraction_task_ids=(),
        model_run_ids=(),
        traces=(),
        terminal_status=HybridEntityGroundingStatus.COMPLETE,
        diagnostics=(),
    )
    payload = canonical_hybrid_entity_grounding_preview_bytes(preview)
    digest = hybrid_entity_grounding_preview_sha256(preview)

    created = store.put_hybrid_entity_grounding_preview(preview, payload, digest)
    reused = store.put_hybrid_entity_grounding_preview(preview, payload, digest)
    reopened = LocalArchiveStore(tmp_path)

    assert created.disposition is ArchivePutDisposition.CREATED
    expected_path = f"extraction/entity-grounding-previews/{preview.id}.json"
    assert created.object.relative_path == expected_path
    assert store.ingestion_evidence_path("hp3_grounding", preview.id) == expected_path
    assert reused.disposition is ArchivePutDisposition.REUSED
    assert reopened.read_hybrid_entity_grounding_preview(preview.id) == payload


def test_hybrid_event_trigger_archive_validates_and_preserves_immutable_bytes(
    tmp_path: Path,
) -> None:
    store = LocalArchiveStore(tmp_path)
    store.initialize()
    inputs = {
        "parent_preview_id": "hgp_" + "1" * 24,
        "parent_preview_sha256": "a" * 64,
        "reference_preview_id": "hrp_" + "2" * 24,
        "reference_preview_sha256": "b" * 64,
        "mention_preview_id": "hxp_" + "3" * 24,
        "mention_preview_sha256": "c" * 64,
        "representation_id": "rep_fixture",
        "context_manifest_ids": ("ctx_trigger",),
        "terminal_status": HybridEventTriggerStatus.COMPLETE,
    }
    preview = build_hybrid_event_trigger_preview(**inputs, paragraph_node_id="nod_fixture")
    other = build_hybrid_event_trigger_preview(**inputs, paragraph_node_id="nod_other")
    payload = canonical_hybrid_event_trigger_preview_bytes(preview)
    other_payload = canonical_hybrid_event_trigger_preview_bytes(other)
    digest = hashlib.sha256(payload).hexdigest()
    expected_path = f"extraction/event-trigger-previews/{preview.id}.json"
    stored = tmp_path / expected_path

    for invalid, error in (
        (b" " + payload, "HybridEventTriggerPreview does not use canonical encoding"),
        (other_payload, "HybridEventTriggerPreview payload is not its canonical DTO encoding"),
    ):
        with pytest.raises(ValueError, match=error):
            store.put_hybrid_event_trigger_preview(
                preview, invalid, hashlib.sha256(invalid).hexdigest()
            )
        assert not stored.exists()

    created = store.put_hybrid_event_trigger_preview(preview, payload, digest)
    reused = store.put_hybrid_event_trigger_preview(preview, payload, digest)
    reopened = LocalArchiveStore(tmp_path)

    assert created.disposition is ArchivePutDisposition.CREATED
    assert created.object.relative_path == expected_path
    assert store.ingestion_evidence_path("hp4_event_triggers", preview.id) == expected_path
    assert reused.disposition is ArchivePutDisposition.REUSED
    assert reopened.read_hybrid_event_trigger_preview(preview.id) == (payload, preview)

    for conflicting, read_error in (
        (b" " + payload, "HybridEventTriggerPreview does not use canonical encoding"),
        (other_payload, "Stored HybridEventTriggerPreview failed canonical validation"),
        (b"different bytes", "HybridEventTriggerPreview is not valid JSON"),
    ):
        stored.write_bytes(conflicting)
        with pytest.raises(ValueError, match="conflicts with its immutable identity"):
            store.put_hybrid_event_trigger_preview(preview, payload, digest)
        assert stored.read_bytes() == conflicting
        with pytest.raises(ValueError, match=read_error):
            reopened.read_hybrid_event_trigger_preview(preview.id)


def test_put_reuse_and_restart_hybrid_event_semantics_preview(tmp_path: Path) -> None:
    store = LocalArchiveStore(tmp_path)
    store.initialize()
    preview = build_hybrid_event_semantics_preview(
        parent_preview_id="htp_" + "1" * 24,
        parent_preview_sha256="a" * 64,
        representation_id="rep_fixture",
        paragraph_node_id="nod_fixture",
        ontology_profile_id="hybrid_event_semantics_v4",
        ontology_profile_sha256=hybrid_event_semantics_profile_sha256(),
        frame_selection_prompt_sha256="b" * 64,
        frame_selection_schema_sha256="c" * 64,
        frame_fit_prompt_sha256="d" * 64,
        frame_fit_schema_sha256="e" * 64,
        role_selection_prompt_sha256="d" * 64,
        role_selection_schema_sha256="e" * 64,
        presentation_prompt_sha256="2" * 64,
        presentation_schema_sha256="3" * 64,
        support_prompt_sha256="f" * 64,
        support_schema_sha256="1" * 64,
        terminal_status=HybridEventSemanticsStatus.COMPLETE,
    )
    payload = canonical_hybrid_event_semantics_preview_bytes(preview)
    digest = hybrid_event_semantics_preview_sha256(preview)

    created = store.put_hybrid_event_semantics_preview(preview, payload, digest)
    reused = store.put_hybrid_event_semantics_preview(preview, payload, digest)
    reopened = LocalArchiveStore(tmp_path)

    assert created.disposition is ArchivePutDisposition.CREATED
    expected_path = f"extraction/event-semantic-previews/{preview.id}.json"
    assert created.object.relative_path == expected_path
    assert store.ingestion_evidence_path("hp6_event_semantics", preview.id) == expected_path
    assert reused.disposition is ArchivePutDisposition.REUSED
    assert reopened.read_hybrid_event_semantics_preview(preview.id) == (payload, preview)

    stored = tmp_path / "extraction" / "event-semantic-previews" / f"{preview.id}.json"
    stored.write_bytes(b"different bytes")
    with pytest.raises(ValueError, match="conflicts with its immutable identity"):
        store.put_hybrid_event_semantics_preview(preview, payload, digest)
    with pytest.raises(ValueError, match="is not valid JSON"):
        reopened.read_hybrid_event_semantics_preview(preview.id)

    other_source = build_hybrid_event_semantics_preview(
        **(
            preview.model_dump(exclude={"id"})
            | {
                "representation_id": "rep_other_fixture",
                "paragraph_node_id": "nod_other_fixture",
            }
        )
    )
    other_payload = canonical_hybrid_event_semantics_preview_bytes(other_source)
    store.put_hybrid_event_semantics_preview(
        other_source, other_payload, hybrid_event_semantics_preview_sha256(other_source)
    )
    assert reopened.read_hybrid_event_semantics_preview(other_source.id) == (
        other_payload,
        other_source,
    )
    stored.write_bytes(other_payload)
    with pytest.raises(
        ValueError, match="Stored HybridEventSemanticsPreview failed canonical validation"
    ):
        reopened.read_hybrid_event_semantics_preview(preview.id)


def test_put_reuse_restart_and_corruption_rejection_for_hybrid_proposal_plan(
    tmp_path: Path,
) -> None:
    store = LocalArchiveStore(tmp_path)
    store.initialize()
    plan = build_hybrid_proposal_plan_record(
        parent_preview_id="hsp_" + "1" * 24,
        parent_preview_sha256="a" * 64,
        representation_id="rep_fixture",
        paragraph_node_id="nod_fixture",
        provenance_activity_id="prv_" + "2" * 24,
    )
    payload = canonical_hybrid_proposal_plan_bytes(plan)
    digest = hashlib.sha256(payload).hexdigest()

    created = store.put_hybrid_proposal_plan(plan, payload, digest)
    reused = store.put_hybrid_proposal_plan(plan, payload, digest)
    reopened = LocalArchiveStore(tmp_path)

    assert created.disposition is ArchivePutDisposition.CREATED
    expected_path = f"extraction/proposal-plans/{plan.id}.json"
    assert created.object.relative_path == expected_path
    assert store.ingestion_evidence_path("hp7_proposal_plan", plan.id) == expected_path
    assert reused.disposition is ArchivePutDisposition.REUSED
    assert reopened.read_hybrid_proposal_plan(plan.id) == payload

    stored = tmp_path / "extraction" / "proposal-plans" / f"{plan.id}.json"
    stored.write_bytes(b"different bytes")
    with pytest.raises(ValueError, match="conflicts with its immutable identity"):
        store.put_hybrid_proposal_plan(plan, payload, digest)
    with pytest.raises(ValueError):
        reopened.read_hybrid_proposal_plan(plan.id)


def test_put_reuse_restart_and_corruption_rejection_for_standing_fact_plan(
    tmp_path: Path,
) -> None:
    store = LocalArchiveStore(tmp_path)
    store.initialize()
    body: dict[str, object] = {
        "schema_version": "standing_fact_plan_v6",
        "parent_plan_id": "hpp_" + "1" * 24,
        "parent_plan_sha256": "a" * 64,
        "mention_preview_id": "hxp_" + "2" * 24,
        "mention_preview_sha256": "b" * 64,
        "reference_preview_id": "hrp_" + "3" * 24,
        "reference_preview_sha256": "c" * 64,
        "representation_id": "rep_fixture",
        "paragraph_node_id": "nod_fixture",
        "context_manifest_id": None,
        "qualification_context_manifest_id": None,
        "policy_id": "hybrid_standing_fact_v6",
        "provenance_activity_id": "prv_" + "4" * 24,
        "drafts": [],
        "propositions": [],
        "qualifications": [],
        "nli_observations": [],
        "proposition_decisions": [],
        "decisions": [],
        "extraction_task_ids": [],
        "model_run_ids": [],
        "traces": [],
        "proposed_changes": [],
        "terminal_status": "complete",
        "diagnostics": [],
    }
    plan = StandingFactPlan.model_validate_json(
        json.dumps({**body, "id": "sfp_" + _json_digest(body)[:24]})
    )
    payload = canonical_standing_fact_plan_bytes(plan)
    digest = hashlib.sha256(payload).hexdigest()

    created = store.put_standing_fact_plan(plan, payload, digest)
    reused = store.put_standing_fact_plan(plan, payload, digest)
    reopened = LocalArchiveStore(tmp_path)

    assert created.disposition is ArchivePutDisposition.CREATED
    expected_path = f"extraction/standing-fact-plans/{plan.id}.json"
    assert created.object.relative_path == expected_path
    assert store.ingestion_evidence_path("hp10_standing_facts", plan.id) == expected_path
    assert reused.disposition is ArchivePutDisposition.REUSED
    assert reopened.read_standing_fact_plan(plan.id) == payload

    stored = tmp_path / "extraction" / "standing-fact-plans" / f"{plan.id}.json"
    stored.write_bytes(b"different bytes")
    with pytest.raises(ValueError, match="conflicts with its immutable identity"):
        store.put_standing_fact_plan(plan, payload, digest)
    with pytest.raises(ValueError):
        reopened.read_standing_fact_plan(plan.id)


def test_put_reuse_and_restart_for_document_reconciliation_evidence(
    tmp_path: Path,
) -> None:
    store = LocalArchiveStore(tmp_path)
    store.initialize()
    preview_payload: dict[str, object] = {
        "schema_version": "document_entity_reconciliation_preview_v2",
        "representation_id": "rep_fixture",
        "policy_id": "document_entity_reconciliation_v2",
        "parent_plans": [],
        "clusters": [],
        "decisions": [],
        "justifications": [],
        "traces": [],
        "diagnostics": [],
    }
    preview = DocumentEntityReconciliationPreview.model_validate(
        {
            **preview_payload,
            "id": f"erp_{_json_digest(preview_payload)[:24]}",
            "parent_plans": (),
            "clusters": (),
            "decisions": (),
            "justifications": (),
            "traces": (),
            "diagnostics": (),
        }
    )
    preview_bytes = canonical_document_entity_reconciliation_preview_bytes(preview)
    plan_payload: dict[str, object] = {
        "schema_version": "reconciled_document_proposal_plan_v2",
        "representation_id": "rep_fixture",
        "policy_id": "reconciled_document_proposal_plan_v2",
        "parent_preview_id": preview.id,
        "parent_preview_sha256": hashlib.sha256(preview_bytes).hexdigest(),
        "parent_plans": [],
        "provenance_activity_id": "prv_" + "1" * 24,
        "proposed_changes": [],
    }
    plan = ReconciledDocumentProposalPlan.model_validate(
        {
            **plan_payload,
            "id": f"rdp_{_json_digest(plan_payload)[:24]}",
            "parent_plans": (),
            "proposed_changes": (),
        }
    )
    plan_bytes = canonical_reconciled_document_proposal_plan_bytes(plan)

    other_payload = {**preview_payload, "representation_id": "rep_other"}
    other_preview = preview.model_copy(
        update={"id": f"erp_{_json_digest(other_payload)[:24]}", "representation_id": "rep_other"}
    )
    for payload, error in (
        (b" " + preview_bytes, "HP-9 Preview does not use canonical encoding"),
        (
            canonical_document_entity_reconciliation_preview_bytes(other_preview),
            "HP-9 Preview payload is not its canonical DTO encoding",
        ),
    ):
        with pytest.raises(ValueError, match=error):
            store.put_document_entity_reconciliation_preview(
                preview, payload, hashlib.sha256(payload).hexdigest()
            )
    assert not list((tmp_path / "extraction" / "entity-reconciliation-previews").glob("*.json"))

    created_preview = store.put_document_entity_reconciliation_preview(
        preview, preview_bytes, hashlib.sha256(preview_bytes).hexdigest()
    )
    reused_preview = store.put_document_entity_reconciliation_preview(
        preview, preview_bytes, hashlib.sha256(preview_bytes).hexdigest()
    )
    created_plan = store.put_reconciled_document_proposal_plan(
        plan, plan_bytes, hashlib.sha256(plan_bytes).hexdigest()
    )
    reopened = LocalArchiveStore(tmp_path)

    assert created_preview.disposition is ArchivePutDisposition.CREATED
    assert reused_preview.disposition is ArchivePutDisposition.REUSED
    assert created_plan.disposition is ArchivePutDisposition.CREATED
    assert reopened.read_document_entity_reconciliation_preview(preview.id) == preview_bytes
    assert reopened.read_reconciled_document_proposal_plan(plan.id) == plan_bytes


def test_put_and_reuse_pdf_transformation_blob(tmp_path: Path) -> None:
    store = LocalArchiveStore(tmp_path)
    store.initialize()
    content = b'{"page":2,"text":"OCR output"}'
    digest = hashlib.sha256(content).hexdigest()

    created = store.put_pdf_transformation_blob(f"blb_{digest}", content, digest)
    reused = store.put_pdf_transformation_blob(f"blb_{digest}", content, digest)

    assert created.object.relative_path == f"transformations/blb_{digest}.bin"
    assert reused.object == created.object
    assert store.read_pdf_transformation_blob(f"blb_{digest}") == content


def test_stage_and_promote_briefing_markdown(tmp_path: Path) -> None:
    store = LocalArchiveStore(tmp_path)

    staged = store.stage_briefing_markdown("brf_daily", "# Daily Briefing\n")

    assert staged.final_object.relative_path == "briefings/daily/brf_daily.md"
    assert staged.final_object.size_bytes == len(b"# Daily Briefing\n")
    assert (tmp_path / staged.staged_relative_path).is_file()
    assert not (tmp_path / staged.final_object.relative_path).exists()

    archive_object = store.promote_staged_object(staged)

    assert archive_object == staged.final_object
    assert not (tmp_path / staged.staged_relative_path).exists()
    assert store.read_briefing_markdown("brf_daily") == "# Daily Briefing\n"


def test_stage_and_promote_briefing_citations_json(tmp_path: Path) -> None:
    store = LocalArchiveStore(tmp_path)
    citations_json = '{"briefing_id":"brf_daily","citations":[]}\n'

    staged = store.stage_briefing_citations_json("brf_daily", citations_json)

    assert staged.final_object.relative_path == "briefings/daily/brf_daily.citations.json"
    assert staged.final_object.size_bytes == len(citations_json.encode("utf-8"))
    assert (tmp_path / staged.staged_relative_path).is_file()
    assert not (tmp_path / staged.final_object.relative_path).exists()

    archive_object = store.promote_staged_object(staged)

    assert archive_object == staged.final_object
    assert not (tmp_path / staged.staged_relative_path).exists()
    assert store.read_briefing_citations_json("brf_daily") == citations_json


def test_promote_staged_object_rejects_existing_final_object(tmp_path: Path) -> None:
    store = LocalArchiveStore(tmp_path)
    existing = store.stage_briefing_markdown("brf_daily", "# Existing\n")
    store.promote_staged_object(existing)
    staged = store.stage_briefing_markdown("brf_daily", "# Replacement\n")

    with pytest.raises(FileExistsError, match="briefings/daily/brf_daily.md"):
        store.promote_staged_object(staged)

    assert (tmp_path / staged.staged_relative_path).is_file()


def test_discard_staged_object_preserves_authoritative_archive_objects(tmp_path: Path) -> None:
    store = LocalArchiveStore(tmp_path)
    assert not hasattr(store, "delete_object")
    content = b"raw source bytes"
    store.put_if_absent_or_identical("src_article_a", content, hashlib.sha256(content).hexdigest())
    staged = store.stage_briefing_markdown("brf_daily", "# Staged\n")

    store.discard_staged_object(staged)
    store.discard_staged_object(staged)

    assert store.read_raw_source("src_article_a") == b"raw source bytes"

    with pytest.raises(ValueError, match="Only an ArchiveStore staging object"):
        store.discard_staged_object(
            StagedArchiveObject(
                staged_relative_path="sources/raw/src_article_a.bin",
                final_object=staged.final_object,
            )
        )


def test_put_rejects_existing_raw_source_with_a_different_digest(tmp_path: Path) -> None:
    store = LocalArchiveStore(tmp_path)
    content = b"raw source bytes"
    store.put_if_absent_or_identical("src_article_a", content, hashlib.sha256(content).hexdigest())

    with pytest.raises(ValueError, match="conflicts with its expected digest"):
        store.put_if_absent_or_identical(
            "src_article_a", b"replacement", hashlib.sha256(b"replacement").hexdigest()
        )


def test_missing_reads_raise(tmp_path: Path) -> None:
    store = LocalArchiveStore(tmp_path)

    with pytest.raises(FileNotFoundError):
        store.read_raw_source("src_missing")
    with pytest.raises(FileNotFoundError):
        store.read_briefing_markdown("brf_missing")
    with pytest.raises(FileNotFoundError):
        store.read_briefing_citations_json("brf_missing")


def test_archive_ids_reject_path_characters(tmp_path: Path) -> None:
    store = LocalArchiveStore(tmp_path)

    with pytest.raises(ValueError, match="unsupported path characters"):
        store.put_if_absent_or_identical(
            "../src_escape", b"escape", hashlib.sha256(b"escape").hexdigest()
        )
    with pytest.raises(ValueError, match="unsupported path characters"):
        store.stage_briefing_markdown("brf/escape", "escape")
    with pytest.raises(ValueError, match="unsupported path characters"):
        store.stage_briefing_citations_json("brf/escape", "escape")


def _empty_hybrid_document_evidence() -> tuple[
    HybridPipelinePolicyManifest,
    HybridDocumentCoverageReport,
]:
    policy_payload: dict[str, object] = {
        "schema_version": "hybrid_pipeline_policy_manifest_v1",
        "policy_id": "hybrid_document_pipeline_v1",
        "representation_id": "rep_archive_fixture",
        "frozen_analysis_plan_id": "anp_archive_fixture",
        "frozen_analysis_plan_sha256": "a" * 64,
        "selected_node_count": 0,
        "excluded_node_count": 1,
        "model_identity": {"name": "fixture"},
        "generation_parameters": {"temperature": 0},
        "mention_proposer_identity": {"name": "fixture"},
        "entity_linker_identity": {"name": "fixture"},
        "pins": (),
    }
    policy_digest = _json_digest(policy_payload)
    manifest_body: dict[str, object] = {
        **policy_payload,
        "policy_digest": policy_digest,
        "work_items": (),
    }
    manifest = HybridPipelinePolicyManifest.model_validate(
        {
            **manifest_body,
            "id": f"hpm_{_json_digest(manifest_body)[:24]}",
        }
    )
    report_body: dict[str, object] = {
        "schema_version": "hybrid_document_coverage_report_v1",
        "policy_manifest_id": manifest.id,
        "policy_manifest_sha256": hashlib.sha256(
            canonical_hybrid_pipeline_policy_manifest_bytes(manifest)
        ).hexdigest(),
        "representation_id": manifest.representation_id,
        "status": HybridDocumentCoverageStatus.COMPLETE,
        "required_paragraph_count": 0,
        "complete_paragraph_count": 0,
        "gap_paragraph_count": 0,
        "records": (),
        "proposed_change_ids": (),
    }
    report = HybridDocumentCoverageReport.model_validate(
        {
            **report_body,
            "id": f"hdc_{_json_digest(report_body)[:24]}",
        }
    )
    return manifest, report


def _json_digest(value: object) -> str:
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()
