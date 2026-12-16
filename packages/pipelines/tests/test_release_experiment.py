"""Offline release controls must preserve each mention without inventing links."""

import hashlib

import pytest
from kotekomi_application.hybrid_entity_grounding import EntityLinkingInput, EntityLinkMention

from scripts.evaluate_release import NoLinks, main


def test_no_match_preserves_both_occurrences() -> None:
    text = "NIST worked with NIST."
    request = EntityLinkingInput(
        source_segment_id="src_fixture",
        source_text_sha256=hashlib.sha256(text.encode()).hexdigest(),
        source_text=text,
        mentions=tuple(
            EntityLinkMention(
                candidate_id="mnc_" + digit * 24, text="NIST", start=start, end=start + 4
            )
            for digit, start in (("1", 0), ("2", 17))
        ),
    )
    execution = NoLinks().link(request)
    evidence = execution.batch.evidences
    assert [item.candidate_id for item in evidence] == [m.candidate_id for m in request.mentions]
    assert [(item.start, item.end) for item in evidence] == [(0, 4), (17, 21)]
    assert all(item.returned_text == "NIST" and not item.candidates for item in evidence)


def test_exhausted_or_negative_prior_cost_stops_before_extraction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    for value in ("100000000", "-1"):
        monkeypatch.setenv("PRIOR_COST_UNITS", value)
        with pytest.raises(ValueError, match="positive budget"):
            main()
