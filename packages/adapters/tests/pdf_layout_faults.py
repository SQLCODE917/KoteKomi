# pyright: reportPrivateUsage=false

"""Source-conserving assembly faults used by real PDF fixture tests."""

from collections import Counter
from dataclasses import replace
from re import Pattern

from kotekomi_adapters.docling_pdf_parser import (
    _LayoutItem,
    _LayoutRegion,
    _partition_exact_source_spans,
    _rendered_layout_item_text,
    _unique_source_span,
)


def source_covering_items(
    items: tuple[_LayoutItem, ...], source: dict[str, tuple[Pattern[str], _LayoutRegion]]
) -> tuple[_LayoutItem, ...]:
    """Require one full geometry-backed source cover with no unrelated text."""
    selected: list[_LayoutItem] = []
    covered: Counter[str] = Counter()
    for item in items:
        rendered = replace(item, text=_rendered_layout_item_text(item), marker=None)
        matches = {
            text: span
            for text, (pattern, region) in source.items()
            if (span := _unique_source_span(rendered, pattern, region)) is not None
        }
        if not matches:
            continue
        parts = _partition_exact_source_spans(rendered, list(matches.values()))
        assert parts[0] is not rendered, "Fault input would consume unrelated native text"
        selected.append(item)
        covered.update(matches.keys())
    assert covered == Counter(source.keys()), "Fault input must cover each exact source once"
    return tuple(selected)


def merge_source_lines(
    prototype: _LayoutItem,
    lines: tuple[_LayoutItem, ...],
    *,
    native_marker: bool = False,
    separate_regions: bool = False,
) -> _LayoutItem:
    regions = tuple(line.regions[0] for line in lines)
    region = replace(
        regions[0],
        left=min(box.left for box in regions),
        right=max(box.right for box in regions),
        top=min(box.top for box in regions),
        bottom=max(box.bottom for box in regions),
    )
    text = " ".join(line.text for line in lines)
    marker = None
    if native_marker:
        marker, _, text = text.partition(" ")
    return replace(
        prototype,
        text=text,
        regions=regions if separate_regions else (region,),
        marker=marker,
        heading_level=None,
        node_type="list_item" if native_marker else "paragraph",
    )
