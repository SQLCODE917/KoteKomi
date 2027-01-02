# pyright: reportPrivateUsage=false


from dataclasses import replace

import pytest
from docling_core.types.doc.base import CoordOrigin
from docling_core.types.doc.page import BoundingRectangle
from docling_parse.pdf_parser import PdfMarkedContentTag, PdfStructure
from kotekomi_adapters.docling_pdf_parser import (
    DoclingPdfParserConfig,
    _finalize_layout_items,
    _LayoutItem,
    _LayoutRegion,
    _PageGeometry,
    build_docling_representation_bundle,
)
from kotekomi_adapters.docling_pdf_tagged_scope import (
    TaggedParagraphGlyphPage,
    _tagged_block_ids,
    tagged_rows,
)
from kotekomi_application import PdfParseInput
from kotekomi_domain import Document, DocumentRepresentationBundle, PdfExtractionPath
from kotekomi_domain.models import canonical_representation_digest

from .test_docling_pdf_tables import NOW, RAW_DIGEST, RAW_PDF


def _glyph(mcid: int, index: int, text: str, x: int, y: int) -> PdfMarkedContentTag:
    return PdfMarkedContentTag(
        mcid=mcid,
        index=index,
        text=text,
        rect=BoundingRectangle(
            r_x0=x,
            r_y0=y,
            r_x1=x + 1,
            r_y1=y,
            r_x2=x + 1,
            r_y2=y + 1,
            r_x3=x,
            r_y3=y + 1,
            coord_origin=CoordOrigin.TOPLEFT,
        ),
    )


def _item(text: str, left: int, top: int, key: str) -> _LayoutItem:
    return _LayoutItem(
        text,
        "paragraph",
        (_LayoutRegion(1, 200, 200, left, top, left + 30, top + 9, 0),),
        source_item_key=key,
    )


@pytest.mark.parametrize(
    "control",
    ["valid", "wrong_header", "wrong_page", "missing_header", "ambiguous", "partial_value"],
)
def test_only_exact_source_tagged_split_headers_are_recorded(control: str) -> None:
    # The value's first marked-content reference has no text glyphs.
    structure = PdfStructure.model_validate(
        {
            "marked": True,
            "elements": [
                {
                    "type": "/Table",
                    "kids": [
                        {
                            "kind": "element",
                            "type": "/TR",
                            "id": "7 0",
                            "kids": [
                                {
                                    "kind": "element",
                                    "type": "/TH",
                                    "element_id": "row-label",
                                    "attributes": {"/Table": {"/Scope": "/Row"}},
                                    "kids": [{"kind": "mcid", "page_no": 1, "mcid": 3}],
                                },
                                {
                                    "kind": "element",
                                    "type": "/TD",
                                    "attributes": {
                                        "/Table": {
                                            "/Headers": [
                                                "adjacent-label"
                                                if control == "wrong_header"
                                                else "row-label"
                                            ]
                                        }
                                    },
                                    "kids": [
                                        {"kind": "mcid", "page_no": 1, "mcid": 4},
                                        {
                                            "kind": "mcid",
                                            "page_no": 2 if control == "wrong_page" else 1,
                                            "mcid": 5,
                                        },
                                    ],
                                },
                            ],
                        }
                    ],
                }
            ],
        }
    )
    items = (
        _item("Service", 10, 10, "header-start"),
        _item("terms follow" if control == "partial_value" else "terms", 60, 10, "value"),
        _item("level", 10, 21, "header-end"),
        _item("Service", 10 if control == "ambiguous" else 110, 10, "other-occurrence"),
    )
    glyphs = (
        *(() if control == "missing_header" else (_glyph(3, 1, "Service", 14, 12),)),
        _glyph(3, 2, "level", 14, 23),
        _glyph(5, 3, "terms", 64, 12),
    )
    bundle = build_docling_representation_bundle(
        parse_input=PdfParseInput(
            document=Document(
                id="doc_tagged_scope", source_id="src_tagged_scope", content_sha256=RAW_DIGEST
            ),
            raw_bytes=RAW_PDF,
            policy_id="born_digital_layout_v1",
            processing_task_fingerprint_id="ptf_tagged_scope",
            parsed_at=NOW,
        ),
        page_geometry=(_PageGeometry(1, 200, 200, 0),),
        layout_items=items,
        parser_version="test",
        config=DoclingPdfParserConfig(),
        tagged_scope_pages=((1, tuple(tagged_rows(structure)), glyphs),),
    )
    edges = tuple(e for e in bundle.edges if e.edge_type == "pdf_tagged_row_header")
    nodes = tuple(node for node in bundle.nodes if node.node_type == "paragraph")
    assert not bundle.tables
    if control == "valid":
        assert [(edge.from_node_id, edge.to_node_id) for edge in edges] == [
            (nodes[1].id, nodes[0].id),
            (nodes[1].id, nodes[2].id),
        ]
    else:
        assert not edges


