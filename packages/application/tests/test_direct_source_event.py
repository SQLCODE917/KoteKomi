"""A bounded realized main clause needs complete exact Source roles, not a frame."""

from __future__ import annotations

import pytest
from kotekomi_application.direct_source_event import derive_direct_source_event
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.semantic_proposition import DirectSourceEvent


def _sentence(
    specification: tuple[tuple[str, str, str, str, int | None], ...],
) -> tuple[str, tuple[EventEntityLinguisticToken, ...]]:
    words: list[str] = []
    tokens: list[EventEntityLinguisticToken] = []
    end = 0
    for index, (text, lemma, pos, dep, parent) in enumerate(specification, 1):
        start = end + (1 if words and text not in {",", ".", "?"} else 0)
        words.append((" " if start > end else "") + text)
        end = start + len(text)
        tokens.append(
            EventEntityLinguisticToken(
                token_id=f"t{index}",
                sentence_id="s1",
                text=text,
                start=start,
                end=end,
                lemma=lemma,
                part_of_speech=pos,
                dependency_relation=dep,
                head_token_id=None if parent is None else f"t{parent}",
            )
        )
    return "".join(words), tuple(tokens)


def _derive(
    specification: tuple[tuple[str, str, str, str, int | None], ...],
    trigger: str,
) -> DirectSourceEvent | None:
    source, tokens = _sentence(specification)
    head = next(token for token in tokens if token.text == trigger)
    return derive_direct_source_event(
        event_id="sge_direct_source_test",
        source_text=source,
        tokens=tokens,
        trigger_span=(head.start, head.end),
    )


def test_realized_main_clause_keeps_its_entire_source_object_and_time() -> None:
    candidate = _derive(
        (
            ("In", "in", "ADP", "case", 2),
            ("June", "June", "PROPN", "obl", 6),
            ("2024", "2024", "NUM", "nmod:unmarked", 2),
            (",", ",", "PUNCT", "punct", 2),
            ("Mira", "Mira", "PROPN", "nsubj", 6),
            ("published", "publish", "VERB", "root", None),
            ("a", "a", "DET", "det", 8),
            ("report", "report", "NOUN", "obj", 6),
            (".", ".", "PUNCT", "punct", 6),
        ),
        "published",
    )
    assert candidate is not None
    assert candidate.subject.text == "Mira"
    assert candidate.subject_name.text == "Mira"
    assert candidate.predicate.text == "published"
    assert candidate.predicate_label == "publish"
    assert candidate.object.text == "a report"
    assert candidate.time is not None and candidate.time.text == "In June 2024"
    assert candidate.statement.text == "In June 2024, Mira published a report"


def test_direct_organization_without_time_is_source_bound() -> None:
    candidate = _derive(
        (
            ("Beacon", "Beacon", "PROPN", "nsubj", 2),
            ("opened", "open", "VERB", "root", None),
            ("the", "the", "DET", "det", 4),
            ("depot", "depot", "NOUN", "obj", 2),
            (".", ".", "PUNCT", "punct", 2),
        ),
        "opened",
    )
    assert candidate is not None
    assert candidate.statement.text == "Beacon opened the depot"
    assert candidate.time is None


@pytest.mark.parametrize(
    ("aux", "dep"), [("would", "aux"), ("not", "advmod"), ("allegedly", "advmod")]
)
def test_unresolved_scope_is_not_promoted(aux: str, dep: str) -> None:
    assert (
        _derive(
            (
                ("Beacon", "Beacon", "PROPN", "nsubj", 3),
                (aux, aux, "AUX" if dep == "aux" else "ADV", dep, 3),
                ("opened", "open", "VERB", "root", None),
                ("the", "the", "DET", "det", 5),
                ("depot", "depot", "NOUN", "obj", 3),
                (".", ".", "PUNCT", "punct", 3),
            ),
            "opened",
        )
        is None
    )


