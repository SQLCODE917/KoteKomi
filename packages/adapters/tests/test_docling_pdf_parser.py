# pyright: reportPrivateUsage=false

from __future__ import annotations

import hashlib
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from kotekomi_adapters.docling_pdf_parser import DoclingPdfParser, DoclingPdfParserConfig
from kotekomi_application import PdfParseInput, PdfProcessingError
from kotekomi_application.pdf_ingest import MISSING_FONT_MAP, STANDARD_LATIN_WITHOUT_MAP
from kotekomi_domain import Document, TextViewKind

from .pdf_subprocess import run_pdf_test_in_subprocess

if TYPE_CHECKING:
    from docling_core.types.doc.document import DoclingDocument

NOW = datetime(2026, 7, 11, tzinfo=UTC)
FIXTURE_PDF = (
    Path(__file__).parent / "fixtures/pdf/2025-community-health-improvement-plan-press-release.pdf"
)


def test_adapter_package_does_not_eagerly_import_docling() -> None:
    import kotekomi_adapters

    assert kotekomi_adapters.LocalArchiveStore is not None
    assert kotekomi_adapters.DoclingPdfParser is DoclingPdfParser
    assert "docling.document_converter" not in sys.modules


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


@pytest.mark.parametrize("ambiguous", [False, True], ids=["complete", "ambiguous"])
def test_tagged_press_release_keeps_exact_regions_after_layout_merge(
    monkeypatch: pytest.MonkeyPatch,
    ambiguous: bool,
) -> None:
    if run_pdf_test_in_subprocess(
        __file__,
        test_tagged_press_release_keeps_exact_regions_after_layout_merge,
        parameter="ambiguous" if ambiguous else "complete",
    ):
        return

    from kotekomi_adapters import docling_pdf_parser

    surfaces = (
        "For Immediate Release",
        "Contact: Jamie Gade",
        "March 18, 2025",
        "Social Determinants of Health Coordinator",
        "Phone: 319-688-5865",
    )
    native_items = docling_pdf_parser._layout_items_from_document
    interleaved = " ".join(surfaces)
    injected_text: list[str] = []

    def merged_release_cells(
        document: DoclingDocument, geometry: tuple[docling_pdf_parser._PageGeometry, ...]
    ) -> tuple[docling_pdf_parser._LayoutItem, ...]:
        items = native_items(document, geometry)
        already_merged = [item for item in items if all(s in item.text for s in surfaces)]
        if already_merged:
            (native_merge,) = already_merged
            combined_text = f"{native_merge.text} {surfaces[0]}" if ambiguous else native_merge.text
            injected_text.append(combined_text)
            return tuple(
                replace(item, text=combined_text) if item is native_merge else item
                for item in items
            )
        matching = {item.text: item for item in items if item.text in surfaces}
        assert set(matching) == set(surfaces)
        bounds = tuple(matching[surface].regions[0] for surface in surfaces)
        combined = replace(
            bounds[0],
            left=min(region.left for region in bounds),
            right=max(region.right for region in bounds),
            top=min(region.top for region in bounds),
            bottom=max(region.bottom for region in bounds),
        )
        # Hosted Docling merged the decoded rows into one ordinary paragraph.
        combined_text = f"{interleaved} {surfaces[0]}" if ambiguous else interleaved
        injected_text.append(combined_text)
        merged = replace(
            matching[surfaces[0]],
            node_type="paragraph",
            text=combined_text,
            regions=(combined,),
            heading_level=None,
        )
        return (*tuple(item for item in items if item.text not in surfaces), merged)

    monkeypatch.setenv("KOTEKOMI_DOCLING_WORKER", "1")
    monkeypatch.setattr(docling_pdf_parser, "_layout_items_from_document", merged_release_cells)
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
        assert not set(surfaces).intersection(nodes)
        return
    assert combined_text not in nodes
    assert all(surface in nodes for surface in surfaces)
    assert all(logical.text.splitlines().count(surface) == 1 for surface in surfaces)
    assert all(nodes[surface].node_type == "paragraph" for surface in surfaces)
    assert nodes[surfaces[2]].order_index == nodes[surfaces[0]].order_index + 1
    assert nodes[surfaces[1]].order_index > nodes[surfaces[2]].order_index
    regions = {region.id: region for region in bundle.source_regions}
    left, contact, date = (regions[nodes[surface].source_region_ids[0]] for surface in surfaces[:3])
    assert left.page_number == contact.page_number == date.page_number == 1
    assert left.right < contact.left and date.right < contact.left
    assert left.top < date.top
    assert abs(left.top - contact.top) < 0.005
