# pyright: reportPrivateUsage=false

import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from docling_core.types.doc.base import BoundingBox
from docling_core.types.doc.common.reference import ProvenanceItem, RefItem
from docling_core.types.doc.document import DoclingDocument
from docling_core.types.doc.items.table.table_data import RichTableCell, TableData
from docling_core.types.doc.labels import DocItemLabel
from kotekomi_adapters import (
    DoclingPdfParser,
    DoclingPdfParserConfig,
    LocalArchiveStore,
    SQLiteLedgerInitializer,
    sqlite_ledger_transaction,
)
from kotekomi_adapters.docling_pdf_parser import (
    _layout_items_from_document,
    _NativeTableLayout,
    _PageGeometry,
    _recovered_column_header_indexes,
    _table_layout_from_document,
    build_docling_representation_bundle,
)
from kotekomi_application import (
    BuildIdentity,
    CaptureRequest,
    ContextManifestInput,
    ContextModelProfile,
    GroundedAssertionCandidate,
    GroundedCandidateBatchInput,
    GroundedEvidenceCandidate,
    GroundedLiteralObject,
    GroundedOrganizationCandidate,
    PdfIngestInput,
    PdfParseInput,
    SourceIdentityHint,
    StableSourceIdentityPolicy,
    TableCellAnalysisPlanningInput,
    Uuid4ProcessingAttemptIdFactory,
    build_context_manifest,
    capture_identity,
    capture_source,
    ingest_pdf,
    load_context_manifest,
    plan_table_cell_analysis_unit,
    submit_grounded_candidate_batch,
    verify_evidence_target,
)
from kotekomi_domain import (
    AnalysisUnitArtifact,
    ContextManifestArtifact,
    Document,
    DocumentRepresentationBundle,
    DocumentVersionKind,
    SourceType,
    TableAnnotationKind,
    TableEvidenceSelector,
    canonical_representation_digest,
)

from .fixtures.pdf.generate_project_fixtures import independent_tagged_tables_pdf
from .pdf_subprocess import run_pdf_test_in_subprocess

FIXTURE = Path(__file__).parent / "fixtures" / "pdf" / "tables" / "complex_table_v1.pdf"
RAW_PDF = FIXTURE.read_bytes()
RAW_DIGEST = "0d05a75d046914ffc90eee9ac96dab3b7233fdde58777a96d8d7a06f94cc4c89"
NOW = datetime(2026, 7, 13, 18, 0, tzinfo=UTC)


class FixtureTokenizer:
    tokenizer_id = "fixture_utf8_whitespace_v1"

    def count_tokens(self, rendered_input: bytes) -> int:
        return len(rendered_input.decode("utf-8").split())


class StrippedHeaderLedger:
    def __init__(self, bundle: DocumentRepresentationBundle) -> None:
        self.bundle = bundle
        self.artifacts: dict[str, AnalysisUnitArtifact] = {}
        self.manifests: dict[str, ContextManifestArtifact] = {}

    def get_document_representation_bundle(
        self, record_id: str
    ) -> DocumentRepresentationBundle | None:
        return self.bundle if record_id == self.bundle.representation.id else None

    def save_analysis_unit_artifact(self, record: AnalysisUnitArtifact) -> None:
        self.artifacts[record.id] = record

    def get_analysis_unit_artifact(self, record_id: str) -> AnalysisUnitArtifact | None:
        return self.artifacts.get(record_id)

    def save_context_manifest_artifact(self, record: ContextManifestArtifact) -> None:
        self.manifests[record.id] = record

    def get_context_manifest_artifact(self, record_id: str) -> ContextManifestArtifact | None:
        return self.manifests.get(record_id)

    def commit_context_planning_outcome(
        self,
        *,
        manifest: ContextManifestArtifact,
        child_analysis_units: tuple[AnalysisUnitArtifact, ...],
    ) -> None:
        self.manifests[manifest.id] = manifest
        for unit in child_analysis_units:
            self.artifacts[unit.id] = unit


