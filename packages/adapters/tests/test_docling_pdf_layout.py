# pyright: reportPrivateUsage=false

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from itertools import product
from pathlib import Path
from typing import cast

import pytest
from kotekomi_adapters import (
    DoclingPdfParser,
    DoclingPdfParserConfig,
    LocalArchiveStore,
    SQLiteLedgerInitializer,
    docling_pdf_parser,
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
    PdfExtractionPath,
    PdfPageQualityStatus,
    SourceType,
    TextViewKind,
)

from .pdf_layout_faults import merge_source_lines, source_covering_items
from .pdf_page_accounting_assertions import assert_retained_pdf_accounting
from .pdf_subprocess import run_pdf_test_in_subprocess

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "pdf"
PDF_PATH = FIXTURE_ROOT / "layout" / "adversarial_columns_hierarchy_v1.pdf"
GOLD_PATH = FIXTURE_ROOT / "gold" / "adversarial_columns_hierarchy_v1.json"
RAW_PDF = PDF_PATH.read_bytes()
RAW_DIGEST = "b28397d8a1951927300a18c6350ec17cc2d7a7784ff2ee525a4d41d80ab13dd8"
NOW = datetime(2026, 7, 13, 12, 0, tzinfo=UTC)
POLICY_ID = "pdf_layout_authority_v1"
BUILD_IDENTITY = BuildIdentity("pdf-layout-proof", "pdf-layout-proof", "a" * 64, "1")


@pytest.mark.parametrize(
    "prelude", ["unique", "duplicate-byline", "section-parent", "duplicate-peer"]
)
def test_tagged_release_preamble_roles_are_constrained_by_source_layout(prelude: str) -> None:
    def item(
        key: str, text: str, left: float, top: float, right: float, level: int | None = None
    ) -> _LayoutItem:
        return _LayoutItem(
            text,
            "heading" if level is not None else "paragraph",
            (_LayoutRegion(1, 800, 1000, left, top, right, top + 12, 0),),
            heading_level=level,
            source_item_key=key,
        )

    owner = item("owner", "Priya Das, Municipal Clerk", 560, 62, 763, 3)
    banner = item("banner", "Press release", 330, 113, 458, 2)
    label = item("label", "FOR IMMEDIATE RELEASE", 46, 156, 219)
    peer = item("peer", "Media information", 564, 156, 692)
    date = item("date", "10 February 2025", 46, 172, 144)
    title = item("title", "City to announce evening transit", 46, 192, 491, 1)
    action = item("action", "The council scheduled an evening hearing.", 46, 225, 491)
    items = [owner, banner, label, peer, date, title, action]

    def mark(key: str, node: _LayoutItem) -> tuple[str, re.Pattern[str], _LayoutRegion]:
        return key, re.compile(re.escape(node.text)), node.regions[0]

    source_paragraphs = [mark("banner-block", banner), mark("owner-block", owner)]
    source_cells = [mark("same-row", label), mark("same-row", peer)]
    if prelude == "duplicate-byline":
        other = item("other", "Alice Ren, Press Officer", 555, 87, 749, 3)
        items.append(other)
        source_paragraphs.append(mark("other-owner", other))
    elif prelude == "section-parent":
        items[-1] = replace(action, source_heading_parent_key=owner.source_item_key)
    elif prelude == "duplicate-peer":
        other = item("second-peer", "Additional media information", 270, 156, 503)
        items.append(other)
        source_cells.append(mark("same-row", other))

    actual = docling_pdf_parser._restore_tagged_release_preamble(
        tuple(items), {1: source_cells}, {1: source_paragraphs}, frozenset()
    )
    expected = list(items)
    if prelude != "duplicate-peer":
        expected[2] = replace(label, node_type="heading", heading_level=banner.heading_level)
    if prelude == "unique":
        expected[0] = replace(owner, node_type="paragraph", heading_level=None)
    assert actual == tuple(expected)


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


