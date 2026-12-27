"""Source-exact clausal objects shared by review and Assertion construction."""

import re
from dataclasses import dataclass
from itertools import pairwise

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import (
    announcement_clauses,
    children_by_head,
    dependency_subtree,
    direct_dependents,
    source_exact_range,
    trigger_head_token,
)


class ObjectComplementUnsupported(ValueError):
    """The object offers no completion this construction can represent."""


@dataclass(frozen=True)
class ClauseContent:
    """Only the governing predicate makes a claim. Keep the inner wording intact."""

    phrase: SourceRange
    action_verb: SourceRange | None = None


# An xcomp can also express raising ("seems to") or take a different subject
# ("asked them to"). Admit only a known governor with no intervening object.
_INFINITIVE = frozenset(
    {
        "agree",
        "aim",
        "attempt",
        "choose",
        "decide",
        "decline",
        "fail",
        "hope",
        "intend",
        "manage",
        "offer",
        "plan",
        "pledge",
        "promise",
        "refuse",
        "resolve",
        "seek",
        "threaten",
        "try",
        "undertake",
        "vow",
    }
)
_GERUND = frozenset(
    {
        "acknowledge",
        "admit",
        "avoid",
        "consider",
        "contemplate",
        "deny",
        "finish",
        "postpone",
        "propose",
        "reject",
        "risk",
    }
)


def governed_action_controller(
    action: EventEntityLinguisticToken, tokens: tuple[EventEntityLinguisticToken, ...]
) -> EventEntityLinguisticToken | None:
    """Bind an open verbal complement to an existing subject-control governor."""
    if action.dependency_relation != "xcomp" or action.part_of_speech != "VERB":
        return None
    return next(
        (
            token
            for token in tokens
            if token.token_id == action.head_token_id
            and token.sentence_id == action.sentence_id
            and token.lemma.casefold() in _INFINITIVE | _GERUND
        ),
        None,
    )


def governed_action_source_ranges(
    *,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    governor: SourceRange,
    action: SourceRange,
    object_range: SourceRange,
) -> tuple[SourceRange, SourceRange] | None:
    """Show a unique controller and its exact clause for an unresolved governed action."""
    if any(
        source_text[span.start : span.end] != span.text for span in (governor, action, object_range)
    ):
        return None
    child = trigger_head_token(action.start, action.end, tokens)
    if child is None or (child.start, child.end) != (action.start, action.end):
        return None
    head = governed_action_controller(child, tokens)
    if (
        head is None
        or (head.start, head.end) != (governor.start, governor.end)
        or head.dependency_relation != "root"
        or head.head_token_id is not None
    ):
        return None
    dependents = direct_dependents(head, tokens)
    subjects = tuple(t for t in dependents if t.dependency_relation == "nsubj")
    if (
        len(subjects) != 1
        or tuple(t for t in dependents if t.dependency_relation == "xcomp") != (child,)
        or any(
            t.dependency_relation in {"obj", "iobj", "expl", "csubj"}
            or t.dependency_relation.startswith("nsubj:")
            for t in dependents
        )
    ):
        return None
    sentence = tuple(t for t in tokens if t.sentence_id == head.sentence_id)
    children = children_by_head(sentence)
    subject = dependency_subtree(subjects[0], children)
    subordinate = dependency_subtree(child, children)
    if any(
        t.dependency_relation.split(":")[0] in {"conj", "cc", "acl", "appos", "nsubj", "csubj"}
        for t in (*subject, *subordinate)
        if t != subjects[0]
    ):
        return None
    objects = tuple(t for t in direct_dependents(child, sentence) if t.dependency_relation == "obj")
    if (
        len(objects) != 1
        or source_exact_range(source_text, dependency_subtree(objects[0], children), sentence)
        != object_range
    ):
        return None
    controller = source_exact_range(source_text, subject, sentence)
    clause = source_exact_range(source_text, (*subject, head, *subordinate), sentence)
    if (
        controller is None
        or clause is None
        or clause.start != controller.start
        or not controller.end <= governor.start < action.start < object_range.start
    ):
        return None
    return controller, clause


def _action_verb(
    head: EventEntityLinguisticToken,
    clause: EventEntityLinguisticToken,
    words: tuple[EventEntityLinguisticToken, ...],
) -> SourceRange:
    """Check control and keep negation within the action it modifies."""
    prefix = tuple(t for t in words if t.start < clause.start)
    if (
        clause.part_of_speech != "VERB"
        or any(t.head_token_id != clause.token_id for t in prefix)
        or any(
            t.dependency_relation.split(":")[0]
            in {
                "nsubj",
                "csubj",
                "cc",
                "conj",
                "advcl",
                "acl",
                "ccomp",
                "xcomp",
                "parataxis",
                "punct",
                "aux",
                "cop",
                "expl",
            }
            or t.part_of_speech == "VERB"
            or (t.dependency_relation == "mark" and t not in prefix)
            for t in words
            if t != clause
        )
    ):
        raise ObjectComplementUnsupported("Expected one action with the governing subject.")
    markers = tuple((t.dependency_relation, t.text.casefold()) for t in prefix)
    to = ("mark", "to")
    neg = ("advmod", "not")
    lemma = head.lemma.casefold()
    infinitive = lemma in _INFINITIVE and markers in {(to,), (neg, to), (to, neg)}
    gerund = lemma in _GERUND and markers in {(), (neg,)} and clause.text.casefold().endswith("ing")
    if not (infinitive or gerund):
        raise ObjectComplementUnsupported("Unsupported action complement form.")
    return SourceRange(start=clause.start, end=clause.end, text=clause.text)