def _capture_request() -> CaptureRequest:
    return CaptureRequest(
        identity_hint=SourceIdentityHint(
            source_type=SourceType.PDF,
            title="KoteKomi complex table fixture",
            stable_key="kotekomi-complex-table-v1",
            uri="file:///fixtures/complex_table_v1.pdf",
        ),
        payload=RAW_PDF,
        media_type="application/pdf",
        storage_locator=f"sources/raw/blb_{RAW_DIGEST}.bin",
        idempotency_key="kotekomi-complex-table-v1",
        retrieval_method="fixture",
        requested_uri="file:///fixtures/complex_table_v1.pdf",
        canonical_uri="file:///fixtures/complex_table_v1.pdf",
        provider_item_id=None,
        provider_version=None,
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


def _node_text(bundle: DocumentRepresentationBundle, node_id: str) -> str:
    node = next(item for item in bundle.nodes if item.id == node_id)
    view = next(item for item in bundle.text_views if item.id == node.text_view_id)
    return view.text[node.start_char : node.end_char]


def _cell_node_id(bundle: DocumentRepresentationBundle, cell_id: str) -> str:
    cell = next(item for item in bundle.table_cells if item.id == cell_id)
    assert cell.node_id is not None
    return cell.node_id


def _stripped_header_bundle(
    bundle: DocumentRepresentationBundle,
    value_cell_id: str,
) -> DocumentRepresentationBundle:
    stripped_cells = tuple(
        cell.model_copy(update={"column_header_cell_ids": ()}) if cell.id == value_cell_id else cell
        for cell in bundle.table_cells
    )
    template = bundle.representation.model_copy(update={"canonical_output_digest": "0" * 64})
    representation = template.model_copy(
        update={
            "canonical_output_digest": canonical_representation_digest(
                template,
                text_views=bundle.text_views,
                nodes=bundle.nodes,
                edges=bundle.edges,
                source_regions=bundle.source_regions,
                quality_report=bundle.quality_report,
                tables=bundle.tables,
                table_fragments=bundle.table_fragments,
                table_rows=bundle.table_rows,
                table_cells=stripped_cells,
                table_annotations=bundle.table_annotations,
                references=bundle.references,
            )
        }
    )
    return DocumentRepresentationBundle(
        representation=representation,
        text_views=bundle.text_views,
        nodes=bundle.nodes,
        edges=bundle.edges,
        source_regions=bundle.source_regions,
        tables=bundle.tables,
        table_fragments=bundle.table_fragments,
        table_rows=bundle.table_rows,
        table_cells=stripped_cells,
        table_annotations=bundle.table_annotations,
        references=bundle.references,
        quality_report=bundle.quality_report,
    )


@pytest.mark.parametrize("merge_units", [False, True], ids=["native", "merged-unit"])
def test_table_value_reaches_context_and_evidence_only_with_header_ancestry_after_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, merge_units: bool
) -> None:
    if merge_units and run_pdf_test_in_subprocess(
        __file__,
        test_table_value_reaches_context_and_evidence_only_with_header_ancestry_after_restart,
        parameter="merged-unit",
    ):
        return

    merged: list[bool] = []
    if merge_units:
        from kotekomi_adapters import docling_pdf_parser as adapter

        def with_merged_unit(
            document: DoclingDocument, pages: tuple[_PageGeometry, ...]
        ) -> tuple[adapter._LayoutItem, ...]:
            items = _layout_items_from_document(document, pages)
            units = [item for item in items if item.node_type == "table_unit"]
            if not units:
                merged.append(False)
                return items
            (unit,) = units
            (neighbor,) = tuple(
                item
                for item in items
                if item.text == "See Table 1 for regional measurement context."
            )
            (upper,), (lower,) = neighbor.regions, unit.regions
            joined = replace(
                neighbor,
                text=f"{neighbor.text} {unit.text}",
                regions=(replace(upper, right=max(upper.right, lower.right), bottom=lower.bottom),),
            )
            merged.append(True)
            return tuple(joined if item is neighbor else item for item in items if item is not unit)

        monkeypatch.setenv("KOTEKOMI_DOCLING_WORKER", "1")
        monkeypatch.setattr(adapter, "_layout_items_from_document", with_merged_unit)
    assert hashlib.sha256(RAW_PDF).hexdigest() == RAW_DIGEST
    ledger_path = tmp_path / "ledger.db"
    archive = LocalArchiveStore(tmp_path / "archive")
    archive.initialize()
    SQLiteLedgerInitializer(ledger_path).initialize()
    request = _capture_request()
    identity_policy = StableSourceIdentityPolicy()
    identity = capture_identity(request, identity_policy)
    archive.put_if_absent_or_identical(identity.raw_blob_id, RAW_PDF, RAW_DIGEST)
    with sqlite_ledger_transaction(ledger_path) as repository:
        capture = capture_source(request, repository, identity_policy)
        ingest = ingest_pdf(
            PdfIngestInput(
                document_id=capture.document.id,
                raw_bytes=RAW_PDF,
                policy_id="canonical_pdf_table_v1",
                ingested_at=NOW,
                raw_blob_id=capture.raw_blob.id,
                build_identity=BuildIdentity("table-proof", "table-proof", "d" * 64, "1"),
            ),
            repository,
            DoclingPdfParser(DoclingPdfParserConfig(enable_table_structure=True)),
            Uuid4ProcessingAttemptIdFactory(),
        )
        assert ingest.representation_id is not None
        bundle = repository.get_document_representation_bundle(ingest.representation_id)
        assert bundle is not None
        if merge_units:
            (injected,) = merged
            print(f"Standalone Unit node merged at adapter boundary: {injected}")
        value_cell = next(
            cell
            for cell in bundle.table_cells
            if cell.node_id is not None and _node_text(bundle, cell.node_id) == "23(a)"
        )
        assert value_cell.row_span == value_cell.column_span == 1
        assert tuple(
            _node_text(bundle, _cell_node_id(bundle, cell_id))
            for cell_id in value_cell.row_header_cell_ids
        ) == ("Region B",)
        assert tuple(
            _node_text(bundle, _cell_node_id(bundle, cell_id))
            for cell_id in value_cell.column_header_cell_ids
        ) == ("Measurements", "2025", "Q2")
        assert {annotation.kind for annotation in bundle.table_annotations} == {
            TableAnnotationKind.CAPTION,
            TableAnnotationKind.UNIT,
            TableAnnotationKind.NOTE,
        }
        (unit_annotation,) = tuple(
            annotation
            for annotation in bundle.table_annotations
            if annotation.kind is TableAnnotationKind.UNIT
        )
        assert unit_annotation.table_id == value_cell.table_id
        assert unit_annotation.fragment_id == value_cell.fragment_id
        assert _node_text(bundle, unit_annotation.node_id) == "Units: index points"
        region_by_id = {region.id: region for region in bundle.source_regions}
        (unit_region,) = (region_by_id[region] for region in unit_annotation.source_region_ids)
        assert unit_region.page_number == 1
        assert abs(unit_region.left - 72.0) < 0.01
        assert abs(unit_region.top - 135.538) < 0.01
        assert {reference.kind.value for reference in bundle.references} == {
            "cross_reference",
            "footnote",
        }

        planning = plan_table_cell_analysis_unit(
            TableCellAnalysisPlanningInput(
                representation_id=bundle.representation.id,
                table_cell_id=value_cell.id,
                policy_id="table_header_closure_v1",
                task_type="table_claim_extraction",
            ),
            repository,
        )
        assert planning.blocked_reason is None
        assert planning.analysis_unit is not None
        manifest = build_context_manifest(
            ContextManifestInput(
                analysis_unit=planning.analysis_unit,
                model_profile=ContextModelProfile("fixture-model", 2048, 32, 16),
                prompt_id="table_claim_prompt_v1",
                prompt_bytes=b"Extract one table claim with its complete headers.",
                schema_id="table_claim_schema_v1",
                schema_bytes=b'{"type":"object"}',
                renderer_version="table_context_renderer_v1",
            ),
            repository,
            FixtureTokenizer(),
        ).manifest
        assert manifest.status.value == "ready"
        selected_text = tuple(
            _node_text(bundle, candidate.node_id) for candidate in manifest.selected_candidates
        )
        assert selected_text == (
            "23(a)",
            "Region B",
            "Measurements",
            "2025",
            "Q2",
            "Table 1. Regional measurements",
            "Units: index points",
            "(a): adjusted value. Note: blank 2025 cells for Region A are intentionally empty.",
        )

        cells_by_id = {cell.id: cell for cell in bundle.table_cells}
        header_cells = tuple(
            cells_by_id[cell_id]
            for cell_id in (
                *value_cell.row_header_cell_ids,
                *value_cell.column_header_cell_ids,
            )
        )
        assert value_cell.node_id is not None
        header_node_ids = tuple(cell.node_id for cell in header_cells)
        assert all(node_id is not None for node_id in header_node_ids)
        evidence_node_ids = (
            value_cell.node_id,
            *(node_id for node_id in header_node_ids if node_id),
        )
        nodes_by_id = {node.id: node for node in bundle.nodes}
        evidence_region_ids = tuple(
            region_id
            for node_id in evidence_node_ids
            for region_id in nodes_by_id[node_id].source_region_ids
        )
        value_node = nodes_by_id[value_cell.node_id]
        logical_view = next(
            view for view in bundle.text_views if view.id == value_node.text_view_id
        )
        batch = submit_grounded_candidate_batch(
            GroundedCandidateBatchInput(
                task_fingerprint=manifest.manifest_digest,
                source_id=capture.source.id,
                document_id=capture.document.id,
                representation_id=bundle.representation.id,
                model_name="deterministic-table-fixture",
                prompt_id=manifest.prompt_id,
                validator_version="table-evidence-validator-v1",
                submitted_at=NOW,
                organizations=(GroundedOrganizationCandidate("org", "Fixture Organization"),),
                evidence=(
                    GroundedEvidenceCandidate(
                        local_id="value",
                        text_view_id=logical_view.id,
                        start_char=value_node.start_char,
                        end_char=value_node.end_char,
                        exact_text="23(a)",
                        node_ids=evidence_node_ids,
                        pdf_region_ids=evidence_region_ids,
                        table_selector=TableEvidenceSelector(
                            table_id=value_cell.table_id,
                            cell_id=value_cell.id,
                            row_header_cell_ids=value_cell.row_header_cell_ids,
                            column_header_cell_ids=value_cell.column_header_cell_ids,
                        ),
                    ),
                ),
                assertions=(
                    GroundedAssertionCandidate(
                        local_id="claim",
                        subject_organization_local_id="org",
                        evidence_local_id="value",
                        relation_label="reported table value",
                        object=GroundedLiteralObject("23 index points"),
                    ),
                ),
            ),
            repository,
        )
        evidence_id = batch.evidence_target_ids_by_local_id["value"]
        attempt_id = batch.validation_attempt_ids_by_evidence_local_id["value"]
        stripped_bundle = _stripped_header_bundle(bundle, value_cell.id)

    with sqlite_ledger_transaction(ledger_path) as repository:
        replayed_bundle = repository.get_document_representation_bundle(ingest.representation_id)
        assert replayed_bundle == bundle
        assert load_context_manifest(manifest.id, repository) == manifest
        evidence = repository.get_evidence_target(evidence_id)
        attempt = repository.get_evidence_validation_attempt(attempt_id)
        assert evidence is not None and attempt is not None
        assert verify_evidence_target(evidence, attempt, repository).valid

    blocked = plan_table_cell_analysis_unit(
        TableCellAnalysisPlanningInput(
            representation_id=stripped_bundle.representation.id,
            table_cell_id=value_cell.id,
            policy_id="table_header_closure_v1",
            task_type="table_claim_extraction",
        ),
        StrippedHeaderLedger(stripped_bundle),
    )
    assert blocked.analysis_unit is None
    assert blocked.blocked_reason == "missing_column_header_ancestry"


