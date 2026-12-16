"""Offline release controls must preserve each mention without inventing links."""

import hashlib
from pathlib import Path

import pytest
from kotekomi_adapters.openai_budget import OpenAIExperimentBudget
from kotekomi_application.hybrid_entity_grounding import EntityLinkingInput, EntityLinkMention
from kotekomi_application.hybrid_mention_interpretation import (
    ContextualKind,
    DiscourseRole,
    Referentiality,
)

from scripts.evaluate_release import NoLinks, answer_instructions, main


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


def test_experiment_offers_only_parser_choices_and_the_current_support() -> None:
    for label in ("s1", "s12"):
        assert answer_instructions(label).decode().splitlines()[-5:] == [
            "candidate: c1",
            f"referentiality: [{'|'.join(Referentiality)}]",
            f"contextual_kind: [{'|'.join(ContextualKind)}]",
            f"discourse_role: [{'|'.join(DiscourseRole)}]",
            f"support: {label}",
        ]


def test_experiment_route_is_one_bounded_push_with_the_prior_cost_carried_forward() -> None:
    workflow = Path(".github/workflows/ledger-experiment.yml").read_text(encoding="utf-8")

    assert "branches: [feature/ledger-47-cross-sentence-quotation]" in workflow
    assert "paths: [.github/workflows/ledger-experiment.yml]" in workflow
    assert "github.event.before == '18324c495996da00145c2d8f3a43d9f3eef6c9f7'" in workflow
    assert "github.run_attempt == 1" in workflow
    assert 'PRIOR_COST_UNITS: "80857725"' in workflow
    assert "feature/ledger-47-quoted-reporting" not in workflow


def test_approved_one_shot_caps_the_remaining_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setenv("PRIOR_COST_UNITS", "80857725")
    monkeypatch.setenv("RELEASE_MODELS", ".")

    def check_budget(_root: Path, _models: Path, budget: OpenAIExperimentBudget) -> None:
        assert budget.limit == 19_000_000

    monkeypatch.setattr("scripts.evaluate_release.evaluate", check_budget)
    main()
