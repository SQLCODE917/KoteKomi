"""One source-owned, unmodalized public present-perfect transitive action."""

from __future__ import annotations

from dataclasses import dataclass

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.quoted_reporting import has_unowned_quotation_delimiter
from kotekomi_application.semantic_proposition import PUBLIC_PERFECT_MANNER, PublicPerfectPredicate
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.standing_fact_actor_role import actor_role_title
from kotekomi_application.trigger_dependencies import (
    children_by_head,
    citation_only_prefix,
    citation_token_ids,
    dependency_subtree,
    direct_dependents,
    is_regular_past_verb,
    source_exact_range,
)
from kotekomi_application.trigger_scope_split import REPORTING_PREDICATE_LEMMAS

_NOMINAL_CONTENT = frozenset(
    {"amod", "case", "compound", "det", "flat", "nmod", "nmod:desc", "nmod:poss"}
)


@dataclass(frozen=True)
class PublicPerfectArguments:
    subject: SourceRange
    subject_head: EventEntityLinguisticToken
    subject_name: SourceRange
    object: SourceRange
    object_head: EventEntityLinguisticToken
    predicate: PublicPerfectPredicate


def bind_public_perfect_action(
    source: str, head: EventEntityLinguisticToken, tokens: tuple[EventEntityLinguisticToken, ...]
) -> PublicPerfectArguments | None:
    """Bind a regular root action with a finite have auxiliary and overt public manner."""
    if (
        not tokens
        or len({t.sentence_id for t in tokens}) != 1
        or not is_regular_past_verb(head)
        or head.dependency_relation != "root"
        or head.lemma.casefold() in REPORTING_PREDICATE_LEMMAS
    ):
        return None
    direct = direct_dependents(head, tokens)
    subjects = [
        t for t in direct if (t.dependency_relation, t.part_of_speech) == ("nsubj", "PROPN")
    ]
    objects = [t for t in direct if (t.dependency_relation, t.part_of_speech) == ("obj", "NOUN")]
    aux = [
        t
        for t in direct
        if (t.dependency_relation, t.lemma, t.part_of_speech) == ("aux", "have", "AUX")
        and t.text.casefold() in {"has", "have"}
    ]
    manner = [
        t
        for t in direct
        if (t.dependency_relation, t.part_of_speech) == ("advmod", "ADV")
        and t.lemma.casefold() in PUBLIC_PERFECT_MANNER
    ]
    if any(len(role) != 1 for role in (subjects, objects, aux, manner)) or any(
        t not in (*subjects, *objects, *aux, *manner) and t.dependency_relation != "punct"
        for t in direct
    ):
        return None
    if "?" in source or has_unowned_quotation_delimiter(source, tokens):
        return None
    subject_head, object_head, auxiliary, adverb = subjects[0], objects[0], aux[0], manner[0]
    graph = children_by_head(tokens)
    subject_tokens = dependency_subtree(subject_head, graph)
    name_tokens = tuple(
        t
        for t in subject_tokens
        if t == subject_head
        or (
            t.head_token_id == subject_head.token_id
            and t.part_of_speech == "PROPN"
            and t.dependency_relation in {"flat", "compound"}
        )
    )
    subject = source_exact_range(source, subject_tokens, tokens)
    name = source_exact_range(source, name_tokens, tokens)
    if subject is None or name is None:
        return None
    if subject != name:
        title = actor_role_title(source, tokens, name)
        if (
            title is None
            or title.form != "postnominal_apposition"
            or subject.start != name.start
            or source[name.end : title.title.start].strip() != ","
            or source[title.title.end : subject.end].strip() != ","
        ):
            return None
    object_tokens = dependency_subtree(object_head, graph)
    if any(
        t.part_of_speech in {"PRON", "VERB", "AUX", "PUNCT"}
        or (t != object_head and t.dependency_relation not in _NOMINAL_CONTENT)
        for t in object_tokens
    ):
        return None
    object_range = source_exact_range(source, object_tokens, tokens)
    a = source_exact_range(source, (auxiliary,), tokens)
    m = source_exact_range(source, (adverb,), tokens)
    if (
        object_range is None
        or a is None
        or m is None
        or not subject.end
        <= a.start
        < a.end
        <= m.start
        < m.end
        <= head.start
        < head.end
        <= object_range.start
    ):
        return None
    if any(
        not source[left:right].isspace()
        for left, right in (
            (subject.end, a.start),
            (a.end, m.start),
            (m.end, head.start),
            (head.end, object_range.start),
        )
    ):
        return None
    owned = {x.token_id for x in (*subject_tokens, *object_tokens, auxiliary, adverb, head)}
    citations = citation_token_ids(source, tokens)
    if any(
        t.token_id not in owned
        and not (
            t.token_id in citations
            and t.end <= subject.start
            or t.text == "."
            and t.start >= object_range.end
            and t.dependency_relation == "punct"
        )
        for t in tokens
    ):
        return None
    if not citation_only_prefix(source, tokens, subject.start, citations) or source[
        object_range.end :
    ].strip() not in {".", ""}:
        return None
    return PublicPerfectArguments(
        subject,
        subject_head,
        name,
        object_range,
        object_head,
        PublicPerfectPredicate(auxiliary=a, manner=m),
    )