def test_unit_recovery_requires_exact_source_text_and_unique_caption_table_gap() -> None:
    from docling_core.types.doc.base import CoordOrigin
    from docling_core.types.doc.page import BoundingRectangle, TextCell
    from kotekomi_adapters.docling_pdf_parser import (
        _decoded_source_lines,
        _LayoutItem,
        _LayoutRegion,
        _restore_table_unit_lines,
        _TableFragmentSpec,
    )

    page = _PageGeometry(1, 600, 800, 0)
    cap_box = _LayoutRegion(1, 600, 800, 30, 40, 180, 50, 0)
    caption = _LayoutItem("Table 2. Rainfall", "table_caption", (cap_box,))
    table_box = replace(cap_box, top=100, bottom=300)
    table = _TableFragmentSpec(1, 0, (1,), (table_box,), 2, 2, ())

    def line(left: int, top: int) -> TextCell:
        box = BoundingBox(l=left, t=top, r=left + 60, b=top + 10, coord_origin=CoordOrigin.TOPLEFT)
        return TextCell(
            index=0,
            text="Unit: millimetres",
            orig="Unit: millimetres",
            from_ocr=False,
            rect=BoundingRectangle.from_bounding_box(box),
        )

    def lines(value: TextCell) -> dict[int, tuple[_LayoutItem, ...]]:
        return _decoded_source_lines((page,), {1: (value,)})

    accepted = _restore_table_unit_lines((caption,), (table,), lines(line(30, 75)))
    assert [(i.node_type, i.text) for i in accepted] == [
        ("table_caption", "Table 2. Rainfall"),
        ("table_unit", "Unit: millimetres"),
    ]
    for unrelated in (line(200, 75), line(30, 330)):
        assert _restore_table_unit_lines((caption,), (table,), lines(unrelated)) == (caption,)
    assert _restore_table_unit_lines((caption,), (table,), {}) == (caption,)
    assert _restore_table_unit_lines((caption,), (table, table), lines(line(30, 75))) == (caption,)
    opaque = _LayoutItem(
        "An unrelated paragraph", "paragraph", (replace(cap_box, top=70, bottom=90),)
    )
    assert _restore_table_unit_lines((caption, opaque), (table,), lines(line(30, 75))) == (
        caption,
        opaque,
    )


