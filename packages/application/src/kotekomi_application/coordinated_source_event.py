"""Exact additive-clause source roles with independently owned shared context."""

from __future__ import annotations

from dataclasses import dataclass

from kotekomi_application.clause_content import (
    ObjectComplementUnsupported,
    derive_reported_that_clause,
)
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.quoted_reporting import (
    has_unowned_quotation_delimiter,
    quotation_confined_to,
)
from kotekomi_application.semantic_proposition import CoordinatedSourceClause
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.subject_names import name_after_subject_title
from kotekomi_application.trigger_dependencies import (
    children_by_head,
    citation_token_ids,
    dependency_subtree,
    direct_dependents,
    is_regular_past_verb,
    source_exact_range,
)
from kotekomi_application.trigger_scope_split import REPORTING_PREDICATE_LEMMAS
from kotekomi_application.trigger_time_qualifier import (
    TriggerTimeUnsupported,
    derive_leading_trigger_time,
)


@dataclass(frozen=True)
class SourceClauseArguments:
    subject: SourceRange
    subject_name: SourceRange
    object: SourceRange
    time: SourceRange | None
    scope: CoordinatedSourceClause | None
    owned_tokens: tuple[EventEntityLinguisticToken, ...]


@dataclass(frozen=True)
class _RootContext:
    subject: SourceRange
    subject_name: SourceRange
    time: SourceRange | None
    characterization: SourceRange | None
    children: dict[str, tuple[EventEntityLinguisticToken, ...]]


def _one_child(
    head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
    relation: str,
) -> EventEntityLinguisticToken | None:
    matches = tuple(t for t in direct_dependents(head, tokens) if t.dependency_relation == relation)
    return matches[0] if len(matches) == 1 else None


def _range(token: EventEntityLinguisticToken) -> SourceRange:
    return SourceRange(start=token.start, end=token.end, text=token.text)


