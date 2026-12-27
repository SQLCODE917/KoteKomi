"""Real pinned-parser source-disjoint coordinate clause controls."""

from dataclasses import asdict
from pathlib import Path

import pytest
from kotekomi_application import LinguisticAnalysis
from kotekomi_application.direct_source_event import derive_direct_source_event
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.semantic_proposition import render_bound_event_proposition
from pydantic import BaseModel, TypeAdapter


class CoordinateCase(BaseModel):
    case: str
    source: str
    trigger: str
    expected: tuple[str, str, str, str] | None
    analysis: LinguisticAnalysis


CASES = TypeAdapter(tuple[CoordinateCase, ...]).validate_json(
    (Path(__file__).parent / "fixtures" / "coordinated-event-clauses.json").read_bytes()
)


@pytest.mark.parametrize("case", CASES, ids=[c.case for c in CASES])
def test_coordinated_source_scope_carries_only_owned_shared_context(case: CoordinateCase) -> None:
    tokens = tuple(
        EventEntityLinguisticToken.model_validate(asdict(t)) for t in case.analysis.tokens
    )
    head = next(t for t in tokens if t.text == case.trigger)
    bound = derive_direct_source_event(
        event_id="sge_coord_fixture",
        source_text=case.source,
        tokens=tokens,
        trigger_span=(head.start, head.end),
    )
    if case.expected is None:
        assert bound is None
        return
    assert bound is not None and bound.coordinated_clause is not None and bound.time is not None
    subject, _, object_, time = case.expected
    assert (
        bound.subject.text,
        bound.subject_name.text,
        bound.object.text,
        bound.time.text,
    ) == case.expected
    assert bound.coordinated_clause.clause.text == f"{case.trigger} {object_}"
    assert (
        case.source[bound.coordinated_clause.clause.start : bound.coordinated_clause.clause.end]
        == bound.coordinated_clause.clause.text
    )
    assert render_bound_event_proposition(bound) == f"{time}, {subject} {case.trigger} {object_}"
    # Evidence remains exact contiguous envelope, while the independent proposition
    # carries only the selected shared roles and its own clause, no previous action.
    assert bound.statement.text == case.source[bound.statement.start : bound.statement.end]
    assert bound.coordinated_clause.governor.text in bound.statement.text
    assert bound.coordinated_clause.governor.text not in render_bound_event_proposition(bound)
    assert bound.coordinated_clause.coordinator.text in {"and", "but"}


def test_root_characterization_preserves_object_and_quote_but_not_later_actions() -> None:
    case = next(c for c in CASES if c.case == "root_characterization")
    tokens = tuple(
        EventEntityLinguisticToken.model_validate(asdict(t)) for t in case.analysis.tokens
    )
    head = next(t for t in tokens if t.text == "dismissed")
    bound = derive_direct_source_event(
        event_id="sge_root_characterization_fixture",
        source_text=case.source,
        tokens=tokens,
        trigger_span=(head.start, head.end),
    )
    assert bound is not None and bound.coordinated_clause is None
    assert bound.object.text == 'the proposal as "risky"'
    assert bound.subject_name.text == "Mira Chen"
    assert bound.time is not None and bound.time.text == "In May 2024"
    assert render_bound_event_proposition(bound) == (
        'In May 2024, Riverside Council chair Mira Chen dismissed the proposal as "risky"'
    )
    assert "opposed" not in bound.statement.text