def test_native_furniture_requires_exact_occurrence_and_independent_body() -> None:
    region = _LayoutRegion(1, 612, 792, 54, 60, 300, 76, 0)
    pages = tuple(_PageGeometry(page, 612, 792, 0) for page in range(1, 10))
    # Repeated real body text alone supplies no native furniture authority.
    first = _LayoutItem("The council met again.", "paragraph", (region,))
    second = replace(first, regions=(replace(region, page_number=2),))
    native = _LayoutItem(
        "Shared notice.",
        "furniture",
        (replace(region, page_number=3),),
        source_page_header=True,
    )
    native_repeat = replace(native, regions=(replace(region, page_number=4),))
    # Identical native furniture text at another position is unrelated body.
    different_position = _LayoutItem(
        native.text, "paragraph", (replace(region, page_number=5, top=300, bottom=316),)
    )
    # Even an exact native match cannot remove a page's only body occurrence.
    sole_body = _LayoutItem(native.text, "paragraph", (replace(region, page_number=6),))
    # Exact other-page native geometry and independent body can corroborate
    # the embedded Docling item with the missing furniture label.
    candidate = replace(sole_body, regions=(replace(region, page_number=7),))
    body = _LayoutItem(
        "The agenda follows.", "paragraph", (replace(region, page_number=7, top=160, bottom=180),)
    )
    # The same geometry in OCR text is not a missing embedded layout label.
    ocr_body = replace(
        candidate, regions=(replace(region, page_number=8),), extraction_path=PdfExtractionPath.OCR
    )
    other_ocr = replace(body, regions=(replace(body.regions[0], page_number=8),))
    # Differently placed same-text body remains body even with other content.
    shifted = replace(different_position, regions=(replace(region, page_number=9, right=301),))
    other_shifted = replace(body, regions=(replace(body.regions[0], page_number=9),))
    output = _finalize_layout_items(
        (
            first,
            second,
            native,
            native_repeat,
            different_position,
            sole_body,
            candidate,
            body,
            ocr_body,
            other_ocr,
            shifted,
            other_shifted,
        ),
        pages,
    )
    assert [(item.text, item.node_type, item.regions[0].page_number) for item in output] == [
        (first.text, "paragraph", 1),
        (first.text, "paragraph", 2),
        (native.text, "furniture", 3),
        (native.text, "furniture", 4),
        (native.text, "paragraph", 5),
        (native.text, "paragraph", 6),
        (native.text, "furniture", 7),
        (body.text, "paragraph", 7),
        (native.text, "paragraph", 8),
        (body.text, "paragraph", 8),
        (native.text, "paragraph", 9),
        (body.text, "paragraph", 9),
    ]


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


_LIST_SURFACES = (
    "a. Nested item Alpha One",
    "1. Primary item Alpha",
    "i. Deep item Alpha One A",
    "b. Nested item Alpha Two",
    "2. Primary item Beta",
)
_COLUMN_GROUPS = (
    (
        "LEFT ONE begins the left narrative.",
        "RIGHT ONE begins the right narrative.",
        "RIGHT TWO follows right one.",
        "LEFT TWO follows left one.",
    ),
    ("RIGHT THREE follows right two.", "LEFT THREE follows left two."),
    (
        "TWO C1 begins column two.",
        "ONE C1 begins column one.",
        "THREE C1 begins column three.",
    ),
    (
        "THREE C2 follows three C1.",
        "TWO C2 follows two C1.",
        "ONE C2 follows one C1.",
    ),
)


def _force_layout_grouping(monkeypatch: pytest.MonkeyPatch, variant: str) -> None:
    """Reassemble exactly the same source lines regardless of native grouping."""
    groups = {
        "merged-columns": _COLUMN_GROUPS,
        "merged-list": (_LIST_SURFACES,),
        "mixed-list": (_LIST_SURFACES[:2], _LIST_SURFACES[2:4], _LIST_SURFACES[4:]),
    }[variant]
    surfaces = {text for group in groups for text in group}
    native = docling_pdf_parser._partition_source_columns
    render = docling_pdf_parser._rendered_layout_item_text

    def interleave(
        items: tuple[_LayoutItem, ...],
        source_lines: dict[int, tuple[_LayoutItem, ...]],
        protected: frozenset[str],
    ) -> tuple[_LayoutItem, ...]:
        source = {
            line.text: line
            for lines in source_lines.values()
            for line in lines
            if line.text in surfaces
        }
        assert source.keys() == surfaces
        selected = source_covering_items(
            items,
            {
                text: (docling_pdf_parser._source_line_pattern(text), line.regions[0])
                for text, line in source.items()
            },
        )

        merged: list[_LayoutItem] = []
        for index, group in enumerate(groups):
            representative = next(item for item in selected if group[0] in render(item))
            merged.append(
                merge_source_lines(
                    representative,
                    tuple(source[line] for line in group),
                    native_marker=variant == "mixed-list" and index == 0,
                )
            )
        return native(
            (*tuple(item for item in items if item not in selected), *merged),
            source_lines,
            protected,
        )

    monkeypatch.setenv("KOTEKOMI_DOCLING_WORKER", "1")
    monkeypatch.setattr(docling_pdf_parser, "_partition_source_columns", interleave)


