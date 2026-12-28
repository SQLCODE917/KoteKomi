from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import cast

import pytest
from kotekomi_application import (
    HYBRID_STAGE_ORDER,
    ArchiveObject,
    ArchivePutDisposition,
    ArchivePutOutcome,
    HybridDocumentArchive,
    HybridDocumentCoverageRecord,
    HybridDocumentCoverageReport,
    HybridDocumentCoverageStatus,
    HybridDocumentLedger,
    HybridDocumentPlan,
    HybridParagraphReceipt,
    HybridParagraphStageRecord,
    HybridParagraphStatus,
    HybridPipelinePolicyManifest,
    HybridPolicyManifestInput,
    HybridPolicyPin,
    HybridStageDisposition,
    HybridStageId,
    build_hybrid_document_coverage_report,
    build_hybrid_paragraph_receipt,
    canonical_hybrid_document_coverage_report_bytes,
    canonical_hybrid_pipeline_policy_manifest_bytes,
    hybrid_document_coverage_report_from_bytes,
    hybrid_pipeline_policy_manifest_from_bytes,
    plan_hybrid_document,
    publish_hybrid_paragraph_receipt,
    validate_hybrid_paragraph_receipt,
)
from kotekomi_application.analysis_coverage import (
    AnalysisCoverageLedger,
    load_frozen_analysis_plan,
)
from kotekomi_domain import (
    AnalysisPlanArtifact,
    AnalysisUnitArtifact,
    DocumentNode,
    DocumentRepresentation,
    DocumentRepresentationBundle,
    ParseQualityReport,
    RepresentationAnalyzability,
    TextView,
    TextViewKind,
    canonical_representation_digest,
)

NOW = datetime(2026, 9, 3, tzinfo=UTC)
TEXT = "Second paragraph.\nFirst paragraph."


class _PlanningLedger:
    def __init__(self, bundle: DocumentRepresentationBundle | None = None) -> None:
        self.bundle = bundle or _bundle()
        self.analysis_units: dict[str, AnalysisUnitArtifact] = {}
        self.analysis_plans: dict[str, AnalysisPlanArtifact] = {}

    def get_document_representation_bundle(
        self, record_id: str
    ) -> DocumentRepresentationBundle | None:
        return self.bundle if record_id == self.bundle.representation.id else None

    def save_analysis_unit_artifact(self, record: AnalysisUnitArtifact) -> None:
        self.analysis_units[record.id] = record

    def get_analysis_unit_artifact(self, record_id: str) -> AnalysisUnitArtifact | None:
        return self.analysis_units.get(record_id)

    def save_analysis_plan_artifact(self, record: AnalysisPlanArtifact) -> None:
        self.analysis_plans[record.id] = record

    def get_analysis_plan_artifact(self, record_id: str) -> AnalysisPlanArtifact | None:
        return self.analysis_plans.get(record_id)


class _PlanningArchive:
    def __init__(self) -> None:
        self.manifests: dict[str, bytes] = {}
        self.receipts: dict[str, bytes] = {}
        self.reports: dict[str, bytes] = {}

    def put_hybrid_pipeline_policy_manifest(
        self,
        manifest: HybridPipelinePolicyManifest,
        payload: bytes,
        expected_sha256: str,
    ) -> ArchivePutOutcome:
        record_id = manifest.id
        assert hashlib.sha256(payload).hexdigest() == expected_sha256
        already_stored = record_id in self.manifests
        prior = self.manifests.setdefault(record_id, payload)
        if prior != payload:
            raise ValueError("immutable conflict")
        return ArchivePutOutcome(
            ArchivePutDisposition.REUSED if already_stored else ArchivePutDisposition.CREATED,
            ArchiveObject(f"fixture/policies/{record_id}.json", len(payload)),
        )

    def read_hybrid_pipeline_policy_manifest(self, manifest_id: str) -> bytes:
        return self.manifests[manifest_id]

    def put_hybrid_paragraph_receipt(
        self,
        receipt: HybridParagraphReceipt,
        payload: bytes,
        expected_sha256: str,
    ) -> ArchivePutOutcome:
        assert hashlib.sha256(payload).hexdigest() == expected_sha256
        assert receipt.id not in self.receipts
        self.receipts[receipt.id] = payload
        return ArchivePutOutcome(
            ArchivePutDisposition.CREATED,
            ArchiveObject(f"fixture/receipts/{receipt.id}.json", len(payload)),
        )

    def read_hybrid_paragraph_receipt(self, receipt_id: str) -> bytes:
        try:
            return self.receipts[receipt_id]
        except KeyError as error:
            raise FileNotFoundError(receipt_id) from error

    def put_hybrid_document_coverage_report(
        self,
        report: HybridDocumentCoverageReport,
        payload: bytes,
        expected_sha256: str,
    ) -> object:
        record_id = report.id
        assert hashlib.sha256(payload).hexdigest() == expected_sha256
        prior = self.reports.setdefault(record_id, payload)
        if prior != payload:
            raise ValueError("immutable conflict")
        return object()

    def read_hybrid_document_coverage_report(self, report_id: str) -> bytes:
        return self.reports[report_id]


