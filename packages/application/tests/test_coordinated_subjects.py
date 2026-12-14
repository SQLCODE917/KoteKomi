"""Explicit group review is necessary for a collective Assertion."""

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

IDS = ("act_ana", "org_meridian")


def _compose(
    *,
    reviewed: tuple[str, ...] = IDS,
    separator: str = "and",
    extra: str = "",
    triple: bool = False,
    missing: bool = False,
    conflict: bool = False,
):
    rows = [("Ana", "PROPN", "nsubj", 6 if triple else (5 if extra else 4))]
    if triple:
        rows.extend([(",", "PUNCT", "punct", 3), ("David", "PROPN", "conj", 1)])
    rows.extend([(separator, "CCONJ", "cc", 5 if triple else 3), ("Meridian", "PROPN", "conj", 1)])
    if extra:
        rows.append((extra, "ADV", "advmod", 5))
    root = len(rows) + 1
    rows.extend(
        [
            ("signed", "VERB", "root", 0),
            ("the", "DET", "det", root + 2),
            ("agreement", "NOUN", "obj", root),
            (".", "PUNCT", "punct", root),
        ]
    )
    tokens: list[EventEntityLinguisticToken] = []
    text = ""
    for i, (word, pos, dep, parent) in enumerate(rows, 1):
        if text and pos != "PUNCT":
            text += " "
        start = len(text)
        text += word
        tokens.append(
            EventEntityLinguisticToken(
                token_id=f"t{i}",
                sentence_id="s1",
                text=word,
                start=start,
                end=len(text),
                lemma="sign" if word == "signed" else word,
                part_of_speech=pos,
                dependency_relation=dep,
                head_token_id=f"t{parent}" if parent else None,
            )
        )
    trigger = tokens[root - 1]
    inventory = build_constituent_candidate_inventory(
        event_id="sge_test",
        source_text=text,
        tokens=tuple(tokens),
        event_expression_start=trigger.start,
        event_expression_end=trigger.end,
    )
    identities = {"act_ana": "Ana"}
    if not missing:
        identities["org_meridian"] = "Meridian"
    if triple:
        identities["act_david"] = "David"
    if conflict:
        identities["act_other"] = "Ana"
    refs = tuple(
        DecontextualizationEntityRef(
            entity_id=key,
            entity_kind="actor" if key.startswith("act_") else "organization",
            canonical_name=name,
            accepted_source_occurrences=(
                SourceRange(start=text.index(name), end=text.index(name) + len(name), text=name),
            ),
        )
        for key, name in identities.items()
    )
    return compose_event_from_resolution(
        event_id=inventory.event_id,
        source_text=text,
        source_text_sha256=inventory.source_text_sha256,
        inventory=inventory,
        tokens=tuple(tokens),
        trigger_head_start=trigger.start,
        trigger_head_end=trigger.end,
        resolution=ReferenceResolution(
            references=EventEntityReferences(entities=refs, subject_value_authorizations=()),
            diagnostics=(),
        ),
        assertion_inputs=AssertionConstructionInputs(
            predicate_by_label={"sign": "signed"},
            identity_by_entity={key: key for key in identities},
            reviewed_subject_ids=reviewed,
            assertion_type=AssertionType.REPORTED_OBSERVATION,
            source_authority=SourceAuthority.SECONDARY,
            attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
            source_id="src_test",
            evidence_target_id="etg_test",
            constructed_at=datetime(2026, 12, 14, tzinfo=UTC),
        ),
    )


def test_group_keeps_people_and_organizations_on_one_action() -> None:
    result = _compose()
    a = result.assertion
    assert a is not None, result.hold_reason
    assert a.subject_entity_id is None and a.subject_value == "Ana and Meridian"
    assert a.predicate == "signed" and a.object_value == "the agreement"
    assert a.qualifiers["subject_ids"] == list(IDS)
    assert str(a.qualifiers["event_id"]).startswith("evt_")
    assert _compose() == result


def test_all_names_in_a_longer_list_are_reviewed() -> None:
    assert _compose(triple=True).assertion is None
    ids = ("act_ana", "act_david", "org_meridian")
    a = _compose(triple=True, reviewed=ids).assertion
    assert a and a.subject_value == "Ana, David and Meridian"
    assert a.qualifiers["subject_ids"] == list(ids)


@pytest.mark.parametrize(
    "reviewed", [(), ("act_ana",), ("act_ana", "act_ana"), tuple(reversed(IDS))]
)
def test_no_implicit_partial_duplicate_or_swapped_binding(reviewed: tuple[str, ...]) -> None:
    assert _compose(reviewed=reviewed).assertion is None


def test_missing_or_ambiguous_occurrences_stay_held() -> None:
    assert _compose(missing=True).hold_reason == "subject_unavailable"
    assert _compose(conflict=True).hold_reason == "subject_unavailable"


@pytest.mark.parametrize("word", ["or", "nor", "versus"])
def test_other_linking_words_cannot_authorize_a_group(word: str) -> None:
    assert _compose(separator=word).assertion is None


@pytest.mark.parametrize("word", ["not", "independently", "possibly"])
def test_do_not_discard_qualifications(word: str) -> None:
    assert _compose(extra=word).assertion is None
