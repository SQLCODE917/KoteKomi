"""One typed exact-role decision shared by review-packet consumers."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.prepositional_predicate import prepositional_predicate_arguments
from kotekomi_application.public_perfect_action import bind_public_perfect_action
from kotekomi_application.quoted_reporting import (
    ContinuedQuotationAttribution,
    continued_quotation_attribution,
    quoted_reporting_arguments,
)
from kotekomi_application.semantic_proposition import PublicPerfectPredicate
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import children_by_head

_SUBJECT_CONTENT_RELATIONS = frozenset(
    {"amod", "case", "compound", "det", "flat", "nmod", "nmod:poss"}
)
_ABOUT_CONTENT_RELATIONS = frozenset(
    {"advcl", "advmod", "amod", "cc", "conj", "det", "mark", "obj", "punct"}
)
_EXCITED_CONTENT_RELATIONS = frozenset(
    {"advcl", "amod", "case", "cc", "compound", "conj", "det", "mark", "obj", "obl", "xcomp"}
)
_INVITATION_CONTENT_RELATIONS = frozenset(
    {"acl", "advcl", "amod", "cc", "compound", "conj", "det", "iobj", "mark", "obj", "xcomp"}
)
_TERMINAL_PUNCTUATION = frozenset({".", "!", "?"})


class ExactArgumentRule(StrEnum):
    """The bounded grammatical rule that owns one exact-role decision."""

    QUOTED_REPORTING = "quoted_reporting"
    PREPOSITIONAL_PREDICATE = "prepositional_predicate"
    COPULAR_ABOUT_GERUND = "copular_about_gerund"
    COPULAR_EXCITED_XCOMP = "copular_excited_xcomp"
    COMMUNITY_INVITATION = "community_invitation"
    PUBLIC_PERFECT_TRANSITIVE = "public_perfect_transitive"


class ExactArgumentInterpretation(BaseModel):
    """The sole exact-role decision stored on a Candidate inventory."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    rule: ExactArgumentRule
    predicate_head_token_id: str = Field(pattern=r"^t[1-9][0-9]*$")
    relation_label: str = Field(min_length=1)
    relation_range: SourceRange
    subject: SourceRange
    subject_head_token_id: str = Field(pattern=r"^t[1-9][0-9]*$")
    object: SourceRange
    object_head_token_id: str = Field(pattern=r"^t[1-9][0-9]*$")
    continued_attribution: ContinuedQuotationAttribution | None = None
    source_named_subject: SourceRange | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    public_perfect_predicate: PublicPerfectPredicate | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