def test_hybrid_document_plan_selects_every_paragraph_in_reading_order() -> None:
    ledger = _PlanningLedger()
    archive = _PlanningArchive()

    result = _plan(_policy_input(), ledger, archive)

    assert result.archive_path == f"fixture/policies/{result.manifest.id}.json"
    assert result.manifest.selected_node_count == 2
    assert result.manifest.excluded_node_count == 1
    assert tuple(item.paragraph_node_id for item in result.manifest.work_items) == (
        "nod_first",
        "nod_second",
    )
    assert tuple(item.ordinal for item in result.manifest.work_items) == (0, 1)
    assert (
        hybrid_pipeline_policy_manifest_from_bytes(archive.manifests[result.manifest.id])
        == result.manifest
    )
    manifest = result.manifest
    planning_ledger = cast(AnalysisCoverageLedger, ledger)
    frozen = load_frozen_analysis_plan(
        manifest.frozen_analysis_plan_id,
        planning_ledger,
        expected_sha256=manifest.frozen_analysis_plan_sha256,
    )
    assert tuple(unit.id for unit in frozen.units) == tuple(
        item.analysis_unit_id for item in manifest.work_items
    )
    with pytest.raises(ValueError, match="Frozen AnalysisPlan digest does not match its pin"):
        load_frozen_analysis_plan(
            manifest.frozen_analysis_plan_id, planning_ledger, expected_sha256="0" * 64
        )


def test_receipt_publication_reports_the_path_committed_by_the_archive() -> None:
    archive = _PlanningArchive()
    plan = _plan(_policy_input(), _PlanningLedger(), archive)
    receipt = build_hybrid_paragraph_receipt(
        plan=plan,
        work=plan.manifest.work_items[0],
        context_manifest_id="ctx_fixture",
        stages=tuple(map(_stage, HYBRID_STAGE_ORDER)),
    )

    digest, path = publish_hybrid_paragraph_receipt(receipt, cast(HybridDocumentArchive, archive))

    assert path == f"fixture/receipts/{receipt.id}.json"
    policy_bytes = archive.read_hybrid_pipeline_policy_manifest(plan.manifest.id)
    assert receipt.policy_manifest_sha256 == hashlib.sha256(policy_bytes).hexdigest()
    assert digest == hashlib.sha256(archive.read_hybrid_paragraph_receipt(receipt.id)).hexdigest()


def test_each_policy_configuration_input_changes_every_paragraph_fingerprint() -> None:
    policy = _policy_input()
    baseline = _plan(policy, _PlanningLedger(), _PlanningArchive())
    assert baseline.manifest.work_items
    changed_inputs = (
        replace(policy, model_identity={"name": "changed-model"}),
        replace(policy, generation_parameters={"temperature": 1}),
        replace(policy, mention_proposer_identity={"model": "changed-proposer"}),
        replace(policy, entity_linker_identity={"model": "changed-linker"}),
        replace(
            policy,
            pins=(HybridPolicyPin(kind="prompt", identity="fixture", sha256="b" * 64),),
        ),
    )

    for changed_input in changed_inputs:
        result = _plan(changed_input, _PlanningLedger(), _PlanningArchive())
        assert result.manifest.policy_digest != baseline.manifest.policy_digest
        assert all(
            original.input_fingerprint != revised.input_fingerprint
            for original, revised in zip(
                baseline.manifest.work_items, result.manifest.work_items, strict=True
            )
        )


