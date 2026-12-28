"""Application inspection operates with fake Ports and canonical model fixtures."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from typing import cast

import pytest
from kotekomi_application import hybrid_document_orchestration
from kotekomi_application.analysis_coverage import (
    AnalysisCoverageLedger,
    FrozenAnalysisPlan,
    freeze_analysis_plan,
    load_frozen_analysis_plan,
)
from kotekomi_application.context_planning import AnalysisPlan
from kotekomi_application.hybrid_document_orchestration import (
    HYBRID_STAGE_ORDER,
    HybridDocumentArchive,
    HybridDocumentClosureInput,
    HybridDocumentCoverageReport,
    HybridDocumentLedger,
    HybridParagraphStageRecord,
    HybridStageDisposition,
    HybridStageId,
    IngestionParagraphCheckpoint,
    build_hybrid_document_coverage_report,
    build_hybrid_paragraph_receipt,
    canonical_hybrid_document_coverage_report_bytes,
    canonical_hybrid_paragraph_receipt_bytes,
    close_hybrid_document_ingestion,
    hybrid_document_coverage_report_from_bytes,
    hybrid_paragraph_receipt_from_bytes,
    hybrid_pipeline_policy_manifest_from_bytes,
    load_hybrid_document_coverage_report,
)
from kotekomi_application.hybrid_mention_interpretation import hybrid_extraction_preview_from_bytes
from kotekomi_application.ingestion_change_sets import build_ingestion_change_set_record
from kotekomi_application.ingestion_debug_summary import SnapshotOperation, build_debug_summary
from kotekomi_application.ingestion_inspection import (
    ArtifactHandle,
    HybridParagraphProgress,
    HybridParagraphStageProgress,
    InspectionContext,
    ParagraphInput,
    ParagraphSnapshot,
    Segment,
    build_profile,
)
from kotekomi_application.ingestion_inspection_reader import (
    InspectionLedger,
    InspectParagraphInput,
    inspect_ingestion_paragraph,
    load_inspection_paragraph,
    load_run_inspection_paragraphs,
)
from kotekomi_application.ingestion_observability import IngestionObservabilityArchive
from kotekomi_application.inspection_session import InspectionSession
from kotekomi_domain import (
    AnalysisRun,
    DocumentRepresentationBundle,
    IngestionChangeSet,
    IngestionChangeSetOrigin,
    IngestionRun,
)

from packages.application.tests.test_hybrid_document_orchestration import (
    _plan,  # pyright: ignore[reportPrivateUsage]
    _PlanningArchive,  # pyright: ignore[reportPrivateUsage]
    _PlanningLedger,  # pyright: ignore[reportPrivateUsage]
    _policy_input,  # pyright: ignore[reportPrivateUsage]
)
from packages.application.tests.test_hybrid_mention_preview import (
    FixtureArchive,
    FixtureLedger,
    FixtureModelRuntime,
    FixtureProposer,
    _run,  # pyright: ignore[reportPrivateUsage]
)
from packages.application.tests.test_ingestion_observability import (
    _complete_ledger,  # pyright: ignore[reportPrivateUsage]
)


def test_projection_and_session_use_effective_adjudication_and_cache_source() -> None:
    ledger = FixtureLedger(paragraph_text="Services had FedRAMP authorization.")
    archive = FixtureArchive()
    preview = _run(
        ledger,
        archive,
        FixtureProposer(proposal_spans=("FedRAMP authorization",)),
        FixtureModelRuntime(proposal_abstains=True, boundary_output=b"c1 | incomplete\n"),
    ).preview
    bundle = ledger.bundle
    node = next(n for n in bundle.nodes if n.id == preview.paragraph_node_id)
    text = next(v for v in bundle.text_views if v.id == node.text_view_id).text[
        node.start_char : node.end_char
    ]
    reads: list[str] = []

    class Source:
        def get_document_representation_bundle(
            self, record_id: str
        ) -> DocumentRepresentationBundle | None:
            reads.append(record_id)
            return ledger.get_document_representation_bundle(record_id)

    class Artifacts:
        def describe_stage(
            self, stage: HybridStageId, output_id: str, expected_sha256: str
        ) -> ArtifactHandle:
            raw = archive.read_hybrid_extraction_preview(output_id)
            assert hashlib.sha256(raw).hexdigest() == expected_sha256
            return ArtifactHandle(
                stage.value,
                output_id,
                f"archive/previews/{output_id}.json",
                hashlib.sha256(raw).hexdigest(),
            )

    snapshots: list[ParagraphSnapshot] = []
    session = InspectionSession(
        Source(),
        artifacts_port=Artifacts(),
        on_snapshot=snapshots.append,
        context=InspectionContext("igr_fixture", "/local/state"),
    )
    session.on_stage_progress(
        HybridParagraphStageProgress(0, 1, bundle.representation.id, node.id, None, None, False)
    )
    assert snapshots[-1].profile.present_stages == frozenset()
    session.on_stage_progress(
        HybridParagraphStageProgress(
            0,
            1,
            bundle.representation.id,
            node.id,
            HybridStageId.HP1_MENTIONS,
            preview,
            False,
            hashlib.sha256(archive.read_hybrid_extraction_preview(preview.id)).hexdigest(),
        )
    )
    profile = snapshots[-1].profile
    assert {m.span.text: m.selected for m in profile.mentions} == {
        "FedRAMP": True,
        "FedRAMP authorization": False,
    }
    assert profile.records[1].data["boundary_status"] == "incomplete"
    assert reads == [bundle.representation.id]
    direct = build_profile(
        text=text,
        representation_id=bundle.representation.id,
        paragraph_node_id=node.id,
        node_start_char=node.start_char,
        stage_outputs={"hp1_mentions": preview},
        bundle=bundle,
    )
    assert replace(profile, artifacts=()) == direct
    count = len(snapshots)
    with pytest.raises(ValueError, match="artifact belongs to another paragraph"):
        session.on_stage_progress(
            HybridParagraphStageProgress(
                0,
                1,
                bundle.representation.id,
                node.id,
                HybridStageId.HP1_MENTIONS,
                preview.model_copy(update={"paragraph_node_id": "node_other"}),
                False,
                snapshots[-1].profile.artifacts[0].sha256,
            )
        )
    assert len(snapshots) == count
    replayed: list[ParagraphSnapshot] = []
    replay = InspectionSession(Source(), on_snapshot=replayed.append)
    replay.replay_stored(
        (
            ParagraphInput(
                0,
                text,
                bundle.representation.id,
                node.id,
                node.start_char,
                "complete",
                (),
                {"hp1_mentions": preview},
                bundle,
            ),
        ),
        None,
    )
    assert replayed[-1].profile.records == direct.records
    captured = build_debug_summary(
        profile,
        ordinal=0,
        paragraph_status="processing",
        operation=SnapshotOperation(mode="ingestion", status="running"),
        visible_stages=profile.present_stages,
        selected_key="hp1_mentions:1",
        context=snapshots[-1].context,
    )
    assert captured.records["hp1_mentions"][1].related_ids
    assert captured.records["hp1_mentions"][1].trace_ids


def test_stored_replay_retains_both_occurrences_in_repeated_segments() -> None:
    text = "Acme  grew.   Acme  grew.   Sales rose."
    ledger = FixtureLedger(paragraph_text=text)
    archive = FixtureArchive()
    preview = _run(
        ledger,
        archive,
        FixtureProposer(empty=True),
        FixtureModelRuntime(proposal_output=b"mention: s1 | o1 | o1\nmention: s2 | o1 | o1\n"),
    ).preview
    bundle = ledger.bundle
    node = next(node for node in bundle.nodes if node.id == preview.paragraph_node_id)
    profile = build_profile(
        text=text,
        representation_id=preview.representation_id,
        paragraph_node_id=node.id,
        node_start_char=node.start_char,
        stage_outputs={"hp1_mentions": preview},
        bundle=bundle,
    )
    assert profile.node_start_char == 13
    assert profile.text_view_id == node.text_view_id
    assert profile.segments == (
        Segment("seg_6dcf3062bb95f5a6f3c79613", 0, 14, "Acme  grew.   "),
        Segment("seg_b958a88f36c60a1c6782abd7", 14, 28, "Acme  grew.   "),
        Segment("seg_0739636012878a6e98e4ced0", 28, 39, "Sales rose."),
    )
    assert sorted(
        (mention.span.start, mention.span.end, mention.span.text)
        for mention in profile.mentions
        if mention.selected
    ) == [(0, 4, "Acme"), (14, 18, "Acme")]

    stored_preview = hybrid_extraction_preview_from_bytes(
        archive.read_hybrid_extraction_preview(preview.id)
    )
    paragraph = ParagraphInput(
        0,
        text,
        preview.representation_id,
        node.id,
        node.start_char,
        "complete",
        (),
        {"hp1_mentions": stored_preview},
        bundle,
    )
    snapshots: list[ParagraphSnapshot] = []
    InspectionSession(ledger, on_snapshot=snapshots.append).replay_stored((paragraph,), None)
    assert snapshots[-1].status == "complete"
    assert snapshots[-1].error is None
    assert snapshots[-1].profile == profile


class ScopedArchive(_PlanningArchive):
    def __init__(self) -> None:
        super().__init__()
        self.receipt_reads: list[str] = []
        self.previews: dict[str, bytes] = {}

    def read_hybrid_extraction_preview(self, preview_id: str) -> bytes:
        return self.previews[preview_id]

    def read_hybrid_paragraph_receipt(self, receipt_id: str) -> bytes:
        self.receipt_reads.append(receipt_id)
        return super().read_hybrid_paragraph_receipt(receipt_id)

    def find_hybrid_document_coverage_report_by_sha256(self, expected_sha256: str) -> str | None:
        return next(
            (
                k
                for k, v in self.reports.items()
                if hashlib.sha256(v).hexdigest() == expected_sha256
            ),
            None,
        )

    def ingestion_evidence_path(self, record_type: str, record_id: str) -> str:
        return f"extraction/{record_type}/{record_id}.json"

    def read_model_run_output(self, model_run_id: str) -> bytes:
        raise AssertionError("Scoped inspection must not read whole-run model payloads.")


class ScopedLedger(_PlanningLedger):
    run: IngestionRun
    analysis: AnalysisRun
    change_set: IngestionChangeSet

    def get_ingestion_run(self, record_id: str) -> IngestionRun | None:
        return self.run if record_id == self.run.id else None

    def get_analysis_run(self, record_id: str) -> AnalysisRun | None:
        return self.analysis if record_id == self.analysis.id else None

    def get_ingestion_change_set(self, record_id: str) -> IngestionChangeSet | None:
        return self.change_set if record_id == self.change_set.id else None


def closed_fixture(
    *, coverage_order: tuple[int, ...] | None = None
) -> tuple[ScopedLedger, ScopedArchive]:
    ledger, archive = ScopedLedger(), ScopedArchive()
    base = _complete_ledger("a" * 64)
    plan = _plan(_policy_input(), ledger, archive)
    from kotekomi_application.hybrid_mention_interpretation import (
        canonical_hybrid_extraction_preview_bytes,
    )

    from packages.application.tests.test_hybrid_document_references import (
        _parent_preview,  # pyright: ignore[reportPrivateUsage]
    )

    for work in plan.manifest.work_items:
        preview = _parent_preview(
            ledger.bundle,
            paragraph_index=next(
                i
                for i, n in enumerate(n for n in ledger.bundle.nodes if n.node_type == "paragraph")
                if n.id == work.paragraph_node_id
            ),
            candidate_texts=(),
        )
        raw = canonical_hybrid_extraction_preview_bytes(preview)
        archive.previews[preview.id] = raw
        receipt = build_hybrid_paragraph_receipt(
            plan=plan,
            work=work,
            context_manifest_id=preview.context_manifest_id,
            stages=(
                HybridParagraphStageRecord(
                    stage_id=HybridStageId.HP1_MENTIONS,
                    disposition=HybridStageDisposition.CREATED,
                    output_id=preview.id,
                    output_sha256=hashlib.sha256(raw).hexdigest(),
                    terminal_status="complete",
                ),
            )
            + tuple(
                HybridParagraphStageRecord(
                    stage_id=s,
                    disposition=HybridStageDisposition.NOT_RUN,
                    diagnostics=("fixture_blocked",),
                )
                for s in HYBRID_STAGE_ORDER[1:]
            ),
        )
        receipt_bytes = canonical_hybrid_paragraph_receipt_bytes(receipt)
        archive.receipts[receipt.id] = receipt_bytes
        ledger.checkpoints.append(
            IngestionParagraphCheckpoint(
                base.runs[0].id,
                work.ordinal,
                work.paragraph_node_id,
                receipt.id,
                hashlib.sha256(receipt_bytes).hexdigest(),
            )
        )
    report = build_hybrid_document_coverage_report(
        ingestion_run_id=base.runs[0].id,
        manifest=plan.manifest,
        ledger=cast(HybridDocumentLedger, ledger),
        archive=cast(HybridDocumentArchive, archive),
    )
    if coverage_order is not None:
        report = HybridDocumentCoverageReport.from_records(
            policy_manifest_id=report.policy_manifest_id,
            policy_manifest_sha256=report.policy_manifest_sha256,
            representation_id=report.representation_id,
            records=tuple(
                report.records[index].model_copy(update={"ordinal": ordinal})
                for ordinal, index in enumerate(coverage_order)
            ),
        )
        archive.reports[report.id] = canonical_hybrid_document_coverage_report_bytes(report)
    assert base.analysis and base.change_set
    ledger.analysis = AnalysisRun.model_validate_json(
        base.analysis.model_copy(
            update={
                "document_id": ledger.bundle.representation.document_id,
                "representation_id": ledger.bundle.representation.id,
            }
        ).model_dump_json()
    )
    ledger.change_set = build_ingestion_change_set_record(
        closed_at=base.change_set.closed_at,
        ingestion_run_id=base.runs[0].id,
        analysis_run_id=ledger.analysis.id,
        representation_id=ledger.bundle.representation.id,
        coverage_report_digest=hashlib.sha256(
            canonical_hybrid_document_coverage_report_bytes(report)
        ).hexdigest(),
        proposed_change_ids=(),
        analysis_origin=IngestionChangeSetOrigin.EXECUTED,
    )
    ledger.run = IngestionRun.model_validate_json(
        base.runs[0]
        .model_copy(
            update={
                "document_id": ledger.analysis.document_id,
                "representation_id": ledger.analysis.representation_id,
                "ingestion_change_set_id": ledger.change_set.id,
            }
        )
        .model_dump_json()
    )
    archive.receipt_reads.clear()
    return ledger, archive


@pytest.mark.parametrize(
    "order",
    [(1, 0), (0, 0)],
    ids=["reordered", "duplicate"],
)
def test_run_lookup_refuses_coverage_outside_the_pinned_policy_scope(
    order: tuple[int, ...],
) -> None:
    ledger, archive = closed_fixture(coverage_order=order)
    with pytest.raises(ValueError, match="does not belong to the ordered policy manifest scope"):
        load_run_inspection_paragraphs(
            ledger.run.id,
            "/local/state",
            cast(InspectionLedger, ledger),
            cast(IngestionObservabilityArchive, archive),
        )


def test_run_lookup_preserves_a_retained_subset_of_the_policy_scope() -> None:
    ledger, archive = closed_fixture(coverage_order=(1,))

    def load() -> tuple[ParagraphInput, ...]:
        return load_run_inspection_paragraphs(
            ledger.run.id,
            "/local/state",
            cast(InspectionLedger, ledger),
            cast(IngestionObservabilityArchive, archive),
        )

    (paragraph,) = load()
    assert (paragraph.ordinal, paragraph.paragraph_node_id) == (0, "nod_second")
    assert paragraph.context is not None
    report_id = paragraph.context.coverage_report_id
    assert report_id is not None

    with pytest.raises(ValueError, match="missing paragraph 1"):
        load_hybrid_document_coverage_report(
            report_id, cast(HybridDocumentLedger, ledger), cast(HybridDocumentArchive, archive)
        )

    del archive.reports[report_id]
    with pytest.raises(ValueError, match="coverage report is missing from the Archive"):
        load()


def test_paragraph_lookup_reads_only_selected_receipt_and_preserves_not_run() -> None:
    ledger, archive = closed_fixture()
    result = inspect_ingestion_paragraph(
        InspectParagraphInput(
            ingestion_run_id=ledger.run.id, paragraph_node_id="nod_first", state_root="/local/state"
        ),
        cast(InspectionLedger, ledger),
        cast(IngestionObservabilityArchive, archive),
    )
    assert result.summary is not None
    assert result.summary.phases[0].status == "complete"
    assert all(p.status == "not run" and p.diagnostic_count == 1 for p in result.summary.phases[1:])
    assert len(set(archive.receipt_reads)) == 1
    assert result.summary.context and result.summary.context.receipt_id == archive.receipt_reads[0]


def test_coverage_reuses_the_verified_source_but_checks_each_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledger, archive = closed_fixture()
    (raw_report,) = archive.reports.values()
    report = hybrid_document_coverage_report_from_bytes(raw_report)
    read_bundle = ledger.get_document_representation_bundle
    source_reads: list[str] = []

    def count_source_read(record_id: str) -> DocumentRepresentationBundle | None:
        source_reads.append(record_id)
        return read_bundle(record_id)

    monkeypatch.setattr(ledger, "get_document_representation_bundle", count_source_read)

    def load() -> HybridDocumentCoverageReport:
        return load_hybrid_document_coverage_report(
            report.id, cast(HybridDocumentLedger, ledger), cast(HybridDocumentArchive, archive)
        )

    assert load() == report
    assert source_reads == [report.representation_id]
    assert archive.receipt_reads == [record.receipt_id for record in report.records]

    # A later receipt still has to prove its own stage bytes.
    receipt = hybrid_paragraph_receipt_from_bytes(archive.receipts[report.records[-1].receipt_id])
    preview_id = receipt.stages[0].output_id
    assert preview_id is not None
    archive.previews[preview_id] += b" "
    with pytest.raises(ValueError, match="stage output does not use canonical encoding"):
        load()


def test_coverage_binds_digest_to_the_receipt_it_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    ledger, archive = closed_fixture()
    (raw_report,) = archive.reports.values()
    report = hybrid_document_coverage_report_from_bytes(raw_report)
    manifest = hybrid_pipeline_policy_manifest_from_bytes(
        archive.manifests[report.policy_manifest_id]
    )
    record = report.records[0]
    receipt = hybrid_paragraph_receipt_from_bytes(archive.receipts[record.receipt_id])
    first, *rest = receipt.stages
    corrupted = first.model_copy(update={"output_sha256": "0" * 64})
    replacement = canonical_hybrid_paragraph_receipt_bytes(
        receipt.model_copy(update={"stages": (corrupted, *rest)})
    )
    read = archive.read_hybrid_paragraph_receipt

    def swap_after_read(receipt_id: str) -> bytes:
        payload = read(receipt_id)
        if receipt_id == record.receipt_id:
            archive.receipts[receipt_id] = replacement
        return payload

    monkeypatch.setattr(archive, "read_hybrid_paragraph_receipt", swap_after_read)
    assert (
        build_hybrid_document_coverage_report(
            ingestion_run_id=ledger.run.id,
            manifest=manifest,
            ledger=cast(HybridDocumentLedger, ledger),
            archive=cast(HybridDocumentArchive, archive),
        )
        == report
    )
    with pytest.raises(ValueError, match="no longer matches its Paragraph Receipts"):
        load_hybrid_document_coverage_report(
            report.id, cast(HybridDocumentLedger, ledger), cast(HybridDocumentArchive, archive)
        )


@pytest.mark.parametrize("fault", ("receipt", "plan"))
def test_closure_refuses_changed_receipt_or_wrong_plan_before_writing(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    ledger, archive = closed_fixture()
    (raw_report,) = archive.reports.values()
    report = hybrid_document_coverage_report_from_bytes(raw_report)
    reads_before_admission: list[str] = []
    if fault == "plan":
        manifest = hybrid_pipeline_policy_manifest_from_bytes(
            archive.manifests[report.policy_manifest_id]
        )
        planning_ledger = cast(AnalysisCoverageLedger, ledger)
        frozen = load_frozen_analysis_plan(manifest.frozen_analysis_plan_id, planning_ledger)
        reordered = freeze_analysis_plan(
            AnalysisPlan(frozen.representation_id, frozen.policy_id, frozen.units[::-1]),
            planning_ledger,
        )
        assert reordered.id != frozen.id
        ledger.analysis_plans[frozen.id] = ledger.analysis_plans[reordered.id]
        diagnostic = "Frozen AnalysisPlan does not match its requested identity"
    else:
        record = report.records[0]
        receipt = hybrid_paragraph_receipt_from_bytes(archive.receipts[record.receipt_id])
        first, *rest = receipt.stages
        changed = first.model_copy(update={"diagnostics": ("changed_after_coverage",)})

        def swap_after_admission(
            plan_id: str, repository: AnalysisCoverageLedger, *, expected_sha256: str | None = None
        ) -> FrozenAnalysisPlan:
            frozen = load_frozen_analysis_plan(plan_id, repository, expected_sha256=expected_sha256)
            reads_before_admission.extend(archive.receipt_reads)
            archive.receipts[record.receipt_id] = canonical_hybrid_paragraph_receipt_bytes(
                receipt.model_copy(update={"stages": (changed, *rest)})
            )
            return frozen

        monkeypatch.setattr(
            hybrid_document_orchestration, "load_frozen_analysis_plan", swap_after_admission
        )
        diagnostic = "no longer matches its Paragraph Receipts"

    def reject_write(**_kwargs: object) -> None:
        pytest.fail("Closure attempted a Ledger write with invalid planned evidence.")

    monkeypatch.setattr(ledger, "commit_analysis_run_scope", reject_write, raising=False)
    run = ledger.run
    assert run.source_id and run.document_id and run.provenance_activity_id
    assert run.completed_at and run.normalized_source_url
    with pytest.raises(ValueError, match=diagnostic):
        close_hybrid_document_ingestion(
            HybridDocumentClosureInput(
                ingestion_run_id=run.id,
                source_id=run.source_id,
                document_id=run.document_id,
                representation_id=report.representation_id,
                capture_provenance_activity_id=run.provenance_activity_id,
                normalized_source_url=run.normalized_source_url,
                report_id=report.id,
                analysis_origin=ledger.change_set.analysis_origin,
                closed_at=run.completed_at,
            ),
            ledger=cast(HybridDocumentLedger, ledger),
            archive=cast(HybridDocumentArchive, archive),
        )

    assert reads_before_admission == []


@pytest.mark.parametrize("first_read_is_valid", [True, False], ids=["late-swap", "wrong-digest"])
def test_paragraph_lookup_returns_stage_evidence_bound_to_receipt(
    monkeypatch: pytest.MonkeyPatch, first_read_is_valid: bool
) -> None:
    ledger, archive = closed_fixture()
    previews = tuple(hybrid_extraction_preview_from_bytes(raw) for raw in archive.previews.values())
    selected = next(preview for preview in previews if preview.paragraph_node_id == "nod_first")
    original = archive.previews[selected.id]
    replacement = next(
        raw for preview_id, raw in archive.previews.items() if preview_id != selected.id
    )
    request = InspectParagraphInput(
        ingestion_run_id=ledger.run.id, paragraph_node_id="nod_first", state_root="/local/state"
    )

    def read(preview_id: str) -> bytes:
        payload = archive.previews[preview_id]
        archive.previews[preview_id] = replacement
        return payload if first_read_is_valid else replacement

    monkeypatch.setattr(archive, "read_hybrid_extraction_preview", read)
    if not first_read_is_valid:
        with pytest.raises(ValueError, match="stage digest does not match Archive bytes"):
            load_inspection_paragraph(
                request,
                cast(InspectionLedger, ledger),
                cast(IngestionObservabilityArchive, archive),
            )
        return

    paragraph = load_inspection_paragraph(
        request, cast(InspectionLedger, ledger), cast(IngestionObservabilityArchive, archive)
    )
    assert paragraph.stage_outputs["hp1_mentions"] == selected
    assert paragraph.artifacts[0].sha256 == hashlib.sha256(original).hexdigest()


@pytest.mark.parametrize("source_exists_at_validation", [True, False], ids=["late-loss", "missing"])
def test_paragraph_lookup_projects_the_source_validated_by_its_receipt(
    monkeypatch: pytest.MonkeyPatch, source_exists_at_validation: bool
) -> None:
    ledger, archive = closed_fixture()
    bundle = ledger.bundle
    snapshots = iter((bundle, None) if source_exists_at_validation else (None,))

    def read(representation_id: str) -> DocumentRepresentationBundle | None:
        assert representation_id == bundle.representation.id
        return next(snapshots, None)

    monkeypatch.setattr(ledger, "get_document_representation_bundle", read)
    request = InspectParagraphInput(
        ingestion_run_id=ledger.run.id, paragraph_node_id="nod_first", state_root="/local/state"
    )
    if not source_exists_at_validation:
        with pytest.raises(ValueError, match="requires a representation"):
            load_inspection_paragraph(
                request,
                cast(InspectionLedger, ledger),
                cast(IngestionObservabilityArchive, archive),
            )
        return

    paragraph = load_inspection_paragraph(
        request, cast(InspectionLedger, ledger), cast(IngestionObservabilityArchive, archive)
    )
    node = next(item for item in bundle.nodes if item.id == request.paragraph_node_id)
    view = next(item for item in bundle.text_views if item.id == node.text_view_id)
    assert paragraph.bundle == bundle
    assert paragraph.node_start_char == node.start_char
    assert paragraph.text == view.text[node.start_char : node.end_char]


def test_run_lookup_checks_policy_evidence_for_a_later_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledger, archive = closed_fixture()
    competing_archive = _PlanningArchive()
    competing = _plan(_policy_input("b" * 64), _PlanningLedger(), competing_archive)
    competing_bytes = competing_archive.read_hybrid_pipeline_policy_manifest(competing.manifest.id)
    read = archive.read_hybrid_pipeline_policy_manifest

    def read_policy(manifest_id: str) -> bytes:
        return competing_bytes if len(archive.receipt_reads) > 1 else read(manifest_id)

    monkeypatch.setattr(archive, "read_hybrid_pipeline_policy_manifest", read_policy)
    with pytest.raises(ValueError, match="Paragraph Receipt policy evidence does not match"):
        load_run_inspection_paragraphs(
            ledger.run.id,
            "/local/state",
            cast(InspectionLedger, ledger),
            cast(IngestionObservabilityArchive, archive),
        )


def test_run_lookup_reuses_the_representation_only_within_its_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledger, archive = closed_fixture()

    def load() -> tuple[ParagraphInput, ...]:
        return load_run_inspection_paragraphs(
            ledger.run.id,
            "/local/state",
            cast(InspectionLedger, ledger),
            cast(IngestionObservabilityArchive, archive),
        )

    expected = load()
    assert len(expected) > 1
    bundle = ledger.bundle
    snapshots = iter((bundle, None))

    def read(representation_id: str) -> DocumentRepresentationBundle | None:
        assert representation_id == bundle.representation.id
        return next(snapshots, None)

    monkeypatch.setattr(ledger, "get_document_representation_bundle", read)
    assert load() == expected
    with pytest.raises(ValueError, match="requires a representation"):
        load()


@pytest.mark.parametrize("failure", ["run", "node", "digest", "receipt"])
def test_narrow_lookup_rejects_missing_and_tampered_evidence(failure: str) -> None:
    ledger, archive = closed_fixture()
    run_id, node_id = ledger.run.id, "nod_first"
    if failure == "run":
        run_id = "missing"
    elif failure == "node":
        node_id = "missing"
    elif failure == "digest":
        ledger.change_set = ledger.change_set.model_copy(update={"change_set_digest": "b" * 64})
    else:
        key = next(iter(archive.receipts))
        archive.receipts[key] += b" "
    with pytest.raises(ValueError):
        inspect_ingestion_paragraph(
            InspectParagraphInput(
                ingestion_run_id=run_id, paragraph_node_id=node_id, state_root="/local/state"
            ),
            cast(InspectionLedger, ledger),
            cast(IngestionObservabilityArchive, archive),
        )


def test_paragraph_lookup_rejects_coverage_bytes_changed_after_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledger, archive = closed_fixture()
    find = archive.find_hybrid_document_coverage_report_by_sha256

    def find_then_replace(expected_sha256: str) -> str:
        report_id = find(expected_sha256)
        assert report_id is not None
        archive.reports[report_id] += b" "
        return report_id

    monkeypatch.setattr(
        archive, "find_hybrid_document_coverage_report_by_sha256", find_then_replace
    )
    with pytest.raises(
        ValueError, match=f"Coverage report digest mismatch for IngestionRun {ledger.run.id}"
    ):
        load_inspection_paragraph(
            InspectParagraphInput(
                ingestion_run_id=ledger.run.id,
                paragraph_node_id="nod_first",
                state_root="/local/state",
            ),
            cast(InspectionLedger, ledger),
            cast(IngestionObservabilityArchive, archive),
        )
    assert not archive.receipt_reads


def test_trump_jr_handoff_preserves_debugging_content_under_six_kib() -> None:
    from pathlib import Path

    from kotekomi_application.ingestion_debug_summary import DebugSummary
    from kotekomi_application.ingestion_inspection import (
        STAGE_ORDER,
        InspectionRecord,
        ParagraphAnnotationProfile,
        Span,
    )

    sample = DebugSummary.model_validate_json(
        (
            Path(__file__).parent / "fixtures/ingestion_inspection/trump_jr_summary_v2.json"
        ).read_text()
    )
    records = tuple(
        InspectionRecord(
            f"{stage}:{index}",
            stage,
            row.record_id,
            row.record_type,
            tuple(
                Span(*sample.spans[s], sample.source.text[sample.spans[s][0] : sample.spans[s][1]])
                for s in row.spans
            ),
            row.data,
            row.related_ids,
            row.trace_ids,
        )
        for stage, rows in sample.records.items()
        for index, row in enumerate(rows)
    )
    profile = ParagraphAnnotationProfile(
        text=sample.source.text,
        representation_id=sample.source.representation_id,
        paragraph_node_id=sample.source.paragraph_node_id,
        node_start_char=sample.source.node_start_char,
        text_view_id=sample.source.text_view_id,
        segments=(),
        mentions=(),
        references=(),
        groundings=(),
        triggers=(),
        events=(),
        standing_facts=(),
        present_stages=frozenset(STAGE_ORDER),
        records=records,
        artifacts=sample.artifacts,
        stage_statuses=tuple((p.stage, p.status) for p in sample.phases),
    )
    selected = next(r.key for r in records if r.record_id == sample.selected_record_id)
    captured = build_debug_summary(
        profile,
        ordinal=sample.paragraph_ordinal,
        paragraph_status=sample.paragraph_status,
        operation=sample.operation,
        visible_stages=STAGE_ORDER,
        selected_key=selected,
        context=sample.context,
    )
    payload = captured.clipboard_json()
    assert len(sample.clipboard_json().encode()) < 6 * 1024
    assert len(payload.encode()) < 6 * 1024
    assert payload.count(sample.source.text) == 1
    assert len(captured.records["hp1_mentions"]) == 6
    by_text = {
        sample.source.text[captured.spans[r.spans[0]][0] : captured.spans[r.spans[0]][1]]: r.data
        for r in captured.records["hp1_mentions"]
    }
    assert by_text["Donald Trump"]["effective_selected"] is True
    assert by_text["Donald Trump Jr."]["effective_selected"] is True
    assert by_text["Trump Jr"]["boundary_status"] == "incomplete"
    assert by_text["Trump Jr"]["effective_selected"] is False
    facts = captured.records["hp10_standing_facts"]
    assert all(r.data["disposition"] == "held" and r.data["reason_codes"] for r in facts)
    assert facts[1].related_ids and facts[1].trace_ids
    assert len(captured.artifacts) == 7


@pytest.mark.parametrize("failure", ["none", "digest", "record", "trace", "node"])
def test_explicit_artifact_lookup_before_run_closure(failure: str) -> None:
    from packages.application.tests.test_ingestion_observability import (
        _running,  # pyright: ignore[reportPrivateUsage]
    )

    ledger = FixtureLedger()
    archive = FixtureArchive()
    preview = _run(ledger, archive, FixtureProposer(), FixtureModelRuntime()).preview
    run = _running("igr_fixture")

    class Ledger:
        def get_ingestion_run(self, record_id: str) -> IngestionRun | None:
            return run if record_id == run.id else None

        def get_document_representation_bundle(self, record_id: str):
            return ledger.get_document_representation_bundle(record_id)

    raw = archive.previews[preview.id]
    record_id = preview.candidates[0].id
    arguments = InspectParagraphInput(
        ingestion_run_id=run.id,
        paragraph_node_id=preview.paragraph_node_id,
        state_root="/local/state",
        phase=HybridStageId.HP1_MENTIONS,
        artifact_id=preview.id,
        artifact_sha256=hashlib.sha256(raw).hexdigest(),
        record_id=record_id,
    )
    if failure == "none":
        result = inspect_ingestion_paragraph(
            arguments,
            cast(InspectionLedger, Ledger()),
            cast(IngestionObservabilityArchive, archive),
        )
        assert (
            result.binding == "explicit_artifact"
            and result.evidence
            and result.evidence["id"] == record_id
        )
        return
    if failure == "digest":
        arguments = arguments.model_copy(update={"artifact_sha256": "a" * 64})
    elif failure == "node":
        arguments = arguments.model_copy(update={"paragraph_node_id": "missing"})
    elif failure == "record":
        arguments = arguments.model_copy(update={"record_id": "missing"})
    else:
        arguments = arguments.model_copy(update={"record_id": None, "trace_id": "missing"})
    with pytest.raises(ValueError):
        inspect_ingestion_paragraph(
            arguments,
            cast(InspectionLedger, Ledger()),
            cast(IngestionObservabilityArchive, archive),
        )


def test_explicit_artifact_for_a_completed_run_must_match_its_receipt() -> None:
    scoped_ledger, scoped_archive = closed_fixture()
    ledger = cast(InspectionLedger, scoped_ledger)
    archive = cast(IngestionObservabilityArchive, scoped_archive)
    request = InspectParagraphInput(
        ingestion_run_id=scoped_ledger.run.id,
        paragraph_node_id="nod_first",
        state_root="/local/state",
        phase=HybridStageId.HP1_MENTIONS,
    )
    first = load_inspection_paragraph(request, ledger, archive)
    (artifact,) = first.artifacts
    other = next(
        paragraph
        for paragraph in load_run_inspection_paragraphs(
            scoped_ledger.run.id, request.state_root, ledger, archive
        )
        if paragraph.paragraph_node_id != first.paragraph_node_id
    )
    (other_artifact,) = other.artifacts
    explicit = request.model_copy(
        update={"artifact_id": artifact.output_id, "artifact_sha256": artifact.sha256}
    )
    result = inspect_ingestion_paragraph(explicit, ledger, archive)
    assert result.binding == "receipt"
    assert result.evidence and result.evidence["id"] == artifact.output_id

    wrong_artifact = explicit.model_copy(
        update={"artifact_id": other_artifact.output_id, "artifact_sha256": other_artifact.sha256}
    )
    with pytest.raises(ValueError, match="not in the selected Run's paragraph receipt"):
        inspect_ingestion_paragraph(wrong_artifact, ledger, archive)

    wrong_digest = explicit.model_copy(update={"artifact_sha256": other_artifact.sha256})
    with pytest.raises(ValueError, match="Explicit artifact digest does not match"):
        inspect_ingestion_paragraph(wrong_digest, ledger, archive)

    scoped_archive.previews[artifact.output_id] = scoped_archive.previews[other_artifact.output_id]
    with pytest.raises(ValueError, match="stage digest does not match Archive bytes"):
        inspect_ingestion_paragraph(explicit, ledger, archive)


def test_not_run_phase_lookup_returns_receipt_diagnostics_and_matches_replay() -> None:
    ledger, archive = closed_fixture()
    input = InspectParagraphInput(
        ingestion_run_id=ledger.run.id, paragraph_node_id="nod_first", state_root="/local/state"
    )
    result = inspect_ingestion_paragraph(
        input.model_copy(update={"phase": HybridStageId.HP2_REFERENCES}),
        cast(InspectionLedger, ledger),
        cast(IngestionObservabilityArchive, archive),
    )
    assert result.evidence and result.evidence["disposition"] == "not_run"
    assert result.evidence["diagnostics"] == ["fixture_blocked"]
    paragraph = load_inspection_paragraph(
        input, cast(InspectionLedger, ledger), cast(IngestionObservabilityArchive, archive)
    )
    snapshots: list[ParagraphSnapshot] = []
    session = InspectionSession(ledger, on_snapshot=snapshots.append)
    session.replay_stored((paragraph,), None)
    snapshot = snapshots[-1]
    assert dict(snapshot.profile.phase_diagnostics)["hp2_references"] == ("fixture_blocked",)

    context = paragraph.context
    assert context is not None and context.receipt_id is not None
    payload = archive.read_hybrid_paragraph_receipt(context.receipt_id)
    receipt = hybrid_paragraph_receipt_from_bytes(payload)
    checkpoint = IngestionParagraphCheckpoint(
        context.ingestion_run_id,
        paragraph.ordinal,
        paragraph.paragraph_node_id,
        receipt.id,
        hashlib.sha256(payload).hexdigest(),
    )
    session = InspectionSession(
        ledger,
        context=replace(context, receipt_id=None, policy_manifest_id=None, coverage_report_id=None),
        on_snapshot=snapshots.append,
    )
    session.on_stage_progress(
        HybridParagraphStageProgress(
            paragraph.ordinal,
            1,
            paragraph.representation_id,
            paragraph.paragraph_node_id,
            HybridStageId.HP1_MENTIONS,
            paragraph.stage_outputs["hp1_mentions"],
            False,
        )
    )
    assert snapshots[-1].status == "processing"
    assert snapshots[-1].context is not None and snapshots[-1].context.receipt_id is None
    with pytest.raises(ValueError, match="committed receipt does not match"):
        session.on_paragraph_progress(
            HybridParagraphProgress(replace(checkpoint, ingestion_run_id="other"), 1, receipt, True)
        )
    session.on_paragraph_progress(HybridParagraphProgress(checkpoint, 1, receipt, True))
    live = snapshots[-1]
    assert live.status == snapshot.status == "gap"
    assert live.gap_reasons == snapshot.gap_reasons and live.gap_reasons
    assert live.profile.stage_statuses == snapshot.profile.stage_statuses
    assert live.profile.phase_diagnostics == snapshot.profile.phase_diagnostics
    assert live.context is not None and live.context.receipt_id == receipt.id
