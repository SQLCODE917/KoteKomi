"""Shared dependency lookups for selection, review and composition."""

from collections.abc import Sequence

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
    tokens: Sequence[EventEntityLinguisticToken],
    sentence_tokens: Sequence[EventEntityLinguisticToken],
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


def native_literal_complement_roots(
    selected: SourceRange, predicate: SourceRange, tokens: tuple[EventEntityLinguisticToken, ...]
) -> tuple[EventEntityLinguisticToken, ...]:
    """Direct literal complement authority for the existing human native review."""
    head = trigger_head_token(predicate.start, predicate.end, tokens)
    if head is None:
        return ()
    return tuple(
        token
        for token in direct_dependents(head, tokens)
        if token.dependency_relation in {"obj", "obl", "ccomp", "xcomp"}
        and selected.start <= token.start < token.end <= selected.end
    )


def _native_literal_owned_tokens(
    selected: SourceRange, predicate: SourceRange, tokens: tuple[EventEntityLinguisticToken, ...]
) -> tuple[tuple[EventEntityLinguisticToken, ...], set[str]]:
    roots = native_literal_complement_roots(selected, predicate, tokens)
    children = children_by_head(tokens)
    return roots, {token.token_id for root in roots for token in dependency_subtree(root, children)}


def _literal_extent_has_owned_tokens(
    complete: SourceRange, owned: set[str], tokens: tuple[EventEntityLinguisticToken, ...]
) -> bool:
    return all(
        token.token_id in owned and complete.start <= token.start < token.end <= complete.end
        for token in tokens
        if complete.start < token.end and token.start < complete.end
    )


def native_literal_extent_owned(
    selected: SourceRange,
    complete: SourceRange,
    predicate: SourceRange,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> bool:
    """Require the extension to stay in the parser's selected literal complement subtree."""
    if (
        selected.start != complete.start
        or selected.end > complete.end
        or not complete.text.startswith(selected.text)
    ):
        return False
    roots, owned = _native_literal_owned_tokens(selected, predicate, tokens)
    return bool(roots) and _literal_extent_has_owned_tokens(complete, owned, tokens)


def complete_owned_native_literal(
    source_text: str,
    selected: SourceRange,
    predicate: SourceRange,
    tokens: tuple[EventEntityLinguisticToken, ...],
    *,
    root_relation: str = "obj",
) -> SourceRange:
    """Carry a clipped single complement only across its exact parser-owned subtree."""
    roots, owned = _native_literal_owned_tokens(selected, predicate, tokens)
    if len(roots) != 1 or roots[0].dependency_relation != root_relation:
        return selected
    own_tokens = tuple(t for t in tokens if t.token_id in owned)
    if not own_tokens or own_tokens[0].start != selected.start:
        return selected
    end = max(t.end for t in own_tokens)
    if end <= selected.end:
        return selected
    complete = SourceRange(start=selected.start, end=end, text=source_text[selected.start : end])
    if complete.text.startswith(selected.text) and _literal_extent_has_owned_tokens(
        complete, owned, tokens
    ):
        return complete
    return selected


def exact_outer_adjunct_attachment(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
    span: SourceRange,
    *,
    allowed_relations: frozenset[str] = frozenset({"obl", "advmod"}),
    allow_ud_subtypes: bool = False,
) -> str | None:
    """Confirm that a supplied source role covers one exact outer parser attachment."""
    children = children_by_head(tokens)
    matches: list[str] = []
    for dependent in direct_dependents(head, tokens):
        relation = dependent.dependency_relation
        if allow_ud_subtypes:
            relation = relation.split(":", maxsplit=1)[0]
        if relation not in allowed_relations:
            continue
        subtree = tuple(
            t
            for t in dependency_subtree(dependent, children)
            if t.part_of_speech != "PUNCT" or span.start <= t.start < t.end <= span.end
        )
        if source_exact_range(source_text, subtree, tokens) == span:
            matches.append(dependent.token_id)
    return matches[0] if len(matches) == 1 else None


def exact_temporal_attachment(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
    time: SourceRange,
    *,
    allow_ud_subtypes: bool = False,
) -> str | None:
    """Confirm one native temporal role with the parser's exact outer attachment."""
    return exact_outer_adjunct_attachment(
        source_text,
        tokens,
        head,
        time,
        allowed_relations=frozenset({"obl", "advmod", "obl:tmod"}),
        allow_ud_subtypes=allow_ud_subtypes,
    )


def is_leading_source_review_presentation(token: EventEntityLinguisticToken) -> bool:
    """Existing exact fronted review prefix allowance, not a citation classification."""
    return token.text in {"[", "]"} or (
        token.part_of_speech == "NUM" and token.dependency_relation == "discourse"
    )
