"""Captured dependency regression for a fronted direct quotation."""

from __future__ import annotations

import hashlib

from kotekomi_application.decontextualization_composition import (
    DecontextualizationAttributionKind,
    DecontextualizationEntityRef,
    DecontextualizationStatus,
    build_decontextualized_proposition,
)
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.parser_constituent_candidate_generation import (
    build_constituent_candidate_inventory,
)
from kotekomi_application.quoted_reporting import (
    has_unrepresented_governed_quotation,
    quoted_reporting_arguments,
)
from kotekomi_application.source_grounded_selection import (
    SourceGroundedSelectionStatus,
    select_source_grounded_constituents,
)
from kotekomi_application.source_ranges import SourceRange

SOURCE = (
    "'Our community is full of passionate people, strong organizations, and "
    "innovative solutions,' said Jamie Gade, Social Determinants of Health Coordinator."
)
EVENT_ID = "sge_quoted_reporting_fixture"


def test_fronted_quotation_keeps_exact_speaker_and_content() -> None:
    tokens = _tokens()
    head = next(token for token in tokens if token.lemma == "say")

    result = quoted_reporting_arguments(
        source_text=SOURCE,
        reporting_head=head,
        tokens=tokens,
    )

    assert result is not None
    assert result.speaker.text == "Jamie Gade"
    assert result.carrier.text == ("said Jamie Gade, Social Determinants of Health Coordinator.")
    assert result.quotation.text == (
        "'Our community is full of passionate people, strong organizations, and "
        "innovative solutions,'"
    )
    assert not has_unrepresented_governed_quotation(
        source_text=SOURCE,
        reporting_head=head,
        tokens=tokens,
        represented_object=result.quotation,
    )


def test_selector_and_composer_preserve_the_same_reporting_arguments() -> None:
    tokens = _tokens()
    head = next(token for token in tokens if token.lemma == "say")
    inventory = build_constituent_candidate_inventory(
        source_text=SOURCE,
        event_id=EVENT_ID,
        tokens=tokens,
        event_expression_start=head.start,
        event_expression_end=head.end,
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
    ] == [
        "Jamie Gade",
        "'Our community is full of passionate people, strong organizations, and "
        "innovative solutions,'",
    ]
    assert selection.answer is not None
    digest = hashlib.sha256(SOURCE.encode()).hexdigest()
    speaker_start = SOURCE.index("Jamie Gade")
    proposition = build_decontextualized_proposition(
        event_id=EVENT_ID,
        source_text=SOURCE,
        source_text_sha256=digest,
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
    )

    assert proposition.status is DecontextualizationStatus.PROPOSITION
    assert proposition.relation_label == "say"
    assert proposition.subject is not None
    assert proposition.subject.exact_fragment.text == "Jamie Gade"
    assert proposition.object is not None
    assert proposition.object.object_value == (
        "'Our community is full of passionate people, strong organizations, and "
        "innovative solutions,'"
    )
    assert proposition.attribution is not None
    assert proposition.attribution.kind is DecontextualizationAttributionKind.SOURCE_NARRATOR


def test_unquoted_complement_keeps_the_existing_general_route() -> None:
    source = "Jamie Gade said the plan worked."
    tokens = _simple_tokens(
        source,
        (
            ("Jamie", "Jamie", "PROPN", "nsubj", 3),
            ("Gade", "Gade", "PROPN", "flat", 1),
            ("said", "say", "VERB", "root", None),
            ("the", "the", "DET", "det", 5),
            ("plan", "plan", "NOUN", "nsubj", 6),
            ("worked", "work", "VERB", "ccomp", 3),
            (".", ".", "PUNCT", "punct", 3),
        ),
    )
    head = tokens[2]

    assert (
        quoted_reporting_arguments(source_text=source, reporting_head=head, tokens=tokens) is None
    )


def test_mismatched_quote_marks_stay_outside_the_direct_quotation_route() -> None:
    source = '\u2018The plan worked" said Jamie Gade.'
    tokens = _simple_tokens(
        source,
        (
            ("\u2018", "\u2018", "PUNCT", "punct", 3),
            ("The", "the", "DET", "det", 3),
            ("plan", "plan", "NOUN", "ccomp", 6),
            ("worked", "work", "VERB", "acl", 3),
            ('"', '"', "PUNCT", "punct", 3),
            ("said", "say", "VERB", "root", None),
            ("Jamie", "Jamie", "PROPN", "nsubj", 6),
            ("Gade", "Gade", "PROPN", "flat", 7),
            (".", ".", "PUNCT", "punct", 6),
        ),
    )

    assert (
        quoted_reporting_arguments(
            source_text=source,
            reporting_head=tokens[5],
            tokens=tokens,
        )
        is None
    )
    assert has_unrepresented_governed_quotation(
        source_text=source,
        reporting_head=tokens[5],
        tokens=tokens,
        represented_object=SourceRange(start=0, end=tokens[4].end, text=source[: tokens[4].end]),
    )


def test_incomplete_quote_uses_the_reporting_triggers_own_boundary() -> None:
    source = 'Officials called the project "a fresh start.'
    tokens = _simple_tokens(
        source,
        (
            ("Officials", "official", "NOUN", "nsubj", 2),
            ("called", "call", "VERB", "root", None),
            ("the", "the", "DET", "det", 4),
            ("project", "project", "NOUN", "obj", 2),
            ('"', '"', "PUNCT", "punct", 2),
            ("a", "a", "DET", "det", 8),
            ("fresh", "fresh", "ADJ", "amod", 8),
            ("start", "start", "NOUN", "xcomp", 2),
            (".", ".", "PUNCT", "punct", 2),
        ),
    )
    assert has_unrepresented_governed_quotation(
        source_text=source,
        reporting_head=tokens[1],
        tokens=tokens,
        represented_object=SourceRange(
            start=tokens[4].start, end=len(source), text=source[tokens[4].start :]
        ),
    )


