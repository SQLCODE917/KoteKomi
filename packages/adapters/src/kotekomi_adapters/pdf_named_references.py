"""Project PDF-authored named citations into existing source DocumentReferences.

QPDF owns native link objects; PDFium owns visible marker text. No link target
is fetched, no text is removed, and a PDF rectangle alone is never a target.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import tempfile
from collections import Counter
from dataclasses import dataclass
from io import BytesIO
from typing import cast

from kotekomi_domain import (
    DocumentNode,
    DocumentReference,
    DocumentReferenceKind,
    PdfNamedReferenceEvidence,
    PdfTargetUriEvidence,
    SourceRegion,
    TextView,
)
from kotekomi_domain.models import (
    JsonValue,
    bind_pdf_named_citation,
    pdf_native_text_binding,
    supported_pdf_uri,
)


@dataclass(frozen=True)
class NativeNamedLink:
    annotation_object: str
    struct_parent: int | None
    source_page_object: str
    source_page_number: int
    rectangle: tuple[float, float, float, float]
    marker: str
    destination_name: str
    destination_page_object: str
    destination_page_number: int
    destination_xyz: tuple[float, float, float]

    def diagnostic(self, reason: str) -> dict[str, JsonValue]:
        return {
            "annotation_object": self.annotation_object,
            "struct_parent": self.struct_parent,
            "source_page_object": self.source_page_object,
            "source_page_number": self.source_page_number,
            "rectangle": list(self.rectangle),
            "marker": self.marker,
            "destination_name": self.destination_name,
            "destination_page_object": self.destination_page_object,
            "destination_page_number": self.destination_page_number,
            "destination_xyz": list(self.destination_xyz),
            "reason": reason,
        }


@dataclass(frozen=True)
class NativeUriLink:
    annotation_object: str
    struct_parent: int | None
    source_page_object: str
    source_page_number: int
    rectangle: tuple[float, float, float, float]
    visible_text: str
    uri: str


@dataclass(frozen=True)
class NativeNamedLinkCapture:
    source_sha256: str
    links: tuple[NativeNamedLink, ...] = ()
    held: tuple[dict[str, JsonValue], ...] = ()
    external_links: int = 0
    unavailable: bool = False
    uri_links: tuple[NativeUriLink, ...] = ()


def _dictionary(value: object) -> dict[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _items(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def _numbers(value: list[object], size: int) -> tuple[float, ...] | None:
    if len(value) != size or any(type(item) not in (int, float) for item in value):
        return None
    numbers = tuple(float(cast(int | float, item)) for item in value)
    return numbers if all(math.isfinite(item) for item in numbers) else None


def capture_pdf_named_links(raw_bytes: bytes, qpdf_executable: str) -> NativeNamedLinkCapture:
    import pypdfium2 as pdfium  # pyright: ignore[reportMissingTypeStubs]

    digest = hashlib.sha256(raw_bytes).hexdigest()
    try:
        with tempfile.NamedTemporaryFile(suffix=".pdf") as source:
            source.write(raw_bytes)
            source.flush()
            completed = subprocess.run(
                (
                    qpdf_executable,
                    "--warning-exit-0",
                    "--json",
                    "--json-key=pages",
                    "--json-key=qpdf",
                    source.name,
                ),
                check=True,
                capture_output=True,
                timeout=60,
            )
        payload = _dictionary(json.loads(completed.stdout))
        qpdf = _items(payload.get("qpdf"))
        if len(qpdf) != 2:
            raise ValueError("QPDF object inventory unavailable.")
        objects = _dictionary(qpdf[1])

        def dereference(value: object) -> object:
            if isinstance(value, str) and value.endswith(" R"):
                return _dictionary(objects.get(f"obj:{value}")).get("value")
            return value

        pages = {
            str(page["object"]): int(cast(int, page["pageposfrom1"]))
            for item in _items(payload.get("pages"))
            if (page := _dictionary(item)) and "object" in page and "pageposfrom1" in page
        }
        catalog = next(
            (
                _dictionary(_dictionary(item).get("value"))
                for item in objects.values()
                if _dictionary(_dictionary(item).get("value")).get("/Type") == "/Catalog"
            ),
            _dictionary(None),
        )
        destinations = _dictionary(dereference(catalog.get("/Dests")))
        if not pages or not catalog:
            raise ValueError("QPDF page or catalog inventory unavailable.")
        links: list[NativeNamedLink] = []
        held: list[dict[str, JsonValue]] = []
        external = 0
        uri_links: list[NativeUriLink] = []
        document = pdfium.PdfDocument(BytesIO(raw_bytes))
        try:
            for page_ref, page_number in sorted(pages.items(), key=lambda item: item[1]):
                annotations = _items(dereference(_dictionary(dereference(page_ref)).get("/Annots")))
                if not annotations:
                    continue
                page = document[page_number - 1]
                try:
                    text_page = page.get_textpage()
                    supported_page = page.get_rotation() == 0 and tuple(page.get_bbox()[:2]) == (
                        0.0,
                        0.0,
                    )
                    width, height = page.get_size()
                    try:
                        for annotation_ref in annotations:
                            annotation = _dictionary(dereference(annotation_ref))
                            if annotation.get("/Subtype") != "/Link":
                                continue
                            rectangle = _numbers(_items(annotation.get("/Rect")), 4)
                            raw_parent = annotation.get("/StructParent")
                            parent = (
                                raw_parent if type(raw_parent) is int and raw_parent >= 0 else None
                            )
                            valid_rectangle = (
                                rectangle is not None
                                and 0 <= rectangle[0] < rectangle[2] <= width
                                and 0 <= rectangle[1] < rectangle[3] <= height
                            )
                            if "/Dest" not in annotation:
                                action = _dictionary(dereference(annotation.get("/A")))
                                if action.get("/S") == "/URI":
                                    external += 1
                                    raw_uri = action.get("/URI")
                                    if (
                                        isinstance(annotation_ref, str)
                                        and isinstance(raw_uri, str)
                                        and raw_uri.startswith("u:")
                                        and supported_pdf_uri(raw_uri[2:])
                                        and supported_page
                                        and valid_rectangle
                                        and rectangle is not None
                                    ):
                                        left, bottom, right, top = rectangle
                                        visible = text_page.get_text_bounded(  # pyright: ignore[reportUnknownMemberType]
                                            left, bottom, right, top
                                        ).strip()
                                        uri_links.append(
                                            NativeUriLink(
                                                annotation_ref,
                                                parent,
                                                page_ref,
                                                page_number,
                                                (left, bottom, right, top),
                                                visible,
                                                raw_uri[2:],
                                            )
                                        )
                                continue
                            name = annotation.get("/Dest")
                            target = (
                                dereference(destinations.get(name))
                                if isinstance(name, str)
                                else None
                            )
                            if isinstance(target, dict):
                                target = dereference(cast(dict[str, object], target).get("/D"))
                            target_items = _items(target)
                            target_page = target_items[0] if len(target_items) == 5 else None
                            xyz = _numbers(target_items[2:], 3)
                            if (
                                not isinstance(annotation_ref, str)
                                or not isinstance(name, str)
                                or rectangle is None
                                or len(target_items) != 5
                                or target_items[1] != "/XYZ"
                                or not isinstance(target_page, str)
                                or target_page not in pages
                                or xyz is None
                                or not supported_page
                            ):
                                held.append(
                                    {
                                        "annotation_object": str(annotation_ref)
                                        if isinstance(annotation_ref, str)
                                        else None,
                                        "source_page_number": page_number,
                                        "destination_name": name if isinstance(name, str) else None,
                                        "rectangle": list(rectangle)
                                        if rectangle is not None
                                        else None,
                                        "reason": "unsupported_named_destination_or_geometry",
                                    }
                                )
                                continue
                            left, bottom, right, top = rectangle
                            if not valid_rectangle:
                                held.append(
                                    {
                                        "annotation_object": annotation_ref,
                                        "source_page_number": page_number,
                                        "destination_name": name,
                                        "rectangle": list(rectangle),
                                        "reason": "invalid_native_rectangle",
                                    }
                                )
                                continue
                            marker = text_page.get_text_bounded(  # pyright: ignore[reportUnknownMemberType]
                                left, bottom, right, top
                            ).strip()
                            links.append(
                                NativeNamedLink(
                                    annotation_ref,
                                    parent,
                                    page_ref,
                                    page_number,
                                    (left, bottom, right, top),
                                    marker,
                                    name,
                                    target_page,
                                    pages[target_page],
                                    cast(tuple[float, float, float], xyz),
                                )
                            )
                    finally:
                        text_page.close()
                finally:
                    page.close()
        finally:
            document.close()
        return NativeNamedLinkCapture(
            digest, tuple(links), tuple(held), external, uri_links=tuple(uri_links)
        )
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, IndexError, KeyError):
        # Native citation inventory is optional source enrichment, not authority
        # over already valid document text. Report unavailable rather than empty.
        return NativeNamedLinkCapture(digest, unavailable=True)


def _target_uri_links(
    capture: NativeNamedLinkCapture,
    target_ids: set[str],
    nodes: tuple[DocumentNode, ...],
    views: dict[str, str],
    regions: dict[str, SourceRegion],
) -> tuple[dict[str, tuple[PdfTargetUriEvidence, ...]], dict[str, JsonValue]]:
    grouped: dict[str, list[PdfTargetUriEvidence]] = {}
    unbound = other = 0
    for link in capture.uri_links:
        match = pdf_native_text_binding(
            link.visible_text, link.source_page_number, link.rectangle, nodes, views, regions
        )
        if match is None:
            unbound += 1
            continue
        node, region, start = match
        if node.id not in target_ids:
            other += 1
            continue
        grouped.setdefault(node.id, []).append(
            PdfTargetUriEvidence(
                annotation_object=link.annotation_object,
                struct_parent=link.struct_parent,
                source_page_object=link.source_page_object,
                source_page_number=link.source_page_number,
                native_rectangle=link.rectangle,
                source_region_id=region.id,
                source_start_char=start,
                source_end_char=start + len(link.visible_text),
                visible_text=link.visible_text,
                uri=link.uri,
            )
        )
    annotation_counts = Counter(x.annotation_object for group in grouped.values() for x in group)
    result: dict[str, tuple[PdfTargetUriEvidence, ...]] = {}
    ambiguous = 0
    for target, links in grouped.items():
        bound: list[PdfTargetUriEvidence] = []
        for link in links:
            if annotation_counts[link.annotation_object] != 1 or any(
                other is not link
                and link.source_start_char < other.source_end_char
                and other.source_start_char < link.source_end_char
                for other in links
            ):
                ambiguous += 1
                continue
            bound.append(link)
        result[target] = tuple(
            sorted(
                bound, key=lambda x: (x.source_start_char, x.source_end_char, x.annotation_object)
            )
        )
    return result, {
        "resolved_target_uri_annotations": sum(map(len, result.values())),
        "ambiguous_target_uri_annotations": ambiguous,
        "unbound_uri_annotations": unbound,
        "other_source_uri_annotations": other,
        "unsupported_uri_annotations": capture.external_links - len(capture.uri_links),
    }


def resolve_pdf_named_references(
    capture: NativeNamedLinkCapture,
    *,
    representation_id: str,
    representation_key: str,
    nodes: tuple[DocumentNode, ...],
    text_views: tuple[TextView, ...],
    source_regions: tuple[SourceRegion, ...],
    existing_reference_count: int,
) -> tuple[tuple[DocumentReference, ...], dict[str, JsonValue]]:
    """Admit only unique corroborated source-format bindings; retain held evidence."""
    views = {view.id: view.text for view in text_views}
    regions = {region.id: region for region in source_regions}
    references: list[DocumentReference] = []
    held = list(capture.held)
    markers = tuple(
        pdf_native_text_binding(
            link.marker, link.source_page_number, link.rectangle, nodes, views, regions
        )
        for link in capture.links
    )
    marker_counts = Counter((item[0].id, item[2]) for item in markers if item is not None)
    for link, marker_binding in zip(capture.links, markers, strict=True):
        if marker_binding is None:
            held.append(link.diagnostic("marker_source_geometry_not_unique"))
            continue
        if marker_counts[(marker_binding[0].id, marker_binding[2])] != 1:
            held.append(link.diagnostic("duplicate_native_marker_binding"))
            continue
        binding, reason = bind_pdf_named_citation(
            link.marker,
            link.destination_name,
            link.destination_page_number,
            marker_binding,
            nodes,
            views,
        )
        if binding is None:
            held.append(link.diagnostic(reason))
            continue
        marker_node, region, start = (
            binding.marker_node,
            binding.marker_region,
            binding.marker_start,
        )
        target, label = binding.target_node, binding.target_label
        end = start + len(link.marker)
        references.append(
            DocumentReference(
                id=f"drf_{representation_key}_{existing_reference_count + len(references) + 1:04d}",
                representation_id=representation_id,
                kind=DocumentReferenceKind.CITATION,
                marker_node_id=marker_node.id,
                target_node_id=target.id,
                marker_start_char=start,
                marker_end_char=end,
                marker_text=link.marker,
                pdf_native_evidence=PdfNamedReferenceEvidence(
                    source_sha256=capture.source_sha256,
                    annotation_object=link.annotation_object,
                    struct_parent=link.struct_parent,
                    source_page_object=link.source_page_object,
                    source_page_number=link.source_page_number,
                    native_rectangle=link.rectangle,
                    marker_region_id=region.id,
                    destination_name=link.destination_name,
                    destination_page_object=link.destination_page_object,
                    destination_page_number=link.destination_page_number,
                    destination_xyz=link.destination_xyz,
                    target_label_start_char=target.start_char,
                    target_label_end_char=target.start_char + len(label),
                    target_label_text=label,
                ),
            )
        )
    uris, uri_metrics = _target_uri_links(
        capture, {ref.target_node_id for ref in references}, nodes, views, regions
    )
    if uris:
        references = [
            ref.model_copy(
                update={
                    "pdf_native_evidence": PdfNamedReferenceEvidence.model_validate(
                        {
                            **native.model_dump(mode="python"),
                            "target_uri_links": uris.get(ref.target_node_id, ()),
                        }
                    )
                }
            )
            if (native := ref.pdf_native_evidence) is not None
            else ref
            for ref in references
        ]
    return tuple(references), {
        "capture_status": "unavailable" if capture.unavailable else "complete",
        "named_link_count": len(capture.links) + len(capture.held),
        "resolved_citation_count": len(references),
        "held_named_links": cast(list[JsonValue], held),
        "external_uri_annotations": capture.external_links,
        **uri_metrics,
    }
