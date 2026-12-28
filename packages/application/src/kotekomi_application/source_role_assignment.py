"""Source-native role assignment candidate; qualification remains HP10 authority."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.event_entity_connections import EventEntityLinguisticEvidence
from kotekomi_application.predicate_argument_receipt import PredicateArgumentReceipt
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.subject_names import named_descriptor_range


class RoleAssignmentEvidence(BaseModel):
    """One exact role description, separately selected title and optional organization.

    A specialist role supplies source scope, not title semantics or an employer.
    The same packet is retained for held and qualified standing fact drafts.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["role assignment"] = "role assignment"
    source_text_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    linguistic_trace_id: Annotated[str, Field(pattern=r"^xst_[a-f0-9]{24}$")]
    predicate_argument_trace_id: Annotated[str, Field(pattern=r"^xst_[a-f0-9]{24}$")]
    native_model_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    native_raw_result_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    source_role: SourceRange
    description: SourceRange
    title: SourceRange
    organization: SourceRange | None = None

    @property
    def target(self) -> SourceRange:
        return self.organization or self.title

    @property
    def source_spans(self) -> tuple[SourceRange, ...]:
        return (
            self.source_role,
            self.description,
            self.title,
            *((self.organization,) if self.organization else ()),
        )

    @model_validator(mode="after")
    def validate_geometry(self) -> Self:
        if not _contains(self.source_role, self.description) or not _contains(
            self.description, self.title
        ):
            raise ValueError("Descriptor and title must lie in their exact specialist scope.")
        if self.organization is None:
            if self.title != self.description:
                raise ValueError("Unresolved organization cannot change the literal title.")
        elif (
            not _contains(self.description, self.organization)
            or self.organization.start != self.description.start
            or self.title.end != self.description.end
            or self.organization.end >= self.title.start
            or self.description.text[
                self.organization.end - self.description.start : self.title.start
                - self.description.start
            ].strip()
        ):
            raise ValueError("Organization and title must retain disjoint exact source ranges.")
        return self


def _contains(outer: SourceRange, inner: SourceRange) -> bool:
    return (
        outer.start <= inner.start < inner.end <= outer.end
        and outer.text[inner.start - outer.start : inner.end - outer.start] == inner.text
    )


def source_role_assignment_candidate(
    source: str,
    syntax: EventEntityLinguisticEvidence,
    candidates: tuple[tuple[str, PredicateArgumentReceipt], ...],
    name: SourceRange,
    organizations: tuple[SourceRange, ...],
) -> RoleAssignmentEvidence | None:
    """Use a native core-role window and a parser named descriptor as evidence only."""
    description = named_descriptor_range(source, name, syntax.tokens)
    if description is None:
        return None
    matches = [
        (trace_id, receipt, role.source_range)
        for trace_id, receipt in candidates
        if receipt.source_segment_id == syntax.source_segment_id
        and receipt.source_text_sha256 == syntax.source_text_sha256
        and receipt.linguistic_trace_id == syntax.trace_id
        for frame in receipt.frames
        if frame.status == "complete"
        for role in frame.roles
        if role.label in {"ARG0", "ARG1", "ARG2", "ARG3", "ARG4", "ARG5"}
        and _contains(role.source_range, description)
        and _contains(role.source_range, name)
    ]
    if not matches:
        return None
    # Multiple native frames may witness the same named descriptor. Use the
    # smallest exact scope; no provider argument number is a semantic role.
    trace_id, receipt, scope = min(
        matches,
        key=lambda match: (
            match[2].end - match[2].start,
            match[2].start,
            match[1].raw_result_sha256,
            match[0],
        ),
    )
    title = description
    organization = None
    contained = tuple(org for org in organizations if _contains(description, org))
    # Only an independently identified organization at the literal descriptor
    # boundary can be separated here. Other forms retain the complete literal
    # description, without fabricating an organizational association.
    if len(contained) == 1 and contained[0].start == description.start:
        proposed = contained[0]
        suffix = source[proposed.end : description.end]
        remainder = suffix.lstrip()
        if remainder and len(suffix) > len(remainder):
            organization = proposed
            title = SourceRange(
                start=description.end - len(remainder), end=description.end, text=remainder
            )
    return RoleAssignmentEvidence(
        source_text_sha256=syntax.source_text_sha256,
        linguistic_trace_id=syntax.trace_id,
        predicate_argument_trace_id=trace_id,
        native_model_fingerprint=receipt.model_fingerprint,
        native_raw_result_sha256=receipt.raw_result_sha256,
        source_role=scope,
        description=description,
        title=title,
        organization=organization,
    )