def _quoted_characterization(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    characterization: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> SourceRange | None:
    """Return only an exact root-owned as-ADJ characterization, not quoted speech."""
    case = _one_child(characterization, tokens, "case")
    if characterization.part_of_speech != "ADJ" or case is None or case.lemma.casefold() != "as":
        return None
    branch = dependency_subtree(characterization, children)
    if any(
        t != characterization and t.dependency_relation not in {"case", "punct", "advmod"}
        for t in branch
    ):
        return None
    context = source_exact_range(source_text, branch, tokens)
    if context is None or not quotation_confined_to(
        source_text, tokens, context, allow_owned_possessives=True
    ):
        return None
    return context


def _root_context(
    *,
    event_id: str,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    governor: EventEntityLinguisticToken,
) -> _RootContext | None:
    """One owner for exact subject, temporal context and a closed root characterization."""
    if (
        governor.dependency_relation != "root"
        or not is_regular_past_verb(governor)
        or governor.lemma.casefold() in REPORTING_PREDICATE_LEMMAS
    ):
        return None
    root_dependents = direct_dependents(governor, tokens)
    if any(
        t.dependency_relation not in {"nsubj", "obj", "obl", "conj", "punct"}
        for t in root_dependents
    ):
        return None
    subject_head = _one_child(governor, tokens, "nsubj")
    if subject_head is None or subject_head.part_of_speech != "PROPN":
        return None
    children = children_by_head(tokens)
    subject_tokens = dependency_subtree(subject_head, children)
    subject = source_exact_range(source_text, subject_tokens, tokens)
    if subject is None or subject.end > governor.start:
        return None
    name = name_after_subject_title(subject, tokens)
    if name is None:
        if any(t.part_of_speech != "PROPN" for t in subject_tokens):
            return None
        name = subject
    later_obliques = tuple(
        t for t in root_dependents if t.dependency_relation == "obl" and t.start >= subject.end
    )
    characterization = None
    if has_unowned_quotation_delimiter(source_text, tokens):
        if len(later_obliques) != 1:
            return None
        characterization = _quoted_characterization(
            source_text, tokens, later_obliques[0], children
        )
        if characterization is None:
            return None
    elif later_obliques:
        return None
    # An alternative, unlike an additive conjunction, does not establish the root action.
    for sibling in (t for t in root_dependents if t.dependency_relation == "conj"):
        connective = _one_child(sibling, tokens, "cc")
        if connective is None or connective.lemma.casefold() not in {"and", "but"}:
            return None
    try:
        temporal = derive_leading_trigger_time(
            event_id=event_id,
            source_text=source_text,
            tokens=tokens,
            head=governor,
            subject=subject,
        )
    except TriggerTimeUnsupported:
        return None
    time = temporal.exact_range if temporal else None
    citations = citation_token_ids(source_text, tokens)
    if any(
        t.part_of_speech != "PUNCT"
        and t.token_id not in citations
        and t.end <= subject.start
        and (time is None or not time.start <= t.start < t.end <= time.end)
        for t in tokens
    ):
        return None
    return _RootContext(subject, name, time, characterization, children)


def _nominal_object(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> SourceRange | None:
    object_head = _one_child(head, tokens, "obj")
    if object_head is None or object_head.part_of_speech not in {"NOUN", "PROPN"}:
        return None
    object_tokens = dependency_subtree(object_head, children)
    if any(
        t.part_of_speech == "PRON"
        or t.dependency_relation
        in {
            "conj",
            "cc",
            "acl",
            "acl:relcl",
            "advcl",
            "ccomp",
            "xcomp",
            "parataxis",
            "nsubj",
            "aux",
            "cop",
            "neg",
        }
        for t in object_tokens
    ):
        return None
    object_range = source_exact_range(source_text, object_tokens, tokens)
    if (
        object_range is None
        or head.end >= object_range.start
        or source_text[head.end : object_range.start].strip()
        or any(
            source_text[a.end : b.start].strip()
            for a, b in zip(object_tokens, object_tokens[1:], strict=False)
        )
        or any(
            t.part_of_speech != "PUNCT"
            and head.start <= t.start < t.end <= object_range.end
            and t != head
            and t not in object_tokens
            for t in tokens
        )
    ):
        return None
    return object_range


def _source_arguments(
    context: _RootContext,
    object_range: SourceRange,
    head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
    scope: CoordinatedSourceClause | None = None,
) -> SourceClauseArguments:
    parts = (context.subject, object_range, *((context.time,) if context.time else ()))
    owned = tuple(
        t for t in tokens if t == head or any(p.start <= t.start < t.end <= p.end for p in parts)
    )
    return SourceClauseArguments(
        context.subject, context.subject_name, object_range, context.time, scope, owned
    )


def derive_characterized_root_arguments(
    *,
    event_id: str,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
) -> SourceClauseArguments | None:
    """Retain the root action's exact nominal object and closed as-characterization."""
    context = _root_context(
        event_id=event_id, source_text=source_text, tokens=tokens, governor=head
    )
    if context is None or context.characterization is None:
        return None
    nominal = _nominal_object(source_text, tokens, head, context.children)
    character = context.characterization
    if (
        nominal is None
        or nominal.end >= character.start
        or source_text[nominal.end : character.start].strip()
    ):
        return None
    complete = SourceRange(
        start=nominal.start, end=character.end, text=source_text[nominal.start : character.end]
    )
    return _source_arguments(context, complete, head, tokens)


def derive_coordinated_source_arguments(
    *,
    event_id: str,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
) -> SourceClauseArguments | None:
    """Own an independent additive clause and its exact root subject/time."""
    if head.dependency_relation != "conj" or not is_regular_past_verb(head):
        return None
    governor = next((t for t in tokens if t.token_id == head.head_token_id), None)
    reported_note = head.lemma.casefold() == "note"
    if governor is None or (
        head.lemma.casefold() in REPORTING_PREDICATE_LEMMAS and not reported_note
    ):
        return None
    context = _root_context(
        event_id=event_id, source_text=source_text, tokens=tokens, governor=governor
    )
    if context is None:
        return None
    # A competing explicitly named earlier conjunct cannot donate subject/time.
    for sibling in direct_dependents(governor, tokens):
        if (
            sibling.dependency_relation == "conj"
            and sibling.start < head.start
            and any(
                t.dependency_relation.startswith("nsubj")
                or t.dependency_relation in {"aux", "neg", "obl"}
                for t in direct_dependents(sibling, tokens)
            )
        ):
            return None
    dependents = direct_dependents(head, tokens)
    object_relation = "ccomp" if reported_note else "obj"
    if any(t.dependency_relation not in {"cc", object_relation, "punct"} for t in dependents):
        return None
    coordinator = _one_child(head, tokens, "cc")
    if (
        coordinator is None
        or not (
            context.subject.end
            <= governor.start
            < governor.end
            <= coordinator.start
            < coordinator.end
            <= head.start
        )
        or source_text[coordinator.end : head.start].strip()
    ):
        return None
    if reported_note:
        clause = _one_child(head, tokens, "ccomp")
        if clause is None:
            return None
        inner_subject = _one_child(clause, tokens, "nsubj")
        if inner_subject is None or inner_subject.part_of_speech != "PROPN":
            return None
        try:
            object_range = derive_reported_that_clause(
                source_text=source_text,
                tokens=tokens,
                head=head,
                clause=clause,
                children=context.children,
            ).phrase
        except ObjectComplementUnsupported:
            return None
    else:
        object_range = _nominal_object(source_text, tokens, head, context.children)
        if object_range is None:
            return None
    scoped = CoordinatedSourceClause(
        governor=_range(governor),
        coordinator=_range(coordinator),
        clause=SourceRange(
            start=head.start, end=object_range.end, text=source_text[head.start : object_range.end]
        ),
    )
    return _source_arguments(context, object_range, head, tokens, scoped)