def test_nist_table_continuation_is_one_logical_table_with_three_page_fragments() -> None:
    raw_pdf = (
        Path(__file__).parent / "fixtures" / "pdf" / "tables" / "nist-srm-2259-certificate.pdf"
    ).read_bytes()
    result = DoclingPdfParser(DoclingPdfParserConfig(enable_table_structure=True)).parse(
        PdfParseInput(
            document=Document(
                id="doc_nist_table_continuation",
                source_id="src_nist_table_continuation",
                content_sha256=hashlib.sha256(raw_pdf).hexdigest(),
            ),
            raw_bytes=raw_pdf,
            policy_id="cross_page_table_v1",
            processing_task_fingerprint_id="ptf_nist_table_continuation",
            parsed_at=NOW,
        )
    )

    assert result.representation_bundle is not None
    bundle = result.representation_bundle
    continuation = next(table for table in bundle.tables if len(table.fragment_ids) == 3)
    fragments_by_id = {fragment.id: fragment for fragment in bundle.table_fragments}
    fragments = tuple(fragments_by_id[fragment_id] for fragment_id in continuation.fragment_ids)
    cells_by_fragment = {
        fragment.id: tuple(cell for cell in bundle.table_cells if cell.fragment_id == fragment.id)
        for fragment in fragments
    }
    assert tuple(fragment.page_numbers for fragment in fragments) == ((2,), (3,), (4,))
    assert tuple(fragment.fragment_index for fragment in fragments) == (0, 1, 2)
    assert fragments[0].continued_from_fragment_id is None
    assert fragments[1].continued_from_fragment_id == fragments[0].id
    assert fragments[2].continued_from_fragment_id == fragments[1].id
    assert fragments[1].repeated_header_cell_ids
    assert fragments[2].repeated_header_cell_ids
    page_two_header_cells = tuple(
        cell for cell in cells_by_fragment[fragments[0].id] if cell.is_column_header
    )
    page_two_header_text = tuple(
        _node_text(bundle, cell.node_id) for cell in page_two_header_cells if cell.node_id
    )
    assert page_two_header_text == (
        "PCB No. (a)",
        "BZ No. (a)",
        "Compound",
        "CAS Registry No.",
        "Mass Fraction (μg/g) (b)",
    )
    page_two_first_data_cell = next(
        cell
        for cell in cells_by_fragment[fragments[0].id]
        if cell.row_index == 1 and cell.column_index == 0
    )
    assert page_two_first_data_cell.column_header_cell_ids


