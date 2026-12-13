"""Bind two explicitly coordinated names without deciding their identities."""

from __future__ import annotations

from itertools import pairwise

from pydantic import BaseModel, ConfigDict

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import dependency_subtree


class PartnerPair(BaseModel):
    """One prepositional argument and the two names it contains."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    head_id: str
    phrase: SourceRange
    names: tuple[str, str]


def _is_description(
    root: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> bool:
    # The parser sometimes attaches a plural description as another conjunct.
    # Require a comma and a relative clause. A bare third name never qualifies.
    if root.part_of_speech != "NOUN" or root.text.casefold() not in {
        "companies",
        "organizations",
        "firms",
    }:
        return False
    parts = children.get(root.token_id, ())
    clauses = [t for t in parts if t.dependency_relation == "acl:relcl"]
    if len(parts) != 2 or len(clauses) != 1:
        return False
    return any(
        t.text == "," and t.dependency_relation == "punct" and t.end <= root.start for t in parts
    ) and any(
        t.text.casefold() in {"that", "which"} and t.dependency_relation == "nsubj"
        for t in children.get(clauses[0].token_id, ())
    )


def derive_partner_pair(
    head: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
    source_text: str,
) -> PartnerPair | None:
    """Claim a direct oblique only after accounting for the whole coordinated phrase."""
    if head.lemma.casefold() != "partner" or head.part_of_speech != "VERB":
        return None
    direct = children.get(head.token_id, ())
    if (
        head.dependency_relation != "root"
        or head.head_token_id is not None
        or sum(t.dependency_relation == "nsubj" for t in direct) != 1
        or any(
            t.dependency_relation not in {"nsubj", "obl", "punct"}
            and not (t.dependency_relation == "aux" and t.lemma.casefold() == "have")
            and not (t.dependency_relation == "advmod" and t.lemma.casefold() == "already")
            for t in direct
        )
    ):
        return None
    counterparts = [
        t
        for t in direct
        if t.dependency_relation == "obl"
        and any(
            c.dependency_relation == "case" and c.text.casefold() == "with"
            for c in children.get(t.token_id, ())
        )
    ]
    if len(counterparts) != 1:
        return None
    first = counterparts[0]
    words = dependency_subtree(first, children)
    if (
        any(t.sentence_id != head.sentence_id for t in words)
        or words[0].text.casefold() != "with"
        or words[0].head_token_id != first.token_id
        or words[0].start <= head.end
        or source_text[head.end : words[0].start].strip()
        or any(a.end > b.start or source_text[a.end : b.start].strip() for a, b in pairwise(words))
    ):
        return None
    # An optional trailing description belongs to the names, outside the argument.
    descriptions = [
        t
        for t in children[first.token_id]
        if t.dependency_relation in {"appos", "conj"} and _is_description(t, children)
    ]
    if descriptions:
        if len(descriptions) != 1:
            return None
        tail = dependency_subtree(descriptions[0], children)
        if words[-len(tail) :] != tail or tail[0].text != ",":
            return None
        words = words[: -len(tail)]

    joins = [i for i, t in enumerate(words) if t.dependency_relation == "cc"]
    if len(joins) != 1:
        return None
    i = joins[0]
    join = words[i]
    left, right = words[1:i], words[i + 1 :]
    if not left or not right or join.text.casefold() != "and":
        return None
    heads = [
        t for t in right if t.dependency_relation == "conj" and t.head_token_id == first.token_id
    ]
    if len(heads) != 1 or join.head_token_id != heads[0].token_id or first not in left:
        return None
    for group, root in ((left, first), (right, heads[0])):
        if any(
            t.part_of_speech != "PROPN"
            or (
                t != root
                and (
                    t.dependency_relation not in {"compound", "flat"}
                    or t.head_token_id != root.token_id
                )
            )
            for t in group
        ):
            return None
    names = (source_text[left[0].start : left[-1].end], source_text[right[0].start : right[-1].end])
    if names[0].casefold().split() == names[1].casefold().split():
        return None
    start, end = words[0].start, words[-1].end
    return PartnerPair(
        head_id=first.token_id,
        phrase=SourceRange(start=start, end=end, text=source_text[start:end]),
        names=names,
    )
