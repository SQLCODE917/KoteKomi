"""Keep the selected subject and its exact name separate from identity decisions."""

from collections.abc import Iterable
from itertools import pairwise

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange

_HONORIFICS = frozenset({"mr", "mrs", "ms", "mx", "miss", "dr", "prof"})


def is_honorific(token: EventEntityLinguisticToken) -> bool:
    return (
        token.dependency_relation == "nmod:desc"
        and token.part_of_speech in {"PROPN", "NOUN"}
        and token.text.casefold().removesuffix(".") in _HONORIFICS
    )


def name_after_honorific(
    subject: SourceRange, tokens: Iterable[EventEntityLinguisticToken]
) -> SourceRange | None:
    """Return only a complete proper name attached to one adjacent prefix."""
    words = sorted(
        (t for t in tokens if t.start < subject.end and subject.start < t.end),
        key=lambda t: t.start,
    )
    if len(words) < 2 or not is_honorific(words[0]):
        return None
    title, head, *rest = words
    if (
        title.start != subject.start
        or words[-1].end != subject.end
        or title.head_token_id != head.token_id
        or head.dependency_relation not in {"nsubj", "nsubj:pass"}
        or any(t.part_of_speech != "PROPN" for t in words[1:])
        or any(
            t.dependency_relation not in {"flat", "compound"} or t.head_token_id != head.token_id
            for t in rest
        )
        or any(
            t.sentence_id != head.sentence_id
            or subject.text[t.start - subject.start : t.end - subject.start] != t.text
            for t in words
        )
        or any(
            not subject.text[a.end - subject.start : b.start - subject.start].isspace()
            for a, b in pairwise(words)
        )
    ):
        return None
    return SourceRange(
        start=head.start, end=subject.end, text=subject.text[head.start - subject.start :]
    )