@pytest.mark.parametrize(
    "control", ["valid", "wrong_title", "missing_mark", "overlap", "ambiguous", "uncovered"]
)
def test_native_fused_row_requires_exact_partition_and_authored_title(control: str) -> None:
    structure = PdfStructure.model_validate(
        {
            "marked": True,
            "elements": [
                {
                    "type": "/Table",
                    "id": "11 0",
                    "kids": [
                        {"kind": "mcid", "page_no": 1, "mcid": 0},
                        {
                            "kind": "element",
                            "type": "/TR",
                            "id": "12 0",
                            "kids": [
                                {
                                    "kind": "element",
                                    "type": "/TH",
                                    "id": "13 0",
                                    "element_id": "title",
                                    "attributes": {"/Table": {"/Scope": "/Column", "/ColSpan": 2}},
                                    "kids": [{"kind": "mcid", "page_no": 1, "mcid": 1}],
                                }
                            ],
                        },
                        {
                            "kind": "element",
                            "type": "/TR",
                            "id": "14 0",
                            "kids": [
                                {
                                    "kind": "element",
                                    "type": "/TH",
                                    "element_id": "label",
                                    "attributes": {"/Table": {"/Scope": "/Row"}},
                                    "kids": [{"kind": "mcid", "page_no": 1, "mcid": 2}],
                                },
                                {
                                    "kind": "element",
                                    "type": "/TD",
                                    "attributes": {
                                        "/Table": {
                                            "/Headers": [
                                                "label",
                                                "other" if control == "wrong_title" else "title",
                                            ]
                                        }
                                    },
                                    "kids": [
                                        {"kind": "mcid", "page_no": 1, "mcid": 3},
                                        {"kind": "mcid", "page_no": 1, "mcid": 4},
                                    ],
                                },
                            ],
                        },
                    ],
                },
                {
                    "type": "/Table",
                    "id": "21 0",
                    "kids": [
                        {
                            "kind": "element",
                            "type": "/TR",
                            "id": "22 0",
                            "kids": [
                                {
                                    "kind": "element",
                                    "type": "/TH",
                                    "id": "23 0",
                                    "element_id": "other",
                                    "attributes": {"/Table": {"/Scope": "/Column", "/ColSpan": 2}},
                                    "kids": [{"kind": "mcid", "page_no": 1, "mcid": 10}],
                                }
                            ],
                        },
                    ],
                },
            ],
        }
    )
    items = (
        replace(_item("Harbor record", 10, 10, "title"), node_type="heading", heading_level=1),
        _item("Started soon" if control == "uncovered" else "Started Monday", 10, 30, "row"),
        *((_item("Unrelated row", 10, 30, "ambiguous"),) if control == "ambiguous" else ()),
        replace(
            _item("Island record", 100, 10, "other-title"), node_type="heading", heading_level=1
        ),
    )
    glyphs = (
        _glyph(1, 1, "Harbor record", 12, 12),
        _glyph(10, 10, "Island record", 102, 12),
        _glyph(2, 2, "Started", 12, 32),
        _glyph(
            3,
            2 if control == "overlap" else 3,
            "Monday" if control == "missing_mark" else "Mon",
            23,
            32,
        ),
        *(() if control == "missing_mark" else (_glyph(4, 4, "day", 27, 32),)),
    )
    bundle = build_docling_representation_bundle(
        parse_input=PdfParseInput(
            document=Document(id="doc_fused", source_id="src_fused", content_sha256=RAW_DIGEST),
            raw_bytes=RAW_PDF,
            policy_id="born_digital_layout_v1",
            processing_task_fingerprint_id="ptf_fused",
            parsed_at=NOW,
        ),
        page_geometry=(_PageGeometry(1, 200, 200, 0),),
        layout_items=items,
        parser_version="test",
        config=DoclingPdfParserConfig(),
        tagged_scope_pages=((1, tuple(tagged_rows(structure)), glyphs),),
    )
    edges = tuple(e for e in bundle.edges if e.edge_type == "pdf_tagged_row_header")
    if control == "valid":
        (edge,) = edges
        assert edge.from_node_id == bundle.nodes[2].id and edge.to_node_id == bundle.nodes[1].id
        assert ":header_0_7:value_8_14:" in edge.provenance_id
        assert DocumentRepresentationBundle.model_validate_json(bundle.model_dump_json()) == bundle
    else:
        assert not edges


