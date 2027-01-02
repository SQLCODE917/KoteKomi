# pyright: reportPrivateUsage=false

from __future__ import annotations

import hashlib
import sys
from datetime import UTC, datetime
from math import isclose
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from kotekomi_adapters.docling_pdf_parser import DoclingPdfParser, DoclingPdfParserConfig
from kotekomi_application import PdfParseInput, PdfProcessingError
from kotekomi_application.pdf_ingest import MISSING_FONT_MAP, STANDARD_LATIN_WITHOUT_MAP
from kotekomi_domain import Document, TextViewKind

from .pdf_layout_faults import merge_source_lines, source_covering_items
from .pdf_subprocess import run_pdf_test_in_subprocess

if TYPE_CHECKING:
    from collections.abc import Iterator

    from docling.backend.docling_parse_backend import ThreadedDoclingParsePageBackend
    from docling_core.types.doc.document import DoclingDocument
    from kotekomi_adapters.docling_pdf_tagged_scope import TaggedBlockEvidence


NOW = datetime(2026, 7, 11, tzinfo=UTC)
FIXTURE_PDF = (
    Path(__file__).parent / "fixtures/pdf/2025-community-health-improvement-plan-press-release.pdf"
)


def test_adapter_package_does_not_eagerly_import_docling() -> None:
    import kotekomi_adapters

    assert kotekomi_adapters.LocalArchiveStore is not None
    assert kotekomi_adapters.DoclingPdfParser is DoclingPdfParser
    assert "docling.document_converter" not in sys.modules


def test_worker_does_not_reuse_a_child_whose_retirement_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kotekomi_adapters.docling_pdf_parser import _DoclingWorkerClient

    client = _DoclingWorkerClient()
    first = None
    try:
        # Malformed protocol envelope keeps a real idle worker without loading
        # the parser or doing any model work.
        assert b"KeyError" in client.request(b"{}", 10)
        first = client._process
        assert first is not None and first.poll() is None
        with monkeypatch.context() as patch:

            def fail_terminate() -> None:
                raise OSError("controlled termination failure")

            patch.setattr(first, "terminate", fail_terminate)
            with pytest.raises(OSError, match="controlled termination failure"):
                client.close()
            assert first.poll() is None
        assert b"KeyError" in client.request(b"{}", 10)
        next_worker = client._process
        assert first.poll() is not None
        assert next_worker is not None and next_worker.pid != first.pid
        client.close()
        client.close()
        assert next_worker.poll() is not None
    finally:
        client.close()
        if first is not None and first.poll() is None:
            first.terminate()
            first.wait(timeout=5)


def test_source_preflight_establishes_the_page_denominator_before_docling() -> None:
    from kotekomi_adapters import docling_pdf_parser

    mixed_pdf = FIXTURE_PDF.parent / "mixed/mixed_born_digital_scan_v1.pdf"
    preflight = docling_pdf_parser.preflight_pdf_source(mixed_pdf.read_bytes(), "fixture")

    assert preflight.page_count == 3
    assert tuple(page.page_index for page in preflight.pages) == (1, 2, 3)
    assert tuple(page.image_coverage for page in preflight.pages) == (
        0.0,
        1.0,
        0.0011883541295306002,
    )
    assert preflight.preflight_tool == "poppler_pdf_preflight"
    assert preflight.preflight_tool_version


def test_docling_parser_blocks_an_uninventoried_source_before_qpdf_repair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kotekomi_adapters import docling_pdf_parser

    raw_pdf = (FIXTURE_PDF.parent / "corrupt/generated/corrupt_truncated_v1.pdf").read_bytes()
    document = Document(
        id="doc_truncated_fixture",
        source_id="src_truncated_fixture",
        content_sha256=hashlib.sha256(raw_pdf).hexdigest(),
    )

    def repair_must_not_run(*args: object, **kwargs: object) -> object:
        del args, kwargs
        raise AssertionError("qpdf repair must not run before source inventory succeeds")

    monkeypatch.setattr(docling_pdf_parser, "_prepare_pdf_source", repair_must_not_run)
    monkeypatch.setenv("KOTEKOMI_DOCLING_WORKER", "1")

    result = DoclingPdfParser(DoclingPdfParserConfig()).parse(
        PdfParseInput(document, raw_pdf, "pdf_policy_v1", "ptf_fixture", NOW)
    )

    assert result.representation_bundle is None
    assert result.transformation_payloads == ()
    assert result.blocking_reasons == (
        "PDF source preflight could not establish an authoritative page inventory.",
    )


