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


def named_descriptor_heads(
    head: EventEntityLinguisticToken,
    tokens: Iterable[EventEntityLinguisticToken],
    *,
    relation: str | None = None,
) -> tuple[EventEntityLinguisticToken, ...]:
    """One retained descriptor attachment lookup, independent of semantic kind."""
    return tuple(
        token
        for token in tokens
        if token.head_token_id == head.token_id
        and token.sentence_id == head.sentence_id
        and token.dependency_relation
        in ({relation} if relation is not None else {"nmod:desc", "appos"})
    )


def exact_named_occurrence(
    source: str, name: SourceRange, tokens: tuple[EventEntityLinguisticToken, ...]
) -> tuple[EventEntityLinguisticToken, frozenset[str]] | None:
    """One exact token-head binding for a selected source occurrence."""
    selected = tuple(t for t in tokens if name.start <= t.start < t.end <= name.end)
    if source_exact_range(source, selected, tokens) != name:
        return None
    ids = frozenset(t.token_id for t in selected)
    heads = tuple(t for t in selected if t.head_token_id not in ids)
    return (heads[0], ids) if len(heads) == 1 else None


def named_descriptor_range(
    source: str, name: SourceRange, tokens: tuple[EventEntityLinguisticToken, ...]
) -> SourceRange | None:
    """Project one retained parser descriptor, not its semantic kind.

    The caller supplies an independently selected named occurrence. No title
    vocabulary, employer, or actor/participant inference is made here.
    """
    binding = exact_named_occurrence(source, name, tokens)
    if binding is None or binding[0].part_of_speech != "PROPN":
        return None
    head, _ = binding
    sentence = tuple(t for t in tokens if t.sentence_id == head.sentence_id)
    descriptors = named_descriptor_heads(head, sentence)
    if len(descriptors) != 1:
        return None
    (descriptor,) = descriptors
    branch = tuple(
        t
        for t in dependency_subtree(descriptor, children_by_head(sentence))
        if t.dependency_relation != "punct"
    )
    value = source_exact_range(source, branch, sentence)
    if value is None or not (value.end <= name.start or name.end <= value.start):
        return None
    return value


def exact_nested_subject_name(
    source: str,
    names: tuple[SourceRange, ...],
    native_head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> SourceRange | None:
    """Choose a complete selected name only across exact native descriptor/determiner prefixes.

    Identity compatibility is established by the caller; this is solely source
    geometry, preserving the complete grammatical subject and all mentions.
    """
    selected = max(names, key=lambda name: name.start)
    if sum(name.start == selected.start for name in names) != 1:
        return None
    name_binding = exact_named_occurrence(source, selected, tokens)
    if name_binding is None or name_binding[0] != native_head:
        return None
    descriptor = named_descriptor_range(source, selected, tokens)
    for name in names:
        binding = exact_named_occurrence(source, name, tokens)
        if name.end != selected.end or binding is None or binding[0] != native_head:
            return None
        if name == selected:
            continue
        extra = tuple(t for t in tokens if t.token_id in binding[1] - name_binding[1])
        prefix = source_exact_range(source, extra, tokens)
        if prefix is None or prefix.start != name.start or prefix.end > selected.start:
            return None
        if not source[prefix.end : selected.start].isspace():
            return None
        determiner = (
            len(extra) == 1
            and extra[0].part_of_speech == "DET"
            and extra[0].dependency_relation == "det"
            and extra[0].head_token_id == native_head.token_id
        )
        if not determiner and prefix != descriptor:
            return None
    return selected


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
    titles = named_descriptor_heads(head, prefix, relation="nmod:desc")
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
