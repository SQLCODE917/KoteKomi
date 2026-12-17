"""Captured dependency regression for the community invitation."""

from __future__ import annotations

from datetime import UTC, datetime

from kotekomi_application import (
    AssertionConstructionInputs,
    EventEntityReferences,
    ReferenceResolution,
    SourceRange,
    build_constituent_candidate_inventory,
    compose_event_from_resolution,
)
from kotekomi_application.decontextualization_composition import DecontextualizationEntityRef
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.exact_argument_interpretation import ExactArgumentRule
from kotekomi_application.source_grounded_selection import (
    SourceGroundedSelectionStatus,
    select_source_grounded_constituents,
)
from kotekomi_domain import AssertionType, AttributionBasis, SourceAuthority

SOURCE = (
    "HealthyJoCo invites all community members to explore the CHIP and discover "
    "ways to get involved in shaping a healthier Johnson County."
)
EVENT_ID = "sge_community_invitation"
SUBJECT = "HealthyJoCo"
OBJECT = (
    "all community members to explore the CHIP and discover ways to get involved "
    "in shaping a healthier Johnson County"
)


def test_invitation_preserves_audience_content_and_scope() -> None:
    tokens = _tokens()
    head = tokens[1]
    inventory = build_constituent_candidate_inventory(
        source_text=SOURCE,
        event_id=EVENT_ID,
        tokens=tokens,
        event_expression_start=head.start,
        event_expression_end=head.end,
    )
    assert inventory.exact_arguments is not None
    assert inventory.exact_arguments.rule is ExactArgumentRule.COMMUNITY_INVITATION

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

    subject = inventory.exact_arguments.subject
    result = compose_event_from_resolution(
        event_id=EVENT_ID,
        source_text=SOURCE,
        source_text_sha256=inventory.source_text_sha256,
        inventory=inventory,
        trigger_head_start=head.start,
        trigger_head_end=head.end,
        tokens=tokens,
        resolution=ReferenceResolution(
            references=EventEntityReferences(
                entities=(
                    DecontextualizationEntityRef(
                        entity_id="org_healthyjoco",
                        entity_kind="organization",
                        canonical_name=SUBJECT,
                        accepted_source_occurrences=(subject,),
                    ),
                ),
                subject_value_authorizations=(),
            ),
            diagnostics=(),
        ),
        assertion_inputs=AssertionConstructionInputs(
            predicate_by_label={"invite": "invited"},
            identity_by_entity={"org_healthyjoco": "org_healthyjoco"},
            assertion_type=AssertionType.REPORTED_OBSERVATION,
            source_authority=SourceAuthority.SECONDARY,
            attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
            source_id="src_community_invitation",
            evidence_target_id="etg_community_invitation",
            constructed_at=datetime(2026, 12, 17, tzinfo=UTC),
        ),
    )

    assert result.status.value == "composed"
    assert result.assertion is not None
    assert result.assertion.subject_entity_id == "org_healthyjoco"
    assert result.assertion.predicate == "invited"
    assert result.assertion.object_value == OBJECT
    assert result.supporting_subject_span == SourceRange(
        start=0,
        end=len(SUBJECT),
        text=SUBJECT,
    )
    assert result.supporting_object_span == SourceRange(
        start=SOURCE.index(OBJECT),
        end=SOURCE.index(OBJECT) + len(OBJECT),
        text=OBJECT,
    )


def test_other_governing_verb_does_not_enter_the_invitation_rule() -> None:
    tokens = tuple(
        token.model_copy(update={"lemma": "encourage"}) if token.text == "invites" else token
        for token in _tokens()
    )
    head = tokens[1]
    inventory = build_constituent_candidate_inventory(
        source_text=SOURCE,
        event_id=EVENT_ID,
        tokens=tokens,
        event_expression_start=head.start,
        event_expression_end=head.end,
    )
    assert inventory.exact_arguments is None


def test_nested_invitation_activities_do_not_duplicate_the_complete_statement() -> None:
    tokens = _tokens()
    for lemma in ("explore", "discover", "get", "shape"):
        head = next(token for token in tokens if token.lemma == lemma)
        inventory = build_constituent_candidate_inventory(
            source_text=SOURCE,
            event_id=f"sge_nested_{lemma}",
            tokens=tokens,
            event_expression_start=head.start,
            event_expression_end=head.end,
        )
        assert inventory.exact_arguments is None


def _tokens() -> tuple[EventEntityLinguisticToken, ...]:
    specs: tuple[tuple[str, str, str, str, int | None], ...] = (
        ("HealthyJoCo", "HealthyJoCo", "PROPN", "nsubj", 2),
        ("invites", "invite", "VERB", "root", None),
        ("all", "all", "DET", "det", 5),
        ("community", "community", "NOUN", "compound", 5),
        ("members", "member", "NOUN", "iobj", 2),
        ("to", "to", "PART", "mark", 7),
        ("explore", "explore", "VERB", "xcomp", 2),
        ("the", "the", "DET", "det", 9),
        ("CHIP", "chip", "NOUN", "obj", 7),
        ("and", "and", "CCONJ", "cc", 11),
        ("discover", "discover", "VERB", "conj", 7),
        ("ways", "way", "NOUN", "obj", 11),
        ("to", "to", "PART", "mark", 14),
        ("get", "get", "VERB", "acl", 12),
        ("involved", "involved", "ADJ", "xcomp", 14),
        ("in", "in", "SCONJ", "mark", 17),
        ("shaping", "shape", "VERB", "advcl", 15),
        ("a", "a", "DET", "det", 21),
        ("healthier", "healthy", "ADJ", "amod", 21),
        ("Johnson", "Johnson", "PROPN", "compound", 21),
        ("County", "County", "PROPN", "obj", 17),
        (".", ".", "PUNCT", "punct", 2),
    )
    cursor = 0
    tokens: list[EventEntityLinguisticToken] = []
    for ordinal, (text, lemma, part, relation, head_ordinal) in enumerate(specs, 1):
        start = SOURCE.index(text, cursor)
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
    return tuple(tokens)