def test_docling_parser_qpdf_configuration_overrides_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kotekomi_adapters import docling_pdf_parser

    monkeypatch.setenv("KOTEKOMI_QPDF_EXECUTABLE", "/toolchain/environment-qpdf")

    assert docling_pdf_parser._configured_qpdf_executable("/toolchain/pinned-qpdf") == (
        "/toolchain/pinned-qpdf"
    )
    assert docling_pdf_parser._configured_qpdf_executable(None) == "/toolchain/environment-qpdf"


def test_docling_geometry_accepts_float_precision_drift_and_rejects_material_change() -> None:
    from kotekomi_adapters import docling_pdf_parser

    source = (docling_pdf_parser._PageGeometry(1, 595.92, 841.92, 0),)
    precision_drift = (
        docling_pdf_parser._PageGeometry(1, 595.9199829101562, 841.9199829101562, 0),
    )
    material_change = (docling_pdf_parser._PageGeometry(1, 595.91, 841.92, 0),)

    docling_pdf_parser._validate_docling_page_geometry(precision_drift, source)
    # pdfinfo -box displays the A4 MediaBox to two decimal places.
    a4 = (docling_pdf_parser._PageGeometry(1, 595.28, 841.89, 0),)
    docling_pdf_parser._validate_docling_page_geometry(
        (docling_pdf_parser._PageGeometry(1, 595.2756, 841.8898, 0),), a4
    )
    with pytest.raises(ValueError, match="canonical source geometry"):
        docling_pdf_parser._validate_docling_page_geometry(
            (docling_pdf_parser._PageGeometry(1, 595.2749, 841.89, 0),), a4
        )
    with pytest.raises(ValueError, match="canonical source geometry"):
        docling_pdf_parser._validate_docling_page_geometry(material_change, source)


def test_docling_parser_raises_when_docling_load_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kotekomi_adapters import docling_pdf_parser

    def fail_to_load() -> tuple[object, object, object, object, object]:
        raise RuntimeError("simulated Docling startup failure")

    raw_pdf = FIXTURE_PDF.read_bytes()
    document = Document(
        id="doc_pdf_fixture",
        source_id="src_pdf_fixture",
        content_sha256=hashlib.sha256(raw_pdf).hexdigest(),
    )
    monkeypatch.setattr(docling_pdf_parser, "_load_docling_components", fail_to_load)
    monkeypatch.setenv("KOTEKOMI_DOCLING_WORKER", "1")

    with pytest.raises(PdfProcessingError, match="PDF parser failed") as failure:
        DoclingPdfParser(DoclingPdfParserConfig()).parse(
            PdfParseInput(document, raw_pdf, "pdf_policy_v1", "ptf_fixture", NOW)
        )
    assert failure.value.code == "pdf_parser_failure"
    assert failure.value.retryable is True


