"""A reviewed expression must account for the complete verb and noun phrase."""

import pytest
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.multiword_predicates import complete_action_candidate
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
