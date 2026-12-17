"""Captured dependency regression for the quoted plan description."""

from __future__ import annotations

import hashlib

import pytest
from kotekomi_application.decontextualization_composition import (
    DecontextualizationAttributionKind,
    DecontextualizationEntityRef,
    DecontextualizationExclusion,
    DecontextualizationStatus,
    build_decontextualized_proposition,
)
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.parser_constituent_candidate_generation import (
    build_constituent_candidate_inventory,
)
from kotekomi_application.source_grounded_selection import (
    SourceGroundedSelectionStatus,
    select_source_grounded_constituents,
)
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_time_qualifier import derive_trigger_arguments

SOURCE = (
    "'Our community is full of passionate people, strong organizations, and innovative "
    "solutions,' said Jamie Gade, Social Determinants of Health Coordinator. "
    "'This plan is about harnessing those strengths and working together to create real, "
    "lasting change. Many of the goals and strategies in the plan build upon the incredible "
    "work already underway in these priority areas.'"
)
EVENT_ID = "sge_quoted_plan_description"
SUBJECT = "This plan"
OBJECT = "about harnessing those strengths and working together to create real, lasting change"


def test_plan_description_preserves_the_copular_meaning_and_speaker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tokens = _tokens()
    head = next(token for token in tokens if token.lemma == "harness")
    inventory = build_constituent_candidate_inventory(
        source_text=SOURCE,
        event_id=EVENT_ID,
        tokens=tokens,
        event_expression_start=head.start,
        event_expression_end=head.end,
    )
    assert inventory.exact_arguments is not None

    def unexpected_rederivation(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise AssertionError("A downstream stage re-derived the stored exact arguments.")

    monkeypatch.setattr(
        "kotekomi_application.trigger_time_qualifier.prepositional_predicate_arguments",
        unexpected_rederivation,
    )
    monkeypatch.setattr(
        "kotekomi_application.decontextualization_composition.continued_quotation_attribution",
        unexpected_rederivation,
    )

    selection = select_source_grounded_constituents(
        event_id=EVENT_ID,
        source_text=SOURCE,
        inventory=inventory,
        trigger_head_start=head.start,
        trigger_head_end=head.end,
        tokens=tokens,
    )

    assert selection.status is SourceGroundedSelectionStatus.SELECTED
    assert [
        conjunct.canonical_boundary.text
        for role in selection.realized_roles
        for conjunct in role.conjuncts
    ] == [SUBJECT, OBJECT]
    assert selection.answer is not None

    subject_start = SOURCE.index(SUBJECT)
    speaker_start = SOURCE.index("Jamie Gade")
    proposition = build_decontextualized_proposition(
        event_id=EVENT_ID,
        source_text=SOURCE,
        source_text_sha256=hashlib.sha256(SOURCE.encode()).hexdigest(),
        inventory=inventory,
        answer=selection.answer,
        trigger_head_start=head.start,
        trigger_head_end=head.end,
        tokens=tokens,
        entities=(
            DecontextualizationEntityRef(
                entity_id="act_jamie_gade",
                entity_kind="actor",
                canonical_name="Jamie Gade",
                accepted_source_occurrences=(
                    SourceRange(
                        start=speaker_start,
                        end=speaker_start + len("Jamie Gade"),
                        text="Jamie Gade",
                    ),
                ),
            ),
        ),
        subject_value_authorizations=(
            DecontextualizationExclusion(
                exclusion_id="exc_quoted_plan_subject",
                contextual_kind="non_entity_value",
                source_range=SourceRange(
                    start=subject_start,
                    end=subject_start + len(SUBJECT),
                    text=SUBJECT,
                ),
                rationale="The quoted plan phrase is a value, not an identity.",
            ),
        ),
    )

    assert proposition.status is DecontextualizationStatus.PROPOSITION
    assert proposition.relation_label == "be"
    assert proposition.relation_range is not None
    assert proposition.relation_range.text == "is"
    assert proposition.subject is not None
    assert proposition.subject.exact_fragment.text == SUBJECT
    assert proposition.object is not None
    assert proposition.object.exact_fragment.text == OBJECT
    assert proposition.attribution is not None
    assert proposition.attribution.kind is DecontextualizationAttributionKind.TARGETED
    assert proposition.attribution.reporter_ref == "act_jamie_gade"


def test_plain_subject_does_not_enter_the_outer_subject_rule() -> None:
    tokens = tuple(
        token.model_copy(update={"dependency_relation": "nsubj"})
        if token.text == "plan" and token.sentence_id == "s2"
        else token
        for token in _tokens()
    )
    head = next(token for token in tokens if token.lemma == "harness")

    inventory = build_constituent_candidate_inventory(
        source_text=SOURCE,
        event_id=EVENT_ID,
        tokens=tokens,
        event_expression_start=head.start,
        event_expression_end=head.end,
    )

    assert inventory.exact_arguments is None


def test_selection_rejects_tampered_stored_relation_evidence() -> None:
    tokens = _tokens()
    head = next(token for token in tokens if token.lemma == "harness")
    inventory = build_constituent_candidate_inventory(
        source_text=SOURCE,
        event_id=EVENT_ID,
        tokens=tokens,
        event_expression_start=head.start,
        event_expression_end=head.end,
    )
    assert inventory.exact_arguments is not None
    tampered = inventory.model_copy(
        update={
            "exact_arguments": inventory.exact_arguments.model_copy(
                update={
                    "relation_range": inventory.exact_arguments.relation_range.model_copy(
                        update={"text": "zz"}
                    )
                }
            )
        }
    )

    with pytest.raises(ValueError, match="disagree with the source text"):
        select_source_grounded_constituents(
            event_id=EVENT_ID,
            source_text=SOURCE,
            inventory=tampered,
            trigger_head_start=head.start,
            trigger_head_end=head.end,
            tokens=tokens,
        )


def test_stored_exact_roles_do_not_suppress_an_independent_time_qualifier() -> None:
    source = "'We won,' Alice said in March."
    specs = (
        ("'", "'", "PUNCT", "punct", 3),
        ("We", "we", "PRON", "nsubj", 3),
        ("won", "win", "VERB", "ccomp", 7),
        (",", ",", "PUNCT", "punct", 3),
        ("'", "'", "PUNCT", "punct", 3),
        ("Alice", "Alice", "PROPN", "nsubj", 7),
        ("said", "say", "VERB", "root", None),
        ("in", "in", "ADP", "case", 9),
        ("March", "March", "PROPN", "obl", 7),
        (".", ".", "PUNCT", "punct", 7),
    )
    cursor = 0
    tokens: list[EventEntityLinguisticToken] = []
    for ordinal, (text, lemma, part, relation, head_ordinal) in enumerate(specs, 1):
        start = source.index(text, cursor)
        end = start + len(text)
        cursor = end
        tokens.append(
            EventEntityLinguisticToken(
                token_id=f"t{ordinal}",
                sentence_id="s1",
                text=text,
                start=start,
                end=end,
                lemma=lemma,
                part_of_speech=part,
                dependency_relation=relation,
                head_token_id=None if head_ordinal is None else f"t{head_ordinal}",
            )
        )
    frozen_tokens = tuple(tokens)
    head = frozen_tokens[6]
    inventory = build_constituent_candidate_inventory(
        source_text=source,
        event_id="sge_timed_quote",
        tokens=frozen_tokens,
        event_expression_start=head.start,
        event_expression_end=head.end,
    )
    assert inventory.exact_arguments is not None

    arguments = derive_trigger_arguments(
        exact_arguments=inventory.exact_arguments,
        event_id="sge_timed_quote",
        source_text=source,
        tokens=frozen_tokens,
        trigger_head_start=head.start,
        trigger_head_end=head.end,
    )

    assert arguments.time is not None
    assert arguments.time.exact_range.text == "in March"


def _tokens() -> tuple[EventEntityLinguisticToken, ...]:
    specs = (
        ("'", "'", "PUNCT", "punct", 5, "s1"),
        ("Our", "our", "PRON", "nmod:poss", 3, "s1"),
        ("community", "community", "NOUN", "nsubj", 5, "s1"),
        ("is", "be", "AUX", "cop", 5, "s1"),
        ("full", "full", "ADJ", "ccomp", 18, "s1"),
        ("of", "of", "ADP", "case", 8, "s1"),
        ("passionate", "passionate", "ADJ", "amod", 8, "s1"),
        ("people", "people", "NOUN", "obl", 5, "s1"),
        (",", ",", "PUNCT", "punct", 11, "s1"),
        ("strong", "strong", "ADJ", "amod", 11, "s1"),
        ("organizations", "organization", "NOUN", "conj", 8, "s1"),
        (",", ",", "PUNCT", "punct", 15, "s1"),
        ("and", "and", "CCONJ", "cc", 15, "s1"),
        ("innovative", "innovative", "ADJ", "amod", 15, "s1"),
        ("solutions", "solution", "NOUN", "conj", 8, "s1"),
        (",", ",", "PUNCT", "punct", 5, "s1"),
        ("'", "'", "PUNCT", "punct", 5, "s1"),
        ("said", "say", "VERB", "root", None, "s1"),
        ("Jamie", "Jamie", "PROPN", "nsubj", 18, "s1"),
        ("Gade", "Gade", "PROPN", "flat", 19, "s1"),
        (",", ",", "PUNCT", "punct", 23, "s1"),
        ("Social", "social", "ADJ", "amod", 23, "s1"),
        ("Determinants", "Determinant", "PROPN", "appos", 19, "s1"),
        ("of", "of", "ADP", "case", 26, "s1"),
        ("Health", "Health", "PROPN", "compound", 26, "s1"),
        ("Coordinator", "coordinator", "PROPN", "nmod", 23, "s1"),
        (".", ".", "PUNCT", "punct", 18, "s1"),
        ("'", "'", "PUNCT", "punct", 33, "s2"),
        ("This", "this", "DET", "det", 30, "s2"),
        ("plan", "plan", "NOUN", "nsubj:outer", 33, "s2"),
        ("is", "be", "AUX", "cop", 33, "s2"),
        ("about", "about", "SCONJ", "mark", 33, "s2"),
        ("harnessing", "harness", "VERB", "root", None, "s2"),
        ("those", "that", "DET", "det", 35, "s2"),
        ("strengths", "strength", "NOUN", "obj", 33, "s2"),
        ("and", "and", "CCONJ", "cc", 37, "s2"),
        ("working", "work", "VERB", "conj", 33, "s2"),
        ("together", "together", "ADV", "advmod", 37, "s2"),
        ("to", "to", "PART", "mark", 40, "s2"),
        ("create", "create", "VERB", "advcl", 37, "s2"),
        ("real", "real", "ADJ", "amod", 44, "s2"),
        (",", ",", "PUNCT", "punct", 41, "s2"),
        ("lasting", "lasting", "ADJ", "amod", 44, "s2"),
        ("change", "change", "NOUN", "obj", 40, "s2"),
        (".", ".", "PUNCT", "punct", 33, "s2"),
        ("Many", "many", "PRON", "nsubj", 55, "s3"),
        ("of", "of", "ADP", "case", 49, "s3"),
        ("the", "the", "DET", "det", 49, "s3"),
        ("goals", "goal", "NOUN", "nmod", 46, "s3"),
        ("and", "and", "CCONJ", "cc", 51, "s3"),
        ("strategies", "strategy", "NOUN", "conj", 49, "s3"),
        ("in", "in", "ADP", "case", 54, "s3"),
        ("the", "the", "DET", "det", 54, "s3"),
        ("plan", "plan", "NOUN", "nmod", 49, "s3"),
        ("build", "build", "VERB", "root", None, "s3"),
        ("upon", "upon", "ADP", "case", 59, "s3"),
        ("the", "the", "DET", "det", 59, "s3"),
        ("incredible", "incredible", "ADJ", "amod", 59, "s3"),
        ("work", "work", "NOUN", "obl", 55, "s3"),
        ("already", "already", "ADV", "advmod", 61, "s3"),
        ("underway", "underway", "ADJ", "acl", 59, "s3"),
        ("in", "in", "ADP", "case", 65, "s3"),
        ("these", "these", "DET", "det", 65, "s3"),
        ("priority", "priority", "NOUN", "compound", 65, "s3"),
        ("areas", "area", "NOUN", "obl", 61, "s3"),
        (".", ".", "PUNCT", "punct", 55, "s3"),
        ("'", "'", "PUNCT", "punct", 55, "s3"),
    )
    cursor = 0
    result: list[EventEntityLinguisticToken] = []
    for ordinal, (text, lemma, part, relation, head_ordinal, sentence_id) in enumerate(specs, 1):
        start = SOURCE.index(text, cursor)
        end = start + len(text)
        cursor = end
        result.append(
            EventEntityLinguisticToken(
                token_id=f"t{ordinal}",
                sentence_id=sentence_id,
                text=text,
                start=start,
                end=end,
                lemma=lemma,
                part_of_speech=part,
                dependency_relation=relation,
                head_token_id=None if head_ordinal is None else f"t{head_ordinal}",
            )
        )
    return tuple(result)
