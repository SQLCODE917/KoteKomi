# pyright: reportPrivateUsage=false

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from kotekomi_adapters import (
    DoclingPdfParser,
    DoclingPdfParserConfig,
    LocalArchiveStore,
    SQLiteLedgerInitializer,
    sqlite_ledger_transaction,
)
from kotekomi_adapters.docling_pdf_parser import (
    _canonical_layout_records,
    _finalize_layout_items,
    _has_semantic_heading_text,
    _LayoutItem,
    _LayoutRegion,
    _PageGeometry,
    _preserve_standalone_paragraph,
)
from kotekomi_application import (
    BuildIdentity,
    CaptureRequest,
    PdfIngestInput,
    SourceIdentityHint,
    StableSourceIdentityPolicy,
    Uuid4ProcessingAttemptIdFactory,
    capture_identity,
    capture_source,
    ingest_pdf,
)
from kotekomi_application.pdf_ingest import STANDARD_LATIN_WITHOUT_MAP, PdfPagePreflight
from kotekomi_domain import (
    DocumentNode,
    DocumentVersionKind,
    PdfPageQualityStatus,
    SourceType,
    TextViewKind,
)

from .pdf_page_accounting_assertions import assert_equivalent_pdf_page_accounting

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "pdf"
PDF_PATH = FIXTURE_ROOT / "layout" / "adversarial_columns_hierarchy_v1.pdf"
GOLD_PATH = FIXTURE_ROOT / "gold" / "adversarial_columns_hierarchy_v1.json"
RAW_PDF = PDF_PATH.read_bytes()
RAW_DIGEST = "b28397d8a1951927300a18c6350ec17cc2d7a7784ff2ee525a4d41d80ab13dd8"
NOW = datetime(2026, 7, 13, 12, 0, tzinfo=UTC)
POLICY_ID = "pdf_layout_authority_v1"
BUILD_IDENTITY = BuildIdentity("pdf-layout-proof", "pdf-layout-proof", "a" * 64, "1")


