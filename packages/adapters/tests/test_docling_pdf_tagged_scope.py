# pyright: reportPrivateUsage=false


import pytest
from docling_core.types.doc.base import CoordOrigin
from docling_core.types.doc.page import BoundingRectangle
from docling_parse.pdf_parser import PdfMarkedContentTag, PdfStructure
from kotekomi_adapters.docling_pdf_parser import (
    DoclingPdfParserConfig,
    _LayoutItem,
    _LayoutRegion,
    _PageGeometry,
    build_docling_representation_bundle,
)
from kotekomi_adapters.docling_pdf_tagged_scope import tagged_rows
from kotekomi_application import PdfParseInput
from kotekomi_domain import Document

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
