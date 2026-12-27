"""Deterministic admission of source spans as proposed identity names."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from kotekomi_application.hybrid_mention_interpretation import (
    ContextualKind,
    DiscourseRole,
    MentionCandidate,
    MentionInterpretation,
    Referentiality,
)

_ADDRESS_TOKEN = re.compile(r"[\w.@:/?&=%+#-]", re.UNICODE)
_DOMAIN = re.compile(r"(?:[\w-]+\.)+[A-Za-z]{2,}(?:\b|/)")
_APPOSITIVE_SEPARATOR = re.compile(r"\s*,\s*")


class SourceNameAdmissionReason(StrEnum):
    """Why one interpreted mention can or cannot name a proposed identity."""

    EXACT_NAME = "exact_name"
    APPOSITIVE_ROLE = "appositive_role"
    COMPOSITE_PERSON_SPAN = "composite_person_span"
    ADDRESS_FRAGMENT = "address_fragment"


@dataclass(frozen=True)
class InterpretedSourceMention:
    """The interpretation fields consumed by source-name admission."""

    candidate_id: str
    source_segment_id: str
    start: int
    end: int
    text: str
    referentiality: Referentiality
    contextual_kind: ContextualKind
    discourse_role: DiscourseRole


def interpreted_source_mentions(
    candidates: tuple[MentionCandidate, ...],
    interpretations: tuple[MentionInterpretation, ...],
) -> tuple[InterpretedSourceMention, ...]:
    """One source-name interpretation per exact candidate; ambiguity remains unavailable."""
    by_candidate: dict[str, list[MentionInterpretation]] = {}
    for interpretation in interpretations:
        by_candidate.setdefault(interpretation.candidate_id, []).append(interpretation)
    return tuple(
        InterpretedSourceMention(
            candidate_id=candidate.id,
            source_segment_id=candidate.source_segment_id,
            start=candidate.start,
            end=candidate.end,
            text=candidate.text,
            referentiality=records[0].referentiality,
            contextual_kind=records[0].contextual_kind,
            discourse_role=records[0].discourse_role,
        )
        for candidate in candidates
        if len(records := by_candidate.get(candidate.id, [])) == 1
    )


@dataclass(frozen=True)
class SourceNameAdmission:
    """One deterministic decision before an Actor or Organization proposal."""

    admitted: bool
    reason: SourceNameAdmissionReason


def evaluate_source_name_admission(
    *,
    source_text: str,
    candidate: InterpretedSourceMention,
    mentions: tuple[InterpretedSourceMention, ...],
) -> SourceNameAdmission:
    """Hold address fragments and bare person titles before identity proposal."""
    if (
        candidate.end <= candidate.start
        or candidate.end > len(source_text)
        or source_text[candidate.start : candidate.end] != candidate.text
    ):
        raise ValueError("Source-name candidate does not match authoritative characters.")
    if any(
        item.source_segment_id == candidate.source_segment_id
        and (
            item.end <= item.start
            or item.end > len(source_text)
            or source_text[item.start : item.end] != item.text
        )
        for item in mentions
    ):
        raise ValueError("Source-name context contains an invalid mention range.")
    if _embedded_in_address(source_text, candidate.start, candidate.end):
        return SourceNameAdmission(False, SourceNameAdmissionReason.ADDRESS_FRAGMENT)
    if _contains_person_name_with_comma_suffix(source_text, candidate, mentions):
        return SourceNameAdmission(False, SourceNameAdmissionReason.COMPOSITE_PERSON_SPAN)
    if _is_appositive_person_role(source_text, candidate, mentions):
        return SourceNameAdmission(False, SourceNameAdmissionReason.APPOSITIVE_ROLE)
    return SourceNameAdmission(True, SourceNameAdmissionReason.EXACT_NAME)


def _embedded_in_address(source_text: str, start: int, end: int) -> bool:
    token_start = start
    while token_start > 0 and _ADDRESS_TOKEN.fullmatch(source_text[token_start - 1]):
        token_start -= 1
    token_end = end
    while token_end < len(source_text) and _ADDRESS_TOKEN.fullmatch(source_text[token_end]):
        token_end += 1
    envelope = source_text[token_start:token_end].rstrip(".,;:!?")
    return "@" in envelope or "://" in envelope or _DOMAIN.fullmatch(envelope) is not None


def _is_appositive_person_role(
    source_text: str,
    candidate: InterpretedSourceMention,
    mentions: tuple[InterpretedSourceMention, ...],
) -> bool:
    if (
        candidate.contextual_kind is not ContextualKind.PERSON
        or candidate.discourse_role is not DiscourseRole.MODIFIER
    ):
        return False
    for preceding in mentions:
        if (
            preceding.candidate_id == candidate.candidate_id
            or preceding.source_segment_id != candidate.source_segment_id
            or preceding.end > candidate.start
            or preceding.referentiality is not Referentiality.SPECIFIC_ENTITY
            or preceding.contextual_kind is not ContextualKind.PERSON
        ):
            continue
        if _APPOSITIVE_SEPARATOR.fullmatch(source_text[preceding.end : candidate.start]):
            return True
    return False


def _contains_person_name_with_comma_suffix(
    source_text: str,
    candidate: InterpretedSourceMention,
    mentions: tuple[InterpretedSourceMention, ...],
) -> bool:
    if (
        candidate.referentiality is not Referentiality.SPECIFIC_ENTITY
        or candidate.contextual_kind is not ContextualKind.PERSON
    ):
        return False
    return any(
        item.candidate_id != candidate.candidate_id
        and item.source_segment_id == candidate.source_segment_id
        and item.start == candidate.start
        and item.end < candidate.end
        and item.referentiality is Referentiality.SPECIFIC_ENTITY
        and item.contextual_kind is ContextualKind.PERSON
        and _APPOSITIVE_SEPARATOR.match(source_text[item.end : candidate.end]) is not None
        for item in mentions
    )
