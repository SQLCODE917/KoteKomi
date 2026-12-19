"""Source boundaries for one action with explicitly named, coordinated subjects."""

from dataclasses import dataclass
from itertools import pairwise

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.subject_names import is_honorific
from kotekomi_application.trigger_dependencies import (
    children_by_head,
    dependency_subtree,
    direct_dependents,
    source_exact_range,
)


@dataclass(frozen=True)
class SubjectMember:
    phrase: SourceRange
    name_start: int

    def matches(self, start: int, end: int) -> bool:
        """Match the full phrase or its complete name at this Source occurrence."""
        return start in (self.phrase.start, self.name_start) and end == self.phrase.end


@dataclass(frozen=True)
class SubjectGroup:
    phrase: SourceRange
    members: tuple[SubjectMember, ...]


def explicit_subject_group(
    source_text: str,
    head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> SubjectGroup | None:
    """Require a complete list joined by 'and' under one affirmative transitive verb."""
    if head.part_of_speech != "VERB" or head.dependency_relation != "root" or head.head_token_id:
        return None
    args = direct_dependents(head, tokens)
    core = [
        t
        for t in args
        if not (t.dependency_relation == "punct" and t.text == "." and t.start > head.end)
    ]
    if [t.dependency_relation for t in core] != ["nsubj", "obj"]:
        return None
    first, obj = core
    children = children_by_head(tokens)
    heads = [
        first,
        *(t for t in children.get(first.token_id, ()) if t.dependency_relation == "conj"),
    ]
    if len(heads) < 2 or obj.start <= head.end:
        return None
    words = dependency_subtree(first, children)
    if (
        any(t.sentence_id != head.sentence_id for t in words)
        or any(
            not source_text[a.end : b.start].isspace() and not (a.end == b.start and b.text == ",")
            for a, b in pairwise((*words, head))
        )
        or any(t.sentence_id == head.sentence_id and t.start < words[0].start for t in tokens)
    ):
        return None
    phrase = source_exact_range(source_text, words, tokens)
    if phrase is None:
        return None
    members: list[SubjectMember] = []
    cursor = 0
    for i, noun in enumerate(heads):
        if noun.part_of_speech != "PROPN" or is_honorific(noun):
            return None
        name = sorted(
            [
                noun,
                *(
                    t
                    for t in children.get(noun.token_id, ())
                    if t.dependency_relation in {"flat", "compound"} and t.part_of_speech == "PROPN"
                ),
            ],
            key=lambda t: t.start,
        )
        titles = [t for t in children.get(noun.token_id, ()) if is_honorific(t)]
        if len(titles) > 1 or (titles and name[0] != noun):
            return None
        part = (*titles, *name)
        if i:
            separator = words[cursor : words.index(part[0])]
            if i == len(heads) - 1:
                if (
                    len(separator) == 2
                    and i > 1
                    and separator[0].text == ","
                    and separator[0].dependency_relation == "punct"
                ):
                    separator = separator[1:]
                    cursor += 1
                if (
                    len(separator) != 1
                    or separator[0].text.casefold() != "and"
                    or separator[0].dependency_relation != "cc"
                    or separator[0].head_token_id != noun.token_id
                ):
                    return None
            elif (
                len(separator) != 1
                or separator[0].text != ","
                or separator[0].dependency_relation != "punct"
            ):
                return None
            cursor += 1
        if words[cursor : cursor + len(part)] != part:
            return None
        cursor += len(part)
        fragment = source_exact_range(source_text, part, tokens)
        if fragment is None:
            return None
        members.append(SubjectMember(fragment, name[0].start))
    if cursor != len(words) or len(
        {source_text[m.name_start : m.phrase.end].casefold() for m in members}
    ) != len(members):
        return None
    return SubjectGroup(phrase, tuple(members))