def test_unrepresented_oblique_is_not_dropped() -> None:
    assert (
        _derive(
            (
                ("Beacon", "Beacon", "PROPN", "nsubj", 2),
                ("opened", "open", "VERB", "root", None),
                ("a", "a", "DET", "det", 4),
                ("depot", "depot", "NOUN", "obj", 2),
                ("in", "in", "ADP", "case", 6),
                ("Riverton", "Riverton", "PROPN", "obl", 2),
                (".", ".", "PUNCT", "punct", 2),
            ),
            "opened",
        )
        is None
    )


def test_embedded_action_is_not_a_realized_main_clause() -> None:
    assert (
        _derive(
            (
                ("Mira", "Mira", "PROPN", "nsubj", 2),
                ("promised", "promise", "VERB", "root", None),
                ("to", "to", "PART", "mark", 4),
                ("open", "open", "VERB", "xcomp", 2),
                ("a", "a", "DET", "det", 6),
                ("depot", "depot", "NOUN", "obj", 4),
                (".", ".", "PUNCT", "punct", 2),
            ),
            "open",
        )
        is None
    )


@pytest.mark.parametrize(("name", "pos"), [("judge", "NOUN"), ("CEO", "NOUN"), ("She", "PRON")])
def test_common_role_or_pronoun_is_not_named_subject_authority(name: str, pos: str) -> None:
    assert (
        _derive(
            (
                (name, name.casefold(), pos, "nsubj", 2),
                ("opened", "open", "VERB", "root", None),
                ("the", "the", "DET", "det", 4),
                ("depot", "depot", "NOUN", "obj", 2),
                (".", ".", "PUNCT", "punct", 2),
            ),
            "opened",
        )
        is None
    )


@pytest.mark.parametrize(
    "variant",
    ("supported", "negated_root", "modal_root", "wrong_counterpart_attachment", "unclosed_quote"),
)
def test_governed_threat_preserves_content_and_preceding_time_without_promoting_action(
    variant: str,
) -> None:
    specification = (
        ("After", "after", "SCONJ", "mark", 3),
        ("Mira", "Mira", "PROPN", "nsubj", 3),
        ("declined", "decline", "VERB", "advcl", 7),
        (",", ",", "PUNCT", "punct", 3),
        ("the", "the", "DET", "det", 6),
        ("committee", "committee", "NOUN", "nsubj", 7),
        ("threatened", "threaten", "VERB", "root", None),
        ("to", "to", "PART", "mark", 9),
        ("withdraw", "withdraw", "VERB", "xcomp", 7),
        ("its", "its", "PRON", "nmod:poss", 11),
        ("funds", "fund", "NOUN", "obj", 9),
        ("from", "from", "ADP", "case", 14),
        ("the", "the", "DET", "det", 14),
        ("foundation", "foundation", "NOUN", "nmod", 11),
        (".", ".", "PUNCT", "punct", 7),
    )
    if variant in {"negated_root", "modal_root", "unclosed_quote"}:
        added = {
            "negated_root": ("not", "not", "ADV", "advmod", 7),
            "modal_root": ("could", "could", "AUX", "aux", 7),
            "unclosed_quote": ('"', '"', "PUNCT", "punct", 7),
        }[variant]
        specification = (*specification, added)
    elif variant == "wrong_counterpart_attachment":
        specification = (
            *specification[:13],
            ("foundation", "foundation", "NOUN", "obl", 9),
            specification[14],
        )
    if variant != "supported":
        assert _derive(specification, "threatened") is None
        return
    candidate = _derive(specification, "threatened")
    assert candidate is not None
    assert candidate.subject.text == "the committee"
    assert candidate.predicate_label == "threaten"
    assert candidate.object.text == "to withdraw its funds from the foundation"
    assert candidate.time is not None and candidate.time.text == "After Mira declined"
    assert candidate.governed_action is not None and candidate.governed_action.text == "withdraw"
    assert tuple(r.text for r in candidate.required_references) == (
        "the committee",
        "its",
        "the foundation",
    )
    assert _derive(specification, "withdraw") is None
