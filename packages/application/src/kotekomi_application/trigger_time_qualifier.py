"""Separate validated oblique arguments from the trigger's time expression."""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.coordinated_partners import PartnerPair, derive_partner_pair
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.exact_argument_interpretation import (
    ExactArgumentInterpretation,
    ExactArgumentRule,
    validate_exact_argument_interpretation,
)
from kotekomi_application.nominal_predicate import NominalPredicate, derive_bound_arguments
from kotekomi_application.prepositional_predicate import (
    PrepositionalPredicateArguments,
    prepositional_predicate_arguments,
)
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import (
    BoundArguments,
    announcement_clauses,
    children_by_head,
    dependency_subtree,
    source_exact_range,
    trigger_head_token,
)
from kotekomi_application.trigger_scope_split import fronted_reporting_carrier

_EventId = Annotated[
    str, Field(pattern=r"^(?:(?:TGE|AHE)-[0-9]{3}|sge_[A-Za-z0-9][A-Za-z0-9_-]*)$")
]

_TRIGGER_ADJUNCT_RELATION = "obl"
_TEMPORAL_PREPOSITIONS = frozenset(
    {
        "in",
        "on",
        "at",
        "since",
        "during",
        "until",
        "after",
        "before",
        "by",
        "from",
        "prior",
        "as",
        "through",
        "within",
    }
)
_MONTH_LEMMAS = frozenset(
    {
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
    }
)
_TEMPORAL_NOUN_LEMMAS = frozenset(
    {
        "year",
        "month",
        "week",
        "day",
        "decade",
        "century",
        "morning",
        "afternoon",
        "evening",
        "night",
        "today",
        "yesterday",
        "tomorrow",
        "tonight",
        "spring",
        "summer",
        "autumn",
        "winter",
    }
)
_PERMITTED_ADJUNCT_RELATIONS = frozenset(
    {
        "case",
        "det",
        "amod",
        "nummod",
        "compound",
        "flat",
        "fixed",
        "punct",
        "nmod:tmod",
        "advmod",
    }
)
_YEAR = re.compile(r"^(1[0-9]{3}|2[0-9]{3})$")


class TriggerTimeUnsupported(ValueError):
    """The trigger's oblique content is not a time expression this Assertion can carry."""


class TriggerTimeQualifier(BaseModel):
    """One exact source time expression attached to a trigger head."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    event_id: _EventId
    exact_range: SourceRange

    @model_validator(mode="after")
    def validate_contract(self) -> TriggerTimeQualifier:
        if not self.exact_range.text.strip():
            raise ValueError("A trigger time qualifier requires text.")
        return self


def _has_temporal_evidence(tokens: tuple[EventEntityLinguisticToken, ...]) -> bool:
    for token in tokens:
        lemma = token.lemma.casefold()
        if token.part_of_speech == "NUM" and _YEAR.match(token.text):
            return True
        if lemma in _MONTH_LEMMAS or lemma in _TEMPORAL_NOUN_LEMMAS:
            return True
    return False


class TriggerArguments(BaseModel):
    """Time and content must come from the same assignment of tokens."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    time: TriggerTimeQualifier | None = None
    reporting_carrier: SourceRange | None = None
    relative_time_clause_head_id: str | None = None
    partners: PartnerPair | None = None
    bound: BoundArguments | None = None
    prepositional: PrepositionalPredicateArguments | None = None


def derive_trigger_time_qualifier(
    *,
    event_id: str,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    trigger_head_start: int,
    trigger_head_end: int,
) -> TriggerTimeQualifier | None:
    """Return the time remaining after assigning any supported counterpart phrase."""
    return derive_trigger_arguments(
        event_id=event_id,
        source_text=source_text,
        tokens=tokens,
        trigger_head_start=trigger_head_start,
        trigger_head_end=trigger_head_end,
    ).time


