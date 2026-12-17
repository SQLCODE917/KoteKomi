"""Shared parser inputs for candidate filtering and pool relaxation tests."""

from __future__ import annotations

import hashlib

from kotekomi_application import (
    EventEntityLinguisticToken,
    ParserConstituent,
    SourceRange,
    parser_constituent_id,
)

EVENT = "AHE-001"


def digest(source: str) -> str:
    return hashlib.sha256(source.encode()).hexdigest()


def token(
    token_id: str,
    text: str,
    start: int,
    end: int,
    head: str | None,
    deprel: str,
    pos: str,
    sentence_id: str = "s1",
) -> EventEntityLinguisticToken:
    return EventEntityLinguisticToken(
        token_id=token_id,
        sentence_id=sentence_id,
        text=text,
        start=start,
        end=end,
        lemma=text.casefold(),
        part_of_speech=pos,
        dependency_relation=deprel,
        head_token_id=head,
    )


def constituent(source: str, token_ids: tuple[str, ...], start: int, end: int) -> ParserConstituent:
    source_hash = digest(source)
    return ParserConstituent(
        constituent_id=parser_constituent_id(source_hash, start, end),
        event_id=EVENT,
        source_text_sha256=source_hash,
        constituent_range=SourceRange(start=start, end=end, text=source[start:end]),
        token_ids=token_ids,
    )


def trigger(source: str, start: int, end: int) -> SourceRange:
    return SourceRange(start=start, end=end, text=source[start:end])
