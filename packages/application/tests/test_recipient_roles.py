"""Exact grammatical roles. No name or positional fallback."""

import re

import pytest
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken as Token
from kotekomi_application.nominal_predicate import supporting_verb_spans
from kotekomi_application.recipient_roles import recipient_arguments
from kotekomi_application.trigger_dependencies import children_by_head


def _tokens(text: str, spec: str) -> tuple[Token, ...]:
    rows: list[Token] = []
    for i, (word, instruction) in enumerate(
        zip(re.finditer(r"\w+|[^\w\s]", text), spec.split(), strict=True), 1
    ):
        pos, dep, parent = instruction.split("/")
        rows.append(
            Token(
                token_id=f"t{i}",
                sentence_id="s1",
                text=word.group(),
                start=word.start(),
                end=word.end(),
                lemma={"made": "make", "gave": "give", "ran": "run", "paid": "pay"}.get(
                    word.group(), word.group().lower()
                ),
                part_of_speech=pos,
                dependency_relation=dep,
                head_token_id=f"t{parent}" if parent != "0" else None,
            )
        )
    return tuple(rows)


@pytest.mark.parametrize("attachment", ["nmod/4", "obl/2"])
def test_recipient_keeps_the_item_for_either_event_head(attachment: str) -> None:
    text = "Maya made a promise to Felix."
    tokens = _tokens(
        text,
        f"PROPN/nsubj/2 VERB/root/0 DET/det/4 NOUN/obj/2 "
        f"ADP/case/6 PROPN/{attachment} PUNCT/punct/2",
    )
    for head in (tokens[1], tokens[3]):
        roles = recipient_arguments(head, tokens, children_by_head(tokens), text)
        assert roles is not None
        assert (
            roles.subject_range.text,
            roles.verb.text,
            roles.object_range.text,
            roles.name.text,
        ) == ("Maya", "made", "a promise", "Felix")
    assert supporting_verb_spans(tokens, text, frozenset({(5, 9), (12, 19)})) == {(5, 9)}


def test_indirect_object_is_never_the_item() -> None:
    text = "Maya gave Felix a blue pen."
    tokens = _tokens(
        text, "PROPN/nsubj/2 VERB/root/0 PROPN/iobj/2 DET/det/6 ADJ/amod/6 NOUN/obj/2 PUNCT/punct/2"
    )
    roles = recipient_arguments(tokens[1], tokens, children_by_head(tokens), text)
    assert roles and roles.name.text == "Felix" and roles.object_range.text == "a blue pen"


@pytest.mark.parametrize(
    "text, spec",
    [
        (
            "Maya paid a visit to Rome.",
            "PROPN/nsubj/2 VERB/root/0 DET/det/4 NOUN/obj/2 ADP/case/6 PROPN/obl/2 PUNCT/punct/2",
        ),
        (
            "Maya ran a race to Rome.",
            "PROPN/nsubj/2 VERB/root/0 DET/det/4 NOUN/obj/2 ADP/case/6 PROPN/obl/2 PUNCT/punct/2",
        ),
        (
            "Maya made a promise to leave.",
            "PROPN/nsubj/2 VERB/root/0 DET/det/4 NOUN/obj/2 PART/mark/6 VERB/acl/4 PUNCT/punct/2",
        ),
        (
            "Maya never gave Felix a pen.",
            "PROPN/nsubj/3 ADV/advmod/3 VERB/root/0 PROPN/iobj/3 "
            "DET/det/6 NOUN/obj/3 PUNCT/punct/3",
        ),
        (
            "Maya might give Felix a pen.",
            "PROPN/nsubj/3 AUX/aux/3 VERB/root/0 PROPN/iobj/3 DET/det/6 NOUN/obj/3 PUNCT/punct/3",
        ),
        (
            "Maya gave Felix and Lee a pen.",
            "PROPN/nsubj/2 VERB/root/0 PROPN/iobj/2 CCONJ/cc/5 "
            "PROPN/conj/3 DET/det/7 NOUN/obj/2 PUNCT/punct/2",
        ),
        (
            "Maya gave a pen to her.",
            "PROPN/nsubj/2 VERB/root/0 DET/det/4 NOUN/obj/2 ADP/case/6 PRON/obl/2 PUNCT/punct/2",
        ),
        (
            "Maya gave a pen to Felix?",
            "PROPN/nsubj/2 VERB/root/0 DET/det/4 NOUN/obj/2 ADP/case/6 PROPN/obl/2 PUNCT/punct/2",
        ),
    ],
)
def test_no_recipient_on_unsupported_reading(text: str, spec: str) -> None:
    tokens = _tokens(text, spec)
    for head in tokens:
        assert recipient_arguments(head, tokens, children_by_head(tokens), text) is None