def test_matching_outer_marks_do_not_certify_a_competing_inner_delimiter() -> None:
    source = '"The plan "worked" said Jamie Gade.'
    tokens = _simple_tokens(
        source,
        (
            ('"', '"', "PUNCT", "punct", 5),
            ("The", "the", "DET", "det", 3),
            ("plan", "plan", "NOUN", "nsubj", 5),
            ('"', '"', "PUNCT", "punct", 5),
            ("worked", "work", "VERB", "ccomp", 7),
            ('"', '"', "PUNCT", "punct", 5),
            ("said", "say", "VERB", "root", None),
            ("Jamie", "Jamie", "PROPN", "nsubj", 7),
            ("Gade", "Gade", "PROPN", "flat", 8),
            (".", ".", "PUNCT", "punct", 7),
        ),
    )
    assert (
        quoted_reporting_arguments(source_text=source, reporting_head=tokens[6], tokens=tokens)
        is None
    )
    assert has_unrepresented_governed_quotation(
        source_text=source,
        reporting_head=tokens[6],
        tokens=tokens,
        represented_object=SourceRange(start=0, end=tokens[5].end, text=source[: tokens[5].end]),
    )


def test_quote_governed_by_a_different_reporting_trigger_does_not_block() -> None:
    source = 'Officials reported the result and Kim said "We won".'
    tokens = _simple_tokens(
        source,
        (
            ("Officials", "official", "NOUN", "nsubj", 2),
            ("reported", "report", "VERB", "root", None),
            ("the", "the", "DET", "det", 4),
            ("result", "result", "NOUN", "obj", 2),
            ("and", "and", "CCONJ", "cc", 7),
            ("Kim", "Kim", "PROPN", "nsubj", 7),
            ("said", "say", "VERB", "conj", 2),
            ('"', '"', "PUNCT", "punct", 10),
            ("We", "we", "PRON", "nsubj", 10),
            ("won", "win", "VERB", "ccomp", 7),
            ('"', '"', "PUNCT", "punct", 10),
            (".", ".", "PUNCT", "punct", 7),
        ),
    )
    assert not has_unrepresented_governed_quotation(
        source_text=source,
        reporting_head=tokens[1],
        tokens=tokens,
        represented_object=None,
    )
    assert has_unrepresented_governed_quotation(
        source_text=source,
        reporting_head=tokens[6],
        tokens=tokens,
        represented_object=None,
    )


def _tokens() -> tuple[EventEntityLinguisticToken, ...]:
    return _simple_tokens(
        SOURCE,
        (
            ("'", "'", "PUNCT", "punct", 5),
            ("Our", "our", "PRON", "nmod:poss", 3),
            ("community", "community", "NOUN", "nsubj", 5),
            ("is", "be", "AUX", "cop", 5),
            ("full", "full", "ADJ", "ccomp", 18),
            ("of", "of", "ADP", "case", 8),
            ("passionate", "passionate", "ADJ", "amod", 8),
            ("people", "people", "NOUN", "obl", 5),
            (",", ",", "PUNCT", "punct", 11),
            ("strong", "strong", "ADJ", "amod", 11),
            ("organizations", "organization", "NOUN", "conj", 8),
            (",", ",", "PUNCT", "punct", 15),
            ("and", "and", "CCONJ", "cc", 15),
            ("innovative", "innovative", "ADJ", "amod", 15),
            ("solutions", "solution", "NOUN", "conj", 8),
            (",", ",", "PUNCT", "punct", 5),
            ("'", "'", "PUNCT", "punct", 5),
            ("said", "say", "VERB", "root", None),
            ("Jamie", "Jamie", "PROPN", "nsubj", 18),
            ("Gade", "Gade", "PROPN", "flat", 19),
            (",", ",", "PUNCT", "punct", 23),
            ("Social", "social", "ADJ", "amod", 23),
            ("Determinants", "Determinant", "PROPN", "appos", 19),
            ("of", "of", "ADP", "case", 26),
            ("Health", "Health", "PROPN", "compound", 26),
            ("Coordinator", "coordinator", "PROPN", "nmod", 23),
            (".", ".", "PUNCT", "punct", 18),
        ),
    )


def _simple_tokens(
    source: str,
    specs: tuple[tuple[str, str, str, str, int | None], ...],
) -> tuple[EventEntityLinguisticToken, ...]:
    cursor = 0
    result: list[EventEntityLinguisticToken] = []
    for ordinal, (text, lemma, part_of_speech, relation, head_ordinal) in enumerate(specs, 1):
        start = source.index(text, cursor)
        end = start + len(text)
        cursor = end
        result.append(
            EventEntityLinguisticToken(
                token_id=f"t{ordinal}",
                sentence_id="s1",
                text=text,
                start=start,
                end=end,
                lemma=lemma,
                part_of_speech=part_of_speech,
                dependency_relation=relation,
                head_token_id=None if head_ordinal is None else f"t{head_ordinal}",
            )
        )
    return tuple(result)
