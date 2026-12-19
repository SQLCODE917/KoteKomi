"""Source-exact regression for the later Johnson County quotation."""

from __future__ import annotations

import hashlib

import pytest
from kotekomi_application.decontextualization_composition import (
    DecontextualizationAttributionKind,
    DecontextualizationEntityRef,
    DecontextualizationExclusion,
    DecontextualizationHoldReason,
    DecontextualizationStatus,
    build_decontextualized_proposition,
)
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.parser_constituent_candidate_generation import (
    build_constituent_candidate_inventory,
)
from kotekomi_application.quoted_reporting import (
    continued_quotation_attribution,
    quoted_reporting_arguments,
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
    "work already underway in these priority areas. Public health is excited to step into "
    "these areas to collaborate with new and existing partners to improve health across "
    "Johnson County.'"
)
EVENT_ID = "sge_quoted_build_upon"
SUBJECT = "Many of the goals and strategies in the plan"
OBJECT = "upon the incredible work already underway in these priority areas"


def test_later_quote_offers_complete_build_upon_arguments() -> None:
    tokens = _tokens()
    head = next(token for token in tokens if token.lemma == "build")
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
    ] == [SUBJECT, OBJECT]


def test_later_quote_review_treats_the_selected_object_as_content_not_time() -> None:
    # The packet preview uses this rule after source-grounded selection.
    tokens = _tokens()
    head = next(token for token in tokens if token.lemma == "build")
    arguments = derive_trigger_arguments(
        review_recipient=True,
        event_id=EVENT_ID,
        source_text=SOURCE,
        tokens=tokens,
        trigger_head_start=head.start,
        trigger_head_end=head.end,
    )

    assert arguments.time is None
    assert arguments.prepositional is not None
    assert arguments.prepositional.subject.text == SUBJECT
    assert arguments.prepositional.object.text == OBJECT


@pytest.mark.parametrize(
    ("reviewed_subject", "accepted_speaker", "accepted_other", "expected_hold"),
    [
        pytest.param(
            False,
            True,
            None,
            DecontextualizationHoldReason.SUBJECT_UNAVAILABLE,
            id="speaker-alone-does-not-authorize-subject",
        ),
        pytest.param(
            True,
            False,
            None,
            DecontextualizationHoldReason.ATTRIBUTION_AMBIGUOUS,
            id="subject-alone-does-not-authorize-speaker",
        ),
        pytest.param(
            True,
            False,
            "carrier_organization",
            DecontextualizationHoldReason.ATTRIBUTION_AMBIGUOUS,
            id="another-entity-in-the-carrier-is-not-the-speaker",
        ),
        pytest.param(
            True,
            True,
            "same_speaker_span",
            DecontextualizationHoldReason.ATTRIBUTION_AMBIGUOUS,
            id="competing-identities-at-exact-speaker-span-remain-ambiguous",
        ),
        pytest.param(True, True, None, None, id="both-reviewed-inputs-preserve-attribution"),
    ],
)
def test_later_quote_requires_reviewed_subject_value_and_speaker(
    reviewed_subject: bool,
    accepted_speaker: bool,
    accepted_other: str | None,
    expected_hold: DecontextualizationHoldReason | None,
) -> None:
    tokens = _tokens()
    head = next(token for token in tokens if token.lemma == "build")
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
    assert selection.answer is not None
    subject_start = SOURCE.index(SUBJECT)
    speaker_start = SOURCE.index("Jamie Gade")

    speaker = DecontextualizationEntityRef(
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
    )
    subject_authorization = DecontextualizationExclusion(
        exclusion_id="exc_quoted_build_subject",
        contextual_kind="non_entity_value",
        source_range=SourceRange(
            start=subject_start,
            end=subject_start + len(SUBJECT),
            text=SUBJECT,
        ),
        rationale="The quoted subject is a source value, not an Actor or Organization.",
    )
    entities = (speaker,) if accepted_speaker else ()
    if accepted_other == "same_speaker_span":
        entities += (speaker.model_copy(update={"entity_id": "act_ambiguous_speaker"}),)
    elif accepted_other == "carrier_organization":
        name = "Social Determinants of Health"
        start = SOURCE.index(name)
        entities += (
            DecontextualizationEntityRef(
                entity_id="org_health_program",
                entity_kind="organization",
                canonical_name=name,
                accepted_source_occurrences=(
                    SourceRange(start=start, end=start + len(name), text=name),
                ),
            ),
        )

    proposition = build_decontextualized_proposition(
        event_id=EVENT_ID,
        source_text=SOURCE,
        source_text_sha256=hashlib.sha256(SOURCE.encode()).hexdigest(),
        inventory=inventory,
        answer=selection.answer,
        trigger_head_start=head.start,
        trigger_head_end=head.end,
        tokens=tokens,
        entities=entities,
        subject_value_authorizations=(subject_authorization,) if reviewed_subject else (),
    )

    if expected_hold is not None:
        assert proposition.status is DecontextualizationStatus.HELD
        assert proposition.hold_reason is expected_hold
        assert proposition.attribution is None
        return

    assert proposition.status is DecontextualizationStatus.PROPOSITION
    assert proposition.subject is not None
    assert proposition.subject.exact_fragment.text == SUBJECT
    assert proposition.object is not None
    assert proposition.object.exact_fragment.text == OBJECT
    assert proposition.attribution is not None
    assert proposition.attribution.kind is DecontextualizationAttributionKind.TARGETED
    assert proposition.attribution.reporter_ref == "act_jamie_gade"
    assert proposition.attribution.exact_carrier is not None
    assert proposition.attribution.exact_carrier.text == (
        "said Jamie Gade, Social Determinants of Health Coordinator."
    )


