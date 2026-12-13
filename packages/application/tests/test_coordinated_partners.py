"""Bounded partnership cases use synthetic dependencies, independent of reviewed names."""

from __future__ import annotations

import pytest
from kotekomi_application.decontextualization_composition import (
    DecontextualizationRoleKind,
    DecontextualizedRole,
)
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_time_qualifier import (
    TriggerArguments,
    TriggerTimeUnsupported,
    derive_trigger_arguments,
)


def _arguments(
    *,
    join: str = "and",
    verb: str = "partner",
    second: str = "Delta",
    extra: tuple[tuple[str, str, str, int], ...] = (),
    gap: str = " ",
    month: str = "April",
    detached: bool = False,
) -> TriggerArguments:
    specs = (
        ("By", "ADP", "case", 2),
        (month, "PROPN", "obl", 4),
        ("Mira", "PROPN", "nsubj", 4),
        (verb, "VERB", "root", 0),
        ("with", "ADP", "case", 6),
        ("Atlas", "PROPN", "obl", 4),
        (join, "CCONJ", "cc", 8),
        (second, "PROPN", "conj", 3 if detached else 6),
        *extra,
    )
    source = ""
    tokens: list[EventEntityLinguisticToken] = []
    for i, (text, pos, relation, parent) in enumerate(specs, 1):
        if source:
            source += gap if i == 7 else " "
        start = len(source)
        source += text
        tokens.append(
            EventEntityLinguisticToken(
                token_id=f"t{i}",
                sentence_id="s1",
                text=text,
                start=start,
                end=len(source),
                part_of_speech=pos,
                lemma=text.casefold(),
                dependency_relation=relation,
                head_token_id=f"t{parent}" if parent else None,
            )
        )
    return derive_trigger_arguments(
        event_id="AHE-001",
        source_text=source,
        tokens=tuple(tokens),
        trigger_head_start=tokens[3].start,
        trigger_head_end=tokens[3].end,
    )


def test_pair_retains_two_names_and_exact_spacing_beside_the_deadline() -> None:
    result = _arguments(gap="  ")
    assert result.partners is not None
    assert result.partners.names == ("Atlas", "Delta")
    assert result.partners.phrase.text == "with Atlas  and Delta"
    assert result.time is not None and result.time.exact_range.text == "By April"


@pytest.mark.parametrize("join", ["or", "nor", "versus"])
def test_alternatives_do_not_become_two_partners(join: str) -> None:
    with pytest.raises(TriggerTimeUnsupported):
        _arguments(join=join)


@pytest.mark.parametrize(
    "extra",
    [
        (("and", "CCONJ", "cc", 10), ("Lumen", "PROPN", "conj", 6)),
        (("in", "ADP", "case", 10), ("Paris", "PROPN", "obl", 4)),
        (("with", "ADP", "case", 10), ("Lumen", "PROPN", "obl", 4)),
        ((",", "PUNCT", "punct", 10), ("companies", "NOUN", "conj", 6)),
        (("instead", "ADV", "advmod", 4),),
        (("not", "PART", "neg", 4),),
    ],
)
def test_unaccounted_content_keeps_the_hold(extra: tuple[tuple[str, str, str, int], ...]) -> None:
    with pytest.raises(TriggerTimeUnsupported):
        _arguments(extra=extra)


def test_unrelated_verbs_and_non_temporal_bounds_stay_held() -> None:
    with pytest.raises(TriggerTimeUnsupported):
        _arguments(verb="met")
    with pytest.raises(TriggerTimeUnsupported):
        _arguments(month="Paris")


def test_disconnected_or_repeated_names_stay_held() -> None:
    with pytest.raises(TriggerTimeUnsupported):
        _arguments(detached=True)
    with pytest.raises(TriggerTimeUnsupported):
        _arguments(gap=" secretly ")
    with pytest.raises(TriggerTimeUnsupported):
        _arguments(second="ATLAS")


def test_role_rejects_partner_names_that_disagree_with_the_source() -> None:
    text = "with Atlas and Delta"
    with pytest.raises(ValueError, match="Partner names"):
        DecontextualizedRole(
            role=DecontextualizationRoleKind.OBJECT,
            exact_fragment=SourceRange(start=0, end=len(text), text=text),
            object_value=text,
            partners=("Delta", "Atlas"),
        )