@pytest.mark.parametrize("variant", ["native", "merged-columns", "merged-list", "mixed-list"])
def test_public_pdf_layout_is_rotation_safe_ordered_hierarchical_and_restart_stable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    variant: str,
) -> None:
    if variant != "native":
        if run_pdf_test_in_subprocess(
            __file__,
            test_public_pdf_layout_is_rotation_safe_ordered_hierarchical_and_restart_stable,
            parameter=variant,
        ):
            return
        _force_layout_grouping(monkeypatch, variant)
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
    assert first.preflight_report_id == second.preflight_report_id
    with sqlite_ledger_transaction(ledger_path) as repository:
        assert_retained_pdf_accounting(first_accounting, second_accounting, repository)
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


@pytest.mark.parametrize("case", ["distinct", "wrapped", "inline", "duplicate", "uncovered"])
def test_source_column_partition_requires_complete_unambiguous_spaced_lines(case: str) -> None:
    left = _LayoutRegion(1, 612, 792, 54, 130, 190, 140, 0)
    right = replace(left, left=330, right=475)
    lower_delta = 12 if case == "wrapped" else 35
    text = (
        "Rainfall, adjusted—2025.",
        "Warehouse (open): 8.",
        "Storage remains dry." if case != "duplicate" else "Rainfall, adjusted—2025.",
        "Supplies: 18.",
    )
    boxes = (
        left,
        right,
        replace(left, top=left.top + lower_delta, bottom=left.bottom + lower_delta),
        replace(right, top=right.top + lower_delta, bottom=right.bottom + lower_delta),
    )
    source_lines = tuple(
        _LayoutItem(value, "paragraph", (box,)) for value, box in zip(text, boxes, strict=True)
    )
    if case == "inline":
        source_lines = source_lines[:2]
    merged = _LayoutItem(
        " ".join(line.text for line in source_lines) + (" Unbound." if case == "uncovered" else ""),
        "paragraph",
        (replace(left, right=right.right, bottom=source_lines[-1].regions[0].bottom),),
    )
    parts = docling_pdf_parser._partition_source_columns((merged,), {1: source_lines}, frozenset())
    assert parts == (source_lines if case == "distinct" else (merged,))


def _synthetic_nested_list_lines() -> tuple[_LayoutItem, ...]:
    return tuple(
        _LayoutItem(text, "paragraph", (_LayoutRegion(1, 612, 792, x, y, x + 100, y + 9, 0),))
        for text, x, y in (
            ("1. Overview", 54, 100),
            ("a. Permission", 78, 135),
            ("i. Archive record", 102, 170),
            ("b. Tests, evidence.", 78, 205),
            ("2. Approval", 54, 240),
        )
    )


def test_source_list_recovers_all_partitions_without_changing_rendered_markers() -> None:
    lines = _synthetic_nested_list_lines()
    render = docling_pdf_parser._rendered_layout_item_text
    expected = [(line.text, line.regions, "list_item") for line in lines]
    for stream, native_marker, separate_regions in product(
        (lines, (lines[1], lines[0], *lines[2:])), (False, True), (False, True)
    ):
        for mask in product((False, True), repeat=len(lines) - 1):
            cuts = (0, *(i for i, split in enumerate(mask, start=1) if split), len(lines))
            merged = tuple(
                merge_source_lines(
                    stream[start],
                    stream[start:end],
                    native_marker=native_marker,
                    separate_regions=separate_regions,
                )
                for start, end in zip(cuts, cuts[1:], strict=False)
            )
            restored = docling_pdf_parser._restore_source_list_items(
                merged, {1: stream}, frozenset()
            )
            ordered = _finalize_layout_items(restored, (_PageGeometry(1, 612, 792, 0),))
            assert [(render(item), item.regions, item.node_type) for item in ordered] == expected


@pytest.mark.parametrize("case", ["numbers", "wrapped", "inline", "duplicate", "unproven"])
def test_source_list_keeps_ambiguous_or_non_list_input_unchanged(case: str) -> None:
    lines = _synthetic_nested_list_lines()
    if case == "numbers":
        lines = (lines[0], lines[-1])
    elif case == "wrapped":
        wrapped = replace(
            lines[1],
            text="continues without a second marker",
            regions=(replace(lines[1].regions[0], top=146, bottom=155),),
        )
        lines = (lines[0], lines[1], wrapped, *lines[2:])
    elif case == "inline":
        lines = (replace(lines[0], text="Release 1.2 includes a. and b. as inline references."),)
    elif case == "duplicate":
        duplicate = replace(lines[2], regions=(replace(lines[2].regions[0], top=180, bottom=189),))
        lines = (*lines[:3], duplicate, *lines[3:])
    else:
        lines = (*lines[:-1], replace(lines[-1], text="4. Approval"))
    merged = merge_source_lines(lines[0], lines, native_marker=case == "wrapped")
    assert docling_pdf_parser._restore_source_list_items((merged,), {1: lines}, frozenset()) == (
        merged,
    )