@pytest.mark.parametrize(
    ("exception_name", "expected_reason"),
    (
        (
            "SecurityError",
            "PDF source is inaccessible under the configured security policy.",
        ),
        (
            "OperationNotAllowed",
            "PDF source access is not permitted by the configured policy.",
        ),
        (
            "DocumentLoadError",
            "PDF source cannot be loaded by the configured parser.",
        ),
    ),
)
def test_docling_parser_returns_a_typed_blocked_result_for_source_conditions(
    monkeypatch: pytest.MonkeyPatch,
    exception_name: str,
    expected_reason: str,
) -> None:
    from docling import exceptions
    from kotekomi_adapters import docling_pdf_parser

    def raise_source_condition() -> tuple[object, object, object, object, object]:
        raise getattr(exceptions, exception_name)("fixture source condition")

    raw_pdf = FIXTURE_PDF.read_bytes()
    document = Document(
        id="doc_pdf_fixture",
        source_id="src_pdf_fixture",
        content_sha256=hashlib.sha256(raw_pdf).hexdigest(),
    )
    monkeypatch.setattr(docling_pdf_parser, "_load_docling_components", raise_source_condition)
    monkeypatch.setenv("KOTEKOMI_DOCLING_WORKER", "1")

    result = DoclingPdfParser(DoclingPdfParserConfig()).parse(
        PdfParseInput(document, raw_pdf, "pdf_policy_v1", "ptf_fixture", NOW)
    )

    assert result.representation_bundle is None
    assert result.blocking_reasons == (expected_reason,)
    assert result.preflight.warnings == ("source_access_blocked", expected_reason)


@pytest.mark.parametrize(
    ("second_font", "expected"),
    [
        ("Times-Italic Type 1 WinAnsi no no no 3 0", STANDARD_LATIN_WITHOUT_MAP),
        ("Courier-Bold Type 1 WinAnsi no no no 3 0", STANDARD_LATIN_WITHOUT_MAP),
        ("Symbol Type 1 WinAnsi no no no 3 0", MISSING_FONT_MAP),
        ("Helvetica Type 1 Custom no no no 3 0", MISSING_FONT_MAP),
        ("Helvetica Type 1 WinAnsi yes no no 3 0", MISSING_FONT_MAP),
        ("Helvetica TrueType WinAnsi yes yes no 3 0", MISSING_FONT_MAP),
        ("[none] Type 3 Custom yes no no 3 0", MISSING_FONT_MAP),
        ("Unrecognized font row", MISSING_FONT_MAP),
    ],
)
def test_short_page_requires_the_whole_font_inventory(second_font: str, expected: str) -> None:
    from kotekomi_adapters import docling_pdf_parser

    first: list[str] = ["Helvetica", "Type", "1", "WinAnsi", "no", "no", "no", "2", "0"]
    assert docling_pdf_parser._font_mapping_warnings((first, second_font.split())) == (expected,)


@pytest.mark.parametrize(
    "wording",
    ["The board made little progress.", "The board met in 2021\u20132022."],
    ids=("ascii", "en-dash"),
)
def test_short_winansi_page_keeps_embedded_wording_without_ocr(wording: str) -> None:
    from kotekomi_domain import PdfExtractionPath, TextViewKind

    from .fixtures.pdf.generate_project_fixtures import _serialize_pdf, _stream

    raw = _serialize_pdf(
        (
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595.2756 841.8898] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            _stream(f"BT /F1 14 Tf 72 720 Td ({wording}) Tj ET\n".encode("cp1252")),
        )
    )
    result = DoclingPdfParser(DoclingPdfParserConfig()).parse(
        PdfParseInput(
            document=Document(
                id="doc_short_pdf",
                source_id="src_short_pdf",
                content_sha256=hashlib.sha256(raw).hexdigest(),
            ),
            raw_bytes=raw,
            policy_id="pdf_document_v1",
            processing_task_fingerprint_id="ptf_short_pdf",
            parsed_at=NOW,
        )
    )
    assert result.preflight.pages[0].warnings == (STANDARD_LATIN_WITHOUT_MAP,)
    assert result.transformation_payloads == ()
    bundle = result.representation_bundle
    assert bundle is not None
    (logical,) = (v for v in bundle.text_views if v.kind is TextViewKind.LOGICAL)
    assert logical.text == wording
    assert bundle.source_regions
    content = [node for node in bundle.nodes if node.parent_node_id is not None]
    assert content and all(node.extraction_path is PdfExtractionPath.EMBEDDED for node in content)


RELEASE_SURFACES = (
    "For Immediate Release",
    "Contact: Jamie Gade",
    "March 18, 2025",
    "Social Determinants of Health Coordinator",
    "Phone: 319-688-5865",
)
RELEASE_BYLINE = "Danielle Pettit-Majewski, Director"


