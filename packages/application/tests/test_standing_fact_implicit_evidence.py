"""Exact syntax controls for the evidence-only product nomination."""

import pytest
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.standing_fact_implicit_evidence import implicit_product_geometry

TEXT = "Ava named Beacon, a service for schools."
ROWS = (
    ("Ava", "PROPN", "nsubj", "t2"),
    ("named", "VERB", "root", None),
    ("Beacon", "PROPN", "obj", "t2"),
    (",", "PUNCT", "punct", "t6"),
    ("a", "DET", "det", "t6"),
    ("service", "NOUN", "appos", "t3"),
    ("for", "ADP", "case", "t8"),
    ("schools", "NOUN", "nmod", "t6"),
    (".", "PUNCT", "punct", "t2"),
)


def _tokens(text: str) -> tuple[EventEntityLinguisticToken, ...]:
    cursor = 0
    tokens: list[EventEntityLinguisticToken] = []
    for ordinal, (word, part, dep, head) in enumerate(ROWS, 1):
        start = text.index(word, cursor)
        cursor = start + len(word)
        tokens.append(
            EventEntityLinguisticToken(
                token_id=f"t{ordinal}",
                sentence_id="s1",
                text=word,
                start=start,
                end=cursor,
                lemma=word.casefold(),
                part_of_speech=part,
                dependency_relation=dep,
                head_token_id=head,
            )
        )
    return tuple(tokens)


def _focus(text: str, name: str) -> SourceRange:
    start = text.index(name)
    return SourceRange(start=start, end=start + len(name), text=name)


@pytest.mark.parametrize("text", (TEXT, '"' + TEXT + '"'))
def test_retains_exact_beneficiary_and_full_unqualified_support(text: str) -> None:
    got = implicit_product_geometry(text, _focus(text, "Beacon"), _tokens(text), 27)
    assert got is not None
    assert got.subject.start == 27 + text.index("Beacon")
    assert got.value.text == "a service for schools"
    assert text[got.value.start - 27 : got.value.end - 27] == got.value.text
    assert got.support.text == text
    assert all(
        getattr(got, field) is None
        for field in (
            "speaker",
            "reference_time",
            "polarity",
            "modality",
            "relation_source_span",
            "identity_id",
        )
    )
    assert not got.qualification_eligible


@pytest.mark.parametrize("mode", ("nearby", "conjunct", "competing", "explicit", "incomplete"))
def test_does_not_turn_other_nominal_shapes_into_product_attachments(mode: str) -> None:
    tokens = list(_tokens(TEXT))
    subject = _focus(TEXT, "Ava" if mode == "nearby" else "Beacon")
    if mode == "conjunct":
        tokens[2] = tokens[2].model_copy(update={"dependency_relation": "conj"})
    elif mode == "competing":
        tokens[7] = tokens[7].model_copy(
            update={"head_token_id": "t3", "dependency_relation": "appos"}
        )
    elif mode == "explicit":
        tokens[5] = tokens[5].model_copy(
            update={"head_token_id": "t2", "dependency_relation": "obj"}
        )
    elif mode == "incomplete":
        # A truncated analysis leaves non-whitespace inside the governing context.
        tokens.pop(7)
    assert implicit_product_geometry(TEXT, subject, tuple(tokens), 0) is None
