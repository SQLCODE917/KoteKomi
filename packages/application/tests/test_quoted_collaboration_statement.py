"""Captured dependency regression for the quoted collaboration statement."""

from __future__ import annotations

import hashlib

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
    "'Earlier remarks,' said Jamie Gade. "
    "'Public health is excited to step into these areas to collaborate with new and "
    "existing partners to improve health across Johnson County.'"
)
EVENT_ID = "sge_quoted_collaboration"
SUBJECT = "Public health"
OBJECT = (
    "excited to step into these areas to collaborate with new and existing partners "
    "to improve health across Johnson County"
)


def test_collaboration_quote_preserves_complete_meaning_and_speaker() -> None:
    tokens = _tokens()
    head = next(token for token in tokens if token.lemma == "step")
    inventory = build_constituent_candidate_inventory(
        source_text=SOURCE,
        event_id=EVENT_ID,
        tokens=tokens,
        event_expression_start=head.start,
        event_expression_end=head.end,
    )
    assert inventory.exact_arguments is not None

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

    arguments = derive_trigger_arguments(
        exact_arguments=inventory.exact_arguments,
        event_id=EVENT_ID,
        source_text=SOURCE,
        tokens=tokens,
        trigger_head_start=head.start,
        trigger_head_end=head.end,
    )
    assert arguments.time is None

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
                exclusion_id="exc_quoted_collaboration_subject",
                contextual_kind="non_entity_value",
                source_range=SourceRange(
                    start=subject_start,
                    end=subject_start + len(SUBJECT),
                    text=SUBJECT,
                ),
                rationale="The quoted public-health phrase is a value, not an identity.",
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


def test_unbounded_adjective_does_not_enter_the_collaboration_rule() -> None:
    tokens = tuple(
        token.model_copy(update={"lemma": "ready"}) if token.text == "excited" else token
        for token in _tokens()
    )
    head = next(token for token in tokens if token.lemma == "step")
    inventory = build_constituent_candidate_inventory(
        source_text=SOURCE,
        event_id=EVENT_ID,
        tokens=tokens,
        event_expression_start=head.start,
        event_expression_end=head.end,
    )
    assert inventory.exact_arguments is None


def test_nested_collaboration_event_does_not_duplicate_the_complete_statement() -> None:
    tokens = _tokens()
    head = next(token for token in tokens if token.lemma == "collaborate")
    inventory = build_constituent_candidate_inventory(
        source_text=SOURCE,
        event_id="sge_nested_collaboration",
        tokens=tokens,
        event_expression_start=head.start,
        event_expression_end=head.end,
    )
    assert inventory.exact_arguments is None


def _tokens() -> tuple[EventEntityLinguisticToken, ...]:
    specs: tuple[tuple[str, str, str, str, int | None, str], ...] = (
        ("'", "'", "PUNCT", "punct", 3, "s1"),
        ("Earlier", "early", "ADJ", "amod", 3, "s1"),
        ("remarks", "remark", "NOUN", "ccomp", 6, "s1"),
        (",", ",", "PUNCT", "punct", 3, "s1"),
        ("'", "'", "PUNCT", "punct", 3, "s1"),
        ("said", "say", "VERB", "root", None, "s1"),
        ("Jamie", "Jamie", "PROPN", "nsubj", 6, "s1"),
        ("Gade", "Gade", "PROPN", "flat", 7, "s1"),
        (".", ".", "PUNCT", "punct", 6, "s1"),
        ("'", "'", "PUNCT", "punct", 14, "s2"),
        ("Public", "Public", "ADJ", "amod", 12, "s2"),
        ("health", "health", "NOUN", "nsubj", 14, "s2"),
        ("is", "be", "AUX", "cop", 14, "s2"),
        ("excited", "excited", "ADJ", "root", None, "s2"),
        ("to", "to", "PART", "mark", 16, "s2"),
        ("step", "step", "VERB", "xcomp", 14, "s2"),
        ("into", "into", "ADP", "case", 19, "s2"),
        ("these", "this", "DET", "det", 19, "s2"),
        ("areas", "area", "NOUN", "obl", 16, "s2"),
        ("to", "to", "PART", "mark", 21, "s2"),
        ("collaborate", "collaborate", "VERB", "advcl", 16, "s2"),
        ("with", "with", "ADP", "case", 26, "s2"),
        ("new", "new", "ADJ", "amod", 26, "s2"),
        ("and", "and", "CCONJ", "cc", 25, "s2"),
        ("existing", "exist", "VERB", "conj", 23, "s2"),
        ("partners", "partner", "NOUN", "obl", 21, "s2"),
        ("to", "to", "PART", "mark", 28, "s2"),
        ("improve", "improve", "VERB", "advcl", 21, "s2"),
        ("health", "health", "NOUN", "obj", 28, "s2"),
        ("across", "across", "ADP", "case", 32, "s2"),
        ("Johnson", "Johnson", "PROPN", "compound", 32, "s2"),
        ("County", "County", "PROPN", "obl", 28, "s2"),
        (".", ".", "PUNCT", "punct", 14, "s2"),
        ("'", "'", "PUNCT", "punct", 14, "s2"),
    )
    cursor = 0
    tokens: list[EventEntityLinguisticToken] = []
    for ordinal, (text, lemma, part, relation, head_ordinal, sentence_id) in enumerate(specs, 1):
        start = SOURCE.index(text, cursor)
        end = start + len(text)
        cursor = end
        tokens.append(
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
    return tuple(tokens)