def _install_native_release_group_fault(
    monkeypatch: pytest.MonkeyPatch, *, ambiguous: bool, partial_input: bool
) -> list[str]:
    """Group the exact authored cells at native output, independently of their visual labels."""
    from dataclasses import replace

    from kotekomi_adapters import docling_pdf_parser
    from kotekomi_adapters.docling_pdf_tagged_scope import TaggedScopePdfBackend

    surfaces = RELEASE_SURFACES
    byline = RELEASE_BYLINE
    native = docling_pdf_parser._layout_items_from_document
    iterator = TaggedScopePdfBackend.iter_pages
    partition = docling_pdf_parser._partition_tagged_cells
    tagged_pages: dict[int, tuple[TaggedBlockEvidence, ...]] = {}
    tagged_paragraphs: dict[int, tuple[TaggedBlockEvidence, ...]] = {}
    injected_text: list[str] = []

    def capture_marks(
        self: TaggedScopePdfBackend,
    ) -> Iterator[ThreadedDoclingParsePageBackend]:
        for page in iterator(self):
            tagged_pages.update(self.tagged_cell_pages)
            tagged_paragraphs.update(self.tagged_paragraph_pages)
            yield page

    def merged_native_cells(
        document: DoclingDocument,
        geometry: tuple[docling_pdf_parser._PageGeometry, ...],
    ) -> tuple[docling_pdf_parser._LayoutItem, ...]:
        items = native(document, geometry)
        patterns = docling_pdf_parser._tagged_block_patterns(items, tagged_pages)[1]
        source = {
            text: (pattern, region)
            for text in surfaces
            for _, pattern, region in patterns
            if pattern.fullmatch(text)
        }
        assert source.keys() == set(surfaces)
        lines = tuple(
            docling_pdf_parser._LayoutItem(text, "paragraph", (source[text][1],))
            for text in surfaces
        )
        selected = source_covering_items(items, source)
        # Hosted native layout grouped four cells and left the phone isolated.
        # Inject before role recovery rather than after it.
        grouped = lines[:-1] if partial_input else lines
        merged = merge_source_lines(selected[0], grouped + (lines[:1] if ambiguous else ()))
        injected_text.append(merged.text)
        others = tuple(item for item in items if item not in selected)
        (owner,) = tuple(item for item in others if item.text == byline)
        others = tuple(
            replace(item, node_type="heading", heading_level=1) if item is owner else item
            for item in others
        )
        return (*others, merged, *(lines[-1:] if partial_input else ()))

    def trace_partition(
        items: tuple[docling_pdf_parser._LayoutItem, ...],
        cells: docling_pdf_parser._TaggedBlockPatterns,
        protected: frozenset[str],
    ) -> tuple[docling_pdf_parser._LayoutItem, ...]:
        paragraphs = docling_pdf_parser._tagged_block_patterns(items, tagged_paragraphs)
        result = partition(items, cells, protected)
        targets = (byline, "PRESS RELEASE", *surfaces)
        for stage, observed in (
            ("before tagged partition", items),
            ("after tagged partition", result),
        ):
            receipt = tuple(
                (
                    text,
                    tuple(
                        (
                            item.node_type,
                            item.source_item_key,
                            item.source_heading_parent_key,
                            tuple((r.left, r.top, r.right, r.bottom) for r in item.regions),
                            docling_pdf_parser._whole_tagged_block_ids(item, cells),
                            docling_pdf_parser._whole_tagged_block_ids(item, paragraphs),
                        )
                        for item in observed
                        if item.text == text
                    ),
                )
                for text in targets
            )
            print(stage, receipt)
        assert not any(item.text == surfaces[0] for item in items)
        if not ambiguous:
            label, peer = (
                next(item for item in result if item.text == surface) for surface in surfaces[:2]
            )
            row = docling_pdf_parser._whole_tagged_block_ids(label, cells)
            assert len(row) == 1
            assert docling_pdf_parser._whole_tagged_block_ids(peer, cells) == row
        return result

    monkeypatch.setenv("KOTEKOMI_DOCLING_WORKER", "1")
    monkeypatch.setattr(TaggedScopePdfBackend, "iter_pages", capture_marks)
    monkeypatch.setattr(docling_pdf_parser, "_partition_tagged_cells", trace_partition)
    monkeypatch.setattr(docling_pdf_parser, "_layout_items_from_document", merged_native_cells)
    return injected_text