def derive_trigger_arguments(
    *,
    review_recipient: bool = False,
    exact_arguments: ExactArgumentInterpretation | None = None,
    inspect_reporting_carrier: bool = False,
    event_id: str,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    trigger_head_start: int,
    trigger_head_end: int,
) -> TriggerArguments:
    """Classify direct obliques, optionally recovering reporting evidence after a time hold."""
    if not 0 <= trigger_head_start < trigger_head_end <= len(source_text):
        raise ValueError("Trigger coordinates are outside the source text.")
    for token in tokens:
        if not 0 <= token.start < token.end <= len(source_text):
            raise ValueError("Time derivation token coordinates are outside the source text.")
        if source_text[token.start : token.end] != token.text:
            raise ValueError("Time derivation token text disagrees with the source text.")
    head = trigger_head_token(trigger_head_start, trigger_head_end, tokens)
    if head is None:
        raise TriggerTimeUnsupported("The trigger head is not one token.")
    if exact_arguments is not None:
        if exact_arguments.predicate_head_token_id != head.token_id:
            raise ValueError("Stored exact arguments belong to another predicate head.")
        validate_exact_argument_interpretation(
            interpretation=exact_arguments,
            source_text=source_text,
            tokens=tokens,
        )
        if exact_arguments.rule is ExactArgumentRule.PREPOSITIONAL_PREDICATE:
            return TriggerArguments(
                prepositional=PrepositionalPredicateArguments(
                    subject=exact_arguments.subject,
                    object=exact_arguments.object,
                    subject_head_token_id=exact_arguments.subject_head_token_id,
                    object_head_token_id=exact_arguments.object_head_token_id,
                )
            )
    else:
        prepositional = prepositional_predicate_arguments(
            source_text=source_text, predicate_head=head, tokens=tokens
        )
        if prepositional is not None:
            # This recognized predicate consumes its sole oblique as the object.
            return TriggerArguments(prepositional=prepositional)
    children = children_by_head(tokens)
    dependents = children.get(head.token_id, ())
    bound = derive_bound_arguments(
        head, tokens, children, source_text, review_recipient=review_recipient
    )
    if isinstance(bound, NominalPredicate):
        # A trailing time (for example "on Monday") cannot supply the object.
        if _has_temporal_evidence((bound.object_head,)) or bound.object_head.lemma.casefold() in {
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        }:
            raise TriggerTimeUnsupported("A time expression cannot supply a nominal complement.")
        # The verb governs the introductory time.
        times = [
            t
            for t in children.get(bound.verb.token_id, ())
            if t.dependency_relation == "obl" and t != bound.object_head
        ]
        if not times:
            return TriggerArguments(bound=bound)
        if len(times) != 1 or times[0].sentence_id != head.sentence_id:
            raise TriggerTimeUnsupported("Ambiguous time on a supporting verb.")
        time = _time_from_oblique(
            event_id, source_text, tokens, times[0], children, allow_period=True
        )
        if time.exact_range.end > bound.subject_range.start:
            raise TriggerTimeUnsupported("Only a leading time can qualify this nominal Event.")
        return TriggerArguments(bound=bound, time=time)
    if bound is not None:
        # Shared participation consumes its only oblique.
        return TriggerArguments(bound=bound)
    partners = derive_partner_pair(head, children, source_text)
    clauses = announcement_clauses(head, dependents)
    adjuncts = [
        child
        for child in dependents
        if child.sentence_id == head.sentence_id
        and (partners is None or child.token_id != partners.head_id)
        and not _inside_exact_object(child, children, exact_arguments)
        and (
            child.dependency_relation == _TRIGGER_ADJUNCT_RELATION
            or (clauses and child.dependency_relation == "obl:unmarked")
        )
    ]
    relative = _leading_relative_time_clause(source_text, head, tokens, children)

    def resolve(reporting_carrier: SourceRange | None = None) -> TriggerArguments:
        if relative is not None and adjuncts:
            raise TriggerTimeUnsupported("The trigger has competing time attachments.")
        if len(adjuncts) > 1:
            raise TriggerTimeUnsupported("The trigger carries more than one oblique dependent.")
        clause_id = None
        time = None
        if relative is not None:
            clause_id, time_range = relative
            time = TriggerTimeQualifier(event_id=event_id, exact_range=time_range)
        elif adjuncts:
            time = _time_from_oblique(event_id, source_text, tokens, adjuncts[0], children)
        return TriggerArguments(
            time=time,
            relative_time_clause_head_id=clause_id,
            reporting_carrier=reporting_carrier,
            partners=partners,
        )

    try:
        return resolve()
    except TriggerTimeUnsupported:
        if not inspect_reporting_carrier:
            raise
        reporting = fronted_reporting_carrier(
            source_text,
            head,
            tuple(adjuncts),
            children,
            tuple(token for token in tokens if token.sentence_id == head.sentence_id),
        )
        if reporting is None:
            raise
        outlet, reporting_carrier = reporting
        adjuncts.remove(outlet)
        return resolve(reporting_carrier)


