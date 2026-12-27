"""Exact additive-clause source roles with independently owned shared context."""

from __future__ import annotations

from dataclasses import dataclass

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
class CoordinatedSourceArguments:
    subject: SourceRange
    subject_name: SourceRange
    object: SourceRange
    time: SourceRange | None
    scope: CoordinatedSourceClause
    owned_tokens: tuple[EventEntityLinguisticToken, ...]


def _one_child(
    head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
    relation: str,
) -> EventEntityLinguisticToken | None:
    matches = tuple(t for t in direct_dependents(head, tokens) if t.dependency_relation == relation)
    return matches[0] if len(matches) == 1 else None


def _range(token: EventEntityLinguisticToken) -> SourceRange:
    return SourceRange(start=token.start, end=token.end, text=token.text)


def _shared_context_is_closed(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    governor: EventEntityLinguisticToken,
    subject: SourceRange,
) -> bool:
    """A later additive clause cannot inherit a prior characterization or report."""
    later_obliques = tuple(
        t
        for t in direct_dependents(governor, tokens)
        if t.dependency_relation == "obl" and t.start >= subject.end
    )
    if not has_unowned_quotation_delimiter(source_text, tokens):
        return not later_obliques
    if len(later_obliques) != 1:
        return False
    (characterization,) = later_obliques
    case = _one_child(characterization, tokens, "case")
    if characterization.part_of_speech != "ADJ" or case is None or case.lemma.casefold() != "as":
        return False
    context = source_exact_range(
        source_text, dependency_subtree(characterization, children_by_head(tokens)), tokens
    )
    return context is not None and quotation_confined_to(
        source_text, tokens, context, allow_owned_possessives=True
    )


def derive_coordinated_source_arguments(
    *,
    event_id: str,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
) -> CoordinatedSourceArguments | None:
    """Own an independent additive transitive clause and its exact root subject/time.

    The clause's evidence is not contiguous with its inherited arguments.
    Preserve the original attachment and use only the actual clause-owned ranges.
    """
    if head.dependency_relation != "conj" or not is_regular_past_verb(head):
        return None
    governor = next((t for t in tokens if t.token_id == head.head_token_id), None)
    if (
        governor is None
        or governor.dependency_relation != "root"
        or not is_regular_past_verb(governor)
        or governor.lemma.casefold() in REPORTING_PREDICATE_LEMMAS
        or head.lemma.casefold() in REPORTING_PREDICATE_LEMMAS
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
    graph = children_by_head(tokens)
    subject_tokens = dependency_subtree(subject_head, graph)
    subject = source_exact_range(source_text, subject_tokens, tokens)
    if subject is None:
        return None
    name = name_after_subject_title(subject, tokens)
    if name is None:
        if any(t.part_of_speech != "PROPN" for t in subject_tokens):
            return None
        name = subject
    if not _shared_context_is_closed(source_text, tokens, governor, subject):
        return None

    # Alternatives or a competing explicitly named earlier conjunct cannot
    # donate a subject/time by grammatical guesswork.
    siblings = tuple(t for t in root_dependents if t.dependency_relation == "conj")
    for sibling in siblings:
        connective = _one_child(sibling, tokens, "cc")
        if connective is None or connective.lemma.casefold() not in {"and", "but"}:
            return None
        if sibling.start < head.start and any(
            t.dependency_relation.startswith("nsubj")
            or t.dependency_relation in {"aux", "neg", "obl"}
            for t in direct_dependents(sibling, tokens)
        ):
            return None
    dependents = direct_dependents(head, tokens)
    if any(t.dependency_relation not in {"cc", "obj", "punct"} for t in dependents):
        return None
    coordinator = _one_child(head, tokens, "cc")
    object_head = _one_child(head, tokens, "obj")
    if (
        coordinator is None
        or object_head is None
        or object_head.part_of_speech not in {"NOUN", "PROPN"}
    ):
        return None
    if (
        not subject.end
        <= governor.start
        < governor.end
        <= coordinator.start
        < coordinator.end
        <= head.start
        or source_text[coordinator.end : head.start].strip()
    ):
        return None
    object_tokens = dependency_subtree(object_head, graph)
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
    ):
        return None
    if any(
        t.part_of_speech != "PUNCT"
        and head.start <= t.start < t.end <= object_range.end
        and t != head
        and t not in object_tokens
        for t in tokens
    ):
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
    scoped = CoordinatedSourceClause(
        governor=_range(governor),
        coordinator=_range(coordinator),
        clause=SourceRange(
            start=head.start, end=object_range.end, text=source_text[head.start : object_range.end]
        ),
    )
    owned = tuple(
        t
        for t in tokens
        if t == head
        or t in subject_tokens
        or t in object_tokens
        or (time is not None and time.start <= t.start < t.end <= time.end)
    )
    return CoordinatedSourceArguments(subject, name, object_range, time, scoped, owned)
