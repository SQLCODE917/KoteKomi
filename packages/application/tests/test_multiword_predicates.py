"""A reviewed expression must account for the complete verb and noun phrase."""

import pytest
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.multiword_predicates import (
    complete_action_candidate,
    nominal_action_candidate,
    reviewed_action_span,
)
from kotekomi_domain.models import complete_action_predicate


@pytest.mark.parametrize(
    ("verb", "lemma", "obj", "expected"),
    [
        ("changed", "change", "places", "changed_places"),
        ("changes", "change", "places", "changes_places"),
        ("led", "lead", "the way", "led_the_way"),
        ("leads", "lead", "the  way", "leads_the_way"),
        ("joined", "join", "forces", "joined_forces"),
        ("lost", "lose", "momentum", "lost_momentum"),
        ("led", "lead", "the team", None),
        ("changed", "change", "the places", None),
        ("changed", "change", "place", None),
        ("made", "make", "a decision", None),
        ("signed", "sign", "the agreement", None),
    ],
)
def test_exact_phrase(verb: str, lemma: str, obj: str, expected: str | None) -> None:
    text = f"Ana {verb} {obj}."
    tokens = _parse(text, lemma)
    trigger = tokens[1]
    result = complete_action_candidate(text, trigger, tokens, (trigger.end + 1, len(text) - 1))
    if expected is None:
        assert result is None
    else:
        assert result and result.text == text[4:-1]
        assert complete_action_predicate(result.text) == expected
        assert (
            complete_action_candidate(text, trigger, tokens, (trigger.end + 1, len(text) - 2))
            is None
        )


def _parse(text: str, lemma: str) -> tuple[EventEntityLinguisticToken, ...]:
    parts = text[:-1].split()
    rows = [("PROPN", "nsubj", 2), ("VERB", "root", 0)]
    if len(parts) == 4:
        rows.append(("DET", "det", 4))
    rows.extend([("NOUN", "obj", 2), ("PUNCT", "punct", 2)])
    tokens: list[EventEntityLinguisticToken] = []
    end = 0
    for i, (word, (pos, dep, parent)) in enumerate(zip([*parts, "."], rows, strict=True), 1):
        start = text.index(word, end)
        end = start + len(word)
        tokens.append(
            EventEntityLinguisticToken(
                token_id=f"t{i}",
                sentence_id="s1",
                text=word,
                start=start,
                end=end,
                lemma=lemma if i == 2 else word,
                part_of_speech=pos,
                dependency_relation=dep,
                head_token_id=f"t{parent}" if parent else None,
            )
        )
    return tuple(tokens)


@pytest.mark.parametrize(
    ("word", "pos", "dependency"),
    [("might", "AUX", "aux"), ("reportedly", "ADV", "advmod"), ("never", "ADV", "neg")],
)
def test_other_verb_dependents_prevent_an_unqualified_action(
    word: str, pos: str, dependency: str
) -> None:
    text = f"Ana {word} lead the way."
    parts = _parse("Ana lead the way.", "lead")
    extra = EventEntityLinguisticToken(
        token_id="t6",
        sentence_id="s1",
        text=word,
        start=4,
        end=4 + len(word),
        lemma=word,
        part_of_speech=pos,
        dependency_relation=dependency,
        head_token_id="t2",
    )
    shift = len(word) + 1
    tokens = (
        parts[0],
        extra,
        *(t.model_copy(update={"start": t.start + shift, "end": t.end + shift}) for t in parts[1:]),
    )
    assert (
        complete_action_candidate(text, tokens[2], tokens, (text.index("the"), len(text) - 1))
        is None
    )


@pytest.mark.parametrize(
    ("text", "lemma", "object_text"),
    [("Ana took charge.", "take", "charge"), ("Ana led the way.", "lead", "the way")],
)
def test_nominal_review_requires_the_exact_unclaimed_dependency(
    text: str, lemma: str, object_text: str
) -> None:
    tokens = _parse(text, lemma)
    verb, noun = tokens[1], tokens[-2]
    trigger = (noun.start, noun.end)
    spans = frozenset({trigger})
    action = nominal_action_candidate(text, trigger, tokens, spans)
    assert action is not None
    assert action.verb == verb
    assert action.object_range == (text.index(object_text), noun.end)
    assert (action.phrase.start, action.phrase.end, action.phrase.text) == (
        verb.start,
        noun.end,
        text[verb.start : noun.end],
    )
    assert nominal_action_candidate(text, (noun.start + 1, noun.end), tokens, spans) is None
    assert nominal_action_candidate(text, trigger, tokens, spans | {(verb.start, verb.end)}) is None
    for updates in ({"head_token_id": "t1"}, {"sentence_id": "s2"}, {"dependency_relation": "obl"}):
        detached = (*tokens[:-2], noun.model_copy(update=updates), tokens[-1])
        assert nominal_action_candidate(text, trigger, detached, spans) is None


@pytest.mark.parametrize(
    "verb,lemma,obj",
    [
        ("made", "make", "steady progress"),
        ("took", "take", "the key"),
        ("made", "make", "an alliance"),
    ],
)
def test_nominal_review_rejects_qualified_or_literal_objects(
    verb: str, lemma: str, obj: str
) -> None:
    text = f"Ana {verb} {obj}."
    tokens = _parse(text, lemma)
    if obj.startswith("steady"):
        tokens = (
            *tokens[:2],
            tokens[2].model_copy(update={"part_of_speech": "ADJ", "dependency_relation": "amod"}),
            *tokens[3:],
        )
    trigger = (tokens[-2].start, tokens[-2].end)
    assert nominal_action_candidate(text, trigger, tokens, frozenset({trigger})) is None


def test_reviewed_span_uses_the_selected_occurrence() -> None:
    text = "Ana took charge. Eva took charge."
    phrase = "took charge"
    start = text.rindex("took")
    end = text.rindex(".")
    result = reviewed_action_span(text, text.rindex("charge"), end, phrase)
    assert result and (result.start, result.end) == (start, end)
    assert reviewed_action_span(text, text.index("charge") + 1, text.index("."), phrase) is None
    assert reviewed_action_span(text, text.rindex("charge"), end, "took control") is None
    assert reviewed_action_span("Ana retook charge.", 11, 17, phrase) is None