def interpret_exact_arguments(
    *,
    source_text: str,
    predicate_head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> ExactArgumentInterpretation | None:
    """Resolve one bounded exact-role rule once for all later consumers."""
    by_id = {token.token_id: token for token in tokens}
    if by_id.get(predicate_head.token_id) != predicate_head:
        raise ValueError("Exact-argument head is absent from the linguistic evidence.")
    _validate_tokens(source_text, tokens)

    quoted = quoted_reporting_arguments(
        source_text=source_text,
        reporting_head=predicate_head,
        tokens=tokens,
    )
    if quoted is not None:
        return _interpretation(
            rule=ExactArgumentRule.QUOTED_REPORTING,
            predicate_head=predicate_head,
            source_text=source_text,
            subject=quoted.speaker,
            subject_head_token_id=quoted.speaker_head_token_id,
            object_range=quoted.quotation,
            object_head_token_id=quoted.quotation_head_token_id,
        )

    public = bind_public_perfect_action(source_text, predicate_head, tokens)
    if public is not None:
        return _interpretation(
            rule=ExactArgumentRule.PUBLIC_PERFECT_TRANSITIVE,
            predicate_head=predicate_head,
            source_text=source_text,
            subject=public.subject,
            subject_head_token_id=public.subject_head.token_id,
            object_range=public.object,
            object_head_token_id=public.object_head.token_id,
            source_named_subject=public.subject_name,
            public_perfect_predicate=public.predicate,
        )

    invitation = _community_invitation(source_text, predicate_head, tokens)
    if invitation is not None:
        subject, subject_head, object_range, object_head = invitation
        return _interpretation(
            rule=ExactArgumentRule.COMMUNITY_INVITATION,
            predicate_head=predicate_head,
            source_text=source_text,
            subject=subject,
            subject_head_token_id=subject_head.token_id,
            object_range=object_range,
            object_head_token_id=object_head.token_id,
        )

    prepositional = prepositional_predicate_arguments(
        source_text=source_text,
        predicate_head=predicate_head,
        tokens=tokens,
    )
    if prepositional is not None:
        return _interpretation(
            rule=ExactArgumentRule.PREPOSITIONAL_PREDICATE,
            predicate_head=predicate_head,
            source_text=source_text,
            subject=prepositional.subject,
            subject_head_token_id=prepositional.subject_head_token_id,
            object_range=prepositional.object,
            object_head_token_id=prepositional.object_head_token_id,
            continued=continued_quotation_attribution(
                source_text=source_text,
                event_head=predicate_head,
                tokens=tokens,
            ),
        )

    copular = _copular_excited_xcomp(source_text, predicate_head, tokens)
    if copular is not None:
        subject, subject_head, relation, object_range, object_head = copular
        return _interpretation(
            rule=ExactArgumentRule.COPULAR_EXCITED_XCOMP,
            predicate_head=predicate_head,
            source_text=source_text,
            relation=relation,
            subject=subject,
            subject_head_token_id=subject_head.token_id,
            object_range=object_range,
            object_head_token_id=object_head.token_id,
            continued=continued_quotation_attribution(
                source_text=source_text,
                event_head=predicate_head,
                tokens=tokens,
            ),
        )

    copular = _copular_about_gerund(source_text, predicate_head, tokens)
    if copular is None:
        return None
    subject, subject_head, relation, object_range = copular
    return _interpretation(
        rule=ExactArgumentRule.COPULAR_ABOUT_GERUND,
        predicate_head=predicate_head,
        source_text=source_text,
        relation=relation,
        subject=subject,
        subject_head_token_id=subject_head.token_id,
        object_range=object_range,
        object_head_token_id=predicate_head.token_id,
        continued=continued_quotation_attribution(
            source_text=source_text,
            event_head=predicate_head,
            tokens=tokens,
        ),
    )


def _community_invitation(
    source_text: str,
    predicate_head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> (
    tuple[
        SourceRange,
        EventEntityLinguisticToken,
        SourceRange,
        EventEntityLinguisticToken,
    ]
    | None
):
    if (
        predicate_head.part_of_speech != "VERB"
        or predicate_head.lemma.casefold() != "invite"
        or predicate_head.dependency_relation != "root"
    ):
        return None
    children = children_by_head(tokens)
    dependents = tuple(
        token
        for token in children.get(predicate_head.token_id, ())
        if token.sentence_id == predicate_head.sentence_id
    )
    subjects = tuple(token for token in dependents if token.dependency_relation == "nsubj")
    audiences = tuple(token for token in dependents if token.dependency_relation == "iobj")
    complements = tuple(token for token in dependents if token.dependency_relation == "xcomp")
    if len(subjects) != 1 or len(audiences) != 1 or len(complements) != 1:
        return None
    subject_head = subjects[0]
    audience_head = audiences[0]
    complement_head = complements[0]
    markers = tuple(
        token
        for token in children.get(complement_head.token_id, ())
        if token.dependency_relation == "mark" and token.lemma.casefold() == "to"
    )
    if len(markers) != 1:
        return None
    marker = markers[0]
    if not (
        subject_head.end
        < predicate_head.start
        < audience_head.end
        < marker.start
        < complement_head.end
    ):
        return None

    subject_tokens = _subtree(subject_head, children)
    if any(
        token != subject_head and token.dependency_relation not in _SUBJECT_CONTENT_RELATIONS
        for token in subject_tokens
    ):
        return None
    subject = _range(source_text, subject_tokens)

    content = tuple(
        sorted(
            {
                token.token_id: token
                for token in (
                    *_subtree(audience_head, children),
                    *_subtree(complement_head, children),
                )
                if token.part_of_speech != "PUNCT"
            }.values(),
            key=lambda token: token.start,
        )
    )
    if audience_head not in content or complement_head not in content or marker not in content:
        return None
    if any(token.dependency_relation not in _INVITATION_CONTENT_RELATIONS for token in content):
        return None
    object_range = _range(source_text, content)
    covered = {
        token.token_id
        for token in tokens
        if token.sentence_id == predicate_head.sentence_id
        and object_range.start <= token.start
        and token.end <= object_range.end
    }
    if covered != {token.token_id for token in content}:
        return None
    return subject, subject_head, object_range, audience_head


def _copular_excited_xcomp(
    source_text: str,
    predicate_head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> (
    tuple[
        SourceRange,
        EventEntityLinguisticToken,
        EventEntityLinguisticToken,
        SourceRange,
        EventEntityLinguisticToken,
    ]
    | None
):
    if predicate_head.part_of_speech != "VERB" or predicate_head.dependency_relation != "xcomp":
        return None
    by_id = {token.token_id: token for token in tokens}
    adjective = by_id.get(predicate_head.head_token_id or "")
    if (
        adjective is None
        or adjective.part_of_speech != "ADJ"
        or adjective.lemma.casefold() != "excited"
        or adjective.dependency_relation != "root"
        or adjective.sentence_id != predicate_head.sentence_id
    ):
        return None
    children = children_by_head(tokens)
    dependents = tuple(
        token
        for token in children.get(adjective.token_id, ())
        if token.sentence_id == adjective.sentence_id
    )
    subjects = tuple(token for token in dependents if token.dependency_relation == "nsubj")
    copulas = tuple(
        token
        for token in dependents
        if token.dependency_relation == "cop" and token.lemma.casefold() == "be"
    )
    complements = tuple(token for token in dependents if token.dependency_relation == "xcomp")
    markers = tuple(
        token
        for token in children.get(predicate_head.token_id, ())
        if token.dependency_relation == "mark" and token.lemma.casefold() == "to"
    )
    if (
        len(subjects) != 1
        or len(copulas) != 1
        or complements != (predicate_head,)
        or len(markers) != 1
    ):
        return None
    subject_head = subjects[0]
    relation = copulas[0]
    marker = markers[0]
    if not subject_head.end < relation.start < adjective.start < marker.start < predicate_head.end:
        return None

    subject_tokens = _subtree(subject_head, children)
    if any(
        token != subject_head and token.dependency_relation not in _SUBJECT_CONTENT_RELATIONS
        for token in subject_tokens
    ):
        return None
    subject = _range(source_text, subject_tokens)

    excluded = {token.token_id for token in subject_tokens} | {relation.token_id}
    content = tuple(
        token
        for token in _subtree(adjective, children)
        if token.token_id not in excluded and token.part_of_speech != "PUNCT"
    )
    if adjective not in content or predicate_head not in content or marker not in content:
        return None
    if any(
        token != adjective and token.dependency_relation not in _EXCITED_CONTENT_RELATIONS
        for token in content
    ):
        return None
    object_range = _range(source_text, content)
    covered = {
        token.token_id
        for token in tokens
        if token.sentence_id == adjective.sentence_id
        and object_range.start <= token.start
        and token.end <= object_range.end
    }
    if covered != {token.token_id for token in content}:
        return None
    return subject, subject_head, relation, object_range, adjective


def validate_exact_argument_interpretation(
    *,
    interpretation: ExactArgumentInterpretation,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> None:
    """Check stored source evidence without repeating its grammatical decision."""
    _validate_tokens(source_text, tokens)
    by_id = {token.token_id: token for token in tokens}
    try:
        predicate_head = by_id[interpretation.predicate_head_token_id]
        subject_head = by_id[interpretation.subject_head_token_id]
        object_head = by_id[interpretation.object_head_token_id]
    except KeyError as error:
        raise ValueError("Stored exact arguments reference absent linguistic evidence.") from error

    for role in (
        interpretation.relation_range,
        interpretation.subject,
        interpretation.object,
    ):
        _validate_source_range(source_text, role)
    _require_token_inside(subject_head, interpretation.subject, "subject")
    _require_token_inside(object_head, interpretation.object, "object")

    relation_tokens = tuple(
        token
        for token in tokens
        if token.start == interpretation.relation_range.start
        and token.end == interpretation.relation_range.end
    )
    if (
        len(relation_tokens) != 1
        or relation_tokens[0].lemma.casefold() != interpretation.relation_label
        or relation_tokens[0].sentence_id != predicate_head.sentence_id
    ):
        raise ValueError("Stored exact relation disagrees with its linguistic evidence.")

    public = interpretation.public_perfect_predicate
    name = interpretation.source_named_subject
    if interpretation.rule is ExactArgumentRule.PUBLIC_PERFECT_TRANSITIVE:
        if public is None or name is None:
            raise ValueError("Public perfect exact roles lack their bound predicate and name.")
        for value in (public.auxiliary, public.manner, name):
            _validate_source_range(source_text, value)
        if not (
            interpretation.subject.start
            <= name.start
            < name.end
            <= interpretation.subject.end
            <= public.auxiliary.start
            < public.auxiliary.end
            <= public.manner.start
            < public.manner.end
            <= relation_tokens[0].start
        ):
            raise ValueError("Public perfect scope disagrees with its exact source roles.")
        for value, relation in ((public.auxiliary, "aux"), (public.manner, "advmod")):
            if not any(
                t.start == value.start
                and t.end == value.end
                and t.dependency_relation == relation
                and t.head_token_id == predicate_head.token_id
                for t in tokens
            ):
                raise ValueError("Public perfect scope differs from its dependency owner.")
    elif public is not None or name is not None:
        raise ValueError("Unrelated exact arguments cannot carry public perfect scope.")

    continued = interpretation.continued_attribution
    if continued is None:
        return
    for evidence in (continued.speaker, continued.carrier, continued.continuation):
        _validate_source_range(source_text, evidence)
    if not (
        continued.carrier.start <= continued.speaker.start
        and continued.speaker.end <= continued.carrier.end
        and continued.carrier.end <= continued.continuation.start
        and continued.continuation.start <= predicate_head.start
        and predicate_head.end <= continued.continuation.end
    ):
        raise ValueError("Stored continued attribution has inconsistent source evidence.")


def _interpretation(
    *,
    rule: ExactArgumentRule,
    predicate_head: EventEntityLinguisticToken,
    source_text: str,
    subject: SourceRange,
    subject_head_token_id: str,
    object_range: SourceRange,
    object_head_token_id: str,
    relation: EventEntityLinguisticToken | None = None,
    continued: ContinuedQuotationAttribution | None = None,
    source_named_subject: SourceRange | None = None,
    public_perfect_predicate: PublicPerfectPredicate | None = None,
) -> ExactArgumentInterpretation:
    relation_token = relation or predicate_head
    relation_range = SourceRange(
        start=relation_token.start,
        end=relation_token.end,
        text=source_text[relation_token.start : relation_token.end],
    )
    return ExactArgumentInterpretation(
        rule=rule,
        predicate_head_token_id=predicate_head.token_id,
        relation_label=relation_token.lemma.casefold(),
        relation_range=relation_range,
        subject=subject,
        subject_head_token_id=subject_head_token_id,
        object=object_range,
        object_head_token_id=object_head_token_id,
        continued_attribution=continued,
        source_named_subject=source_named_subject,
        public_perfect_predicate=public_perfect_predicate,
    )


def _copular_about_gerund(
    source_text: str,
    predicate_head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> (
    tuple[
        SourceRange,
        EventEntityLinguisticToken,
        EventEntityLinguisticToken,
        SourceRange,
    ]
    | None
):
    if predicate_head.part_of_speech != "VERB":
        return None
    children = children_by_head(tokens)
    dependents = tuple(
        token
        for token in children.get(predicate_head.token_id, ())
        if token.sentence_id == predicate_head.sentence_id
    )
    subjects = tuple(token for token in dependents if token.dependency_relation == "nsubj:outer")
    copulas = tuple(
        token
        for token in dependents
        if token.dependency_relation == "cop" and token.lemma.casefold() == "be"
    )
    markers = tuple(
        token
        for token in dependents
        if token.dependency_relation == "mark" and token.lemma.casefold() == "about"
    )
    if len(subjects) != 1 or len(copulas) != 1 or len(markers) != 1:
        return None
    subject_head = subjects[0]
    relation = copulas[0]
    marker = markers[0]
    if not subject_head.end < relation.start < marker.start < predicate_head.end:
        return None

    subject_tokens = _subtree(subject_head, children)
    if any(
        token != subject_head and token.dependency_relation not in _SUBJECT_CONTENT_RELATIONS
        for token in subject_tokens
    ):
        return None
    subject = _range(source_text, subject_tokens)

    predicate_tokens = _subtree(predicate_head, children)
    content = tuple(
        token
        for token in predicate_tokens
        if token.start >= marker.start
        and not (token.part_of_speech == "PUNCT" and token.text in _TERMINAL_PUNCTUATION)
    )
    if marker not in content or predicate_head not in content:
        return None
    if any(
        token != predicate_head and token.dependency_relation not in _ABOUT_CONTENT_RELATIONS
        for token in content
    ):
        return None
    object_range = _range(source_text, content)
    covered = {
        token.token_id
        for token in tokens
        if token.sentence_id == predicate_head.sentence_id
        and object_range.start <= token.start
        and token.end <= object_range.end
    }
    if covered != {token.token_id for token in content}:
        return None
    return subject, subject_head, relation, object_range


def _subtree(
    root: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> tuple[EventEntityLinguisticToken, ...]:
    found: dict[str, EventEntityLinguisticToken] = {}
    pending = [root]
    while pending:
        token = pending.pop()
        if token.token_id in found or token.sentence_id != root.sentence_id:
            continue
        found[token.token_id] = token
        pending.extend(children.get(token.token_id, ()))
    return tuple(sorted(found.values(), key=lambda token: token.start))


def _range(source_text: str, tokens: tuple[EventEntityLinguisticToken, ...]) -> SourceRange:
    start = tokens[0].start
    end = tokens[-1].end
    return SourceRange(start=start, end=end, text=source_text[start:end])


def _validate_source_range(source_text: str, source_range: SourceRange) -> None:
    if (
        not 0 <= source_range.start < source_range.end <= len(source_text)
        or source_text[source_range.start : source_range.end] != source_range.text
    ):
        raise ValueError("Stored exact arguments disagree with the source text.")


def _require_token_inside(
    token: EventEntityLinguisticToken, source_range: SourceRange, role: str
) -> None:
    if not source_range.start <= token.start < token.end <= source_range.end:
        raise ValueError(f"Stored exact {role} head is outside its source evidence.")


def _validate_tokens(source_text: str, tokens: tuple[EventEntityLinguisticToken, ...]) -> None:
    for token in tokens:
        if (
            not 0 <= token.start < token.end <= len(source_text)
            or source_text[token.start : token.end] != token.text
        ):
            raise ValueError("Exact-argument token disagrees with the source text.")