def test_tagged_grid_requires_observed_blanks_and_unambiguous_whole_nodes() -> None:
    from docling_core.types.doc.page import BoundingRectangle
    from docling_parse.pdf_parser import PdfMarkedContentTag
    from kotekomi_adapters.docling_pdf_parser import _LayoutItem, _LayoutRegion, _tagged_grid_cells

    def mark(index: int, text: str, left: float) -> PdfMarkedContentTag:
        return PdfMarkedContentTag(
            index=index,
            text=text,
            mcid=index,
            rect=BoundingRectangle(
                r_x0=left,
                r_y0=780,
                r_x1=left + 3,
                r_y1=780,
                r_x2=left + 3,
                r_y2=784,
                r_x3=left,
                r_y3=784,
            ),
        )

    page = _PageGeometry(3, 612, 792, 0)
    alpha = _LayoutItem("A", "paragraph", (_LayoutRegion(3, 612, 792, 10, 8, 14, 12, 0),))
    beta = _LayoutItem("B", "paragraph", (_LayoutRegion(3, 612, 792, 20, 8, 24, 12, 0),))
    marks = (mark(1, "A", 10), mark(2, " ", 15), mark(3, "B", 20))
    grid = (3, ((1,), (2,), (3,)), marks)
    result = _tagged_grid_cells(grid, page, (alpha, beta))
    assert result is not None
    cells, consumed = result
    assert [cell.text for cell in cells] == ["A", " ", "B"]
    assert consumed == {0, 1}
    assert _tagged_grid_cells((3, grid[1], (marks[0], marks[2])), page, (alpha, beta)) is None
    assert _tagged_grid_cells(grid, page, (alpha, alpha, beta)) is None
    assert _tagged_grid_cells(grid, page, (replace(alpha, text="AX"), beta)) is None


