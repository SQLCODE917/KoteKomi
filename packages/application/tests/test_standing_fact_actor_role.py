"""Source-disjoint Actor role descriptions from pinned parser evidence."""

from dataclasses import asdict
from pathlib import Path

import pytest
from kotekomi_application import LinguisticAnalysis
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.standing_fact_actor_role import actor_role_title
from pydantic import BaseModel, TypeAdapter


class ActorRoleCase(BaseModel):
    case: str
    source: str
    analysis: LinguisticAnalysis
    expected: tuple[tuple[str, str | None, str | None], ...]


CASES = TypeAdapter(tuple[ActorRoleCase, ...]).validate_json(
    (Path(__file__).parent / "fixtures" / "actor-role-titles.json").read_bytes()
)


@pytest.mark.parametrize("case", CASES, ids=[case.case for case in CASES])
def test_exact_actor_role_descriptions(case: ActorRoleCase) -> None:
    source = case.source
    tokens = tuple(
        EventEntityLinguisticToken.model_validate(asdict(t)) for t in case.analysis.tokens
    )
    for name, expected, form in case.expected:
        start = source.index(name)
        result = actor_role_title(
            source, tokens, SourceRange(start=start, end=start + len(name), text=name)
        )
        if expected is None:
            assert result is None
        else:
            assert result is not None
            assert result.title.text == expected
            assert result.form == form
            assert source[result.title.start : result.title.end] == expected


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_apposition",
        "wrong_prefix",
        "possessive_suffix",
        "ambiguous_title",
        "reported",
        "modal",
        "unowned_quote",
    ],
)
def test_actor_role_title_refuses_unowned_name_or_attachment(fault: str) -> None:
    case = CASES[0]
    source = case.source
    tokens = tuple(
        EventEntityLinguisticToken.model_validate(asdict(t)) for t in case.analysis.tokens
    )
    name = "Morgan" if fault in {"wrong_apposition", "reported"} else "Avery Chen"
    if fault == "wrong_apposition":
        tokens = tuple(
            t.model_copy(update={"head_token_id": "t12"}) if t.token_id == "t5" else t
            for t in tokens
        )
    elif fault == "wrong_prefix":
        tokens = tuple(
            t.model_copy(update={"head_token_id": "t1"}) if t.token_id == "t11" else t
            for t in tokens
        )
    elif fault == "possessive_suffix":
        name += "'s"
    elif fault == "ambiguous_title":
        tokens = tuple(
            t.model_copy(update={"head_token_id": "t12", "dependency_relation": "nmod:desc"})
            if t.token_id == "t10"
            else t
            for t in tokens
        )
    elif fault == "modal":
        tokens = tuple(
            t.model_copy(update={"lemma": "would"}) if t.dependency_relation == "aux" else t
            for t in tokens
        )
    elif fault == "unowned_quote":
        source += '"'
    else:
        tokens = tuple(
            t.model_copy(update={"lemma": "report"}) if t.dependency_relation == "root" else t
            for t in tokens
        )
    start = source.index(name)
    assert (
        actor_role_title(source, tokens, SourceRange(start=start, end=start + len(name), text=name))
        is None
    )