def _adjacent_clause_fragment(
    *,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
    clause: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> tuple[tuple[EventEntityLinguisticToken, ...], SourceRange]:
    words = dependency_subtree(clause, children)
    if (
        words[0].start <= head.end
        or any(t.sentence_id != head.sentence_id for t in words)
        or any(
            a.end > b.start or source_text[a.end : b.start].strip()
            for a, b in pairwise((head, *words))
        )
    ):
        raise ObjectComplementUnsupported("Disconnected clause content.")
    fragment = source_exact_range(source_text, words, tokens)
    if fragment is None:
        raise ObjectComplementUnsupported("The clause overlaps another argument.")
    return words, fragment


def derive_reported_that_clause(
    *,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
    clause: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> ClauseContent:
    """Bind an already-owned reporting carrier's exact adjacent that-clause.

    This is content of the reporting act, not an independently established fact.
    The caller owns admission of the carrier and its subject/scope.
    """
    if (
        clause.dependency_relation != "ccomp"
        or clause.head_token_id != head.token_id
        or head.part_of_speech != "VERB"
    ):
        raise ObjectComplementUnsupported("Expected one governed reporting complement.")
    words, fragment = _adjacent_clause_fragment(
        source_text=source_text, tokens=tokens, head=head, clause=clause, children=children
    )
    arguments = children.get(clause.token_id, ())
    markers = [t for t in arguments if t.dependency_relation == "mark"]
    if (
        clause.part_of_speech != "VERB"
        or markers != [words[0]]
        or words[0].text.casefold() != "that"
        or sum(t.dependency_relation == "nsubj" for t in arguments) != 1
        or any(
            t.dependency_relation in {"conj", "parataxis", "ccomp"} for t in words if t != clause
        )
    ):
        raise ObjectComplementUnsupported("Expected a single adjacent that-clause.")
    # Citation markers can attach to the last name in a reported clause.
    text = re.sub(r"(?<=\.)\s*(?:\[\d+\]\s*)+$", "", fragment.text)
    return ClauseContent(
        SourceRange(start=fragment.start, end=fragment.start + len(text), text=text)
    )


def derive_clause_content(
    *,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    trigger_span: tuple[int, int],
    relative_time_clause_head_id: str | None = None,
) -> ClauseContent | None:
    """Derive the same contiguous object for preview and saved recomposition."""
    head = trigger_head_token(*trigger_span, tokens)
    if head is None:
        return None
    dependents = direct_dependents(head, tokens)
    reported = announcement_clauses(head, dependents)
    if reported:
        clauses = reported
    elif head.lemma.casefold() in _INFINITIVE | _GERUND and not any(
        t.dependency_relation in {"obj", "iobj"} for t in dependents
    ):
        clauses = tuple(t for t in dependents if t.dependency_relation == "xcomp")
    else:
        return None
    if not clauses:
        return None
    subjects = [t for t in dependents if t.dependency_relation == "nsubj"]
    if (
        head.dependency_relation != "root"
        or head.head_token_id is not None
        or head.part_of_speech != "VERB"
        or len(clauses) != 1
        or len(subjects) != 1
        or any(
            t not in (subjects[0], clauses[0])
            and t.dependency_relation != "punct"
            and not (
                t.dependency_relation == "advcl" and t.token_id == relative_time_clause_head_id
            )
            and not (reported and t.dependency_relation in {"obl", "obl:unmarked"})
            and not (
                (reported or relative_time_clause_head_id is not None)
                and t.dependency_relation == "discourse"
                and t.text.isdecimal()
            )
            for t in dependents
        )
    ):
        raise ObjectComplementUnsupported("Expected one independent governing action.")
    clause = clauses[0]
    children = children_by_head(tokens)
    if reported:
        return derive_reported_that_clause(
            source_text=source_text, tokens=tokens, head=head, clause=clause, children=children
        )
    words, fragment = _adjacent_clause_fragment(
        source_text=source_text, tokens=tokens, head=head, clause=clause, children=children
    )
    subject = dependency_subtree(subjects[0], children)
    if (
        subject[-1].end >= head.start
        or source_text[subject[-1].end : head.start].strip()
        or any(
            t.dependency_relation == "punct" and (t.text != "." or t.start < fragment.end)
            for t in dependents
        )
    ):
        raise ObjectComplementUnsupported("Expected a declarative action with a preceding subject.")
    return ClauseContent(fragment, _action_verb(head, clause, words))
