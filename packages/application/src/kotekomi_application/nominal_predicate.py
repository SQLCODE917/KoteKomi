"""Bind an existing nominal Event to its supporting verb and exact complement."""

from itertools import pairwise

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.recipient_roles import RecipientArguments, recipient_arguments
from kotekomi_application.shared_participation import derive_shared_participation
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import (
    BoundArguments,
    children_by_head,
    dependency_subtree,
)

# The Event proposal already passed nominal candidate generation. Keep the
# verb, modifiers and preposition verbatim instead of guessing a paraphrase.
_SUPPORT_VERBS = frozenset(
    {
        "reach",
        "make",
        "take",
        "give",
        "have",
        "pay",
        "conduct",
        "hold",
        "issue",
        "file",
        "enter",
        "perform",
        "provide",
        "launch",
        "sign",
        "form",
    }
)
_LINKS = frozenset({"with", "to", "against", "about", "into", "on", "for", "over", "from"})
_ARTICLES = frozenset({"a", "an", "the"})


class NominalPredicate(BoundArguments):
    """The nominal head owns the Event. Its verb carries the clause's scope."""

    verb: EventEntityLinguisticToken
    predicate_phrase: SourceRange


def _simple_nominal(
    words: tuple[EventEntityLinguisticToken, ...], root: EventEntityLinguisticToken
) -> bool:
    return (
        bool(words)
        and words[-1] == root
        and root.part_of_speech in {"PROPN", "NOUN"}
        and all(
            t.dependency_relation in {"compound", "flat", "amod"}
            or (t.dependency_relation == "det" and t.text.casefold() in _ARTICLES)
            for t in words[:-1]
        )
    )


def derive_bound_arguments(
    head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
    source_text: str,
    *,
    review_recipient: bool = False,
) -> BoundArguments | None:
    """Recover a complete pair for constructions beyond direct subject/object selection."""
    if review_recipient:
        recipient = recipient_arguments(head, tokens, children, source_text)
        if recipient is not None:
            return recipient
    if head.part_of_speech != "NOUN" or head.dependency_relation != "obj":
        return derive_shared_participation(head, tokens, children, source_text)

    verb = next((t for t in tokens if t.token_id == head.head_token_id), None)
    if (
        verb is None
        or verb.part_of_speech != "VERB"
        or verb.lemma.casefold() not in _SUPPORT_VERBS
        or verb.head_token_id is not None
        or verb.dependency_relation != "root"
    ):
        return None
    direct = children.get(verb.token_id, ())
    subjects = [t for t in direct if t.dependency_relation == "nsubj"]
    if len(subjects) != 1:
        return None
    subject = subjects[0]
    name = dependency_subtree(subject, children)
    if not _simple_nominal(name, subject):
        return None

    # Parsers attach the prepositional phrase to either the noun or the verb.
    # Only one such phrase can be represented. Keep a leading time separate.
    modifiers = children.get(head.token_id, ())
    complements = [t for t in modifiers if t.dependency_relation == "nmod"]
    complements.extend(t for t in direct if t.dependency_relation == "obl" and t.start >= head.end)
    if len(complements) != 1:
        return None
    obj = complements[0]
    phrase = dependency_subtree(obj, children)
    prep = phrase[0]
    if (
        prep.dependency_relation != "case"
        or prep.head_token_id != obj.token_id
        or prep.text.casefold() not in _LINKS
        or not _simple_nominal(phrase[1:], obj)
    ):
        return None

    # Reject possession, negation, reports, competing parties and open clauses.
    # Only a separately coordinated following action can fall outside the quote.
    tail = [t for t in direct if t.dependency_relation == "conj"]
    if tail:
        if len(tail) != 1 or tail[0].part_of_speech != "VERB":
            return None
        continuation = dependency_subtree(tail[0], children)
        if (
            continuation[0].dependency_relation != "cc"
            or continuation[0].text.casefold() != "and"
            or continuation[0].start < obj.end
        ):
            return None
    auxiliaries = [t for t in direct if t.dependency_relation == "aux"]
    if len(auxiliaries) > 1 or any(t.lemma.casefold() != "have" for t in auxiliaries):
        return None
    if any(
        t != head and t.dependency_relation not in {"nsubj", "aux", "punct", "obl", "conj"}
        for t in direct
    ):
        return None
    nominal = tuple(t for t in dependency_subtree(head, children) if t not in phrase)
    if not _simple_nominal(nominal, head):
        return None
    # Require the words of the assertion to account for the whole interval.
    sequence = (*name, *auxiliaries, verb, *nominal, *phrase)
    if (
        any(t.sentence_id != head.sentence_id for t in sequence)
        or any(
            a.end > b.start or source_text[a.end : b.start].strip() for a, b in pairwise(sequence)
        )
        or any(t.dependency_relation == "punct" and t.text == "?" for t in direct)
    ):
        return None
    return NominalPredicate(
        subject=subject,
        subject_range=SourceRange(
            start=name[0].start, end=subject.end, text=source_text[name[0].start : subject.end]
        ),
        object_head=obj,
        object_range=SourceRange(
            start=prep.start, end=obj.end, text=source_text[prep.start : obj.end]
        ),
        verb=verb,
        predicate_phrase=SourceRange(
            start=verb.start, end=head.end, text=source_text[verb.start : head.end]
        ),
    )


def supporting_verb_spans(
    tokens: tuple[EventEntityLinguisticToken, ...],
    source_text: str,
    event_spans: frozenset[tuple[int, int]],
) -> frozenset[tuple[int, int]]:
    """Give a promoted nominal Event priority only over its own support verb."""
    children = children_by_head(tokens)
    covered: set[tuple[int, int]] = set()
    for token in tokens:
        if token.part_of_speech != "NOUN" or (token.start, token.end) not in event_spans:
            continue
        pair = derive_bound_arguments(token, tokens, children, source_text, review_recipient=True)
        if isinstance(pair, (NominalPredicate, RecipientArguments)):
            span = (pair.verb.start, pair.verb.end)
            if span in event_spans:
                covered.add(span)
    return frozenset(covered)
