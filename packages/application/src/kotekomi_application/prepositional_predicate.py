"""Exact arguments for bounded verb-preposition predicates."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import children_by_head

_SUBJECT_RELATIONS = frozenset({"nsubj", "nsubj:pass"})
_OBJECT_RELATION = "obl"
_OBJECT_CASES = frozenset({("build", "upon")})
_SUBJECT_CONTENT_RELATIONS = frozenset(
    {
        "amod",
        "case",
        "cc",
        "compound",
        "conj",
        "det",
        "fixed",
        "flat",
        "nmod",
        "nmod:poss",
        "nummod",
    }
)
_OBJECT_CONTENT_RELATIONS = _SUBJECT_CONTENT_RELATIONS | frozenset({"acl", "advmod", "obl"})
_COMPETING_ARGUMENT_RELATIONS = frozenset({"ccomp", "iobj", "obj", "xcomp"})


class PrepositionalPredicateArguments(BaseModel):
    """One verb's exact subject and source-grounded prepositional object."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    subject: SourceRange
    object: SourceRange
    subject_head_token_id: str
    object_head_token_id: str


def prepositional_predicate_arguments(
    *,
    source_text: str,
    predicate_head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> PrepositionalPredicateArguments | None:
    """Return one unambiguous argument pair for a recognized prepositional predicate.

    The bounded vocabulary currently recognizes ``build upon``.
    The preposition and its complete nominal complement form the object range.
    Competing objects or clauses keep the Event on the general route.
    """
    by_id = {token.token_id: token for token in tokens}
    if by_id.get(predicate_head.token_id) != predicate_head:
        raise ValueError("Prepositional predicate head is absent from the linguistic evidence.")
    _validate_tokens(source_text, tokens)
    children = children_by_head(tokens)
    dependents = tuple(
        token
        for token in children.get(predicate_head.token_id, ())
        if token.sentence_id == predicate_head.sentence_id
    )
    subjects = tuple(
        token for token in dependents if token.dependency_relation in _SUBJECT_RELATIONS
    )
    objects = tuple(token for token in dependents if token.dependency_relation == _OBJECT_RELATION)
    if (
        len(subjects) != 1
        or len(objects) != 1
        or any(token.dependency_relation in _COMPETING_ARGUMENT_RELATIONS for token in dependents)
    ):
        return None

    object_head = objects[0]
    case_markers = tuple(
        token
        for token in children.get(object_head.token_id, ())
        if token.dependency_relation == "case" and token.sentence_id == predicate_head.sentence_id
    )
    if len(case_markers) != 1:
        return None
    marker = case_markers[0]
    if (predicate_head.lemma.casefold(), marker.lemma.casefold()) not in _OBJECT_CASES:
        return None

    subject_head = subjects[0]
    subject_ids = _bounded_subtree_ids(
        subject_head,
        children,
        permitted_relations=_SUBJECT_CONTENT_RELATIONS,
    )
    object_ids = _bounded_subtree_ids(
        object_head,
        children,
        permitted_relations=_OBJECT_CONTENT_RELATIONS,
    )
    if marker.token_id not in object_ids:
        return None
    subject = _range(source_text, subject_ids, by_id, tokens)
    object_range = _range(source_text, object_ids, by_id, tokens)
    if subject.end > predicate_head.start or object_range.start < predicate_head.end:
        return None
    return PrepositionalPredicateArguments(
        subject=subject,
        object=object_range,
        subject_head_token_id=subject_head.token_id,
        object_head_token_id=object_head.token_id,
    )


def _validate_tokens(source_text: str, tokens: tuple[EventEntityLinguisticToken, ...]) -> None:
    for token in tokens:
        if (
            not 0 <= token.start < token.end <= len(source_text)
            or source_text[token.start : token.end] != token.text
        ):
            raise ValueError("Prepositional predicate token disagrees with the source text.")


def _bounded_subtree_ids(
    root: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
    *,
    permitted_relations: frozenset[str],
) -> frozenset[str]:
    included = {root.token_id}
    pending = [root]
    while pending:
        parent = pending.pop()
        for child in children.get(parent.token_id, ()):
            if child.sentence_id != root.sentence_id or child.token_id in included:
                continue
            if child.dependency_relation not in permitted_relations:
                continue
            if child.part_of_speech in {"AUX", "VERB"}:
                continue
            included.add(child.token_id)
            pending.append(child)
    return frozenset(included)


def _range(
    source_text: str,
    token_ids: frozenset[str],
    by_id: dict[str, EventEntityLinguisticToken],
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> SourceRange:
    ordered = sorted((by_id[token_id] for token_id in token_ids), key=lambda token: token.start)
    start = ordered[0].start
    end = ordered[-1].end
    if any(
        start <= token.start
        and token.end <= end
        and token.sentence_id == ordered[0].sentence_id
        and token.token_id not in token_ids
        for token in tokens
    ):
        raise ValueError("Prepositional predicate range hides unsupported linguistic content.")
    return SourceRange(start=start, end=end, text=source_text[start:end])
