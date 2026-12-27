"""Exact source-owned Actor title roles, without literal predicate characters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.quoted_reporting import (
    has_unowned_quotation_delimiter,
    source_owned_possessive_marker,
)
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.subject_names import is_honorific
from kotekomi_application.trigger_dependencies import (
    children_by_head,
    dependency_subtree,
    source_exact_range,
)
from kotekomi_application.trigger_scope_split import REPORTING_PREDICATE_LEMMAS

ActorRoleTitleForm = Literal["postnominal_apposition", "prenominal_description"]


@dataclass(frozen=True)
class ActorRoleTitle:
    title: SourceRange
    form: ActorRoleTitleForm


def actor_role_title(
    source: str, tokens: tuple[EventEntityLinguisticToken, ...], focus: SourceRange
) -> ActorRoleTitle | None:
    """Bind one title to its exact named occurrence, independently of a main action."""
    if (
        not tokens
        or len({t.sentence_id for t in tokens}) != 1
        or "?" in source
        or any(source[t.start : t.end] != t.text for t in tokens)
        or has_unowned_quotation_delimiter(source, tokens)
    ):
        return None
    name = tuple(t for t in tokens if focus.start <= t.start < t.end <= focus.end)
    if not name or any(t.part_of_speech != "PROPN" for t in name):
        return None
    name_ids = {t.token_id for t in name}
    heads = tuple(t for t in name if t.head_token_id not in name_ids)
    if (
        len(heads) != 1
        or source_exact_range(source, name, tokens) != focus
        or any(not source[a.end : b.start].isspace() for a, b in zip(name, name[1:], strict=False))
    ):
        return None
    (head,) = heads
    if any(
        t != head
        and (t.head_token_id != head.token_id or t.dependency_relation not in {"flat", "compound"})
        for t in name
    ):
        return None
    graph = children_by_head(tokens)
    by_id = {t.token_id: t for t in tokens}
    parent = by_id.get(head.head_token_id or "")
    if parent is None:
        return None
    if head.dependency_relation == "nmod:poss":
        # A title can belong to the person in an object's possessive modifier,
        # never to the later noun, and never include the possessive suffix.
        if (parent.part_of_speech, parent.dependency_relation) != ("NOUN", "obj"):
            return None
        root = by_id.get(parent.head_token_id or "")
    elif head.dependency_relation in {"nsubj", "obj"}:
        root = parent
    else:
        return None
    if (
        root is None
        or (root.part_of_speech, root.dependency_relation) != ("VERB", "root")
        or root.lemma.casefold() in REPORTING_PREDICATE_LEMMAS
        or any(
            t.dependency_relation not in {"nsubj", "obj", "punct", "aux", "advmod", "obl"}
            or (t.dependency_relation == "aux" and t.lemma.casefold() != "have")
            or (
                t.dependency_relation == "advmod"
                and t.lemma.casefold() in {"not", "never", "allegedly", "reportedly"}
            )
            for t in graph.get(root.token_id, ())
        )
    ):
        return None
    extras = tuple(t for t in graph.get(head.token_id, ()) if t.token_id not in name_ids)
    titles = tuple(t for t in extras if t.dependency_relation in {"appos", "nmod:desc"})
    if len(titles) != 1:
        return None
    (title_head,) = titles
    if is_honorific(title_head) or title_head.part_of_speech not in {"NOUN", "ADJ"}:
        return None
    owned_case = tuple(t for t in extras if source_owned_possessive_marker(t, tokens))
    if head.dependency_relation == "nmod:poss" and len(owned_case) != 1:
        return None
    if any(
        t != title_head
        and t not in owned_case
        and not (t.dependency_relation == "punct" and t.text == ",")
        for t in extras
    ):
        return None
    branch = tuple(t for t in dependency_subtree(title_head, graph) if t.part_of_speech != "PUNCT")
    if (
        not branch
        or any(
            t.dependency_relation
            not in {"appos", "nmod:desc", "det", "compound", "flat", "nmod", "case", "amod"}
            or t.part_of_speech not in {"NOUN", "PROPN", "ADJ", "ADP", "DET"}
            for t in branch
        )
        or any(
            not source[a.end : b.start].isspace() for a, b in zip(branch, branch[1:], strict=False)
        )
    ):
        return None
    value = source_exact_range(source, branch, tokens)
    if value is None:
        return None
    if title_head.dependency_relation == "appos":
        articles = tuple(
            t for t in graph.get(title_head.token_id, ()) if t.dependency_relation == "det"
        )
        if (
            head.dependency_relation == "nmod:poss"
            or title_head.part_of_speech != "NOUN"
            or len(articles) != 1
            or articles[0].lemma.casefold() != "the"
            or focus.end > value.start
            or source[focus.end : value.start].strip() != ","
            or not source[value.end :].lstrip().startswith(",")
        ):
            return None
        return ActorRoleTitle(value, "postnominal_apposition")
    if (
        value.end > focus.start
        or not source[value.end : focus.start].isspace()
        or (
            title_head.part_of_speech == "ADJ"
            and not any(t.part_of_speech in {"PROPN", "NOUN"} for t in branch)
        )
    ):
        return None
    return ActorRoleTitle(value, "prenominal_description")