def _capture_request() -> CaptureRequest:
    return CaptureRequest(
        identity_hint=SourceIdentityHint(
            source_type=SourceType.PDF,
            title="KoteKomi adversarial PDF layout fixture",
            stable_key="kotekomi-adversarial-layout-v1",
            uri="file:///fixtures/adversarial_columns_hierarchy_v1.pdf",
        ),
        payload=RAW_PDF,
        media_type="application/pdf",
        storage_locator=f"sources/raw/blb_{RAW_DIGEST}.bin",
        idempotency_key="kotekomi-adversarial-layout-v1",
        retrieval_method="fixture",
        requested_uri="file:///fixtures/adversarial_columns_hierarchy_v1.pdf",
        canonical_uri="file:///fixtures/adversarial_columns_hierarchy_v1.pdf",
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


def _ingest_input(document_id: str, raw_blob_id: str) -> PdfIngestInput:
    return PdfIngestInput(
        document_id=document_id,
        raw_bytes=RAW_PDF,
        policy_id=POLICY_ID,
        ingested_at=NOW,
        raw_blob_id=raw_blob_id,
        build_identity=BUILD_IDENTITY,
    )


def _node_text(node: DocumentNode, views_by_id: dict[str, str]) -> str:
    return views_by_id[node.text_view_id][node.start_char : node.end_char]


def test_punctuation_only_heading_text_is_not_semantic() -> None:
    assert not _has_semantic_heading_text("###")
    assert _has_semantic_heading_text("1. Background")


def test_short_embedded_sentence_remains_reviewable_without_flattening_headings() -> None:
    region = _LayoutRegion(1, 612, 792, 54, 72, 300, 90, 0)
    page = PdfPagePreflight(1, 612, 792, 0, 20, warnings=(STANDARD_LATIN_WITHOUT_MAP,))
    sentence = _LayoutItem("The council met.", "heading", (region,), heading_level=1)
    paragraph = _LayoutItem(sentence.text, "paragraph", (region,))
    assert _preserve_standalone_paragraph((sentence,), (page,)) == (paragraph,)

    title = _LayoutItem("Council Minutes", "heading", (region,), heading_level=1)
    footer = _LayoutItem("Page one.", "furniture", (region,))
    for items in ((title,), (footer,), (sentence, paragraph)):
        assert _preserve_standalone_paragraph(items, (page,)) == items
    ordinary = PdfPagePreflight(1, 612, 792, 0, 20)
    assert _preserve_standalone_paragraph((sentence,), (ordinary,)) == (sentence,)
    second = PdfPagePreflight(2, 612, 792, 0, 0)
    assert _preserve_standalone_paragraph((sentence,), (page, second)) == (sentence,)


def test_corroborated_page_heading_respects_recurrence_and_ambiguous_furniture() -> None:
    region = _LayoutRegion(1, 612, 792, 54, 50, 300, 70, 0)
    pages = tuple(_PageGeometry(page, 612, 792, 0) for page in range(1, 10))

    def header(text: str, page: int, *, left: float = 54, bottom: float = 70) -> _LayoutItem:
        return _LayoutItem(
            text,
            "furniture",
            (replace(region, page_number=page, left=left, bottom=bottom),),
            source_page_header=True,
        )

    leading = _LayoutItem("Council minutes", "heading", (region,))
    repeated = (header("Council record 2", 2), header("Council record 3", 3))
    shifted = header("Unique notice", 4, left=40)
    duplicate = header("Two identical items", 5)
    restored = header("Budget hearing", 6)
    footer = replace(header("Stand-alone footer", 7), source_page_header=False)
    overlapping = header("Same position as body", 8, bottom=110)
    punctuation = header("###", 9)
    bodies = tuple(
        _LayoutItem(
            "Committee discussion on this page.",
            "paragraph",
            (replace(region, page_number=page, top=100, bottom=115),),
        )
        for page in range(1, 10)
    )
    output = _finalize_layout_items(
        (
            leading,
            *repeated,
            shifted,
            duplicate,
            duplicate,
            restored,
            footer,
            overlapping,
            punctuation,
            *bodies,
        ),
        pages,
    )
    headings = [(item.text, item.regions) for item in output if item.node_type == "heading"]
    assert headings == [(leading.text, leading.regions), (restored.text, restored.regions)]
    assert {item.text for item in output if item.node_type == "furniture"} == {
        item.text for item in (*repeated, shifted, duplicate, footer, overlapping, punctuation)
    }


def test_canonical_layout_preserves_heading_ancestry_across_page_boundaries() -> None:
    page_one_region = _LayoutRegion(1, 612.0, 792.0, 54.0, 72.0, 300.0, 90.0, 0)
    page_two_region = _LayoutRegion(2, 612.0, 792.0, 54.0, 72.0, 500.0, 102.0, 0)
    _, _, nodes, _, _ = _canonical_layout_records(
        representation_id="rep_cross_page_hierarchy",
        representation_key="cross_page_hierarchy",
        logical_view_id="tvw_cross_page_logical",
        display_view_id="tvw_cross_page_display",
        layout_items=(
            _LayoutItem("Background", "heading", (page_one_region,), heading_level=1),
            _LayoutItem(
                "Artificial intelligence in the U.S. military",
                "heading",
                (page_one_region,),
                heading_level=2,
            ),
            _LayoutItem(
                "Directive 3000.09 governs responsible military AI use.",
                "paragraph",
                (page_two_region,),
            ),
        ),
    )

    background, military_ai, directive = nodes

    assert military_ai.parent_node_id == background.id
    assert directive.parent_node_id == military_ai.id
    assert directive.section_path == (
        "Background",
        "Artificial intelligence in the U.S. military",
    )
    assert directive.structural_path == (
        "document",
        "heading:0001",
        "heading:0002",
        "paragraph:0003",
    )


def test_canonical_layout_uses_docling_heading_parent_over_visual_reordering() -> None:
    region = _LayoutRegion(1, 612.0, 792.0, 54.0, 72.0, 500.0, 102.0, 0)
    _, _, nodes, _, _ = _canonical_layout_records(
        representation_id="rep_docling_parent",
        representation_key="docling_parent",
        logical_view_id="tvw_docling_parent_logical",
        display_view_id="tvw_docling_parent_display",
        layout_items=(
            _LayoutItem(
                "Document title",
                "heading",
                (region,),
                heading_level=1,
                source_item_key="title",
            ),
            _LayoutItem(
                "Appeal case",
                "heading",
                (region,),
                heading_level=2,
                source_item_key="appeal-case",
            ),
            _LayoutItem(
                "References",
                "heading",
                (region,),
                heading_level=1,
                source_item_key="references",
            ),
            _LayoutItem(
                "26-1049",
                "paragraph",
                (region,),
                source_heading_parent_key="appeal-case",
            ),
        ),
    )

    _, appeal_case, _, docket = nodes

    assert docket.parent_node_id == appeal_case.id
    assert docket.section_path == ("Document title", "Appeal case")


def test_public_pdf_layout_is_rotation_safe_ordered_hierarchical_and_restart_stable(
    tmp_path: Path,
) -> None:
    assert hashlib.sha256(RAW_PDF).hexdigest() == RAW_DIGEST
    gold = cast(dict[str, object], json.loads(GOLD_PATH.read_text(encoding="utf-8")))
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

    parser = DoclingPdfParser(DoclingPdfParserConfig())
    with sqlite_ledger_transaction(ledger_path) as repository:
        first = ingest_pdf(
            _ingest_input(capture.document.id, capture.raw_blob.id),
            repository,
            parser,
            Uuid4ProcessingAttemptIdFactory(),
        )
        assert first.representation_id is not None
        first_bundle = repository.get_document_representation_bundle(first.representation_id)
        first_accounting = repository.get_pdf_page_accounting_bundle(first.preflight_report_id)

    with sqlite_ledger_transaction(ledger_path) as repository:
        second = ingest_pdf(
            _ingest_input(capture.document.id, capture.raw_blob.id),
            repository,
            parser,
            Uuid4ProcessingAttemptIdFactory(),
        )
        assert second.representation_id is not None
        second_bundle = repository.get_document_representation_bundle(second.representation_id)
        second_accounting = repository.get_pdf_page_accounting_bundle(second.preflight_report_id)

    assert archive.read_raw_source(capture.raw_blob.id) == RAW_PDF
    assert first.representation_id == second.representation_id
    assert first_bundle is not None
    assert second_bundle == first_bundle
    assert first_accounting is not None
    assert second_accounting is not None
    assert first.preflight_report_id != second.preflight_report_id
    assert_equivalent_pdf_page_accounting(first_accounting, second_accounting)
    assert [page.rotation for page in first_accounting.page_inventory] == [0, 0, 90]
    assert all(
        status.status is PdfPageQualityStatus.ACCEPTABLE
        for status in first_accounting.page_extraction_statuses
    )

    views = {view.kind: view for view in first_bundle.text_views}
    assert set(views) == {TextViewKind.LOGICAL, TextViewKind.DISPLAY}
    logical_lines = views[TextViewKind.LOGICAL].text.splitlines()
    display_lines = views[TextViewKind.DISPLAY].text.splitlines()
    assert logical_lines == gold["logical_analysis_lines"]
    for furniture in cast(list[str], gold["forbidden_logical_lines"]):
        assert furniture not in logical_lines
    for furniture in cast(list[str], gold["furniture_lines"]):
        assert furniture in display_lines

    views_by_id = {view.id: view.text for view in first_bundle.text_views}
    content_nodes = tuple(
        sorted(
            (node for node in first_bundle.nodes if node.parent_node_id is not None),
            key=lambda node: node.order_index,
        )
    )
    nodes_by_text = {_node_text(node, views_by_id): node for node in content_nodes}
    assert [
        _node_text(node, views_by_id) for node in content_nodes if node.node_type == "furniture"
    ] == gold["furniture_lines"]
    assert sum(node.node_type == "list_item" for node in content_nodes) == 5
    for parent_text, child_text in cast(list[list[str]], gold["hierarchy"]):
        assert nodes_by_text[child_text].parent_node_id == nodes_by_text[parent_text].id

    logical_nodes = tuple(node for node in content_nodes if node.node_type != "furniture")
    reading_edges = tuple(edge for edge in first_bundle.edges if edge.edge_type == "reading_order")
    assert tuple(edge.from_node_id for edge in reading_edges) == tuple(
        node.id for node in logical_nodes[:-1]
    )
    assert tuple(edge.to_node_id for edge in reading_edges) == tuple(
        node.id for node in logical_nodes[1:]
    )

    rotated_node = nodes_by_text["ROTATED BODY remains inside canonical coordinates."]
    rotated_region = next(
        region
        for region in first_bundle.source_regions
        if region.id in rotated_node.source_region_ids
    )
    assert rotated_region.page_number == 3
    assert rotated_region.rotation_applied == 90
    assert (rotated_region.page_width, rotated_region.page_height) == (612.0, 792.0)
    assert (
        round(rotated_region.left, 3),
        round(rotated_region.top, 3),
        round(rotated_region.right, 3),
        round(rotated_region.bottom, 3),
    ) == (54.0, 142.102, 327.251, 152.277)
