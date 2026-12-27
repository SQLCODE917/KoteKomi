"""Project provider token intervals against one retained parser token sequence.

A parser sentence is a coordinate window, not semantic scope or publication authority.
Keep the entire original Source and linguistic trace for downstream judgment.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from itertools import groupby

from kotekomi_domain import EvidenceTarget

from kotekomi_application.event_entity_connections import (
    EventEntityLinguisticToken,
    validate_event_entity_linguistic_tokens,
)
from kotekomi_application.hybrid_document_references import (
    HybridReferencePreview,
    ReferenceDecision,
)
from kotekomi_application.source_ranges import SourceRange


@dataclass(frozen=True)
class ProjectedSourceRole:
    label: str
    source_range: SourceRange
    token_ids: tuple[str, ...]
    sentence_id: str
    source_text_sha256: str


@dataclass(frozen=True)
class SourceTokenWindow:
    source: SourceRange
    tokens: tuple[EventEntityLinguisticToken, ...]
    source_text_sha256: str

    @property
    def token_texts(self) -> tuple[str, ...]:
        return tuple(token.text for token in self.tokens)

    def bind_echo(self, echo: tuple[str, ...]) -> AlignedSourceTokenWindow:
        """Provider output must echo the exact submitted pretokenized sequence."""
        if echo != self.token_texts:
            raise ValueError("Provider token echo differs from the submitted Source window.")
        return AlignedSourceTokenWindow(self)


@dataclass(frozen=True)
class AlignedSourceTokenWindow:
    window: SourceTokenWindow

    def project_role(self, label: str, start: int, end: int) -> ProjectedSourceRole:
        """Map a half-open provider index interval, never its display string."""
        window = self.window
        if (
            type(start) is not int
            or type(end) is not int
            or not 0 <= start < end <= len(window.tokens)
        ):
            raise ValueError("Provider role interval is outside the exact token window.")
        if not label.strip():
            raise ValueError("Provider role label is empty.")
        selected = window.tokens[start:end]
        left, right = selected[0].start, selected[-1].end
        return ProjectedSourceRole(
            label=label,
            source_range=SourceRange(
                start=left,
                end=right,
                text=window.source.text[left - window.source.start : right - window.source.start],
            ),
            token_ids=tuple(token.token_id for token in selected),
            sentence_id=selected[0].sentence_id,
            source_text_sha256=window.source_text_sha256,
        )


def source_token_windows(
    source_text: str, tokens: tuple[EventEntityLinguisticToken, ...]
) -> tuple[SourceTokenWindow, ...]:
    """Keep original token IDs and coordinates; no text reconstruction or renumbering."""
    if not tokens:
        raise ValueError("Source token sequence is empty.")
    validate_event_entity_linguistic_tokens(tokens)
    if any(
        token.end > len(source_text) or source_text[token.start : token.end] != token.text
        for token in tokens
    ):
        raise ValueError("Source window tokens differ from retained Source.")
    if (
        source_text[: tokens[0].start].strip()
        or source_text[tokens[-1].end :].strip()
        or any(
            left.end > right.start or source_text[left.end : right.start].strip()
            for left, right in zip(tokens, tokens[1:], strict=False)
        )
    ):
        raise ValueError("Source window tokens do not cover the complete Source.")
    groups = tuple(
        tuple(group) for _, group in groupby(tokens, key=lambda token: token.sentence_id)
    )
    if len(groups) != len({token.sentence_id for token in tokens}):
        raise ValueError("Source window sentence tokens are interleaved.")
    digest = hashlib.sha256(source_text.encode()).hexdigest()
    return tuple(
        SourceTokenWindow(
            source=SourceRange(
                start=group[0].start,
                end=group[-1].end,
                text=source_text[group[0].start : group[-1].end],
            ),
            tokens=group,
            source_text_sha256=digest,
        )
        for group in groups
    )


@dataclass(frozen=True)
class RoleReferenceBinding:
    role: ProjectedSourceRole
    support_target_id: str
    decisions: tuple[ReferenceDecision, ...]


def bind_role_references(
    role: ProjectedSourceRole,
    support: EvidenceTarget,
    preview: HybridReferencePreview,
    *,
    support_target_id: str,
    reference_preview_id: str,
) -> RoleReferenceBinding:
    """Carry existing HP2 decisions by exact occurrence, including holds, without rejudging."""
    source = support.exact_text
    span = role.source_range
    if (
        support.id != support_target_id
        or preview.id != reference_preview_id
        or preview.representation_id != support.representation_id
        or support.end_char - support.start_char != len(source)
        or hashlib.sha256(source.encode()).hexdigest() != role.source_text_sha256
        or not 0 <= span.start < span.end <= len(source)
        or source[span.start : span.end] != span.text
    ):
        raise ValueError("Role Source range differs from its retained support or HP2 preview.")
    start, end = support.start_char + span.start, support.start_char + span.end
    decisions: list[ReferenceDecision] = []
    for decision in preview.reference_decisions:
        reference = decision.reference_span
        if (
            reference.representation_id != support.representation_id
            or reference.text_view_id != support.text_view_id
            or reference.node_id not in support.node_ids
            or reference.end_char <= start
            or reference.start_char >= end
        ):
            continue
        if not start <= reference.start_char < reference.end_char <= end or (
            source[
                reference.start_char - support.start_char : reference.end_char - support.start_char
            ]
            != reference.text
        ):
            raise ValueError("Role overlaps an incomplete or different HP2 Source occurrence.")
        decisions.append(decision)
    return RoleReferenceBinding(role, support.id, tuple(decisions))
