"""A bounded source-only status construction uses the actual pinned parser geometry."""

from dataclasses import asdict
from pathlib import Path

import pytest
from kotekomi_application import LinguisticAnalysis
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.standing_fact_literal_status import bind_negated_literal_status
from pydantic import BaseModel, TypeAdapter


class StatusCase(BaseModel):
    source: str
    analysis: LinguisticAnalysis


CASES = TypeAdapter(tuple[StatusCase, ...]).validate_json(
    (Path(__file__).parent / "fixtures/negated-literal-status.json").read_bytes()
)


@pytest.mark.parametrize("case", CASES[:8], ids=[row.source.strip() for row in CASES[:8]])
def test_exact_negated_status(case: StatusCase) -> None:
    # Parser output is the external Port fixture, not handwritten dependency data.
    source = case.source
    tokens = tuple(
        EventEntityLinguisticToken.model_validate(asdict(t)) for t in case.analysis.tokens
    )
    name = "June permit" if "June permit" in source else "March timetable"
    start = source.index(name)
    result = bind_negated_literal_status(
        source, tokens, SourceRange(start=start, end=start + len(name), text=name)
    )
    positive = source in {
        "The March timetable is not final. ",
        "[12] The March timetable is not final. ",
        "The June permit is not valid.",
    }
    if not positive:
        assert result is None
    else:
        assert result is not None
        assert (result.subject.text, result.relation.text, result.status.text) == (
            "The " + name,
            "is not",
            "valid" if "June permit" in source else "final",
        )
        assert (
            source[result.subject.start : result.status.end]
            == f"The {name} is not {result.status.text}"
        )
        assert (
            bind_negated_literal_status(
                source,
                tokens,
                SourceRange(
                    start=start + name.index(" ") + 1, end=start + len(name), text=name.split()[1]
                ),
            )
            is None
        )
