"""An explicit dative depends on both the transfer verb and its theme."""

from itertools import pairwise

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken as Token
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import BoundArguments, dependency_subtree

# "to" alone also marks destinations, infinitives and noun complements.
_TRANSFER = frozenset(
    {
        "give",
        "send",
        "offer",
        "award",
        "lend",
        "grant",
        "pay",
        "sell",
        "donate",
        "hand",
        "mail",
        "write",
        "deliver",
        "provide",
        "present",
        "issue",
        "show",
        "forward",
        "promise",
        "assign",
        "teach",
        "tell",
        "return",
        "transfer",
    }
)
_MAKE_OBJECTS = frozenset({"promise", "offer", "payment", "donation", "grant", "loan", "pledge"})


class RecipientArguments(BoundArguments):
    """The grammatical object stays separate from the named recipient."""

    verb: Token
    name: SourceRange


def _named(words: tuple[Token, ...], head: Token) -> bool:
    return head.part_of_speech == "PROPN" and all(
        t == head
        or (
            t.part_of_speech == "PROPN"
            and t.dependency_relation in {"flat", "compound", "nmod:desc"}
        )
        for t in words
    )


def recipient_arguments(
    head: Token, tokens: tuple[Token, ...], children: dict[str, tuple[Token, ...]], source_text: str
) -> RecipientArguments | None:
    """Recognize one complete affirmative clause, never an isolated preposition."""
    if head.part_of_speech == "NOUN" and head.dependency_relation == "obj":
        verb = next((t for t in tokens if t.token_id == head.head_token_id), None)
    else:
        verb = head
    if (
        verb is None
        or verb.part_of_speech != "VERB"
        or verb.dependency_relation != "root"
        or verb.head_token_id is not None
        or verb.sentence_id != head.sentence_id
    ):
        return None
    direct = children.get(verb.token_id, ())
    subjects = [t for t in direct if t.dependency_relation == "nsubj"]
    objects = [t for t in direct if t.dependency_relation == "obj"]
    if len(subjects) != 1 or len(objects) != 1:
        return None
    subject, item = subjects[0], objects[0]
    if item.part_of_speech != "NOUN" or head not in (verb, item):
        return None
    lemma = verb.lemma.casefold()
    # Other senses of pay include visits, attention and respect.
    if lemma == "pay" and item.lemma.casefold() not in {
        "fee",
        "rent",
        "fine",
        "salary",
        "wage",
        "sum",
        "bonus",
        "commission",
        "royalty",
        "dividend",
    }:
        return None
    if lemma not in _TRANSFER and not (lemma == "make" and item.lemma.casefold() in _MAKE_OBJECTS):
        return None
    parties = [t for t in direct if t.dependency_relation in {"iobj", "obl"}]
    parties.extend(t for t in children.get(item.token_id, ()) if t.dependency_relation == "nmod")
    if len(parties) != 1:
        return None
    party = parties[0]
    subject_words = dependency_subtree(subject, children)
    phrase = dependency_subtree(party, children)
    indirect = party.dependency_relation == "iobj"
    name = phrase if indirect else phrase[1:]
    if not indirect and (
        phrase[0].text.casefold() != "to"
        or phrase[0].dependency_relation != "case"
        or phrase[0].head_token_id != party.token_id
    ):
        return None
    if party not in name or not _named(name, party) or not _named(subject_words, subject):
        return None
    theme = tuple(t for t in dependency_subtree(item, children) if t not in phrase)
    if theme[-1] != item or any(
        t.dependency_relation not in {"amod", "compound", "nummod"}
        and not (
            t.dependency_relation == "det"
            and t.text.casefold() in {"a", "an", "the", "some", "this", "that"}
        )
        for t in theme[:-1]
    ):
        return None
    sentence = tuple(t for t in tokens if t.sentence_id == verb.sentence_id)
    content = sentence[:-1] if sentence[-1].text == "." else sentence
    args = (*phrase, *theme) if indirect else (*theme, *phrase)
    if (
        content != (*subject_words, verb, *args)
        or any(not source_text[a.end : b.start].isspace() for a, b in pairwise(content))
        or any(source_text[t.start : t.end] != t.text for t in content)
    ):
        return None

    def span(words: tuple[Token, ...]) -> SourceRange:
        start, end = words[0].start, words[-1].end
        return SourceRange(start=start, end=end, text=source_text[start:end])

    return RecipientArguments(
        subject=subject,
        subject_range=span(subject_words),
        object_head=item,
        object_range=span(theme),
        verb=verb,
        name=span(name),
    )