@pytest.mark.parametrize("partial_input", [False, True], ids=["native-input", "partial-input"])
@pytest.mark.parametrize("ambiguous", [False, True], ids=["complete", "ambiguous"])
def test_tagged_press_release_keeps_exact_regions_after_layout_merge(
    monkeypatch: pytest.MonkeyPatch,
    ambiguous: bool,
    partial_input: bool,
) -> None:
    if run_pdf_test_in_subprocess(
        __file__,
        test_tagged_press_release_keeps_exact_regions_after_layout_merge,
        parameter="-".join(
            (
                "ambiguous" if ambiguous else "complete",
                "partial-input" if partial_input else "native-input",
            )
        ),
    ):
        return

    surfaces = RELEASE_SURFACES
    byline = RELEASE_BYLINE
    injected_text = _install_native_release_group_fault(
        monkeypatch, ambiguous=ambiguous, partial_input=partial_input
    )
    raw = FIXTURE_PDF.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "510e8700c0afde7206599f9d0ebd8374b1034204f02e36066aec57d8054b43b7"
    )
    document = Document(
        id="doc_release_cells",
        source_id="src_release_cells",
        content_sha256=hashlib.sha256(raw).hexdigest(),
    )
    result = DoclingPdfParser(DoclingPdfParserConfig()).parse(
        PdfParseInput(document, raw, "pdf_policy_v1", "ptf_release_cells", NOW)
    )
    bundle = result.representation_bundle
    assert bundle is not None
    logical = next(view for view in bundle.text_views if view.kind is TextViewKind.LOGICAL)
    nodes = {
        logical.text[node.start_char : node.end_char]: node
        for node in bundle.nodes
        if node.text_view_id == logical.id and node.node_type != "document"
    }
    (combined_text,) = injected_text
    if ambiguous:
        assert combined_text in nodes
        assert set(surfaces).intersection(nodes) == ({surfaces[-1]} if partial_input else set())
        assert nodes[byline].node_type == "heading"
        return
    assert combined_text not in nodes
    assert all(surface in nodes for surface in surfaces)
    assert all(logical.text.splitlines().count(surface) == 1 for surface in surfaces)
    assert nodes[byline].node_type == "paragraph"
    assert nodes[surfaces[0]].node_type == "heading"
    assert all(nodes[surface].node_type == "paragraph" for surface in surfaces[1:])
    assert nodes[surfaces[2]].order_index == nodes[surfaces[0]].order_index + 1
    assert nodes[surfaces[1]].order_index > nodes[surfaces[2]].order_index
    regions = {region.id: region for region in bundle.source_regions}
    left, contact, date = (regions[nodes[surface].source_region_ids[0]] for surface in surfaces[:3])
    assert left.page_number == contact.page_number == date.page_number == 1
    assert left.right < contact.left and date.right < contact.left
    assert left.top < date.top
    assert abs(left.top - contact.top) < 0.005


