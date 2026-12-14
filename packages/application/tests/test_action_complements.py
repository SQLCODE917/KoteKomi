"""Operator readings from the D09 review with captured Stanza dependency trees."""

from collections.abc import Sequence
from datetime import UTC, datetime

import pytest
from kotekomi_application import (
    AssertionConstructionInputs,
    EventEntityLinguisticToken,
    EventEntityReferences,
    ReferenceResolution,
    SourceRange,
    build_constituent_candidate_inventory,
    compose_event_from_resolution,
)
from kotekomi_application.decontextualization_composition import DecontextualizationEntityRef
from kotekomi_domain import AssertionType, AttributionBasis, SourceAuthority

# Each row is (surface, lemma, POS, relation, one-based parent or zero).
Row = tuple[str, str, str, str, int]
TREES: dict[str, tuple[Row, ...]] = {
    "IBM declined to provide translation services for the Nuremberg Trials.": (
        ("IBM", "IBM", "PROPN", "nsubj", 2),
        ("declined", "decline", "VERB", "root", 0),
        ("to", "to", "PART", "mark", 4),
        ("provide", "provide", "VERB", "xcomp", 2),
        ("translation", "translation", "NOUN", "compound", 6),
        ("services", "service", "NOUN", "obj", 4),
        ("for", "for", "ADP", "case", 10),
        ("the", "the", "DET", "det", 10),
        ("Nuremberg", "Nuremberg", "PROPN", "compound", 10),
        ("Trials", "Trial", "PROPN", "nmod", 6),
        (".", ".", "PUNCT", "punct", 2),
    ),
    "Musharraf planned to give a speech against Islamic extremism.": (
        ("Musharraf", "Musharraf", "PROPN", "nsubj", 2),
        ("planned", "plan", "VERB", "root", 0),
        ("to", "to", "PART", "mark", 4),
        ("give", "give", "VERB", "xcomp", 2),
        ("a", "a", "DET", "det", 6),
        ("speech", "speech", "NOUN", "obj", 4),
        ("against", "against", "ADP", "case", 9),
        ("Islamic", "Islamic", "ADJ", "amod", 9),
        ("extremism", "extremism", "NOUN", "nmod", 6),
        (".", ".", "PUNCT", "punct", 2),
    ),
    "Chopin denied forming a friendship with Franz Liszt.": (
        ("Chopin", "Chopin", "PROPN", "nsubj", 2),
        ("denied", "deny", "VERB", "root", 0),
        ("forming", "form", "VERB", "xcomp", 2),
        ("a", "a", "DET", "det", 5),
        ("friendship", "friendship", "NOUN", "obj", 3),
        ("with", "with", "ADP", "case", 7),
        ("Franz", "Franz", "PROPN", "nmod", 5),
        ("Liszt", "Liszt", "PROPN", "flat", 7),
        (".", ".", "PUNCT", "punct", 2),
    ),
    "Nanjing considered issuing a red alert for air pollution.": (
        ("Nanjing", "Nanjing", "PROPN", "nsubj", 2),
        ("considered", "consider", "VERB", "root", 0),
        ("issuing", "issue", "VERB", "xcomp", 2),
        ("a", "a", "DET", "det", 6),
        ("red", "red", "ADJ", "amod", 6),
        ("alert", "alert", "NOUN", "obj", 3),
        ("for", "for", "ADP", "case", 9),
        ("air", "air", "NOUN", "compound", 9),
        ("pollution", "pollution", "NOUN", "obl", 3),
        (".", ".", "PUNCT", "punct", 2),
    ),
}


def _tokens(text: str, rows: Sequence[Row]) -> tuple[EventEntityLinguisticToken, ...]:
    tokens: list[EventEntityLinguisticToken] = []
    end = 0
    for index, (word, lemma, pos, relation, parent) in enumerate(rows, 1):
        start = text.index(word, end)
        end = start + len(word)
        tokens.append(
            EventEntityLinguisticToken(
                token_id=f"t{index}",
                sentence_id="s1",
                text=word,
                lemma=lemma,
                part_of_speech=pos,
                dependency_relation=relation,
                head_token_id=f"t{parent}" if parent else None,
                start=start,
                end=end,
            )
        )
    return tuple(tokens)


def _compose(
    text: str, tokens: tuple[EventEntityLinguisticToken, ...], trigger: EventEntityLinguisticToken
):
    subject = tokens[0]
    actor = subject.text in {"Chopin", "Musharraf", "Mira"}
    ref = DecontextualizationEntityRef(
        entity_id="act_subject" if actor else "org_subject",
        entity_kind="actor" if actor else "organization",
        canonical_name=subject.text,
        accepted_source_occurrences=(SourceRange(start=0, end=subject.end, text=subject.text),),
    )
    inventory = build_constituent_candidate_inventory(
        event_id="AHE-001",
        source_text=text,
        tokens=tokens,
        event_expression_start=trigger.start,
        event_expression_end=trigger.end,
    )
    return compose_event_from_resolution(
        event_id=inventory.event_id,
        source_text=text,
        source_text_sha256=inventory.source_text_sha256,
        inventory=inventory,
        tokens=tokens,
        trigger_head_start=trigger.start,
        trigger_head_end=trigger.end,
        resolution=ReferenceResolution(
            references=EventEntityReferences(entities=(ref,), subject_value_authorizations=()),
            diagnostics=(),
        ),
        assertion_inputs=AssertionConstructionInputs(
            predicate_by_label={trigger.lemma: trigger.text},
            identity_by_entity={ref.entity_id: ref.entity_id},
            assertion_type=AssertionType.REPORTED_OBSERVATION,
            source_authority=SourceAuthority.SECONDARY,
            attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
            source_id="src_action",
            evidence_target_id="etg_action",
            constructed_at=datetime(2026, 12, 14, tzinfo=UTC),
        ),
    )


