"""Keep the selected subject and its exact name separate from identity decisions."""

from collections.abc import Iterable
from itertools import pairwise

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import (
    children_by_head,
    dependency_subtree,
    source_exact_range,
)

_HONORIFICS = frozenset({"mr", "mrs", "ms", "mx", "miss", "dr", "prof"})


def is_honorific(token: EventEntityLinguisticToken) -> bool:
    return (
        token.dependency_relation == "nmod:desc"
        and token.part_of_speech in {"PROPN", "NOUN"}
        and token.text.casefold().removesuffix(".") in _HONORIFICS
    )


def name_after_subject_title(
    subject: SourceRange, tokens: Iterable[EventEntityLinguisticToken]
) -> SourceRange | None:
    """Bind the complete proper name inside an exact, already-selected titled subject."""
    supplied = tuple(tokens)
    words = sorted(
        (t for t in supplied if t.start < subject.end and subject.start < t.end),
        key=lambda t: t.start,
    )
    heads = [
        token
        for token in words
        if token.part_of_speech == "PROPN" and token.dependency_relation in {"nsubj", "nsubj:pass"}
    ]
    if len(heads) != 1:
        return None
    (head,) = heads
    head_index = words.index(head)
    prefix, name_suffix = words[:head_index], words[head_index + 1 :]
    titles = [
        token
        for token in prefix
        if token.dependency_relation == "nmod:desc" and token.head_token_id == head.token_id
    ]
    if (
        len(titles) != 1
        or words[0].start != subject.start
        or words[-1].end != subject.end
        or any(
            t.part_of_speech != "PROPN"
            or t.dependency_relation not in {"flat", "compound"}
            or t.head_token_id != head.token_id
            for t in name_suffix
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
    (title,) = titles
    if is_honorific(title):
        if prefix != [title]:
            return None
    elif (
        title.part_of_speech != "NOUN"
        or tuple(prefix) != dependency_subtree(title, children_by_head(supplied))
        or any(
            token.dependency_relation
            not in {"nmod:desc", "nmod", "compound", "case", "amod", "det"}
            or token.part_of_speech not in {"NOUN", "PROPN", "ADJ", "ADP", "DET"}
            for token in prefix
        )
    ):
        return None
    return SourceRange(
        start=head.start, end=subject.end, text=subject.text[head.start - subject.start :]
    )


def source_named_subject(
    source_text: str,
    subject_head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> tuple[SourceRange, SourceRange] | None:
    """Use the same exact named subject geometry across source-owned clauses."""
    if subject_head.part_of_speech != "PROPN":
        return None
    subject_tokens = dependency_subtree(subject_head, children)
    subject = source_exact_range(source_text, subject_tokens, tokens)
    if subject is None:
        return None
    name = name_after_subject_title(subject, tokens)
    if name is None:
        if any(t.part_of_speech != "PROPN" for t in subject_tokens):
            return None
        name = subject
    return subject, name