@pytest.mark.parametrize("partial_native", [False, True], ids=["native", "grouped"])
@pytest.mark.parametrize("tag_authority", [True, False], ids=["tagged", "unbound"])
def test_release_layout_roles_require_exact_preamble_source(
    monkeypatch: pytest.MonkeyPatch, tag_authority: bool, partial_native: bool
) -> None:
    if run_pdf_test_in_subprocess(
        __file__,
        test_release_layout_roles_require_exact_preamble_source,
        parameter="-".join(
            ("tagged" if tag_authority else "unbound", "grouped" if partial_native else "native")
        ),
    ):
        return

    from dataclasses import replace

    from kotekomi_adapters import docling_pdf_parser

    byline = RELEASE_BYLINE
    label = RELEASE_SURFACES[0]
    banner = "PRESS RELEASE"
    date = RELEASE_SURFACES[2]
    if partial_native:
        _install_native_release_group_fault(monkeypatch, ambiguous=False, partial_input=True)
    restore = docling_pdf_parser._restore_tagged_release_preamble
    injected: dict[str, docling_pdf_parser._LayoutRegion] = {}

    def flip_roles(
        items: tuple[docling_pdf_parser._LayoutItem, ...],
        cells: docling_pdf_parser._TaggedBlockPatterns,
        paragraphs: docling_pdf_parser._TaggedBlockPatterns,
        protected: frozenset[str],
    ) -> tuple[docling_pdf_parser._LayoutItem, ...]:
        # Role binding consumes whole authored surfaces, not native visual groups.
        # Retain all partition inputs; suppress authority only for the rule under test.
        for item in items:
            if item.text in {byline, label}:
                (region,) = item.regions
                assert item.text not in injected
                injected[item.text] = region
        assert injected.keys() == {byline, label}
        label_item, peer = (
            next(item for item in items if item.text == text) for text in RELEASE_SURFACES[:2]
        )
        row = docling_pdf_parser._whole_tagged_block_ids(label_item, cells)
        assert len(row) == 1
        assert docling_pdf_parser._whole_tagged_block_ids(peer, cells) == row
        (owner,) = tuple(item for item in items if item.text == byline)
        assert len(docling_pdf_parser._whole_tagged_block_ids(owner, paragraphs)) == 1
        flipped = tuple(
            replace(item, node_type="heading", heading_level=1)
            if item.text == byline
            else replace(item, node_type="paragraph", heading_level=None)
            if item.text == label
            else item
            for item in items
        )
        return restore(flipped, cells if tag_authority else {}, paragraphs, protected)

    monkeypatch.setenv("KOTEKOMI_DOCLING_WORKER", "1")
    monkeypatch.setattr(docling_pdf_parser, "_restore_tagged_release_preamble", flip_roles)
    raw = FIXTURE_PDF.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    assert digest == "510e8700c0afde7206599f9d0ebd8374b1034204f02e36066aec57d8054b43b7"
    document = Document(
        id="doc_release_roles", source_id="src_release_roles", content_sha256=digest
    )
    result = DoclingPdfParser(DoclingPdfParserConfig()).parse(
        PdfParseInput(document, raw, "pdf_policy_v1", "ptf_release_roles", NOW)
    )
    bundle = result.representation_bundle
    assert bundle is not None
    logical = next(view for view in bundle.text_views if view.kind is TextViewKind.LOGICAL)
    nodes = {
        logical.text[node.start_char : node.end_char]: node
        for node in bundle.nodes
        if node.text_view_id == logical.id and node.node_type != "document"
    }
    assert nodes[byline].node_type == ("paragraph" if tag_authority else "heading")
    assert nodes[label].node_type == ("heading" if tag_authority else "paragraph")
    assert nodes[banner].node_type == "heading"
    assert nodes[date].node_type == "paragraph"
    assert (
        sum(
            text.startswith("Johnson County Public Health's HealthyJoCo Releases")
            and node.node_type == "heading"
            for text, node in nodes.items()
        )
        == 1
    )
    assert (
        sum(
            text.startswith("IOWA CITY, Iowa") and node.node_type == "paragraph"
            for text, node in nodes.items()
        )
        == 1
    )
    regions = {region.id: region for region in bundle.source_regions}
    for text, before in injected.items():
        assert logical.text.splitlines().count(text) == 1
        (region_id,) = nodes[text].source_region_ids
        after = regions[region_id]
        assert (after.page_number, after.left, after.top, after.right, after.bottom) == (
            before.page_number,
            before.left,
            before.top,
            before.right,
            before.bottom,
        )


