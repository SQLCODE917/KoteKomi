"""Offline release controls must preserve each mention without inventing links."""

import hashlib
import re
from pathlib import Path

import pytest
from kotekomi_adapters.openai_budget import OpenAIExperimentBudget
from kotekomi_application.hybrid_entity_grounding import EntityLinkingInput, EntityLinkMention
from kotekomi_application.hybrid_mention_interpretation import (
    ContextualKind,
    DiscourseRole,
    Referentiality,
)

from scripts.check_release_push import BASE, BRANCH, WORKFLOW, permitted
from scripts.evaluate_release import DIGEST, OPENAI_MODEL, PDF, NoLinks, answer_instructions, main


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

    assert f"branches: [{BRANCH}]" in workflow
    assert f"paths: [{WORKFLOW}]" in workflow
    assert f"github.ref == 'refs/heads/{BRANCH}'" in workflow
    assert "github.repository == 'SQLCODE917/KoteKomi'" in workflow
    assert "github.run_attempt == 1 && !github.event.forced" in workflow
    if "OPENAI_API_KEY" in workflow:
        parent = re.search(r'EXPECTED_PARENT: "([0-9a-f]{40})"', workflow)
        assert parent is not None
        assert f"github.event.before == '{parent[1]}'" in workflow
        assert workflow.count("secrets.") == 1
        assert workflow.count("OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}") == 1
        preflight = workflow.index("test_release_experiment.py")
        guard = workflow.index("python -I scripts/check_release_push.py")
        key = workflow.index("OPENAI_API_KEY")
        assert preflight < guard < key < workflow.index("python -I scripts/evaluate_release.py")
        assert "continue-on-error" not in workflow
        assert 'PRIOR_COST_UNITS: "92842500"' in workflow
    else:
        assert "evaluate_release.py" not in workflow
        assert "secrets." not in workflow
    assert hashlib.sha256(PDF.read_bytes()).hexdigest() == DIGEST
    assert DIGEST == "510e8700c0afde7206599f9d0ebd8374b1034204f02e36066aec57d8054b43b7"
    assert OPENAI_MODEL == "gpt-5.4-mini-2026-03-17"


def test_transition_requires_exact_parent_and_single_workflow_change() -> None:
    parent = "a" * 40

    def allowed(
        repository: str = "SQLCODE917/KoteKomi",
        ref: str = f"refs/heads/{BRANCH}",
        event: str = "push",
        attempt: str = "1",
        forced: bool = False,
        before: str = parent,
        expected: str = parent,
        parents: tuple[str, ...] = (parent,),
        checkpoint: str = BASE,
        paths: tuple[str, ...] = (WORKFLOW,),
    ) -> bool:
        return permitted(
            repository=repository,
            ref=ref,
            event=event,
            attempt=attempt,
            forced=forced,
            before=before,
            expected=expected,
            parents=list(parents),
            checkpoint_parents=[checkpoint],
            paths=list(paths),
        )

    assert allowed()
    assert not allowed(repository="fork/KoteKomi")
    assert not allowed(ref="refs/heads/main")
    assert not allowed(event="pull_request")
    assert not allowed(attempt="2")
    assert not allowed(forced=True)
    assert not allowed(before="0" * 40)
    assert not allowed(expected="disabled")
    assert not allowed(parents=(parent, BASE))
    assert not allowed(checkpoint=parent)
    assert not allowed(paths=(WORKFLOW, "scripts/evaluate_release.py"))
    assert not allowed(paths=())


@pytest.mark.parametrize(("prior", "limit"), [("92842500", 7_157_500), ("0", 19_000_000)])
def test_approved_one_shot_caps_the_remaining_budget(
    monkeypatch: pytest.MonkeyPatch, prior: str, limit: int
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setenv("PRIOR_COST_UNITS", prior)
    monkeypatch.setenv("RELEASE_MODELS", ".")

    def check_budget(_root: Path, _models: Path, budget: OpenAIExperimentBudget) -> None:
        assert budget.limit == limit

    monkeypatch.setattr("scripts.evaluate_release.evaluate", check_budget)
    main()