def derive_leading_trigger_time(
    *,
    event_id: str,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
    subject: SourceRange,
) -> TriggerTimeQualifier | None:
    """A shared coordinate context can only inherit one explicit leading time."""
    children = children_by_head(tokens)
    adjuncts = tuple(
        t
        for t in children.get(head.token_id, ())
        if t.dependency_relation in {"obl", "obl:unmarked"} and t.start < subject.start
    )
    if not adjuncts:
        return None
    if len(adjuncts) != 1:
        raise TriggerTimeUnsupported("Competing leading coordinate time attachments.")
    result = _time_from_oblique(event_id, source_text, tokens, adjuncts[0], children)
    if result.exact_range.end > subject.start:
        raise TriggerTimeUnsupported("Shared time is not before the subject.")
    return result


def _leading_relative_time_clause(
    source_text: str,
    head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> tuple[str, SourceRange] | None:
    """Keep a leading before/after clause attached to the independently governed action."""
    dependents = children.get(head.token_id, ())
    subjects = tuple(t for t in dependents if t.dependency_relation == "nsubj")
    if (
        head.dependency_relation != "root"
        or head.part_of_speech != "VERB"
        or len(subjects) != 1
        or sum(t.dependency_relation == "xcomp" for t in dependents) != 1
    ):
        return None
    clauses = tuple(t for t in dependents if t.dependency_relation == "advcl")
    if len(clauses) != 1:
        return None
    (clause,) = clauses
    arguments = children.get(clause.token_id, ())
    markers = tuple(t for t in arguments if t.dependency_relation == "mark")
    if (
        clause.part_of_speech != "VERB"
        or len(markers) != 1
        or markers[0].part_of_speech != "SCONJ"
        or markers[0].text.casefold() not in {"after", "before"}
        or sum(t.dependency_relation == "nsubj" for t in arguments) != 1
    ):
        return None
    subtree = dependency_subtree(clause, children)
    comma = subtree[-1]
    subject_tokens = dependency_subtree(subjects[0], children)
    subject_start = min(t.start for t in subject_tokens)
    if any(t.sentence_id != head.sentence_id for t in (*subtree, *subject_tokens)):
        raise TriggerTimeUnsupported("The relative time attachment crosses a sentence boundary.")
    if (
        subtree[0] != markers[0]
        or comma.text != ","
        or comma.head_token_id != clause.token_id
        or not comma.end < subject_start < head.start
    ):
        return None
    sentence = tuple(t for t in tokens if t.sentence_id == head.sentence_id)
    time = source_exact_range(source_text, subtree[:-1], sentence)
    if (
        time is None
        or time.end > comma.start
        or source_text[time.end : comma.start].strip()
        or source_text[comma.end : subject_start].strip()
    ):
        return None
    return clause.token_id, time


def _inside_exact_object(
    token: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
    exact_arguments: ExactArgumentInterpretation | None,
) -> bool:
    """Recognize an oblique already carried by the stored exact object."""
    if exact_arguments is None:
        return False
    return all(
        exact_arguments.object.start <= item.start and item.end <= exact_arguments.object.end
        for item in dependency_subtree(token, children)
    )


def _time_from_oblique(
    event_id: str,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    adjunct: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
    *,
    allow_period: bool = False,
) -> TriggerTimeQualifier:
    subtree = dependency_subtree(adjunct, children)
    identifiers = {token.token_id for token in subtree}
    span_start = subtree[0].start
    span_end = subtree[-1].end
    for token in tokens:
        if span_start <= token.start and token.end <= span_end:
            if token.token_id not in identifiers:
                raise TriggerTimeUnsupported("The oblique subtree is not contiguous.")
    if adjunct.dependency_relation == "obl:unmarked":
        # Preserve the relative expression as written. Its anchor can be unknown.
        start, end = subtree[0].start, adjunct.end
        text = source_text[start:end]
        if (
            not re.fullmatch(r"the\s+following\s+(?:day|week|month|year)", text, re.IGNORECASE)
            or any(t.sentence_id != adjunct.sentence_id for t in subtree)
            or any(t.end > end and t.dependency_relation != "punct" for t in subtree)
        ):
            raise TriggerTimeUnsupported("Unsupported unmarked announcement time.")
        return TriggerTimeQualifier(
            event_id=event_id, exact_range=SourceRange(start=start, end=end, text=text)
        )
    unmarked_years = [token for token in subtree if token.dependency_relation == "nmod:unmarked"]
    if unmarked_years and (
        len(unmarked_years) != 1
        or adjunct.lemma.casefold() not in _MONTH_LEMMAS
        or unmarked_years[0].head_token_id != adjunct.token_id
        or unmarked_years[0].sentence_id != adjunct.sentence_id
        or unmarked_years[0].start < adjunct.end
        or unmarked_years[0].part_of_speech != "NUM"
        or not _YEAR.fullmatch(unmarked_years[0].text)
        or children.get(unmarked_years[0].token_id)
    ):
        raise TriggerTimeUnsupported("An unmarked year requires one month head and no dependents.")
    relations = {token.dependency_relation for token in subtree if token is not adjunct}
    if not relations <= _PERMITTED_ADJUNCT_RELATIONS | {"nmod:unmarked"}:
        raise TriggerTimeUnsupported("The oblique carries content this Assertion cannot represent.")
    for token in subtree:
        if token.dependency_relation == "nmod":
            raise TriggerTimeUnsupported("The oblique carries a second prepositional complement.")
    cases = [token for token in subtree if token.dependency_relation == "case"]
    if len(cases) != 1:
        raise TriggerTimeUnsupported("The oblique requires exactly one case marker.")
    preposition = cases[0].lemma.casefold()
    if preposition not in _TEMPORAL_PREPOSITIONS:
        raise TriggerTimeUnsupported("The oblique does not open with a temporal preposition.")
    named_period = (
        allow_period
        and preposition in {"in", "during"}
        and adjunct.lemma.casefold() in {"administration", "term", "tenure"}
        and any(
            t.part_of_speech == "PROPN" and t.head_token_id == adjunct.token_id for t in subtree
        )
        and all(
            t.dependency_relation in {"case", "compound", "det", "punct", "flat"} or t == adjunct
            for t in subtree
        )
    )
    if preposition != "prior" and not named_period and not _has_temporal_evidence(subtree):
        raise TriggerTimeUnsupported("The oblique carries no temporal evidence.")
    kept = [token for token in subtree if token.dependency_relation != "punct"]
    if not kept:
        raise TriggerTimeUnsupported("The oblique is only punctuation.")
    start = kept[0].start
    end = kept[-1].end
    return TriggerTimeQualifier(
        event_id=event_id,
        exact_range=SourceRange(start=start, end=end, text=source_text[start:end]),
    )