def _observe_table_predictions(
    monkeypatch: pytest.MonkeyPatch, *, page_number: int, drop: bool
) -> list[int]:
    from typing import Any

    from docling.datamodel.base_models import Cluster, Page
    from docling.models.stages.layout.layout_object_detection_model import (
        LayoutObjectDetectionModel,
    )

    observed_middle: list[int] = []
    raw_clusters = LayoutObjectDetectionModel._predictions_to_clusters

    def without_middle_table(
        model: LayoutObjectDetectionModel, page: Page, image: Any, engine_output: Any
    ) -> list[Cluster]:
        clusters = raw_clusters(model, page, image, engine_output)
        if page.page_no != page_number:
            return clusters
        remaining = [cluster for cluster in clusters if cluster.label != DocItemLabel.TABLE]
        observed_middle.append(len(clusters) - len(remaining))
        return remaining if drop else clusters

    monkeypatch.setenv("KOTEKOMI_DOCLING_WORKER", "1")
    monkeypatch.setattr(
        LayoutObjectDetectionModel, "_predictions_to_clusters", without_middle_table
    )
    return observed_middle


def _ingest_table_fixture(tmp_path: Path, raw: bytes) -> DocumentRepresentationBundle:
    digest = hashlib.sha256(raw).hexdigest()
    capture_request = replace(
        _capture_request(), payload=raw, storage_locator=f"sources/raw/blb_{digest}.bin"
    )
    archive = LocalArchiveStore(tmp_path / "archive")
    archive.initialize()
    db = tmp_path / "ledger.db"
    SQLiteLedgerInitializer(db).initialize()
    identity = capture_identity(capture_request, StableSourceIdentityPolicy())
    archive.put_if_absent_or_identical(identity.raw_blob_id, raw, digest)
    with sqlite_ledger_transaction(db) as ledger:
        capture = capture_source(capture_request, ledger, StableSourceIdentityPolicy())
        result = ingest_pdf(
            PdfIngestInput(
                document_id=capture.document.id,
                raw_bytes=raw,
                policy_id="cross_page_table_v1",
                ingested_at=NOW,
                raw_blob_id=capture.raw_blob.id,
                build_identity=BuildIdentity("table-gap", "table-gap", "d" * 64, "1"),
            ),
            ledger,
            DoclingPdfParser(DoclingPdfParserConfig(enable_table_structure=True)),
            Uuid4ProcessingAttemptIdFactory(),
        )
        assert result.representation_id is not None
        original = ledger.get_document_representation_bundle(result.representation_id)
    with sqlite_ledger_transaction(db) as ledger:
        bundle = ledger.get_document_representation_bundle(result.representation_id)
    assert bundle is not None and bundle == original
    assert archive.read_raw_source(capture.raw_blob.id) == raw
    return bundle


