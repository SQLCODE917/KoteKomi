"""Shared dependency lookups for selection, review and composition."""

import re

from pydantic import BaseModel, ConfigDict

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange


class BoundArguments(BaseModel):
    """Exact role boundaries for selection and subsequent evidence checks."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    subject: EventEntityLinguisticToken
    subject_range: SourceRange
    object_head: EventEntityLinguisticToken
    object_range: SourceRange


def trigger_head_token(
    head_start: int,
    head_end: int,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> EventEntityLinguisticToken | None:
    matches = [token for token in tokens if token.start <= head_start and head_end <= token.end]
    if len(matches) == 1:
        return matches[0]
    return None


def direct_dependents(
    head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> tuple[EventEntityLinguisticToken, ...]:
    return tuple(
        token
        for token in tokens
        if token.head_token_id == head.token_id and token.sentence_id == head.sentence_id
    )


def unique_direct_dependent(
    head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
    relation: str,
) -> EventEntityLinguisticToken | None:
    """One exact dependency role, or no deterministic selection."""
    matches = tuple(t for t in direct_dependents(head, tokens) if t.dependency_relation == relation)
    return matches[0] if len(matches) == 1 else None


def additive_nominal_conjunct(
    conjunct: EventEntityLinguisticToken, tokens: tuple[EventEntityLinguisticToken, ...]
) -> tuple[EventEntityLinguisticToken, EventEntityLinguisticToken] | None:
    """Prove one closed additive nominal/nominal-modifier branch, never another predicate."""
    if conjunct.dependency_relation != "conj":
        return None
    by_id = {t.token_id: t for t in tokens}
    parent = by_id.get(conjunct.head_token_id or "")
    governor = by_id.get(parent.head_token_id or "") if parent is not None else None
    coordinator = unique_direct_dependent(conjunct, tokens, "cc")
    if (
        parent is None
        or governor is None
        or coordinator is None
        or governor.part_of_speech not in {"NOUN", "PROPN"}
        or coordinator.part_of_speech != "CCONJ"
        or coordinator.lemma.casefold() != "and"
        or direct_dependents(conjunct, tokens) != (coordinator,)
        or any(
            t != conjunct and t.dependency_relation not in {"case", "det", "amod", "compound"}
            for t in direct_dependents(parent, tokens)
        )
    ):
        return None
    nominal = {"NOUN", "PROPN"}
    modifiers = {"ADJ", "VERB"}
    if (
        parent.dependency_relation == "nmod"
        and parent.part_of_speech in nominal
        and conjunct.part_of_speech in nominal
    ):
        return conjunct, coordinator
    if (
        parent.dependency_relation == "amod"
        and parent.part_of_speech in modifiers
        and conjunct.part_of_speech in modifiers
        and all(
            t.part_of_speech != "VERB" or t.text.casefold().endswith(("ed", "ing"))
            for t in (parent, conjunct)
        )
    ):
        return conjunct, coordinator
    return None


def selects_subject_possessor(
    tokens: tuple[EventEntityLinguisticToken, ...],
    *,
    predicate_bounds: tuple[int, int],
    selected_bounds: tuple[int, int],
) -> bool:
    """Prove that an exact selection contains only the possessor of a simple subject."""
    predicate = trigger_head_token(*predicate_bounds, tokens)
    if (
        predicate is None
        or (predicate.start, predicate.end) != predicate_bounds
        or predicate.part_of_speech != "VERB"
        or predicate.dependency_relation != "root"
        or predicate.head_token_id is not None
    ):
        return False
    sentence = tuple(token for token in tokens if token.sentence_id == predicate.sentence_id)
    children = children_by_head(sentence)
    subjects = [
        token
        for token in children.get(predicate.token_id, ())
        if token.dependency_relation == "nsubj"
    ]
    if len(subjects) != 1 or subjects[0].part_of_speech not in {"NOUN", "PROPN"}:
        return False
    subject = subjects[0]
    modifiers = children.get(subject.token_id, ())
    if any(token.dependency_relation in {"cc", "conj", "appos"} for token in modifiers):
        return False
    start, end = selected_bounds
    possessors = [
        token
        for token in modifiers
        if token.dependency_relation == "nmod:poss" and start <= token.start < token.end <= end
    ]
    if len(possessors) != 1 or start < subject.end and subject.start < end:
        return False
    selected = tuple(token for token in sentence if start <= token.start < token.end <= end)
    if not selected or (selected[0].start, selected[-1].end) != selected_bounds:
        return False
    possessor = dependency_subtree(possessors[0], children)
    return all(token in possessor for token in selected)


def announcement_clauses(
    head: EventEntityLinguisticToken,
    dependents: tuple[EventEntityLinguisticToken, ...],
) -> tuple[EventEntityLinguisticToken, ...]:
    """Scope both reported content and unmarked time to the same construction."""
    if head.lemma.casefold() != "announce":
        return ()
    return tuple(
        child
        for child in dependents
        if child.sentence_id == head.sentence_id and child.dependency_relation == "ccomp"
    )


def children_by_head(
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> dict[str, tuple[EventEntityLinguisticToken, ...]]:
    grouped: dict[str, list[EventEntityLinguisticToken]] = {}
    for token in tokens:
        if token.head_token_id is not None:
            grouped.setdefault(token.head_token_id, []).append(token)
    return {token_id: tuple(items) for token_id, items in grouped.items()}


def dependency_subtree(
    head: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> tuple[EventEntityLinguisticToken, ...]:
    seen = {head.token_id}
    collected = [head]
    pending = [head]
    while pending:
        current = pending.pop()
        for child in children.get(current.token_id, ()):
            if child.token_id in seen:
                raise ValueError("Cyclic trigger dependency.")
            seen.add(child.token_id)
            collected.append(child)
            pending.append(child)
    return tuple(sorted(collected, key=lambda token: (token.start, token.end)))


def source_exact_range(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    sentence_tokens: tuple[EventEntityLinguisticToken, ...],
) -> SourceRange | None:
    if not tokens:
        return None
    selected_ids = {token.token_id for token in tokens}
    ordered = sorted(tokens, key=lambda token: (token.start, token.end))
    for token in ordered:
        if source_text[token.start : token.end] != token.text:
            raise ValueError("Decontextualization token offsets drifted from source text.")
    start = ordered[0].start
    end = ordered[-1].end
    for token in sentence_tokens:
        if token.token_id in selected_ids:
            continue
        if start < token.start and token.end < end:
            return None
    return SourceRange(start=start, end=end, text=source_text[start:end])


def citation_token_ids(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> frozenset[str]:
    ranges = tuple(
        (match.start(), match.end()) for match in re.finditer(r"\[[0-9]+\]", source_text)
    )
    return frozenset(
        token.token_id
        for token in tokens
        if any(start <= token.start and token.end <= end for start, end in ranges)
    )


def citation_only_prefix(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    end: int,
    cited: frozenset[str],
) -> bool:
    """Prove prefix characters from the caller's already-resolved citation tokens."""
    return all(
        char.isspace() or any(t.token_id in cited and t.start <= offset < t.end for t in tokens)
        for offset, char in enumerate(source_text[:end])
    )


def is_regular_past_verb(token: EventEntityLinguisticToken) -> bool:
    """A conservative finite action form, not a claim of realized scope."""
    return (
        token.part_of_speech == "VERB"
        and token.text.casefold().endswith("ed")
        and token.text.casefold() != token.lemma.casefold()
    )
