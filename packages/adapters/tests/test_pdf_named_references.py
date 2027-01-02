# pyright: reportPrivateUsage=false
"""Native authored citation fixture: QPDF and PDFium, not guessed citation text."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import cast

import pytest
from kotekomi_adapters.docling_pdf_parser import DoclingPdfParser, DoclingPdfParserConfig
from kotekomi_application import PdfParseInput
from kotekomi_domain import Document, DocumentRepresentationBundle, EvidenceTarget
from kotekomi_domain.models import JsonValue

from .fixtures.pdf.generate_project_fixtures import _pdf_string, _serialize_pdf, _stream
from .pdf_subprocess import run_pdf_test_in_subprocess

SOURCE_LINES = (
    ("Council adopted the rule [1].", 720),
    ("Ordinary count [9] remains.", 665),
    ("Wrong destination [2].", 610),
    ("Duplicate entry [3].", 555),
    ("Repeated marker [4] and [4].", 500),
    ("Overlaid link [5].", 445),
    ("A later source uses [1].", 390),
)
BIBLIOGRAPHY_LINES = (
    ("References", 720),
    ("1. Published source evidence.", 665),
    ("2. Wrong-page source.", 610),
    ("3. First repeated label.", 555),
    ("3. Second repeated label.", 500),
    ("4. Marker ambiguity source.", 445),
    ("5. Overlaid link source.", 390),
)


def _citation_pdf(name_prefix: str = "") -> bytes:
    lines = SOURCE_LINES
    bibliography = BIBLIOGRAPHY_LINES

    def stream(items: tuple[tuple[str, int], ...]) -> bytes:
        return _stream(
            b"\n".join(
                f"BT /F1 {20 if line == 'References' else 12} Tf 72 {baseline} Td ".encode()
                + _pdf_string(line)
                + b" Tj ET"
                for line, baseline in items
            )
        )

    annotations: list[bytes] = []
    for ordinal, (line, baseline) in enumerate(lines):
        if ordinal == 1:
            continue
        marker = line[line.index("[") : line.index("]") + 1]
        start = 72 + line.index(marker) * 7.2
        number = marker[1:-1]
        rect = f"[{start:.2f} {baseline - 1} {start + len(marker) * 7.2 - 0.15:.2f} {baseline + 8}]"
        annotation = (
            f"<< /Type /Annot /Subtype /Link /Rect {rect} "
            f"/Dest /cite_note-{name_prefix}{number} /StructParent {ordinal} >>"
        ).encode()
        annotations.append(annotation)
        if ordinal == 5:
            annotations.append(annotation)
    annots = b" ".join(f"{index} 0 R".encode() for index in range(9, 9 + len(annotations)))
    uri_annotations: list[bytes] = []

    def uri_link(line: str, baseline: int, text: str, uri: str) -> bytes:
        start = 72 + line.index(text) * 7.2
        rect = f"[{start:.2f} {baseline - 1} {start + len(text) * 7.2 - 0.15:.2f} {baseline + 8}]"
        return (
            f"<< /Type /Annot /Subtype /Link /Rect {rect} /A << /S /URI /URI ".encode()
            + _pdf_string(uri)
            + b" >> >>"
        )

    first, y = bibliography[1]
    uri_annotations.extend(
        (
            uri_link(first, y, "Published", "https://example.invalid/original"),
            uri_link(first, y, "source", "https://example.invalid/archive"),
            uri_link(first, y, "evidence", "https://example.invalid/overlay-one"),
            uri_link(first, y, "evidence", "https://example.invalid/overlay-two"),
            uri_link(first, y, "1.", "mailto:source@example.invalid"),
            uri_link(
                bibliography[2][0],
                bibliography[2][1],
                "Wrong-page",
                "https://example.invalid/outside",
            ),
            b"<< /Type /Annot /Subtype /Link /Rect [400 100 420 110] "
            b"/A << /S /URI /URI (https://example.invalid/unbound) >> >>",
        )
    )
    uri_annots = b" ".join(
        f"{index} 0 R".encode()
        for index in range(9 + len(annotations), 9 + len(annotations) + len(uri_annotations))
    )
    pages = (
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R /Annots [" + annots + b"] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 7 0 R /Annots [" + uri_annots + b"] >>",
    )
    return _serialize_pdf(
        (
            b"<< /Type /Catalog /Pages 2 0 R /Dests 8 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
            *pages,
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
            stream(lines),
            stream(bibliography),
            (
                f"<< /cite_note-{name_prefix}1 [4 0 R /XYZ 72 670 0] "
                f"/cite_note-{name_prefix}2 [3 0 R /XYZ 72 615 0] "
                f"/cite_note-{name_prefix}3 [4 0 R /XYZ 72 560 0] "
                f"/cite_note-{name_prefix}4 [4 0 R /XYZ 72 450 0] "
                f"/cite_note-{name_prefix}5 [4 0 R /XYZ 72 395 0] >>"
            ).encode(),
            *annotations,
            *uri_annotations,
        )
    )


def test_actual_untyped_pdf_named_citations_are_held() -> None:
    if run_pdf_test_in_subprocess(__file__, test_actual_untyped_pdf_named_citations_are_held):
        return
    raw = _citation_pdf()
    document = Document(
        id="doc_native_citation_fixture",
        source_id="src_native_citation_fixture",
        content_sha256=hashlib.sha256(raw).hexdigest(),
    )
    result = DoclingPdfParser(DoclingPdfParserConfig()).parse(
        PdfParseInput(
            document,
            raw,
            "pdf_policy_v1",
            "ptf_native_citation_fixture",
            datetime(2026, 7, 11, tzinfo=UTC),
        )
    )
    assert result.representation_bundle is not None
    bundle = result.representation_bundle
    # This deliberately untagged fixture is not recognized as a typed
    # bibliography by the current layout model. Native evidence alone must
    # never fabricate the missing source structure.
    assert not any(ref.kind.value == "citation" for ref in bundle.references)
    metric = bundle.quality_report.metric_values["pdf_native_named_links"]
    assert isinstance(metric, dict) and metric["named_link_count"] == 7
    assert metric["resolved_citation_count"] == 0
    view = next(v for v in bundle.text_views if v.kind.value == "logical")
    assert "Ordinary count [9]" in view.text


@pytest.mark.parametrize("name_prefix", ("", "record_name-2021-", ":7-"))
def test_native_pdf_citation_canonical_source_binding_and_adverse_controls(
    name_prefix: str,
) -> None:
    """Real native annotations + the fixture's authored canonical source layout."""
    from kotekomi_adapters import docling_pdf_parser as parser
    from kotekomi_adapters.pdf_named_references import (
        capture_pdf_named_links,
        resolve_pdf_named_references,
    )

    raw = _citation_pdf(name_prefix)
    document = Document(
        id="doc_native_citation_fixture",
        source_id="src_native_citation_fixture",
        content_sha256=hashlib.sha256(raw).hexdigest(),
    )
    parse_input = PdfParseInput(
        document,
        raw,
        "pdf_policy_v1",
        "ptf_native_citation_fixture",
        datetime(2026, 7, 11, tzinfo=UTC),
    )

    def item(page: int, text: str, baseline: int, kind: str) -> parser._LayoutItem:
        # Exact fixture-authored page, line, and role. The actual captured
        # PDFium rectangle must still lie wholly inside this source region.
        region = parser._LayoutRegion(
            page,
            612,
            792,
            72,
            792 - baseline - 10,
            72 + len(text) * (12 if kind == "heading" else 7.2),
            792 - baseline + 3,
            0,
        )
        return parser._LayoutItem(
            text, kind, (region,), heading_level=1 if kind == "heading" else None
        )

    items = tuple(item(1, line, y, "paragraph") for line, y in SOURCE_LINES) + tuple(
        item(2, line, y, "heading" if line == "References" else "list_item")
        for line, y in BIBLIOGRAPHY_LINES
    )
    geometry = (parser._PageGeometry(1, 612, 792, 0), parser._PageGeometry(2, 612, 792, 0))
    baseline = parser.build_docling_representation_bundle(
        parse_input=parse_input,
        page_geometry=geometry,
        layout_items=items,
        parser_version="fixture",
        config=DoclingPdfParserConfig(),
    )
    assert not baseline.references
    capture = capture_pdf_named_links(raw, "qpdf")
    assert not capture.unavailable and len(capture.links) == 7 and not capture.held
    # Independent exact projection against the actual source DTO (no parser rerun).
    refs, metrics = resolve_pdf_named_references(
        capture,
        representation_id=baseline.representation.id,
        representation_key=baseline.representation.id.removeprefix("rep_"),
        nodes=baseline.nodes,
        text_views=baseline.text_views,
        source_regions=baseline.source_regions,
        existing_reference_count=0,
    )
    assert len(refs) == 2
    ref, repeat_ref = refs
    native = ref.pdf_native_evidence
    assert native is not None
    assert (
        ref.marker_text == "[1]"
        and native.source_page_number == 1
        and native.destination_page_number == 2
    )
    assert native.annotation_object == "9 0 R" and native.struct_parent == 0
    assert (
        native.target_label_text == "1." and native.destination_name == f"/cite_note-{name_prefix}1"
    )
    assert [(x.visible_text, x.uri) for x in native.target_uri_links] == [
        ("Published", "https://example.invalid/original"),
        ("source", "https://example.invalid/archive"),
    ]
    assert len({x.annotation_object for x in native.target_uri_links}) == 2
    assert repeat_ref.marker_node_id != ref.marker_node_id
    assert repeat_ref.target_node_id == ref.target_node_id
    assert repeat_ref.pdf_native_evidence is not None
    assert repeat_ref.pdf_native_evidence.target_uri_links == native.target_uri_links
    assert metrics["external_uri_annotations"] == 7
    assert metrics["resolved_target_uri_annotations"] == 2
    assert metrics["ambiguous_target_uri_annotations"] == 2
    assert metrics["unbound_uri_annotations"] == 1
    assert metrics["other_source_uri_annotations"] == 1
    assert metrics["unsupported_uri_annotations"] == 1
    held = metrics["held_named_links"]
    assert isinstance(held, list)
    assert [cast(dict[str, JsonValue], x)["reason"] for x in held] == [
        "destination_page_bibliography_label_not_unique",
        "destination_page_bibliography_label_not_unique",
        "marker_source_geometry_not_unique",
        "duplicate_native_marker_binding",
        "duplicate_native_marker_binding",
    ]
    bundle = parser.build_docling_representation_bundle(
        parse_input=parse_input,
        page_geometry=geometry,
        layout_items=items,
        parser_version="fixture",
        config=DoclingPdfParserConfig(),
        native_named_links=capture,
    )
    assert bundle.references == refs and baseline.text_views == bundle.text_views
    assert baseline.nodes == bundle.nodes and baseline.source_regions == bundle.source_regions
    assert DocumentRepresentationBundle.model_validate_json(bundle.model_dump_json()) == bundle
    from kotekomi_adapters.extraction_view.render import profile_annotations, render_live_block
    from kotekomi_application.ingestion_inspection import build_profile
    from kotekomi_application.source_ranges import citation_markers_for_evidence

    marker_node = next(n for n in bundle.nodes if n.id == ref.marker_node_id)
    marker_view = next(v for v in bundle.text_views if v.id == marker_node.text_view_id)
    source = marker_view.text[marker_node.start_char : marker_node.end_char]
    evidence = EvidenceTarget(
        id="etg_native_citation_fixture",
        source_id=document.source_id,
        document_id=document.id,
        representation_id=bundle.representation.id,
        text_view_id=marker_view.id,
        text_view_digest=marker_view.content_digest,
        start_char=marker_node.start_char,
        end_char=marker_node.end_char,
        exact_text=source,
        normalization_policy=marker_view.normalization_policy,
        node_ids=(marker_node.id,),
        pdf_region_ids=marker_node.source_region_ids,
    )
    (marker,) = citation_markers_for_evidence(bundle, evidence)
    assert (
        marker.reference_id == ref.id
        and source[marker.source_range.start : marker.source_range.end] == "[1]"
    )
    assert (
        marker.reference_sha256
        == hashlib.sha256(
            json.dumps(
                ref.model_dump(mode="json"),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
    )
    sliced = evidence.model_copy(
        update={
            "end_char": ref.marker_end_char - 1,
            "exact_text": marker_view.text[marker_node.start_char : ref.marker_end_char - 1],
        }
    )
    assert citation_markers_for_evidence(bundle, sliced) == ()
    for field, value in (
        ("representation_id", "rep_foreign"),
        ("document_id", "doc_foreign"),
        ("text_view_digest", "f" * 64),
        ("exact_text", "foreign"),
    ):
        with pytest.raises(ValueError, match="Citation marker EvidenceTarget"):
            citation_markers_for_evidence(bundle, evidence.model_copy(update={field: value}))
    profile = build_profile(
        text=source,
        representation_id=bundle.representation.id,
        paragraph_node_id=marker_node.id,
        node_start_char=marker_node.start_char,
        stage_outputs={},
        bundle=bundle,
    )
    (citation,) = profile.source_citations
    assert citation.source_reference_id == ref.id and citation.source_span.text == "[1]"
    assert citation.targets[0].node_id == ref.target_node_id and citation.targets[
        0
    ].text.startswith("1. ")
    assert not profile.references and "hp2_references" not in profile.present_stages
    (record,) = profile.records
    assert record.record_type == "DocumentReference" and record.record_id == ref.id
    assert [
        x["uri"] for x in cast(list[dict[str, JsonValue]], record.data["target_uri_links"])
    ] == ["https://example.invalid/original", "https://example.invalid/archive"]
    (annotation,) = profile_annotations(profile)
    assert (
        annotation.span.text == "[1]"
        and "Source link, not a semantic assertion" in annotation.details
    )
    live = render_live_block(profile, ())
    assert "Source link, not a semantic assertion" in live
    assert "https://example.invalid/original" in live and "https://example.invalid/archive" in live
    assert "hp2_references" not in live.splitlines()[0]
    assert not profile.present_stages

    from kotekomi_application.ingestion_debug_summary import (
        SnapshotOperation,
        build_debug_summary,
        resolve_copied_witness,
    )
    from kotekomi_application.ingestion_inspection import InspectionContext, ParagraphInput

    context = InspectionContext("igr_citation_fixture", ".")
    copied = build_debug_summary(
        profile,
        ordinal=0,
        paragraph_status="processing",
        operation=SnapshotOperation(
            mode="ingestion", status="running", ingestion_run_id=context.ingestion_run_id
        ),
        visible_stages={"hp2_references"},
        selected_key=record.key,
        context=context,
    )
    assert copied.selected_record_id == ref.id and not copied.artifacts
    paragraph = ParagraphInput(
        0,
        source,
        bundle.representation.id,
        marker_node.id,
        marker_node.start_char,
        "processing",
        (),
        {},
        bundle,
        context,
    )
    assert resolve_copied_witness(copied, (paragraph,)) == (0, record)
    # Source authority remains exact when a later validated paragraph receipt exists.
    later = replace(paragraph, context=replace(context, receipt_id="hpr_fixture_later"))
    assert resolve_copied_witness(copied, (later,)) == (0, record)
    # A real source witness is not merely a claimed ID or arbitrary copied range.
    selected = copied.records["hp2_references"][0]
    for field, value in (
        ("source_bundle_sha256", "f" * 64),
        ("source_reference_sha256", "f" * 64),
        ("authority", "unverified"),
    ):
        altered = selected.model_copy(update={"data": {**selected.data, field: value}})
        tampered = copied.model_copy(update={"records": {"hp2_references": (altered,)}})
        with pytest.raises(ValueError, match="copied Source reference|exact TextView range"):
            resolve_copied_witness(tampered, (later,))
    assert selected.data["source_bundle_sha256"] == bundle.representation.canonical_output_digest
    assert selected.data["source_reference_sha256"] == marker.reference_sha256

    for field, value in (
        ("source_sha256", "f" * 64),
        ("destination_page_number", 1),
        ("destination_name", "/cite_note-2"),
        ("destination_name", "/cite_note-ref-2"),
        ("destination_name", "/arbitrary-ref-1"),
        ("destination_name", "/cite_note-7-1"),
        ("destination_name", "/cite_note-unnormalized__ref-1"),
        (
            "marker_region_id",
            next(n.source_region_ids[0] for n in baseline.nodes if n.id == ref.target_node_id),
        ),
        ("native_rectangle", [1.0, 1.0, 3.0, 3.0]),
        ("target_label_text", "2."),
    ):
        payload = bundle.model_dump(mode="json")
        payload["references"][0]["pdf_native_evidence"][field] = value
        with pytest.raises(ValueError, match="PDF native citation"):
            DocumentRepresentationBundle.model_validate_json(json.dumps(payload))

    # Both repeated citation witnesses must carry the same exact target-local
    # authored link evidence. Rehashed/mutated coordinates are not selectors.
    for field, value in (
        ("uri", "mailto:forged@example.invalid"),
        ("uri", "https://example.invalid/\u009b"),
        ("source_start_char", 0),
        ("source_end_char", 1),
        ("source_region_id", marker_node.source_region_ids[0]),
        ("source_page_number", 1),
        ("native_rectangle", [1.0, 1.0, 3.0, 3.0]),
        ("visible_text", "Bogusword"),
    ):
        payload = bundle.model_dump(mode="json")
        for ref_payload in payload["references"]:
            ref_payload["pdf_native_evidence"]["target_uri_links"][0][field] = value
        with pytest.raises(ValueError, match="PDF target URI"):
            DocumentRepresentationBundle.model_validate_json(json.dumps(payload))
    payload = bundle.model_dump(mode="json")
    payload["references"][1]["pdf_native_evidence"]["target_uri_links"] = []
    with pytest.raises(ValueError, match="disagree on their authored URI"):
        DocumentRepresentationBundle.model_validate_json(json.dumps(payload))
    # A copied witness cannot invent a valid-looking URI under real source IDs.
    link = cast(list[dict[str, JsonValue]], selected.data["target_uri_links"])[0]
    forged = selected.model_copy(
        update={
            "data": {
                **selected.data,
                "target_uri_links": [{**link, "uri": "https://example.invalid/forged"}],
            }
        }
    )
    with pytest.raises(ValueError, match="exact TextView range"):
        resolve_copied_witness(
            copied.model_copy(update={"records": {"hp2_references": (forged,)}}), (later,)
        )