def test_tagged_middle_table_survives_missing_visual_prediction_and_cold_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if run_pdf_test_in_subprocess(
        __file__, test_tagged_middle_table_survives_missing_visual_prediction_and_cold_read
    ):
        return

    observed_middle = _observe_table_predictions(monkeypatch, page_number=3, drop=True)
    raw = (FIXTURE.parent / "nist-srm-2259-certificate.pdf").read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    assert digest == "f3dcad66dcba49e3cd17215abe5fa1e350303073ae8480506d9aba95a51ca5cd"
    bundle = _ingest_table_fixture(tmp_path, raw)
    (removed,) = observed_middle
    if removed:
        print(f"Removed {removed} raw page 3 table prediction(s)")
    else:
        print("Page 3 prediction ran with the table already absent")
    (table,) = bundle.tables
    fragments = {fragment.id: fragment for fragment in bundle.table_fragments}
    assert tuple(fragments[f].page_numbers for f in table.fragment_ids) == ((2,), (3,), (4,))
    middle = fragments[table.fragment_ids[1]]
    assert middle.continued_from_fragment_id == table.fragment_ids[0]
    assert fragments[table.fragment_ids[2]].continued_from_fragment_id == middle.id
    cells = [cell for cell in bundle.table_cells if cell.fragment_id == middle.id]
    assert len(cells) == 225
    assert len({cell.row_index for cell in cells}) == 45
    assert {cell.column_index for cell in cells} == set(range(5))
    assert sum(cell.node_id is None for cell in cells) == 43
    values = [cell for cell in cells if cell.node_id is not None]
    assert len({cell.node_id for cell in values}) == 182
    assert all(cell.source_region_ids for cell in values)
    nodes = {node.id: node for node in bundle.nodes}
    assert all(
        cell.node_id is not None and nodes[cell.node_id].source_page_numbers == (3,)
        for cell in values
    )
    text = [
        _node_text(bundle, node.id)
        for node in bundle.nodes
        if node.source_page_numbers == (3,) and node.node_type != "furniture"
    ]
    assert sum(value.count("52663-61-3") for value in text) == 1
    for caption, page in (
        ("Table 1 Continued on Page 3", 2),
        ("Table 1 Continued", 3),
        ("Table 1 Continued on Page 4", 3),
        ("Table 1 Continued", 4),
    ):
        matches = [
            annotation
            for annotation in bundle.table_annotations
            if annotation.kind is TableAnnotationKind.CAPTION
            and _node_text(bundle, annotation.node_id) == caption
            and nodes[annotation.node_id].source_page_numbers == (page,)
        ]
        (annotation,) = matches
        assert annotation.table_id == table.id
        assert annotation.fragment_id is not None
        assert fragments[annotation.fragment_id].page_numbers == (page,)


@pytest.mark.parametrize("drop_grid", [False, True], ids=["native", "dropped"])
def test_independent_tagged_tables_with_equal_headers_stay_separate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drop_grid: bool
) -> None:
    if run_pdf_test_in_subprocess(
        __file__,
        test_independent_tagged_tables_with_equal_headers_stay_separate,
        parameter="dropped" if drop_grid else "native",
    ):
        return

    observed = _observe_table_predictions(monkeypatch, page_number=2, drop=drop_grid)
    raw = independent_tagged_tables_pdf()
    bundle = _ingest_table_fixture(tmp_path, raw)
    (predictions,) = observed
    assert predictions >= 1, "The real detector must propose the adverse middle grid"
    fragments = sorted(bundle.table_fragments, key=lambda fragment: fragment.page_numbers)
    assert [fragment.page_numbers for fragment in fragments] == [(1,), (2,), (3,)]
    assert all(fragment.continued_from_fragment_id is None for fragment in fragments)
    assert len(bundle.tables) == 3
    for index, (fragment, subject) in enumerate(
        zip(fragments, ("Orchard", "Harbor", "Studio"), strict=True), start=1
    ):
        cells = [cell for cell in bundle.table_cells if cell.fragment_id == fragment.id]
        blank = [cell for cell in cells if cell.node_id is None]
        headers = [
            _node_text(bundle, cell.node_id)
            for cell in cells
            if cell.is_column_header and cell.node_id is not None
        ]
        assert len(cells) == 15 and len(blank) == 1
        assert headers == ["Item", "Quantity", "Status"]
        grid = {(cell.row_index, cell.column_index): cell for cell in cells}
        rows = [
            tuple(
                _node_text(bundle, node_id) if (node_id := grid[row, col].node_id) else None
                for col in range(3)
            )
            for row in range(5)
        ]
        assert rows == [
            ("Item", "Quantity", "Status"),
            (f"{subject} tray", "41", "Ready"),
            (f"{subject} case", "52", None),
            (f"{subject} box", "63", "Checked"),
            (f"{subject} cart", "74", "Stored"),
        ]
        assert all(cell.source_region_ids for cell in cells if cell.node_id is not None)
        (annotation,) = [
            annotation
            for annotation in bundle.table_annotations
            if annotation.kind is TableAnnotationKind.CAPTION
            and _node_text(bundle, annotation.node_id) == f"Table {index}. {subject} supplies"
        ]
        assert annotation.fragment_id == fragment.id and annotation.table_id == fragment.table_id
        assert f"The {subject.lower()} audit was filed separately." in [
            _node_text(bundle, node.id)
            for node in bundle.nodes
            if node.source_page_numbers == (index,)
        ]


