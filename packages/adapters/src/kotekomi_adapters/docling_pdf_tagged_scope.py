"""Bind explicit tagged PDF row headers to text already owned by Docling."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from docling.backend.docling_parse_backend import (
    ThreadedDoclingParseDocumentBackend,
    ThreadedDoclingParsePageBackend,
)
from docling_parse.pdf_parser import PdfMarkedContentRef, PdfMarkedContentTag, PdfStructureElement
from kotekomi_application.context_planning import PDF_TAGGED_ROW_HEADER_EDGE
from kotekomi_domain import (
    DocumentEdge,
    DocumentEdgeProvenanceKind,
    DocumentNode,
    PdfExtractionPath,
)

if TYPE_CHECKING:
    from docling_core.types.doc.page import TextCell
    from docling_parse.pdf_parser import PdfStructure

    from kotekomi_adapters.docling_pdf_parser import _LayoutItem


@dataclass(frozen=True)
class TaggedRow:
    page: int
    object_id: str
    header_mcids: tuple[int, ...]
    value_mcids: tuple[int, ...]


def _cell_refs(cell: PdfStructureElement) -> Iterator[PdfMarkedContentRef]:
    for child in cell.kids:
        if isinstance(child, PdfMarkedContentRef):
            yield child
        elif isinstance(child, PdfStructureElement):
            yield from _cell_refs(child)


def _standard_role(structure: PdfStructure, element: PdfStructureElement) -> str:
    name, namespace = structure.resolve_role(element)
    return (
        name.lstrip("/")
        if namespace in {"http://iso.org/pdf/ssn", "http://iso.org/pdf2/ssn"}
        else ""
    )


def tagged_rows(structure: PdfStructure) -> Iterator[TaggedRow]:
    if not structure.marked:
        return

    for table in structure.iter_elements():
        if _standard_role(structure, table) != "Table":
            continue
        for row in table.kids:
            if (
                not isinstance(row, PdfStructureElement)
                or _standard_role(structure, row) != "TR"
                or not row.id
            ):
                continue
            cells = tuple(cell for cell in row.kids if isinstance(cell, PdfStructureElement))
            if len(cells) != 2 or tuple(_standard_role(structure, cell) for cell in cells) != (
                "TH",
                "TD",
            ):
                continue
            header, value = cells
            header_attrs = header.attributes.get("/Table", {})
            value_attrs = value.attributes.get("/Table", {})
            refs = value_attrs.get("/Headers")
            if (
                header_attrs.get("/Scope") != "/Row"
                or not header.element_id
                or not isinstance(refs, list)
                or header.element_id not in refs
                or any(
                    attrs.get(span, 1) != 1
                    for attrs in (header_attrs, value_attrs)
                    for span in ("/ColSpan", "/RowSpan")
                )
            ):
                continue
            hrefs, vrefs = tuple(_cell_refs(header)), tuple(_cell_refs(value))
            pages = {item.page_no for item in (*hrefs, *vrefs)}
            if not hrefs or not vrefs or len(pages) != 1:
                continue
            page = next(iter(pages))
            hm = tuple(dict.fromkeys(item.mcid for item in hrefs))
            vm = tuple(dict.fromkeys(item.mcid for item in vrefs))
            if page is not None and page > 0 and set(hm).isdisjoint(vm):
                yield TaggedRow(page, row.id, hm, vm)


@dataclass(frozen=True)
class TaggedParagraphGlyphPage:
    """Authored paragraph MCID ownership and all observed marks on one page."""

    blocks: tuple[tuple[str, tuple[int, ...]], ...]
    marks: tuple[PdfMarkedContentTag, ...]
    table_mcids: frozenset[int] = frozenset[int]()


def restore_authored_paragraphs(
    items: tuple[_LayoutItem, ...],
    pages: dict[int, TaggedParagraphGlyphPage],
) -> tuple[_LayoutItem, ...]:
    """Restore only whole visible items uniquely owned by authored, non-artifact P glyphs."""
    from kotekomi_adapters.docling_pdf_parser import _region_contains

    restored: set[int] = set()
    for page, evidence in pages.items():
        page_items = {
            str(index): item
            for index, item in enumerate(items)
            if any(region.page_number == page for region in item.regions)
        }
        candidates = {
            key: item
            for key, item in page_items.items()
            if item.node_type == "furniture"
            and item.extraction_path is PdfExtractionPath.EMBEDDED
            and len(item.regions) == 1
        }
        if not candidates or not evidence.blocks:
            continue
        glyphs = tuple(mark for mark in evidence.marks if mark.text.strip())
        if (
            len({mark.index for mark in glyphs}) != len(glyphs)
            or any(mark.rect is None for mark in glyphs)
            or len({key for key, _ in evidence.blocks}) != len(evidence.blocks)
        ):
            continue
        hits = {mark.index: _mark_item_hits(mark, page_items, page=page) for mark in glyphs}
        use_counts = Counter(mcid for _, mcids in evidence.blocks for mcid in mcids)
        for key, item in candidates.items():
            visible = tuple(mark for mark in glyphs if key in hits[mark.index])
            if not visible or any(
                hits[mark.index] != (key,)
                or mark.artifact_type is not None
                or use_counts[mark.mcid] != 1
                for mark in visible
            ):
                continue
            visible_mcids = {mark.mcid for mark in visible}
            owners = [mcids for _, mcids in evidence.blocks if visible_mcids.issubset(mcids)]
            if len(owners) != 1:
                continue
            (owner,) = owners
            if not evidence.table_mcids.isdisjoint(owner):
                continue
            if {mark.index for mark in glyphs if mark.mcid in owner} != {
                mark.index for mark in visible
            }:
                continue
            ordered = sorted(visible, key=lambda mark: mark.index)
            if not _same_visible_text([mark.text for mark in ordered], item.text):
                continue
            (region,) = item.regions
            boxes = [
                mark.rect.to_bounding_box().to_top_left_origin(region.page_height)
                for mark in ordered
                if mark.rect is not None
            ]
            bounds = replace(
                region,
                left=min(box.l for box in boxes),
                right=max(box.r for box in boxes),
                top=min(box.t for box in boxes),
                bottom=max(box.b for box in boxes),
            )
            if _region_contains(region, bounds) and _region_contains(bounds, region):
                restored.add(int(key))

    return tuple(
        replace(item, node_type="paragraph") if index in restored else item
        for index, item in enumerate(items)
    )


type TaggedBlockEvidence = tuple[str, tuple[PdfMarkedContentTag, ...]]
type _BlockIdsByPage = dict[int, list[tuple[str, tuple[int, ...]]]]


def _block_mcids(element: PdfStructureElement) -> tuple[int, tuple[int, ...]] | None:
    refs = tuple(_cell_refs(element))
    pages = {ref.page_no for ref in refs}
    if len(pages) != 1:
        return None
    (page,) = pages
    if page is None or page < 1:
        return None
    return page, tuple(dict.fromkeys(ref.mcid for ref in refs))


def _tagged_block_ids(
    structure: PdfStructure | None,
) -> tuple[_BlockIdsByPage, _BlockIdsByPage, dict[int, set[int]]]:
    cells: _BlockIdsByPage = defaultdict(list)
    paragraphs: _BlockIdsByPage = defaultdict(list)
    table_mcids: dict[int, set[int]] = defaultdict(set)
    if structure is not None and structure.marked:
        for block in structure.iter_elements():
            role = _standard_role(structure, block)
            # Exclusion is exact source membership, not the stricter
            # single-page block eligibility required for table partitioning.
            if role in {"TH", "TD"}:
                for ref in _cell_refs(block):
                    if ref.page_no is not None and ref.page_no > 0:
                        table_mcids[ref.page_no].add(ref.mcid)
            if not block.id:
                continue
            if role == "P" and (paragraph := _block_mcids(block)) is not None:
                page, mcids = paragraph
                paragraphs[page].append((block.id, mcids))
            if role != "TR":
                continue
            for node in block.kids:
                if not isinstance(node, PdfStructureElement) or _standard_role(
                    structure, node
                ) not in {"TH", "TD"}:
                    continue
                if (cell := _block_mcids(node)) is not None:
                    page, mcids = cell
                    cells[page].append((block.id, mcids))
    return cells, paragraphs, table_mcids


def _unique_block_marks(
    blocks: list[tuple[str, tuple[int, ...]]],
    marks: tuple[PdfMarkedContentTag, ...],
) -> tuple[TaggedBlockEvidence, ...]:
    use_counts = Counter(mcid for _, block in blocks for mcid in block)
    by_mark: dict[int, list[PdfMarkedContentTag]] = defaultdict(list)
    for tag in marks:
        if use_counts[tag.mcid] == 1 and tag.artifact_type is None:
            by_mark[tag.mcid].append(tag)
    return tuple(
        (block_id, tuple(tag for mcid in block for tag in by_mark[mcid]))
        for block_id, block in blocks
        if all(by_mark[mcid] for mcid in block)
    )


class _DecodedLinesPdfBackend(ThreadedDoclingParseDocumentBackend):
    def iter_pages(self) -> Iterator[ThreadedDoclingParsePageBackend]:
        self.source_line_pages: dict[int, tuple[TextCell, ...]] = {}
        for page in super().iter_pages():
            decoded = page.get_segmented_page()
            if decoded is not None:
                self.source_line_pages[page.page_no] = tuple(decoded.textline_cells)
            yield page


class TaggedScopePdfBackend(_DecodedLinesPdfBackend):
    """Capture tag links before the existing threaded page decoder is released."""

    def iter_pages(self) -> Iterator[ThreadedDoclingParsePageBackend]:
        annotations = self.parser.get_annotations(self.doc_key)
        structure = annotations.structure if annotations is not None else None
        rows_by_page: dict[int, list[TaggedRow]] = defaultdict(list)
        if structure is not None:
            for row in tagged_rows(structure):
                rows_by_page[row.page].append(row)
        cells_by_page, paragraphs_by_page, table_mcids_by_page = _tagged_block_ids(structure)
        self.tagged_cell_pages: dict[int, tuple[TaggedBlockEvidence, ...]] = {}
        self.tagged_paragraph_pages: dict[int, tuple[TaggedBlockEvidence, ...]] = {}
        self.tagged_paragraph_glyph_pages: dict[int, TaggedParagraphGlyphPage] = {}
        self.tagged_scope_pages: list[
            tuple[int, tuple[TaggedRow, ...], tuple[PdfMarkedContentTag, ...]]
        ] = []
        for page in super().iter_pages():
            number = page._result.page_number
            rows = rows_by_page.get(number)
            cells = cells_by_page.get(number, [])
            paragraphs = paragraphs_by_page.get(number, [])
            if rows or cells or paragraphs:
                marks = tuple(page._result.get_marked_content())
                if rows:
                    wanted = {
                        mcid for row in rows for mcid in (*row.header_mcids, *row.value_mcids)
                    }
                    tags = tuple(tag for tag in marks if tag.mcid in wanted)
                    self.tagged_scope_pages.append((number, tuple(rows), tags))
                if cells:
                    self.tagged_cell_pages[number] = _unique_block_marks(cells, marks)
                if paragraphs:
                    self.tagged_paragraph_pages[number] = _unique_block_marks(paragraphs, marks)
                    # Keep all observed marks for whole-item positive ownership. The
                    # strict block/partition reader above still requires every MCID.
                    self.tagged_paragraph_glyph_pages[number] = TaggedParagraphGlyphPage(
                        tuple(paragraphs),
                        marks,
                        frozenset(table_mcids_by_page.get(number, ())),
                    )
            yield page


def _same_visible_text(glyphs: list[str], text: str) -> bool:
    return "".join("".join(glyphs).split()) == "".join(text.split())


def _mark_item_hits(
    tag: PdfMarkedContentTag,
    items: dict[str, _LayoutItem],
    *,
    page: int | None = None,
) -> tuple[str, ...]:
    if tag.rect is None:
        return ()
    bounds = tag.rect.to_bounding_box()
    x = (bounds.l + bounds.r) / 2
    hits: list[str] = []
    for key, item in items.items():
        regions = item.regions[:1] if page is None else item.regions
        for region in regions:
            if page is not None and region.page_number != page:
                continue
            bbox = bounds.to_top_left_origin(region.page_height)
            y = (bbox.t + bbox.b) / 2
            if region.left <= x <= region.right and region.top <= y <= region.bottom:
                hits.append(key)
                break
    return tuple(hits)


def _whole_nodes(
    mcids: tuple[int, ...],
    tags: tuple[PdfMarkedContentTag, ...],
    items: dict[str, _LayoutItem],
) -> tuple[str, ...]:
    text_by_node: dict[str, list[str]] = defaultdict(list)
    cell_tags = sorted((tag for tag in tags if tag.mcid in mcids), key=lambda tag: tag.index)
    for tag in cell_tags:
        if not tag.text.strip():
            continue
        hits = _mark_item_hits(tag, items)
        if len(hits) != 1:
            return ()
        text_by_node[hits[0]].append(tag.text)
    if any(
        not _same_visible_text(text, items[node_id].text) for node_id, text in text_by_node.items()
    ):
        return ()
    return tuple(text_by_node)


def tagged_header_edges(
    tagged_scope_pages: tuple[
        tuple[int, tuple[TaggedRow, ...], tuple[PdfMarkedContentTag, ...]], ...
    ],
    items: tuple[_LayoutItem, ...],
    nodes: tuple[DocumentNode, ...],
    representation_id: str,
) -> tuple[DocumentEdge, ...]:
    if not tagged_scope_pages:
        return ()
    scopes: list[tuple[TaggedRow, str, tuple[str, ...]]] = []
    for page, rows, tags in tagged_scope_pages:
        page_items = {
            node.id: item
            for item, node in zip(items, nodes, strict=True)
            if node.node_type == "paragraph"
            and len(item.regions) == 1
            and item.regions[0].page_number == page
            and item.source_item_key is not None
        }
        observed_mcids = {tag.mcid for tag in tags}
        for row in rows:
            # Require the complete header. A known value fragment can own a
            # header dependency even when another value reference has no glyphs.
            if not observed_mcids.issuperset(row.header_mcids):
                continue
            headers = _whole_nodes(row.header_mcids, tags, page_items)
            values = _whole_nodes(row.value_mcids, tags, page_items)
            if len(headers) > 1 and len(values) == 1 and values[0] not in headers:
                scopes.append((row, values[0], headers))
    focus_counts = Counter(value for _, value, _ in scopes)
    edges: list[DocumentEdge] = []
    for row, value, headers in scopes:
        if focus_counts[value] != 1:
            continue
        for header in headers:
            edges.append(
                DocumentEdge(
                    id=f"deg_{representation_id.removeprefix('rep_')}_tagged_header_{len(edges):04d}",
                    representation_id=representation_id,
                    from_node_id=value,
                    to_node_id=header,
                    edge_type=PDF_TAGGED_ROW_HEADER_EDGE,
                    provenance_kind=DocumentEdgeProvenanceKind.PARSER,
                    provenance_id=f"docling_tagged_row_v1:page_{row.page}:object_{row.object_id}",
                )
            )
    return tuple(edges)


type TaggedTableRows = tuple[tuple[int, ...], ...]
type TaggedTablePage = tuple[int, TaggedTableRows, tuple[PdfMarkedContentTag, ...]]


def tagged_table_rows(structure: PdfStructure) -> Iterator[tuple[int, TaggedTableRows]]:
    """Read simple rectangular tables with explicit, distinct marked cells."""

    if not structure.marked:
        return
    for table in structure.iter_elements():
        if _standard_role(structure, table) != "Table":
            continue
        rows: list[tuple[PdfMarkedContentRef, ...]] = []
        for row in table.kids:
            if not isinstance(row, PdfStructureElement) or _standard_role(structure, row) != "TR":
                break
            refs: list[PdfMarkedContentRef] = []
            for cell in row.kids:
                if (
                    not isinstance(cell, PdfStructureElement)
                    or _standard_role(structure, cell) not in ({"TH"} if not rows else {"TH", "TD"})
                    or any(
                        cell.attributes.get("/Table", {}).get(span, 1) != 1
                        for span in ("/RowSpan", "/ColSpan")
                    )
                ):
                    break
                found = tuple(_cell_refs(cell))
                if len(found) != 1:
                    break
                refs.append(found[0])
            if len(refs) != len(row.kids) or not refs or (rows and len(refs) != len(rows[0])):
                break
            rows.append(tuple(refs))
        if len(rows) != len(table.kids) or len(rows) < 2:
            continue
        pages = {ref.page_no for row in rows for ref in row}
        mcids = tuple(tuple(ref.mcid for ref in row) for row in rows)
        distinct = {mcid for row in mcids for mcid in row}
        if len(pages) == 1 and len(distinct) == len(rows) * len(rows[0]):
            (page,) = pages
            if page is not None and page > 0:
                yield page, mcids


class TaggedTablePdfBackend(_DecodedLinesPdfBackend):
    """Capture table evidence from the same decoder before Docling releases a page."""

    def iter_pages(self) -> Iterator[ThreadedDoclingParsePageBackend]:
        annotations = self.parser.get_annotations(self.doc_key)
        structure = annotations.structure if annotations is not None else None
        grids: dict[int, list[TaggedTableRows]] = defaultdict(list)
        if structure is not None:
            for number, rows in tagged_table_rows(structure):
                grids[number].append(rows)
        self.tagged_table_pages: list[TaggedTablePage] = []
        for page in super().iter_pages():
            number = page.page_no
            if number in grids:
                marks = page._result.get_marked_content()
                for rows in grids[number]:
                    wanted = {mcid for row in rows for mcid in row}
                    self.tagged_table_pages.append(
                        (number, rows, tuple(mark for mark in marks if mark.mcid in wanted))
                    )
            yield page