@pytest.mark.parametrize(
    ("subject", "predicate", "content", "verb"),
    [
        ("IBM", "declined", "to provide translation services for the Nuremberg Trials", "provide"),
        ("Musharraf", "planned", "to give a speech against Islamic extremism", "give"),
        ("Chopin", "denied", "forming a friendship with Franz Liszt", "forming"),
        ("Nanjing", "considered", "issuing a red alert for air pollution", "issuing"),
    ],
)
def test_reviewed_actions(subject: str, predicate: str, content: str, verb: str) -> None:
    text = f"{subject} {predicate} {content}."
    tokens = _tokens(text, TREES[text])
    governor = tokens[1]
    for token in tokens:
        if token != governor and token.part_of_speech in {"VERB", "NOUN"}:
            assert _compose(text, tokens, token).assertion is None
    result = _compose(text, tokens, governor)
    assertion = result.assertion
    assert assertion is not None, result.hold_reason
    assert result.subject_text == subject
    assert assertion.predicate == predicate
    assert result.object_text == assertion.object_value == content
    assert assertion.object_entity_id is None
    assert result.supporting_object_span == SourceRange(
        start=text.index(content), end=len(text) - 1, text=content
    )
    assert assertion.qualifiers == {
        "polarity": "affirmed",
        "modality": "actual",
        "action_complement": {"verb": verb, "scope": "content_only"},
    }


def _example(text: str) -> tuple[EventEntityLinguisticToken, ...]:
    """Controlled variants use the same subject and vary grammatical scope."""
    facts = {
        "Mira": ("PROPN", "nsubj", "Mira", "root"),
        "may": ("AUX", "aux", "may", "root"),
        "never": ("ADV", "advmod", "never", "root"),
        "not": ("PART", "advmod", "not", "publish"),
        "to": ("PART", "mark", "to", "publish"),
        "publish": ("VERB", "xcomp", "publish", "root"),
        "figures": ("NOUN", "obj", "figure", "publish"),
        "and": ("CCONJ", "cc", "and", "leave"),
        "leave": ("VERB", "conj", "leave", "publish"),
        "?": ("PUNCT", "punct", "?", "root"),
        ".": ("PUNCT", "punct", ".", "root"),
    }
    roots = {
        "planned": "plan",
        "managed": "manage",
        "appeared": "appear",
        "plan": "plan",
        "promised": "promise",
    }
    words = text[:-1].split() + [text[-1]]
    root = next(w for w in words if w in roots)
    rows: list[Row] = []
    for word in words:
        if word == root:
            rows.append((word, roots[word], "VERB", "root", 0))
        else:
            pos, rel, lemma, parent = facts[word]
            rows.append(
                (word, lemma, pos, rel, words.index(root if parent == "root" else parent) + 1)
            )
    return _tokens(text, rows)


@pytest.mark.parametrize(
    "text",
    [
        "Mira may plan to publish figures.",
        "Mira never planned to publish figures.",
        "Mira planned to publish figures?",
        "Mira planned to publish figures and leave.",
        "Mira appeared to publish figures.",
        "Mira planned publish figures.",
    ],
)
def test_no_claim_from_unsupported_structure(text: str) -> None:
    tokens = _example(text)
    for t in tokens:
        if t.part_of_speech == "VERB":
            assert _compose(text, tokens, t).assertion is None


@pytest.mark.parametrize(
    "predicate,content",
    [
        ("promised", "not to publish figures"),
        ("planned", "to  publish figures"),
        ("managed", "to publish figures"),
    ],
)
def test_actual_governor_preserves_complete_embedded_wording(predicate: str, content: str) -> None:
    text = f"Mira {predicate} {content}."
    tokens = _example(text)
    result = _compose(text, tokens, tokens[1])
    assert result.assertion is not None
    assert result.assertion.predicate == predicate
    assert result.assertion.object_value == content
    assert result.assertion.qualifiers["polarity"] == "affirmed"
    assert _compose(text, tokens, next(t for t in tokens if t.text == "publish")).assertion is None


def test_omitted_negation_cannot_be_silently_skipped() -> None:
    text = "Mira promised not to publish figures."
    tokens = _example(text.replace("not", "   "))
    result = _compose(text, tokens, tokens[1])
    assert result.assertion is None
    assert result.hold_reason == "unsupported_object_complement"


def test_independently_reported_action_keeps_its_own_subject_and_evidence() -> None:
    text = "Mira published figures."
    tokens = _tokens(
        text,
        [
            ("Mira", "Mira", "PROPN", "nsubj", 2),
            ("published", "publish", "VERB", "root", 0),
            ("figures", "figure", "NOUN", "obj", 2),
            (".", ".", "PUNCT", "punct", 2),
        ],
    )
    result = _compose(text, tokens, tokens[1])
    assert result.assertion is not None
    assert result.assertion.predicate == "published"
    assert result.assertion.object_value == "figures"
    assert "action_complement" not in result.assertion.qualifiers
