"""Production ownership of one source-exact half-open range."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Self

from kotekomi_domain import (
    DocumentReference,
    DocumentReferenceKind,
    DocumentRepresentationBundle,
    EvidenceTarget,
)
from pydantic import BaseModel, ConfigDict, Field, model_validator


class SourceRange(BaseModel):
    """One source-exact half-open range bound to its own text."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    start: Annotated[int, Field(ge=0)]
    end: Annotated[int, Field(gt=0)]
    text: Annotated[str, Field(min_length=1)]

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.end - self.start != len(self.text):
            raise ValueError("Source range does not match its text length.")
        return self


class PredicateArgumentRole(BaseModel):
    """One role candidate bound to the original, unrenumbered parser tokens."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    label: str
    source_range: SourceRange
    token_ids: tuple[str, ...]


class SourceCitationMarker(BaseModel):
    """One exact local marker from a validated named/page/printed-label source link."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    reference_id: Annotated[str, Field(pattern=r"^drf_[A-Za-z0-9][A-Za-z0-9_-]*$")]
    reference_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    source_range: SourceRange


def document_reference_sha256(reference: DocumentReference) -> str:
    """Pin the exact existing source record, not a newly derived relation."""
    return hashlib.sha256(
        json.dumps(
            reference.model_dump(mode="json"),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


def citation_markers_for_evidence(
    bundle: DocumentRepresentationBundle, target: EvidenceTarget
) -> tuple[SourceCitationMarker, ...]:
    """Carry only fully contained exact native markers; no semantic target assertion."""
    if (
        target.representation_id != bundle.representation.id
        or target.document_id != bundle.representation.document_id
        or len(target.node_ids) != 1
    ):
        raise ValueError("Citation marker EvidenceTarget belongs to another source scope.")
    node = next((node for node in bundle.nodes if node.id == target.node_ids[0]), None)
    view = next((view for view in bundle.text_views if view.id == target.text_view_id), None)
    if (
        node is None
        or view is None
        or node.text_view_id != view.id
        or view.content_digest != target.text_view_digest
        or not node.start_char <= target.start_char < target.end_char <= node.end_char
        or view.text[target.start_char : target.end_char] != target.exact_text
    ):
        raise ValueError("Citation marker EvidenceTarget does not match exact Source.")
    markers: list[SourceCitationMarker] = []
    for reference in bundle.references:
        if (
            reference.kind is not DocumentReferenceKind.CITATION
            or reference.pdf_native_evidence is None
            or reference.marker_node_id != node.id
            or not target.start_char
            <= reference.marker_start_char
            < reference.marker_end_char
            <= target.end_char
        ):
            continue
        start, end = (
            reference.marker_start_char - target.start_char,
            reference.marker_end_char - target.start_char,
        )
        if target.exact_text[start:end] != reference.marker_text:
            raise ValueError("Citation marker does not match exact source segment.")
        digest = document_reference_sha256(reference)
        markers.append(
            SourceCitationMarker(
                reference_id=reference.id,
                reference_sha256=digest,
                source_range=SourceRange(start=start, end=end, text=reference.marker_text),
            )
        )
    return tuple(
        sorted(
            markers,
            key=lambda item: (item.source_range.start, item.source_range.end, item.reference_id),
        )
    )