@pytest.mark.parametrize("native_layout", ["unmodified", "merged", "ambiguous"])
def test_tagged_release_trailing_paragraphs_keep_source_regions(
    monkeypatch: pytest.MonkeyPatch, native_layout: str
) -> None:
    if run_pdf_test_in_subprocess(
        __file__,
        test_tagged_release_trailing_paragraphs_keep_source_regions,
        parameter=native_layout,
    ):
        return

    from kotekomi_adapters import docling_pdf_parser as parser

    separator = "###"
    wrapped = (
        "Learn more about Johnson County Public Health",
        "Follow us on Facebook and Instagram",
    )
    surfaces = (separator, *wrapped)
    arrange_columns = parser._partition_source_columns
    injected: list[str] = []

    def merge_trailing_content(
        items: tuple[parser._LayoutItem, ...],
        decoded: dict[int, tuple[parser._LayoutItem, ...]],
        protected: frozenset[str],
    ) -> tuple[parser._LayoutItem, ...]:
        lines = {line.text: line for line in decoded[1] if line.text in surfaces}
        assert lines.keys() == set(surfaces)
        selected = source_covering_items(
            items,
            {
                text: (parser._source_line_pattern(text), lines[text].regions[0])
                for text in surfaces
            },
        )
        hosted_lines = tuple(lines[text] for text in surfaces)
        if native_layout == "ambiguous":
            hosted_lines += (lines[separator],)
        merged = merge_source_lines(selected[0], hosted_lines)
        injected.append(merged.text)
        return arrange_columns(
            (*tuple(item for item in items if item not in selected), merged), decoded, protected
        )

    monkeypatch.setenv("KOTEKOMI_DOCLING_WORKER", "1")
    if native_layout != "unmodified":
        monkeypatch.setattr(parser, "_partition_source_columns", merge_trailing_content)
    raw = FIXTURE_PDF.read_bytes()
    parsed = DoclingPdfParser(DoclingPdfParserConfig()).parse(
        PdfParseInput(
            Document(
                id="doc_release_trailing",
                source_id="src_release_trailing",
                content_sha256=hashlib.sha256(raw).hexdigest(),
            ),
            raw,
            "pdf_policy_v1",
            "ptf_release_trailing",
            NOW,
        )
    )
    bundle = parsed.representation_bundle
    assert bundle is not None
    logical = next(view for view in bundle.text_views if view.kind is TextViewKind.LOGICAL)
    paragraphs = {
        logical.text[node.start_char : node.end_char]: node
        for node in bundle.nodes
        if node.text_view_id == logical.id and node.node_type == "paragraph"
    }
    assert len(injected) == int(native_layout != "unmodified")
    wrapped_text = " ".join(wrapped)
    if native_layout == "ambiguous":
        assert injected[0] in paragraphs
        assert separator not in paragraphs and wrapped_text not in paragraphs
        return

    assert f"{separator} {wrapped_text}" not in paragraphs
    marker_node, body_node = paragraphs[separator], paragraphs[wrapped_text]
    assert marker_node.order_index + 1 == body_node.order_index
    assert logical.text[marker_node.start_char : body_node.end_char] == (
        f"{separator}\n{wrapped_text}"
    )
    assert any(
        edge.edge_type == "reading_order"
        and edge.from_node_id == marker_node.id
        and edge.to_node_id == body_node.id
        for edge in bundle.edges
    )
    regions = {region.id: region for region in bundle.source_regions}
    (marker_id,) = paragraphs[separator].source_region_ids
    (wrapped_id,) = paragraphs[wrapped_text].source_region_ids
    marker, body = regions[marker_id], regions[wrapped_id]
    assert marker.page_number == body.page_number == 1
    assert isclose(marker.top, 665.164, abs_tol=0.000001)
    assert isclose(marker.bottom, 675.9271381215469, abs_tol=0.000001)
    assert isclose(body.top, 678.964, abs_tol=0.000001)
    assert isclose(body.bottom, 704.723138121547, abs_tol=0.000001)
    assert marker.bottom < body.top
    assert logical.text.count(separator) == logical.text.count(wrapped_text) == 1
    assert not set(wrapped).intersection(paragraphs)
