"""Source-disjoint controls for an implicit classification with no predicate span."""

from __future__ import annotations

import pytest
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.standing_fact_appositive import organization_class_range


@pytest.mark.parametrize(
    "case",
    [
        "class",
        "wrong_head",
        "alias",
        "modal",
        "negated",
        "reported",
        "fenced",
        "quoted",
        "conditional",
        "question",
    ],
)
def test_nominal_classification_requires_exact_independent_source(case: str) -> None:
    specs: list[tuple[str, str, str, str | None]] = [
        ("Ava", "PROPN", "nsubj", "t2"),
        ("visited", "VERB", "root", None),
        ("Beacon", "PROPN", "obj", "t2"),
        (",", "PUNCT", "punct", "t2"),
        ("a", "DET", "det", "t7"),
        ("rail", "NOUN", "compound", "t7"),
        ("operator", "NOUN", "appos", "t3"),
        (".", "PUNCT", "punct", "t2"),
    ]
    if case == "wrong_head":
        specs[6] = ("operator", "NOUN", "appos", "t1")
    if case == "alias":
        specs[6] = ("Transit", "PROPN", "appos", "t3")
    if case == "modal":
        specs.append(("might", "AUX", "aux", "t2"))
    if case == "negated":
        specs.append(("not", "PART", "advmod", "t2"))
    if case == "reported":
        specs[1] = ("reported", "VERB", "root", None)
    if case == "fenced":
        specs[3] = ('"', "PUNCT", "punct", "t2")
    if case == "quoted":
        specs[3] = ("«", "PUNCT", "punct", "t2")
        specs[-1] = ("»", "PUNCT", "punct", "t2")
    if case == "conditional":
        specs = specs[:-1] + [
            (",", "PUNCT", "punct", "t2"),
            ("if", "SCONJ", "mark", "t10"),
            ("requested", "VERB", "advcl", "t2"),
            (".", "PUNCT", "punct", "t2"),
        ]
    if case == "question":
        specs[-1] = ("?", "PUNCT", "punct", "t2")
    source = " ".join(word for word, _, _, _ in specs)
    tokens: list[EventEntityLinguisticToken] = []
    start = 0
    for index, (word, pos, relation, head) in enumerate(specs, 1):
        tokens.append(
            EventEntityLinguisticToken(
                token_id=f"t{index}",
                sentence_id="s1",
                text=word,
                start=start,
                end=start + len(word),
                lemma=word.casefold().removesuffix("ed") if word == "reported" else word.casefold(),
                part_of_speech=pos,
                dependency_relation=relation,
                head_token_id=head,
            )
        )
        start += len(word) + 1
    focus = tokens[2]
    result = organization_class_range(
        source, tuple(tokens), SourceRange(start=focus.start, end=focus.end, text=focus.text)
    )
    if case == "class":
        assert result is not None
        assert result.text == "a rail operator"
        assert result.text == source[result.start : result.end]
    else:
        assert result is None