def test_partial_stage_is_an_accounted_gap_but_advisory_hp7_diagnostic_is_not() -> None:
    plan = _plan(_policy_input(), _PlanningLedger(), _PlanningArchive())
    work = plan.manifest.work_items[0]
    stages = tuple(
        _stage(
            stage,
            terminal_status="partial" if stage is HybridStageId.HP3_GROUNDING else "complete",
            diagnostics=("advisory_event_gaps:1",)
            if stage is HybridStageId.HP7_PROPOSAL_PLAN
            else (),
        )
        for stage in HYBRID_STAGE_ORDER
    )

    partial = build_hybrid_paragraph_receipt(
        plan=plan,
        work=work,
        context_manifest_id="ctx_fixture",
        stages=stages,
    )
    complete = build_hybrid_paragraph_receipt(
        plan=plan,
        work=work,
        context_manifest_id="ctx_fixture",
        stages=tuple(
            _stage(
                stage,
                diagnostics=("advisory_event_gaps:1",)
                if stage is HybridStageId.HP7_PROPOSAL_PLAN
                else (),
            )
            for stage in HYBRID_STAGE_ORDER
        ),
    )

    assert partial.status is HybridParagraphStatus.GAP
    assert partial.gap_reasons == ("hp3_grounding:partial",)
    assert complete.status is HybridParagraphStatus.COMPLETE
    assert complete.gap_reasons == ()


def test_policy_manifest_rejects_noncanonical_and_tampered_bytes() -> None:
    result = _plan(_policy_input(), _PlanningLedger(), _PlanningArchive())
    canonical = canonical_hybrid_pipeline_policy_manifest_bytes(result.manifest)

    with pytest.raises(ValueError, match="canonical encoding"):
        hybrid_pipeline_policy_manifest_from_bytes(b" " + canonical)
    with pytest.raises(ValueError, match="identity does not match"):
        hybrid_pipeline_policy_manifest_from_bytes(
            canonical.replace(result.manifest.id.encode(), b"hpm_000000000000000000000000", 1)
        )


def test_document_coverage_requires_every_receipt() -> None:
    ledger = _PlanningLedger()
    archive = _PlanningArchive()
    plan = _plan(_policy_input(), ledger, archive)

    with pytest.raises(ValueError, match="missing paragraph 0"):
        build_hybrid_document_coverage_report(
            manifest=plan.manifest,
            ledger=cast(HybridDocumentLedger, ledger),
            archive=cast(HybridDocumentArchive, archive),
        )


def test_empty_document_produces_complete_empty_coverage() -> None:
    ledger = _PlanningLedger(_bundle(include_paragraphs=False))
    archive = _PlanningArchive()
    plan = _plan(_policy_input(), ledger, archive)

    report = build_hybrid_document_coverage_report(
        manifest=plan.manifest,
        ledger=cast(HybridDocumentLedger, ledger),
        archive=cast(HybridDocumentArchive, archive),
    )

    assert report.status is HybridDocumentCoverageStatus.COMPLETE
    assert report.required_paragraph_count == 0
    assert report.complete_paragraph_count == 0
    assert report.gap_paragraph_count == 0
    assert report.records == ()
    assert archive.reports[report.id] == canonical_hybrid_document_coverage_report_bytes(report)


def _mixed_coverage_report() -> HybridDocumentCoverageReport:
    outcomes = (
        (HybridParagraphStatus.COMPLETE, ("proposal_z", "proposal_a"), ()),
        (HybridParagraphStatus.GAP, ("proposal_b", "proposal_a"), ("hp1_mentions:partial",)),
        (HybridParagraphStatus.COMPLETE, (), ()),
    )
    return HybridDocumentCoverageReport.from_records(
        policy_manifest_id="hpm_" + "0" * 24,
        policy_manifest_sha256="a" * 64,
        representation_id="rep_fixture",
        records=tuple(
            HybridDocumentCoverageRecord(
                ordinal=ordinal,
                paragraph_node_id=f"nod_{ordinal}",
                input_fingerprint=f"{ordinal:064x}",
                receipt_id=f"hpr_{ordinal:024x}",
                receipt_sha256=f"{ordinal + 1:064x}",
                status=status,
                proposed_change_ids=proposals,
                gap_reasons=gaps,
            )
            for ordinal, (status, proposals, gaps) in enumerate(outcomes)
        ),
    )