@pytest.mark.parametrize("invalid_reference", [False, True])
def test_docling_reference_backed_table_preserves_text_without_inventing_grid(
    invalid_reference: bool,
) -> None:
    document = DoclingDocument(name="reference-backed content")
    table = document.add_table(
        data=TableData(num_rows=1, num_cols=1),
        prov=ProvenanceItem(page_no=1, charspan=(0, 0), bbox=BoundingBox(l=30, t=20, r=130, b=90)),
    )
    group = document.add_group(name="content", parent=table)
    for text, top in (("First source line", 30), ("Second source line", 55)):
        document.add_text(
            label=DocItemLabel.TEXT,
            text=text,
            parent=group,
            prov=ProvenanceItem(
                page_no=1,
                charspan=(0, len(text)),
                bbox=BoundingBox(l=40, t=top, r=120, b=top + 8),
            ),
        )
    document.add_table_cell(
        table,
        RichTableCell(
            text="",
            start_row_offset_idx=0,
            end_row_offset_idx=1,
            start_col_offset_idx=0,
            end_col_offset_idx=1,
            ref=group.get_ref(),
        ),
    )
    geometry = (_PageGeometry(page_number=1, width=200, height=200, rotation=0),)
    if invalid_reference:
        cell = table.data.table_cells[0]
        assert isinstance(cell, RichTableCell)
        cell.ref = RefItem.model_validate({"$ref": "#/groups/999"})
        with pytest.raises(ValueError, match="unresolved"):
            _table_layout_from_document(document, geometry, excluded_pages=frozenset())
        return

    table_items, table_fragments, reference_groups = _table_layout_from_document(
        document, geometry, excluded_pages=frozenset()
    )
    assert not table_items
    bundle = build_docling_representation_bundle(
        parse_input=PdfParseInput(
            document=Document(
                id="doc_reference_group", source_id="src_reference_group", content_sha256=RAW_DIGEST
            ),
            raw_bytes=RAW_PDF,
            policy_id="born_digital_layout_v1",
            processing_task_fingerprint_id="ptf_reference_group",
            parsed_at=NOW,
        ),
        page_geometry=geometry,
        layout_items=_layout_items_from_document(document, geometry),
        parser_version="test",
        config=DoclingPdfParserConfig(),
        table_fragments=table_fragments,
        reference_table_groups=reference_groups,
    )
    assert not (bundle.tables or bundle.table_fragments or bundle.table_cells or bundle.table_rows)
    first, second = (node for node in bundle.nodes if node.node_type == "paragraph")
    assert (_node_text(bundle, first.id), _node_text(bundle, second.id)) == (
        "First source line",
        "Second source line",
    )
    (group_region,) = set(region.id for region in bundle.source_regions) - {
        *first.source_region_ids,
        *second.source_region_ids,
    }
    assert bundle.quality_report.metric_values["unavailable_table_grids"] == [
        {"source_region_ids": [group_region], "member_node_ids": [first.id, second.id]}
    ]


def test_unmatched_adjacent_table_rows_do_not_promote_column_headers() -> None:
    current = _NativeTableLayout(
        native_table_index=1,
        page_numbers=(2,),
        regions=(),
        raw_cells=(SimpleNamespace(start_row_offset_idx=0),),
        row_count=1,
        column_count=1,
        declared_header_signature=(),
        leading_row_index=0,
        leading_row_signature=((0, "first table"),),
    )
    following = _NativeTableLayout(
        native_table_index=2,
        page_numbers=(3,),
        regions=(),
        raw_cells=(),
        row_count=1,
        column_count=1,
        declared_header_signature=((0, "different table"),),
        leading_row_index=0,
        leading_row_signature=((0, "different table"),),
    )

    assert _recovered_column_header_indexes((current, following), frozenset({(1, 2)})) == {}
