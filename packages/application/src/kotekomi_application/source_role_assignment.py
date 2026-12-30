"""Source-native role assignment candidate; qualification remains HP10 authority."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.event_entity_connections import EventEntityLinguisticEvidence
from kotekomi_application.predicate_argument_receipt import (
    CORE_PREDICATE_ROLES,
    PredicateArgumentCandidate,
)
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.subject_names import exact_named_occurrence, named_descriptor_range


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
    leading_determiner: SourceRange | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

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
            *((self.leading_determiner,) if self.leading_determiner else ()),
        )

    @model_validator(mode="after")
    def validate_geometry(self) -> Self:
        if not _contains(self.source_role, self.description) or not _contains(
            self.description, self.title
        ):
            raise ValueError("Descriptor and title must lie in their exact specialist scope.")
        if self.organization is None:
            if self.title != self.description or self.leading_determiner is not None:
                raise ValueError("Unresolved organization cannot change the literal title.")
        elif (
            not _contains(self.description, self.organization)
            or self.title.end != self.description.end
            or self.organization.end >= self.title.start
            or self.description.text[
                self.organization.end - self.description.start : self.title.start
                - self.description.start
            ].strip()
        ):
            raise ValueError("Organization and title must retain disjoint exact source ranges.")
        elif self.leading_determiner is None:
            if self.organization.start != self.description.start:
                raise ValueError("Organization must begin at its exact descriptor boundary.")
        elif (
            not _contains(self.description, self.leading_determiner)
            or self.leading_determiner.start != self.description.start
            or self.leading_determiner.end >= self.organization.start
            or self.description.text[
                self.leading_determiner.end - self.description.start : self.organization.start
                - self.description.start
            ].strip()
        ):
            raise ValueError(
                "Leading determiner and organization must retain disjoint exact source ranges."
            )
        return self


def _contains(outer: SourceRange, inner: SourceRange) -> bool:
    return (
        outer.start <= inner.start < inner.end <= outer.end
        and outer.text[inner.start - outer.start : inner.end - outer.start] == inner.text
    )


def _leading_role_determiner(
    source: str,
    syntax: EventEntityLinguisticEvidence,
    description: SourceRange,
    organization: SourceRange,
    title: SourceRange,
) -> SourceRange | None:
    """Prove an exact native determiner of the same title modified by the organization."""
    prefix = tuple(
        token
        for token in syntax.tokens
        if description.start <= token.start < token.end <= organization.start
    )
    if len(prefix) != 1:
        return None
    (token,) = prefix
    if (
        token.start != description.start
        or token.part_of_speech != "DET"
        or token.dependency_relation != "det"
        or token.head_token_id is None
        or source[token.start : token.end] != token.text
        or not source[token.end : organization.start].isspace()
    ):
        return None
    head = next((t for t in syntax.tokens if t.token_id == token.head_token_id), None)
    binding = exact_named_occurrence(source, organization, syntax.tokens)
    if (
        head is None
        or head.sentence_id != token.sentence_id
        or not title.start <= head.start < head.end <= title.end
        or binding is None
        or binding[0].sentence_id != token.sentence_id
        or binding[0].head_token_id != head.token_id
        or binding[0].dependency_relation != "compound"
    ):
        return None
    return SourceRange(start=token.start, end=token.end, text=token.text)


def source_role_assignment_candidate(
    source: str,
    syntax: EventEntityLinguisticEvidence,
    candidates: tuple[PredicateArgumentCandidate, ...],
    name: SourceRange,
    organizations: tuple[SourceRange, ...],
    *,
    allow_leading_determiner: bool = False,
) -> RoleAssignmentEvidence | None:
    """Use a native core-role window and a parser named descriptor as evidence only."""
    description = named_descriptor_range(source, name, syntax.tokens)
    if description is None:
        return None
    matches = [
        (trace.id, receipt, role.source_range)
        for trace, receipt in candidates
        if receipt.source_segment_id == syntax.source_segment_id
        and receipt.source_text_sha256 == syntax.source_text_sha256
        and receipt.linguistic_trace_id == syntax.trace_id
        for frame in receipt.frames
        if frame.status == "complete"
        for role in frame.roles
        if role.label in CORE_PREDICATE_ROLES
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
    leading_determiner = None
    contained = tuple(org for org in organizations if _contains(description, org))
    # An independently identified organization at the exact descriptor boundary,
    # or following its verified native title determiner, may be separated. Other
    # forms retain the complete literal description without fabricated association.
    if len(contained) == 1:
        (proposed,) = contained
        suffix = source[proposed.end : description.end]
        remainder = suffix.lstrip()
        if remainder and len(suffix) > len(remainder):
            candidate_title = SourceRange(
                start=description.end - len(remainder), end=description.end, text=remainder
            )
            if allow_leading_determiner and proposed.start > description.start:
                leading_determiner = _leading_role_determiner(
                    source, syntax, description, proposed, candidate_title
                )
            if proposed.start == description.start or leading_determiner is not None:
                organization = proposed
                title = candidate_title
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
        leading_determiner=leading_determiner,
    )