def test_coverage_outcome_uses_the_ordered_paragraph_results() -> None:
    report = _mixed_coverage_report()

    assert report.status is HybridDocumentCoverageStatus.COMPLETE_WITH_GAPS
    assert report.required_paragraph_count == 3
    assert (report.complete_paragraph_count, report.gap_paragraph_count) == (2, 1)
    assert report.proposed_change_ids == ("proposal_a", "proposal_b", "proposal_z")
    assert tuple(record.paragraph_node_id for record in report.records) == (
        "nod_0",
        "nod_1",
        "nod_2",
    )


@pytest.mark.parametrize(
    ("altered", "reason"),
    [
        ({"complete_paragraph_count": 1, "gap_paragraph_count": 2}, "status counts"),
        ({"status": "complete"}, "terminal status"),
        ({"proposed_change_ids": ["proposal_a", "proposal_z"]}, "ProposedChange union"),
    ],
    ids=("swapped-counts", "erased-gap", "lost-proposal-from-gap"),
)
def test_replay_rejects_a_rehashed_coverage_report_with_incorrect_outcome(
    altered: dict[str, object], reason: str
) -> None:
    report = _mixed_coverage_report()
    payload = report.model_dump(mode="json", exclude={"id"}) | altered
    content = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    payload["id"] = "hdc_" + hashlib.sha256(content.encode()).hexdigest()[:24]
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n"

    with pytest.raises(ValueError, match=reason):
        hybrid_document_coverage_report_from_bytes(raw.encode())


def test_receipt_replay_rejects_changed_authoritative_paragraph_characters() -> None:
    ledger = _PlanningLedger()
    archive = _PlanningArchive()
    plan = _plan(_policy_input(), ledger, archive)
    work = plan.manifest.work_items[0]
    stages = (
        _stage(HybridStageId.HP1_MENTIONS, terminal_status="blocked"),
        *(
            HybridParagraphStageRecord(
                stage_id=stage,
                disposition=HybridStageDisposition.NOT_RUN,
                diagnostics=("stopped_after:hp1_mentions:blocked",),
            )
            for stage in HYBRID_STAGE_ORDER[1:]
        ),
    )
    receipt = build_hybrid_paragraph_receipt(
        plan=plan,
        work=work,
        context_manifest_id="ctx_fixture",
        stages=stages,
    )
    text_view = ledger.bundle.text_views[0]
    ledger.bundle = ledger.bundle.model_copy(
        update={
            "text_views": (
                text_view.model_copy(update={"text": text_view.text.replace("First", "Alter")}),
            )
        }
    )

    with pytest.raises(ValueError, match="authoritative text digest changed"):
        validate_hybrid_paragraph_receipt(
            receipt,
            plan.manifest,
            work,
            cast(HybridDocumentLedger, ledger),
            cast(HybridDocumentArchive, archive),
        )


def _policy_input(prompt_sha: str = "a" * 64) -> HybridPolicyManifestInput:
    return HybridPolicyManifestInput(
        representation_id="rep_hp8_fixture",
        model_identity={"name": "fixture"},
        generation_parameters={"temperature": 0},
        mention_proposer_identity={"model": "fixture"},
        entity_linker_identity={"model": "fixture"},
        pins=(HybridPolicyPin(kind="prompt", identity="fixture", sha256=prompt_sha),),
    )


def _plan(
    policy: HybridPolicyManifestInput,
    ledger: _PlanningLedger,
    archive: _PlanningArchive,
) -> HybridDocumentPlan:
    return plan_hybrid_document(
        policy,
        cast(HybridDocumentLedger, ledger),
        cast(HybridDocumentArchive, archive),
    )


