"""Bind explicit tagged PDF row headers to text already owned by Docling."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from docling.backend.docling_parse_backend import (
    ThreadedDoclingParseDocumentBackend,
    ThreadedDoclingParsePageBackend,
)
from docling_parse.pdf_parser import (
    PdfMarkedContentRef,
    PdfMarkedContentTag,
    PdfObjectRef,
    PdfStructureElement,
)
from kotekomi_application.context_planning import PDF_TAGGED_ROW_HEADER_EDGE
from kotekomi_domain import (
    DocumentEdge,
    DocumentEdgeProvenanceKind,
    DocumentNode,
    PdfExtractionPath,
)
from kotekomi_domain.models import (
    PdfLiteralUriDisplayEvidence,
    pdf_literal_uri_display_edge,
    pdf_tagged_blockquote_edge,
)

if TYPE_CHECKING:
    from docling_core.types.doc.page import TextCell
    from docling_parse.pdf_parser import PdfStructure

    from kotekomi_adapters.docling_pdf_parser import _LayoutItem
    from kotekomi_adapters.pdf_named_references import NativeNamedLinkCapture


@dataclass(frozen=True)
class TaggedRow:
    page: int
    object_id: str
    header_mcids: tuple[int, ...]
    value_mcids: tuple[int, ...]
    table_title: TaggedTableTitle | None = None


@dataclass(frozen=True)
class TaggedTableTitle:
    table_object_id: str
    header_object_id: str
    mcids: tuple[int, ...]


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

    element_ids = Counter(
        element.element_id for element in structure.iter_elements() if element.element_id
    )
    for table in structure.iter_elements():
        if _standard_role(structure, table) != "Table":
            continue
        title = _tagged_two_column_title(structure, table, element_ids)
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
                scoped_title = None
                if title is not None:
                    title_header, title_refs = title
                    title_mcids = tuple(dict.fromkeys(ref.mcid for ref in title_refs))
                    if (
                        title_header.element_id in refs
                        and element_ids[header.element_id] == 1
                        and {ref.page_no for ref in title_refs} == {page}
                        and set(title_mcids).isdisjoint((*hm, *vm))
                    ):
                        scoped_title = TaggedTableTitle(table.id, title_header.id, title_mcids)
                yield TaggedRow(page, row.id, hm, vm, scoped_title)


def _tagged_two_column_title(
    structure: PdfStructure, table: PdfStructureElement, element_ids: Counter[str]
) -> tuple[PdfStructureElement, tuple[PdfMarkedContentRef, ...]] | None:
    if not table.id or not table.kids:
        return None
    first = next((child for child in table.kids if isinstance(child, PdfStructureElement)), None)
    if (
        not isinstance(first, PdfStructureElement)
        or _standard_role(structure, first) != "TR"
        or len(first.kids) != 1
    ):
        return None
    header = first.kids[0]
    if not isinstance(header, PdfStructureElement):
        return None
    attrs = header.attributes.get("/Table", {})
    if (
        _standard_role(structure, header) != "TH"
        or not header.id
        or not header.element_id
        or element_ids[header.element_id] != 1
        or attrs.get("/Scope") != "/Column"
        or attrs.get("/ColSpan") != 2
        or attrs.get("/RowSpan", 1) != 1
    ):
        return None
    refs = tuple(_cell_refs(header))
    return (header, refs) if refs else None


@dataclass(frozen=True)
class TaggedUriLink:
    object_id: str
    mcids: tuple[int, ...]
    annotation_objects: tuple[str, ...]


def tagged_uri_links(structure: PdfStructure | None) -> dict[int, tuple[TaggedUriLink, ...]]:
    """Resolve authored Link marked-content and its explicit native annotation references."""
    result: dict[int, list[TaggedUriLink]] = defaultdict(list)
    if structure is None or not structure.marked:
        return {}
    for element in structure.iter_elements():
        if _standard_role(structure, element) != "Link" or not element.id:
            continue
        block = _block_mcids(element)
        refs = tuple(x for x in element.kids if isinstance(x, PdfObjectRef))
        if block is None or not refs:
            continue
        page, mcids = block
        if any(ref.page_no != page or ref.subtype != "/Link" for ref in refs):
            continue
        objects = tuple(f"{ref.obj} R" for ref in refs)
        if len(set(objects)) == len(objects):
            result[page].append(TaggedUriLink(element.id, mcids, objects))
    return {page: tuple(links) for page, links in result.items()}


@dataclass(frozen=True)
class TaggedParagraphGlyphPage:
    """Authored body MCID ownership and all observed marks on one page."""

    blocks: tuple[tuple[str, tuple[int, ...]], ...]
    marks: tuple[PdfMarkedContentTag, ...]
    table_mcids: frozenset[int] = frozenset[int]()
    quote_blocks: tuple[tuple[str, tuple[int, ...]], ...] = ()
    quote_excluded_mcids: frozenset[int] = frozenset[int]()
    uri_links: tuple[TaggedUriLink, ...] = ()


@dataclass(frozen=True)
class AuthoredBlockQuoteProof:
    object_id: str
    mcids: tuple[int, ...]
    visible_sha256: str


def _whole_visible_authored_items(
    items: tuple[_LayoutItem, ...],
    page: int,
    marks: tuple[PdfMarkedContentTag, ...],
    blocks: tuple[tuple[str, tuple[int, ...]], ...],
    excluded_mcids: frozenset[int],
    node_type: str,
) -> dict[int, tuple[str, tuple[int, ...], tuple[PdfMarkedContentTag, ...]]]:
    """One exact whole-item glyph owner for authored paragraph and quote evidence."""
    from kotekomi_adapters.docling_pdf_parser import _region_contains

    page_items = {
        str(index): item
        for index, item in enumerate(items)
        if any(region.page_number == page for region in item.regions)
    }
    candidates = {
        key: item
        for key, item in page_items.items()
        if item.node_type == node_type
        and item.extraction_path is PdfExtractionPath.EMBEDDED
        and len(item.regions) == 1
    }
    if not candidates or not blocks:
        return {}
    glyphs = tuple(mark for mark in marks if mark.text.strip())
    if (
        len({mark.index for mark in glyphs}) != len(glyphs)
        or any(mark.rect is None for mark in glyphs)
        or len({key for key, _ in blocks}) != len(blocks)
    ):
        return {}
    hits = {mark.index: _mark_item_hits(mark, page_items, page=page) for mark in glyphs}
    use_counts = Counter(mcid for _, mcids in blocks for mcid in mcids)
    matched: dict[int, tuple[str, tuple[int, ...], tuple[PdfMarkedContentTag, ...]]] = {}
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
        owners = [(block_id, mcids) for block_id, mcids in blocks if visible_mcids.issubset(mcids)]
        if len(owners) != 1:
            continue
        ((block_id, owner),) = owners
        if not excluded_mcids.isdisjoint(owner):
            continue
        if {mark.index for mark in glyphs if mark.mcid in owner} != {
            mark.index for mark in visible
        }:
            continue
        ordered = tuple(sorted(visible, key=lambda mark: mark.index))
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
            matched[int(key)] = (block_id, owner, ordered)
    return matched


def restore_authored_paragraphs(
    items: tuple[_LayoutItem, ...],
    pages: dict[int, TaggedParagraphGlyphPage],
) -> tuple[_LayoutItem, ...]:
    """Restore only whole visible items uniquely owned by authored, non-artifact P glyphs."""
    restored = {
        index
        for page, evidence in pages.items()
        for index in _whole_visible_authored_items(
            items, page, evidence.marks, evidence.blocks, evidence.table_mcids, "furniture"
        )
    }
    return tuple(
        replace(item, node_type="paragraph") if index in restored else item
        for index, item in enumerate(items)
    )


def bind_authored_blockquotes(
    items: tuple[_LayoutItem, ...],
    pages: dict[int, TaggedParagraphGlyphPage],
) -> tuple[_LayoutItem, ...]:
    """Keep unambiguous authored quote structure without changing paragraph text or type."""
    matches: dict[int, AuthoredBlockQuoteProof] = {}
    for page, evidence in pages.items():
        for index, (block_id, mcids, visible) in _whole_visible_authored_items(
            items,
            page,
            evidence.marks,
            evidence.quote_blocks,
            evidence.table_mcids | evidence.quote_excluded_mcids,
            "paragraph",
        ).items():
            digest = hashlib.sha256(
                json.dumps(
                    [mark.model_dump(mode="json") for mark in visible],
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
            matches[index] = AuthoredBlockQuoteProof(block_id, mcids, digest)
    return tuple(
        replace(item, authored_blockquote=matches[index]) if index in matches else item
        for index, item in enumerate(items)
    )


def tagged_literal_uri_display_edges(
    pages: dict[int, TaggedParagraphGlyphPage],
    items: tuple[_LayoutItem, ...],
    nodes: tuple[DocumentNode, ...],
    text: str,
    capture: NativeNamedLinkCapture,
) -> tuple[DocumentEdge, ...]:
    """Prove literal visible URI fragments through explicit Link/OBJREF glyph custody."""
    from urllib.parse import unquote

    links = {link.annotation_object: link for link in capture.uri_links}
    object_counts = Counter(link.annotation_object for link in capture.uri_links)
    edges: list[DocumentEdge] = []
    for page, evidence in pages.items():
        page_items = {
            str(index): item
            for index, item in enumerate(items)
            if any(region.page_number == page for region in item.regions)
        }
        use_counts = Counter(mcid for link in evidence.uri_links for mcid in link.mcids)
        uri_counts = Counter(ref for link in evidence.uri_links for ref in link.annotation_objects)
        glyphs = tuple(mark for mark in evidence.marks if mark.text.strip())
        if len({mark.index for mark in glyphs}) != len(glyphs):
            continue
        for link in evidence.uri_links:
            native = tuple(
                links[ref]
                for ref in link.annotation_objects
                if ref in links and object_counts[ref] == uri_counts[ref] == 1
            )
            if len(native) != len(link.annotation_objects) or not native:
                continue
            uri = native[0].uri
            if any(a.source_page_number != page or a.uri != uri for a in native):
                continue
            expected_display = {uri, unquote(uri)}
            if sum(len(a.visible_text) for a in native) not in {len(t) for t in expected_display}:
                continue
            visible = tuple(mark for mark in glyphs if mark.mcid in link.mcids)
            if not visible or any(
                mark.artifact_type is not None or mark.rect is None or use_counts[mark.mcid] != 1
                for mark in visible
            ):
                continue
            visible_indices = {mark.index for mark in visible}
            owners = {_mark_item_hits(mark, page_items, page=page) for mark in visible}
            if len(owners) != 1 or len(owner := next(iter(owners))) != 1:
                continue
            index = int(owner[0])
            item = items[index]
            node = nodes[index]
            if item.extraction_path is not PdfExtractionPath.EMBEDDED or len(item.regions) != 1:
                continue
            region = item.regions[0]
            # QPDF annotation identity, PDFium visible text and Docling glyph ownership
            # are separate authorities. Partition all Link glyphs by the exact authored
            # rectangles, without expanding a canonical region or guessing nearby text.
            groups: list[tuple[tuple[PdfMarkedContentTag, ...], str, str]] = []
            for annotation in native:
                left, bottom, right, top = annotation.rectangle
                group: list[PdfMarkedContentTag] = []
                for mark in glyphs:
                    if mark.rect is None:
                        continue
                    box = mark.rect.to_bounding_box().to_bottom_left_origin(region.page_height)
                    if (
                        left <= (box.l + box.r) / 2 <= right
                        and bottom <= (box.b + box.t) / 2 <= top
                    ):
                        group.append(mark)
                if not group or any(mark.index not in visible_indices for mark in group):
                    break
                # A different decoding of one glyph may be present in Docling;
                # exact source characters come from PDFium and its URI action.
                if len("".join("".join(m.text for m in group).split())) != len(
                    "".join(annotation.visible_text.split())
                ):
                    break
                groups.append((tuple(group), annotation.visible_text, annotation.annotation_object))
            if len(groups) != len(native) or Counter(
                m.index for group, _, _ in groups for m in group
            ) != Counter(m.index for m in visible):
                continue
            groups.sort(key=lambda group: min(m.index for m in group[0]))
            if "".join(part for _, part, _ in groups) not in expected_display:
                continue
            fragments: list[tuple[int, int]] = []
            node_text = text[node.start_char : node.end_char]
            for _, part, _ in groups:
                if not part or node_text.count(part) != 1:
                    break
                start = node.start_char + node_text.index(part)
                fragments.append((start, start + len(part)))
            if len(fragments) != len(groups):
                continue
            ordered = tuple(sorted(visible, key=lambda mark: mark.index))
            digest = hashlib.sha256(
                json.dumps(
                    [m.model_dump(mode="json") for m in ordered],
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
            try:
                proof = PdfLiteralUriDisplayEvidence(
                    source_sha256=capture.source_sha256,
                    page=page,
                    object_id=link.object_id,
                    mcids=link.mcids,
                    annotation_objects=tuple(ref for _, _, ref in groups),
                    fragments=tuple(fragments),
                    uri=uri,
                    visible_sha256=digest,
                )
                edges.append(pdf_literal_uri_display_edge(node, text, proof, capture.source_sha256))
            except ValueError:
                continue
    return tuple(edges)


def tagged_blockquote_edges(
    items: tuple[_LayoutItem, ...], nodes: tuple[DocumentNode, ...]
) -> tuple[DocumentEdge, ...]:
    return tuple(
        pdf_tagged_blockquote_edge(
            node, object_id=proof.object_id, mcids=proof.mcids, visible_sha256=proof.visible_sha256
        )
        for item, node in zip(items, nodes, strict=True)
        if (proof := item.authored_blockquote) is not None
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
) -> tuple[
    _BlockIdsByPage, _BlockIdsByPage, dict[int, set[int]], _BlockIdsByPage, dict[int, set[int]]
]:
    cells: _BlockIdsByPage = defaultdict(list)
    paragraphs: _BlockIdsByPage = defaultdict(list)
    table_mcids: dict[int, set[int]] = defaultdict(set)
    quotes: _BlockIdsByPage = defaultdict(list)
    quote_exclusions: dict[int, set[int]] = defaultdict(set)
    if structure is not None and structure.marked:
        for block in structure.iter_elements():
            role = _standard_role(structure, block)
            # Exclusion is exact source membership, not the stricter
            # single-page block eligibility required for table partitioning.
            if role in {"TH", "TD"}:
                for ref in _cell_refs(block):
                    if ref.page_no is not None and ref.page_no > 0:
                        table_mcids[ref.page_no].add(ref.mcid)
            if role == "BlockQuote":
                quote = _block_mcids(block)
                if block.id and re.fullmatch(r"[1-9][0-9]* [0-9]+", block.id) and quote:
                    page, mcids = quote
                    quotes[page].append((block.id, mcids))
                else:
                    # A page fragment of a multi-page or unidentified quote cannot
                    # certify a whole item (including an overlapping nested quote).
                    for ref in _cell_refs(block):
                        if ref.page_no is not None and ref.page_no > 0:
                            quote_exclusions[ref.page_no].add(ref.mcid)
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
    return cells, paragraphs, table_mcids, quotes, quote_exclusions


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
        cells_by_page, paragraphs_by_page, table_mcids_by_page, quotes, quote_exclusions = (
            _tagged_block_ids(structure)
        )
        uri_links_by_page = tagged_uri_links(structure)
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
            quote_blocks = quotes.get(number, [])
            uri_links = uri_links_by_page.get(number, ())
            if rows or cells or paragraphs or quote_blocks or uri_links:
                marks = tuple(page._result.get_marked_content())
                if rows:
                    wanted = {
                        mcid
                        for row in rows
                        for mcid in (
                            *row.header_mcids,
                            *row.value_mcids,
                            *(row.table_title.mcids if row.table_title else ()),
                        )
                    }
                    tags = tuple(tag for tag in marks if tag.mcid in wanted)
                    self.tagged_scope_pages.append((number, tuple(rows), tags))
                if cells:
                    self.tagged_cell_pages[number] = _unique_block_marks(cells, marks)
                if paragraphs:
                    self.tagged_paragraph_pages[number] = _unique_block_marks(paragraphs, marks)
                if paragraphs or quote_blocks or uri_links:
                    # Keep all observed marks once for whole-item positive ownership.
                    # The strict block/partition reader still requires every MCID.
                    self.tagged_paragraph_glyph_pages[number] = TaggedParagraphGlyphPage(
                        tuple(paragraphs),
                        marks,
                        frozenset(table_mcids_by_page.get(number, ())),
                        tuple(quote_blocks),
                        frozenset(quote_exclusions.get(number, ())),
                        uri_links,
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


def _fused_row_scope(
    row: TaggedRow,
    tags: tuple[PdfMarkedContentTag, ...],
    items: dict[str, _LayoutItem],
) -> tuple[str, str, str] | None:
    title = row.table_title
    if title is None:
        return None
    all_mcids = (*row.header_mcids, *row.value_mcids, *title.mcids)
    if not {tag.mcid for tag in tags}.issuperset(all_mcids):
        return None
    titles = _whole_nodes(title.mcids, tags, items)
    if len(titles) != 1:
        return None
    (title_id,) = titles
    if items[title_id].node_type != "heading":
        return None
    owned: set[str] = set()
    parts: list[str] = []
    intervals: list[tuple[int, int]] = []
    for mcids in (row.header_mcids, row.value_mcids):
        glyphs = sorted(
            (tag for tag in tags if tag.mcid in mcids and tag.text.strip()),
            key=lambda tag: tag.index,
        )
        if not glyphs:
            return None
        indices = [tag.index for tag in glyphs]
        if len(set(indices)) != len(indices):
            return None
        intervals.append((indices[0], indices[-1]))
        for glyph in glyphs:
            hits = _mark_item_hits(glyph, items)
            if len(hits) != 1:
                return None
            owned.add(hits[0])
        parts.append("".join("".join(tag.text for tag in glyphs).split()))
    if len(owned) != 1 or intervals[0][1] >= intervals[1][0]:
        return None
    (focus,) = owned
    if items[focus].node_type != "paragraph":
        return None
    text = items[focus].text
    visible = tuple(index for index, char in enumerate(text) if not char.isspace())
    if (
        focus == title_id
        or "".join(text[index] for index in visible) != "".join(parts)
        or not all(parts)
    ):
        return None
    split = len(parts[0])
    header_end, value_start = visible[split - 1] + 1, visible[split]
    if header_end >= value_start:
        return None
    # Local canonical character intervals, not a guessed split or a semantic claim.
    provenance = (
        f"docling_tagged_fused_row_v1:page_{row.page}:table_{title.table_object_id}"
        f":object_{row.object_id}:title_{title.header_object_id}"
        f":header_{visible[0]}_{header_end}:value_{value_start}_{visible[-1] + 1}"
        f":sha256_{hashlib.sha256(text.encode()).hexdigest()}"
    )
    return focus, title_id, provenance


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
    fused: list[tuple[str, str, str]] = []
    for page, rows, tags in tagged_scope_pages:
        source_items = {
            node.id: item
            for item, node in zip(items, nodes, strict=True)
            if len(item.regions) == 1
            and item.regions[0].page_number == page
            and item.source_item_key is not None
        }
        page_items = {
            node_id: item for node_id, item in source_items.items() if item.node_type == "paragraph"
        }
        observed_mcids = {tag.mcid for tag in tags}
        for row in rows:
            fused_scope = _fused_row_scope(row, tags, source_items)
            if fused_scope is not None:
                fused.append(fused_scope)
            # Require the complete header. A known value fragment can own a
            # header dependency even when another value reference has no glyphs.
            if not observed_mcids.issuperset(row.header_mcids):
                continue
            headers = _whole_nodes(row.header_mcids, tags, page_items)
            values = _whole_nodes(row.value_mcids, tags, page_items)
            if len(headers) > 1 and len(values) == 1 and values[0] not in headers:
                scopes.append((row, values[0], headers))
    focus_counts = Counter(value for _, value, _ in scopes)
    fused_counts = Counter(focus for focus, _, _ in fused)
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
    for focus, title, provenance in fused:
        if fused_counts[focus] == 1 and focus not in focus_counts:
            edges.append(
                DocumentEdge(
                    id=f"deg_{representation_id.removeprefix('rep_')}_tagged_header_{len(edges):04d}",
                    representation_id=representation_id,
                    from_node_id=focus,
                    to_node_id=title,
                    edge_type=PDF_TAGGED_ROW_HEADER_EDGE,
                    provenance_kind=DocumentEdgeProvenanceKind.PARSER,
                    provenance_id=provenance,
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