@pytest.mark.parametrize(
    "control",
    [
        "valid",
        "untagged",
        "partial",
        "foreign",
        "artifact",
        "competing",
        "duplicate",
        "wrong_page",
        "wrong_geometry",
        "wrong_text",
        "duplicate_glyph",
        "other_block_text",
        "table_cell",
        "multi_page_cell",
        "existing_body",
        "same_text_other_page",
    ],
)
def test_native_furniture_requires_complete_positive_authored_paragraph_glyphs(
    control: str,
) -> None:
    # A source link may own a drawing-only MCID (2), not a text glyph.
    # Its absence does not authorize any text: the entire visible item does.
    bounds = _LayoutRegion(1, 200, 200, 10, 170, 12, 171, 0)
    candidate = _LayoutItem("Permit issued.", "furniture", (bounds,))
    true_footer = _LayoutItem("Page 1", "furniture", (replace(bounds, left=90, right=91),))
    marks = (
        _glyph(1, 1, "Permit ", 10, 170),
        _glyph(3, 2, "issued.", 11, 170),
        _glyph(4, 3, "Page 1", 90, 170),
    )
    blocks = (("authored_p", (1, 2, 3)),)
    items = (candidate, true_footer)
    page = 1
    geometry = (_PageGeometry(1, 200, 200, 0),)
    table_mcids: frozenset[int] = frozenset[int]()
    if control == "untagged":
        blocks = ()
    elif control == "partial":
        marks = marks[1:]
    elif control == "foreign":
        marks = (*marks, _glyph(5, 4, "other", 10, 170))
    elif control == "artifact":
        marks = (marks[0].model_copy(update={"artifact_type": "Pagination"}), *marks[1:])
    elif control == "competing":
        blocks = (*blocks, ("another_p", (3,)))
    elif control == "duplicate":
        items = (*items, candidate)
    elif control == "wrong_page":
        page = 2
    elif control == "wrong_geometry":
        candidate = replace(candidate, regions=(replace(bounds, left=9),))
        items = (candidate, true_footer)
    elif control == "wrong_text":
        candidate = replace(candidate, text="Permit denied.")
        items = (candidate, true_footer)
    elif control == "duplicate_glyph":
        marks = (*marks, marks[0])
    elif control == "other_block_text":
        marks = (*marks, _glyph(3, 4, "continued", 30, 160))
    elif control == "table_cell":
        table_mcids = frozenset({2})
    elif control == "multi_page_cell":
        paragraph = {
            "kind": "element",
            "type": "/P",
            "id": "authored_p",
            "kids": [{"kind": "mcid", "page_no": 1, "mcid": m} for m in (1, 2, 3)],
        }
        structure = PdfStructure.model_validate(
            {
                "marked": True,
                "elements": [
                    {
                        "type": "/Table",
                        "kids": [
                            {
                                "kind": "element",
                                "type": "/TR",
                                "id": "row",
                                "kids": [
                                    {
                                        "kind": "element",
                                        "type": "/TD",
                                        "id": "cell",
                                        "kids": [
                                            paragraph,
                                            {"kind": "mcid", "page_no": 2, "mcid": 8},
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        )
        cells, paragraphs, table_mcids_by_page, _, _ = _tagged_block_ids(structure)
        assert not cells[1]  # The strict partition correctly cannot split this cell.
        blocks = tuple(paragraphs[1])
        table_mcids = frozenset(table_mcids_by_page[1])
        assert table_mcids == {1, 2, 3}
    elif control == "existing_body":
        items = (*items, replace(candidate, node_type="paragraph"))
    elif control == "same_text_other_page":
        geometry = (*geometry, _PageGeometry(2, 200, 200, 0))
        items = (
            *items,
            replace(candidate, node_type="paragraph", regions=(replace(bounds, page_number=2),)),
        )
    result = _finalize_layout_items(
        items,
        geometry,
        tagged_paragraph_glyph_pages={page: TaggedParagraphGlyphPage(blocks, marks, table_mcids)},
    )
    expected = {
        "valid": ["paragraph"],
        "duplicate": ["furniture", "furniture"],
        "existing_body": ["furniture", "paragraph"],
        "same_text_other_page": ["paragraph", "paragraph"],
    }.get(control, ["furniture"])
    assert sorted(item.node_type for item in result if item.text == candidate.text) == expected
    if control == "same_text_other_page":
        assert [item.regions[0].page_number for item in result if item.text == candidate.text] == [
            1,
            2,
        ]
    assert [item for item in result if item.text == true_footer.text] == [true_footer]


@pytest.mark.parametrize(
    "control",
    ("valid", "untagged", "nested", "multipage", "partial", "foreign", "duplicate", "ocr", "table"),
)
def test_authored_blockquote_retains_exact_body_structure_without_attribution(control: str) -> None:
    # One native marked block without literal quote delimiters. MCID 2 has no visible text,
    # but complete whole-item visible text, unique ownership and geometry are the authority.
    block = {
        "kind": "element",
        "type": "/BlockQuote",
        "id": "7 0",
        "kids": [{"kind": "mcid", "page_no": 1, "mcid": m} for m in (1, 2, 3)],
    }
    elements = [block]
    if control == "nested":
        elements = [{"type": "/BlockQuote", "id": "8 0", "kids": [block]}]
    elif control == "multipage":
        elements = [
            {
                "type": "/BlockQuote",
                "id": "8 0",
                "kids": [block, {"kind": "mcid", "page_no": 2, "mcid": 8}],
            }
        ]
    structure = PdfStructure.model_validate({"marked": control != "untagged", "elements": elements})
    _, _, table_mcids, quotes, quote_exclusions = _tagged_block_ids(structure)
    bounds = _LayoutRegion(1, 200, 200, 10, 20, 12, 21, 0)
    quote = _LayoutItem("Permit issued.", "paragraph", (bounds,))
    other = _LayoutItem("Unrelated body.", "paragraph", (replace(bounds, left=80, right=82),))
    items = (quote, other)
    marks = (_glyph(1, 1, "Permit ", 10, 20), _glyph(3, 2, "issued.", 11, 20))
    if control == "partial":
        marks = marks[:1]
    elif control == "foreign":
        marks = (*marks, _glyph(5, 3, "unrelated", 10, 20))
    elif control == "duplicate":
        items = (*items, quote)
    elif control == "ocr":
        items = (replace(quote, extraction_path=PdfExtractionPath.OCR), other)
    elif control == "table":
        table_mcids[1] = {2}
    geometry = (_PageGeometry(1, 200, 200, 0),)
    projected = _finalize_layout_items(
        items,
        geometry,
        tagged_paragraph_glyph_pages={
            1: TaggedParagraphGlyphPage(
                (),
                marks,
                frozenset(table_mcids.get(1, ())),
                quote_blocks=tuple(quotes.get(1, ())),
                quote_excluded_mcids=frozenset(quote_exclusions.get(1, ())),
            )
        },
    )
    assert all(item.node_type == "paragraph" for item in projected)
    bundle = build_docling_representation_bundle(
        parse_input=PdfParseInput(
            document=Document(id="doc_quote", source_id="src_quote", content_sha256=RAW_DIGEST),
            raw_bytes=RAW_PDF,
            policy_id="born_digital_layout_v1",
            processing_task_fingerprint_id="ptf_quote_scope",
            parsed_at=NOW,
        ),
        page_geometry=geometry,
        layout_items=projected,
        parser_version="test",
        config=DoclingPdfParserConfig(),
    )
    edges = tuple(e for e in bundle.edges if e.edge_type == "pdf_tagged_blockquote")
    if control != "valid":
        assert not edges
        return
    (edge,) = edges
    node = next(n for n in bundle.nodes if n.id == edge.to_node_id)
    view = next(v for v in bundle.text_views if v.id == node.text_view_id)
    assert (
        node.node_type == "paragraph" and view.text[node.start_char : node.end_char] == quote.text
    )
    assert node.parent_node_id == edge.from_node_id
    assert "page_1:object_7 0:mcids_1,2,3" in edge.provenance_id
    # A self-consistently rehashed bundle cannot transplant the native source provenance.
    changed = edge.model_copy(
        update={"provenance_id": edge.provenance_id.replace("page_1", "page_2")}
    )
    changed_edges = tuple(changed if e == edge else e for e in bundle.edges)
    digest = canonical_representation_digest(
        bundle.representation,
        text_views=bundle.text_views,
        nodes=bundle.nodes,
        edges=changed_edges,
        source_regions=bundle.source_regions,
        quality_report=bundle.quality_report,
    )
    rehashed = bundle.model_copy(
        update={
            "edges": changed_edges,
            "representation": bundle.representation.model_copy(
                update={"canonical_output_digest": digest}
            ),
        }
    )
    with pytest.raises(ValueError, match="authored BlockQuote"):
        DocumentRepresentationBundle.model_validate(rehashed.model_dump())


@pytest.mark.parametrize(
    "control",
    (
        "valid",
        "named_anchor",
        "wrong_target",
        "foreign_glyph",
        "duplicate",
        "missing_annotation",
        "wrong_object_page",
    ),
)
def test_native_literal_uri_display_retains_exact_source_span(control: str) -> None:
    from kotekomi_adapters.docling_pdf_tagged_scope import tagged_uri_links
    from kotekomi_adapters.pdf_named_references import NativeNamedLinkCapture, NativeUriLink
    from kotekomi_domain.models import (
        PDF_LITERAL_URI_DISPLAY_EDGE,
        validate_literal_uri_display_edge,
    )

    first, second = "https://example.org/", "Northstar_Labs"
    text = f"Read {first} {second} today."
    uri = first + second
    first_visible = first if control != "named_anchor" else "Read"
    second_visible = second
    target = uri if control != "wrong_target" else first + "Elsewhere"
    annotations = (
        NativeUriLink("11 0 R", 1, "2 0 R", 1, (15, 185, 25, 191), first_visible, target),
        NativeUriLink("12 0 R", 2, "2 0 R", 1, (25, 175, 35, 181), second_visible, target),
    )
    if control == "missing_annotation":
        annotations = annotations[:1]
    glyphs = (_glyph(1, 1, first, 20, 10), _glyph(2, 2, second, 30, 20))
    if control == "foreign_glyph":
        glyphs = (*glyphs, _glyph(3, 3, "x", 31, 20))
    region = _LayoutRegion(1, 200, 200, 10, 8, 50, 23, 0)
    items = (_LayoutItem(text, "paragraph", (region,)),)
    if control == "duplicate":
        items = (*items, items[0])
    structure = PdfStructure.model_validate(
        {
            "marked": True,
            "elements": [
                {
                    "type": "/Link",
                    "id": "10 0",
                    "kids": [
                        {"kind": "mcid", "page_no": 1, "mcid": 1},
                        {"kind": "mcid", "page_no": 1, "mcid": 2},
                        {"kind": "objref", "page_no": 1, "obj": "11 0", "subtype": "/Link"},
                        {
                            "kind": "objref",
                            "page_no": 2 if control == "wrong_object_page" else 1,
                            "obj": "12 0",
                            "subtype": "/Link",
                        },
                    ],
                }
            ],
        }
    )
    links = tagged_uri_links(structure).get(1, ())
    bundle = build_docling_representation_bundle(
        parse_input=PdfParseInput(
            document=Document(id="doc_uri", source_id="src_uri", content_sha256=RAW_DIGEST),
            raw_bytes=RAW_PDF,
            policy_id="born_digital_layout_v1",
            processing_task_fingerprint_id="ptf_uri",
            parsed_at=NOW,
        ),
        page_geometry=(_PageGeometry(1, 200, 200, 0),),
        layout_items=items,
        parser_version="test",
        config=DoclingPdfParserConfig(),
        native_named_links=NativeNamedLinkCapture(RAW_DIGEST, uri_links=annotations),
        tagged_uri_pages={1: TaggedParagraphGlyphPage((), glyphs, uri_links=links)},
    )
    edges = tuple(e for e in bundle.edges if e.edge_type == PDF_LITERAL_URI_DISPLAY_EDGE)
    if control != "valid":
        assert edges == ()
        return
    (edge,) = edges
    node = next(n for n in bundle.nodes if n.id == edge.to_node_id)
    view = next(v for v in bundle.text_views if v.id == node.text_view_id)
    proof = validate_literal_uri_display_edge(edge, node, view.text, RAW_DIGEST)
    assert view.text[proof.start_char : proof.end_char] == first + " " + second
    assert proof.uri == uri
    assert DocumentRepresentationBundle.model_validate_json(bundle.model_dump_json()) == bundle
    changed = edge.model_copy(
        update={"provenance_id": edge.provenance_id.replace(RAW_DIGEST, "0" * 64)}
    )
    changed_edges = tuple(changed if e == edge else e for e in bundle.edges)
    digest = canonical_representation_digest(
        bundle.representation,
        text_views=bundle.text_views,
        nodes=bundle.nodes,
        edges=changed_edges,
        source_regions=bundle.source_regions,
        quality_report=bundle.quality_report,
    )
    raw = bundle.model_copy(
        update={
            "edges": changed_edges,
            "representation": bundle.representation.model_copy(
                update={"canonical_output_digest": digest}
            ),
        }
    )
    with pytest.raises(ValueError, match="literal URI display"):
        DocumentRepresentationBundle.model_validate_json(raw.model_dump_json())
