"""Exact literal status of a source-resolved nominal, not a named-entity fact."""

from __future__ import annotations

from dataclasses import dataclass

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import (
    children_by_head,
    citation_token_ids,
    dependency_subtree,
    source_exact_range,
)


@dataclass(frozen=True)
class LiteralStatusBinding:
    subject: SourceRange
    relation: SourceRange
    status: SourceRange


def bind_negated_literal_status(
    source: str, tokens: tuple[EventEntityLinguisticToken, ...], reference: SourceRange
) -> LiteralStatusBinding | None:
    """Bind only a complete, unmodalized, unquoted ``the nominal is not adjective``."""
    if (
        not tokens
        or len({t.sentence_id for t in tokens}) != 1
        or any(source[t.start : t.end] != t.text for t in tokens)
    ):
        return None
    roots = [t for t in tokens if t.dependency_relation == "root"]
    if len(roots) != 1 or roots[0].part_of_speech != "ADJ":
        return None
    (root,) = roots
    graph = children_by_head(tokens)
    children = graph.get(root.token_id, ())
    subjects = [
        t for t in children if (t.dependency_relation, t.part_of_speech) == ("nsubj", "NOUN")
    ]
    copulas = [
        t
        for t in children
        if (t.dependency_relation, t.lemma, t.text.casefold()) == ("cop", "be", "is")
    ]
    negations = [t for t in children if (t.dependency_relation, t.lemma) == ("advmod", "not")]
    if any(len(items) != 1 for items in (subjects, copulas, negations)):
        return None
    subject_tokens = dependency_subtree(subjects[0], graph)
    if any(
        t != subjects[0]
        and (
            t.dependency_relation not in {"det", "compound", "amod"}
            or t.head_token_id != subjects[0].token_id
        )
        for t in subject_tokens
    ):
        return None
    if not subject_tokens or (subject_tokens[0].dependency_relation, subject_tokens[0].lemma) != (
        "det",
        "the",
    ):
        return None
    subject = source_exact_range(source, subject_tokens, tokens)
    ref = source_exact_range(source, subject_tokens[1:], tokens)
    relation = source_exact_range(source, (copulas[0], negations[0]), tokens)
    status = source_exact_range(source, (root,), tokens)
    if subject is None or ref != reference or relation is None or status is None:
        return None
    if (
        not subject.end <= relation.start < relation.end <= status.start
        or not source[subject.end : relation.start].isspace()
        or not source[relation.end : status.start].isspace()
        or relation.text.casefold() != "is not"
        or source[status.end :].strip() != "."
    ):
        return None
    cited = citation_token_ids(source, tokens)
    if any(
        not char.isspace()
        and not any(t.token_id in cited and t.start <= offset < t.end for t in tokens)
        for offset, char in enumerate(source[: subject.start])
    ):
        return None
    owned = {t.token_id for t in (*subject_tokens, copulas[0], negations[0], root)}
    if any(
        t.token_id not in owned
        and not (
            t.token_id in cited
            and t.end <= subject.start
            or t.text == "."
            and t.start >= status.end
            and t.dependency_relation == "punct"
        )
        for t in tokens
    ):
        return None
    return LiteralStatusBinding(subject, relation, status)