def _stage(
    stage_id: HybridStageId,
    *,
    terminal_status: str = "complete",
    diagnostics: tuple[str, ...] = (),
) -> HybridParagraphStageRecord:
    return HybridParagraphStageRecord(
        stage_id=stage_id,
        disposition=HybridStageDisposition.CREATED,
        output_id=f"out_{stage_id.value}",
        output_sha256="a" * 64,
        terminal_status=terminal_status,
        diagnostics=diagnostics,
    )


def _bundle(*, include_paragraphs: bool = True) -> DocumentRepresentationBundle:
    representation_id = "rep_hp8_fixture"
    text_view = TextView(
        id="tvw_hp8_fixture",
        representation_id=representation_id,
        kind=TextViewKind.LOGICAL,
        content_digest=hashlib.sha256(TEXT.encode()).hexdigest(),
        text=TEXT,
        normalization_policy="utf8_identity_v1",
    )
    split = TEXT.index("\n")
    root = DocumentNode(
        id="nod_root",
        representation_id=representation_id,
        node_type="document",
        order_index=0,
        text_view_id=text_view.id,
        start_char=0,
        end_char=len(TEXT),
    )
    second = DocumentNode(
        id="nod_second",
        representation_id=representation_id,
        parent_node_id=root.id,
        node_type="paragraph",
        order_index=2,
        text_view_id=text_view.id,
        start_char=0,
        end_char=split,
    )
    first = DocumentNode(
        id="nod_first",
        representation_id=representation_id,
        parent_node_id=root.id,
        node_type="paragraph",
        order_index=1,
        text_view_id=text_view.id,
        start_char=split + 1,
        end_char=len(TEXT),
    )
    nodes = (root, second, first) if include_paragraphs else (root,)
    quality = ParseQualityReport(
        id="pqr_hp8_fixture",
        representation_id=representation_id,
        metric_values={"text_char_count": len(TEXT)},
        analyzability=RepresentationAnalyzability.ACCEPTABLE,
    )
    template = DocumentRepresentation(
        id=representation_id,
        document_id="doc_hp8_fixture",
        parser_name="fixture",
        parser_version="1",
        parser_config_digest="a" * 64,
        processing_task_fingerprint_id="ptf_hp8_fixture",
        input_blob_digest=hashlib.sha256(TEXT.encode()).hexdigest(),
        canonical_output_digest="0" * 64,
        created_at=NOW,
    )
    representation = template.model_copy(
        update={
            "canonical_output_digest": canonical_representation_digest(
                template,
                text_views=(text_view,),
                nodes=nodes,
                edges=(),
                source_regions=(),
                quality_report=quality,
            )
        }
    )
    return DocumentRepresentationBundle(
        representation=representation,
        text_views=(text_view,),
        nodes=nodes,
        quality_report=quality,
    )


def test_fixed_presentation_policy_matches_both_retained_contract_pins() -> None:
    from kotekomi_application.hybrid_document_orchestration import (
        validate_fixed_presentation_policy,
    )
    from kotekomi_application.hybrid_event_semantics import (
        HYBRID_EVENT_FIXED_PRESENTATION_PROMPT_ID,
        HYBRID_EVENT_FIXED_PRESENTATION_SCHEMA_ID,
    )

    pins = (
        HybridPolicyPin(
            kind="prompt", identity=HYBRID_EVENT_FIXED_PRESENTATION_PROMPT_ID, sha256="a" * 64
        ),
        HybridPolicyPin(
            kind="schema", identity=HYBRID_EVENT_FIXED_PRESENTATION_SCHEMA_ID, sha256="b" * 64
        ),
    )
    validate_fixed_presentation_policy((), None, None)
    validate_fixed_presentation_policy(pins, "a" * 64, "b" * 64)
    for altered, prompt, schema in (
        (pins, "c" * 64, "b" * 64),
        (pins, "a" * 64, "c" * 64),
        (pins[:1], "a" * 64, "b" * 64),
        (pins, None, None),
        ((), "a" * 64, "b" * 64),
        (pins[:1], None, None),
        (pins, "a" * 64, None),
        ((pins[0], pins[1].model_copy(update={"kind": "prompt"})), "a" * 64, "b" * 64),
    ):
        with pytest.raises(ValueError, match="fixed presentation policy"):
            validate_fixed_presentation_policy(altered, prompt, schema)
