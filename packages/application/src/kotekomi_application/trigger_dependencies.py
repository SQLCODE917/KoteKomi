"""Shared dependency lookups for selection, review and composition."""

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken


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
