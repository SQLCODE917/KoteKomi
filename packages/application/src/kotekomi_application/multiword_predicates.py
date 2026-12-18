"""Offer a complete verb phrase for review without deciding its meaning."""

from dataclasses import dataclass
from itertools import pairwise

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import (
    children_by_head,
    dependency_subtree,
    direct_dependents,
    source_exact_range,
    trigger_head_token,
)

# Match verb lemmas, but retain determiners and noun number. In particular,
# "changed a place" and "led the team" must keep their ordinary objects.
_COMPLEMENTS = {
    "break": {"the ice", "ranks", "ground"},
    "change": {"places", "sides", "course"},
    "gain": {"ground", "momentum"},
    "join": {"forces"},
    "lead": {"the way"},
    "lose": {"ground", "heart", "momentum"},
    "make": {"progress", "headway"},
    "stand": {"guard", "trial"},
    "swap": {"places", "roles"},
    "switch": {"places", "sides", "roles"},
    "take": {"turns", "office", "charge"},
    "trade": {"places", "roles"},
}


def complete_action_candidate(
    text: str,
    head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
    object_range: tuple[int, int],
) -> SourceRange | None:
    """Return an exact verb and unqualified direct object in one affirmative clause."""
    options = _COMPLEMENTS.get(head.lemma.casefold())
    if (
        not options
        or head.part_of_speech != "VERB"
        or head.dependency_relation != "root"
        or head.head_token_id is not None
    ):
        return None
    core = [
        child
        for child in direct_dependents(head, tokens)
        if not (
            child.dependency_relation == "punct" and child.text == "." and child.start > head.end
        )
    ]
    if [child.dependency_relation for child in core] != ["nsubj", "obj"]:
        return None
    subject, noun = core
    if (
        subject.start >= head.start
        or noun.part_of_speech != "NOUN"
        or any(
            t.sentence_id == head.sentence_id
            and t.start < head.start
            and t.dependency_relation in {"neg", "advmod", "aux", "mark"}
            for t in tokens
        )
    ):
        return None
    words = dependency_subtree(noun, children_by_head(tokens))
    if words[-1] != noun or (words[0].start, noun.end) != object_range:
        return None
    if any(t.dependency_relation != "det" for t in words[:-1]):
        return None
    if " ".join(t.text.casefold() for t in words) not in options:
        return None
    phrase = (head, *words)
    if any(t.sentence_id != head.sentence_id for t in words) or any(
        not text[a.end : b.start].isspace() for a, b in pairwise(phrase)
    ):
        return None
    if any(
        t.sentence_id == head.sentence_id and t.start >= noun.end and t.text != "." for t in tokens
    ):
        return None
    return source_exact_range(text, phrase, tokens)


@dataclass(frozen=True)
class NominalAction:
    verb: EventEntityLinguisticToken
    phrase: SourceRange
    object_range: tuple[int, int]


def nominal_action_candidate(
    text: str,
    trigger: tuple[int, int],
    tokens: tuple[EventEntityLinguisticToken, ...],
    event_spans: frozenset[tuple[int, int]],
) -> NominalAction | None:
    """Recognize the whole action while retaining the selected noun Event."""
    noun = trigger_head_token(*trigger, tokens)
    if (
        noun is None
        or (noun.start, noun.end) != trigger
        or noun.part_of_speech != "NOUN"
        or noun.dependency_relation != "obj"
    ):
        return None
    verbs = [
        token
        for token in tokens
        if token.token_id == noun.head_token_id and token.sentence_id == noun.sentence_id
    ]
    if len(verbs) != 1:
        return None
    verb = verbs[0]
    if (verb.start, verb.end) in event_spans:
        return None
    # A separate complement belongs to the existing nominal construction.
    # The complete-action matcher rejects both noun and verb attachments.
    words = dependency_subtree(noun, children_by_head(tokens))
    object_range = (words[0].start, noun.end)
    phrase = complete_action_candidate(text, verb, tokens, object_range)
    return NominalAction(verb, phrase, object_range) if phrase is not None else None


def reviewed_action_span(
    text: str, trigger_start: int, trigger_end: int, phrase: str
) -> SourceRange | None:
    """Anchor a saved action to its exact initial verb or final noun occurrence."""
    words = phrase.split()
    if len(words) < 2 or not 0 <= trigger_start < trigger_end <= len(text):
        return None
    trigger = text[trigger_start:trigger_end]
    starts: list[int] = []
    if trigger == words[0]:
        starts.append(trigger_start)
    if trigger == words[-1]:
        starts.append(trigger_end - len(phrase))
    matches = [
        start
        for start in starts
        if start >= 0
        and text.startswith(phrase, start)
        and (start == 0 or not text[start - 1].isalnum())
        and (start + len(phrase) == len(text) or not text[start + len(phrase)].isalnum())
    ]
    if len(matches) != 1:
        return None
    start = matches[0]
    return SourceRange(start=start, end=start + len(phrase), text=phrase)