@pytest.mark.parametrize(
    ("intervening", "quotation", "adjacent"),
    [
        pytest.param(
            "The release adds context. ",
            "'Goals build upon existing work.'",
            False,
            id="narration-before-opening",
        ),
        pytest.param(
            "'Goals build upon existing work.' The release adds context. ",
            "'Goals build upon existing work.'",
            False,
            id="same-words-after-first-block-closes",
        ),
        pytest.param(
            "",
            "'Early steps are underway. Goals build upon the county's existing work.'",
            True,
            id="straight-apostrophe-inside-adjacent-quote",
        ),
        pytest.param(
            "",
            "‘Early steps are underway. Goals build upon the county’s existing work.’",
            True,
            id="typographic-apostrophe-inside-adjacent-quote",
        ),
    ],
)
def test_continued_attribution_stays_inside_the_first_adjacent_quote(
    intervening: str, quotation: str, adjacent: bool
) -> None:
    source = "'Progress,' said Jamie Gade. " + intervening + quotation
    reporting_tokens = _tokens_from_specs(
        source,
        (
            ("'", "'", "PUNCT", "punct", 2, "s1"),
            ("Progress", "progress", "NOUN", "ccomp", 5, "s1"),
            (",", ",", "PUNCT", "punct", 2, "s1"),
            ("'", "'", "PUNCT", "punct", 2, "s1"),
            ("said", "say", "VERB", "root", None, "s1"),
            ("Jamie", "Jamie", "PROPN", "nsubj", 5, "s1"),
            ("Gade", "Gade", "PROPN", "flat", 6, "s1"),
            (".", ".", "PUNCT", "punct", 5, "s1"),
        ),
    )
    quote_start = len(source) - len(quotation)
    event_start = quote_start + quotation.index("build")
    event = EventEntityLinguisticToken(
        token_id="t9",
        text="build",
        lemma="build",
        part_of_speech="VERB",
        dependency_relation="root",
        start=event_start,
        end=event_start + len("build"),
        sentence_id="s3",
    )
    tokens = (*reporting_tokens, event)
    reported = quoted_reporting_arguments(
        source_text=source, reporting_head=reporting_tokens[4], tokens=tokens
    )
    assert reported is not None

    result = continued_quotation_attribution(source_text=source, event_head=event, tokens=tokens)
    if adjacent:
        assert result is not None
        assert result.speaker == reported.speaker
        assert result.carrier == reported.carrier
        assert result.continuation == SourceRange(
            start=quote_start, end=len(source), text=quotation
        )
    else:
        assert result is None


def _tokens() -> tuple[EventEntityLinguisticToken, ...]:
    return _tokens_from_specs(
        SOURCE,
        (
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
            ("Many", "many", "PRON", "nsubj", 37, "s3"),
            ("of", "of", "ADP", "case", 31, "s3"),
            ("the", "the", "DET", "det", 31, "s3"),
            ("goals", "goal", "NOUN", "nmod", 28, "s3"),
            ("and", "and", "CCONJ", "cc", 33, "s3"),
            ("strategies", "strategy", "NOUN", "conj", 31, "s3"),
            ("in", "in", "ADP", "case", 36, "s3"),
            ("the", "the", "DET", "det", 36, "s3"),
            ("plan", "plan", "NOUN", "nmod", 31, "s3"),
            ("build", "build", "VERB", "root", None, "s3"),
            ("upon", "upon", "ADP", "case", 41, "s3"),
            ("the", "the", "DET", "det", 41, "s3"),
            ("incredible", "incredible", "ADJ", "amod", 41, "s3"),
            ("work", "work", "NOUN", "obl", 37, "s3"),
            ("already", "already", "ADV", "advmod", 43, "s3"),
            ("underway", "underway", "ADJ", "acl", 41, "s3"),
            ("in", "in", "ADP", "case", 47, "s3"),
            ("these", "these", "DET", "det", 47, "s3"),
            ("priority", "priority", "NOUN", "compound", 47, "s3"),
            ("areas", "area", "NOUN", "obl", 43, "s3"),
            (".", ".", "PUNCT", "punct", 37, "s3"),
        ),
    )


def _tokens_from_specs(
    source: str,
    specs: tuple[tuple[str, str, str, str, int | None, str], ...],
) -> tuple[EventEntityLinguisticToken, ...]:
    cursor = 0
    result: list[EventEntityLinguisticToken] = []
    for ordinal, (text, lemma, part, relation, head_ordinal, sentence_id) in enumerate(specs, 1):
        start = source.index(text, cursor)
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
