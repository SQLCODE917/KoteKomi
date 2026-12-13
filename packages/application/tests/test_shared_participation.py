"""Check selection and composition on a different sentence from the reviewed capture."""

import pytest
from kotekomi_application import (
    DecontextualizationHoldReason,
    EventEntityLinguisticToken,
    SourceGroundedBoundaryGap,
    SourceGroundedSelectionStatus,
    build_constituent_candidate_inventory,
    build_decontextualized_proposition,
    select_source_grounded_constituents,
)

_EVENT = "AHE-001"


def _sentence(
    *,
    join: str = "and",
    auxiliary: str = "had",
    activity: str = "assessment",
    determiner: str = "a",
    inserted: tuple[str, str, str, int] | None = None,
    gap: str = " ",
) -> tuple[str, tuple[EventEntityLinguisticToken, ...]]:
    specs: list[tuple[str, str, str, int]] = [
        ("Mira", "PROPN", "compound", 2),
        ("Labs", "PROPN", "nsubj", 4),
        ("had", "AUX", "aux", 4),
        ("signed", "VERB", "root", 0),
        ("papers", "NOUN", "obj", 4),
        (join, "CCONJ", "cc", 8),
        (auxiliary, "AUX", "aux", 8),
        ("participated", "VERB", "conj", 4),
        ("in", "ADP", "case", 12),
        (determiner, "DET", "det", 12),
        ("technical", "ADJ", "amod", 12),
        (activity, "NOUN", "obl", 8),
    ]
    if inserted:
        specs.insert(6, inserted)
    source = ""
    tokens: list[EventEntityLinguisticToken] = []
    for i, (text, pos, relation, parent) in enumerate(specs, 1):
        if inserted and parent >= 7:
            parent += 1
        if source:
            source += gap if text == "technical" else " "
        start = len(source)
        source += text
        tokens.append(
            EventEntityLinguisticToken(
                token_id=f"t{i}",
                sentence_id="s1",
                text=text,
                start=start,
                end=len(source),
                lemma="participate" if text == "participated" else text.casefold(),
                part_of_speech=pos,
                dependency_relation=relation,
                head_token_id=f"t{parent}" if parent else None,
            )
        )
    return source, tuple(tokens)


def _select(
    source: str, tokens: tuple[EventEntityLinguisticToken, ...], *, omit_activity: bool = False
):
    head = next(t for t in tokens if t.lemma == "participate")
    inventory = build_constituent_candidate_inventory(
        event_id=_EVENT,
        source_text=source,
        tokens=tokens,
        event_expression_start=head.start,
        event_expression_end=head.end,
    )
    if omit_activity:
        inventory = inventory.model_copy(
            update={
                "constituents": tuple(
                    c
                    for c in inventory.constituents
                    if c.constituent_range.start != source.index("in ")
                )
            }
        )
    selection = select_source_grounded_constituents(
        event_id=_EVENT,
        source_text=source,
        tokens=tokens,
        inventory=inventory,
        trigger_head_start=head.start,
        trigger_head_end=head.end,
    )
    return head, inventory, selection


def test_requires_two_exact_candidates_and_both_selected_roles() -> None:
    source, tokens = _sentence(gap="  ")
    head, inventory, selection = _select(source, tokens)
    assert selection.answer is not None
    assert [r.conjuncts[0].canonical_boundary.text for r in selection.realized_roles] == [
        "Mira Labs",
        "in a  technical assessment",
    ]
    partial = selection.answer.model_copy(
        update={"selected_label_indexes": selection.answer.selected_label_indexes[:1]}
    )
    result = build_decontextualized_proposition(
        event_id=_EVENT,
        source_text=source,
        source_text_sha256=inventory.source_text_sha256,
        tokens=tokens,
        inventory=inventory,
        answer=partial,
        entities=(),
        trigger_head_start=head.start,
        trigger_head_end=head.end,
    )
    assert result.hold_reason is DecontextualizationHoldReason.UNSUPPORTED_COORDINATION
    _, _, incomplete = _select(source, tokens, omit_activity=True)
    assert incomplete.boundary_gap is SourceGroundedBoundaryGap.NO_COVERING_CANDIDATE


@pytest.mark.parametrize(
    "sentence",
    [
        _sentence(join="or"),
        _sentence(auxiliary="might"),
        _sentence(determiner="no"),
        _sentence(activity="building"),
        _sentence(activity="year"),
        _sentence(gap=" missing "),
        _sentence(inserted=("never", "ADV", "advmod", 8)),
        _sentence(inserted=("also", "ADV", "advmod", 4)),
        _sentence(inserted=("elsewhere", "ADV", "obl", 8)),
    ],
)
def test_unsafe_coordination_cannot_borrow_a_subject(
    sentence: tuple[str, tuple[EventEntityLinguisticToken, ...]],
) -> None:
    _, _, selection = _select(*sentence)
    assert selection.status is SourceGroundedSelectionStatus.EMPTY
    assert selection.realized_roles == ()


def test_second_verb_keeps_its_own_explicit_subject() -> None:
    _, _, selection = _select(*_sentence(inserted=("Delta", "PROPN", "nsubj", 8)))
    assert selection.status is SourceGroundedSelectionStatus.SELECTED
    (subject,) = selection.realized_roles
    assert subject.conjuncts[0].canonical_boundary.text == "Delta"
