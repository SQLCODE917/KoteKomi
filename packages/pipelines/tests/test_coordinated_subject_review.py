"""One PDF, two reviewed identities, one pending Event and one pending Assertion."""

# pyright: reportPrivateUsage=false
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_adapters.composition_outcome_store import CompositionOutcomeStore
from kotekomi_application import (
    LinguisticAnalysis,
    LinguisticAnalysisInput,
    LinguisticToken,
    UniversalPartOfSpeech,
)
from kotekomi_application.candidate_wiki import build_candidate_knowledge_view, plan_candidate_wiki
from kotekomi_application.event_participants import matches_reviewed_event
from kotekomi_application.mention_proposer import (
    MentionProposal,
    MentionProposalBatch,
    MentionProposalInput,
)
from kotekomi_domain import Event, ReviewStatus
from kotekomi_pipelines import cli, event_review_workflow
from kotekomi_pipelines.hybrid_document_ingestion import _FixtureMentionProposer

from packages.pipelines.tests import test_operator_journey as operator
from packages.pipelines.tests.support import operator_journey_fixtures as fixtures

NAMES = ("Mrs. Reynolds", "Mr. Darcy")
TEXT = "Mrs. Reynolds and Mr. Darcy welcomed the visitors."


def _analysis(self: object, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
    assert request.source_text == TEXT
    # The dependency tree captured at the previous blind review.
    rows = [
        ("Mrs.", "PROPN", "nmod:desc", 2),
        ("Reynolds", "PROPN", "nsubj", 6),
        ("and", "CCONJ", "cc", 5),
        ("Mr.", "PROPN", "nmod:desc", 5),
        ("Darcy", "PROPN", "conj", 2),
        ("welcomed", "VERB", "root", 0),
        ("the", "DET", "det", 8),
        ("visitors", "NOUN", "obj", 6),
        (".", "PUNCT", "punct", 6),
    ]
    tokens: list[LinguisticToken] = []
    end = 0
    for i, (word, pos, dep, parent) in enumerate(rows, 1):
        start = TEXT.index(word, end)
        end = start + len(word)
        tokens.append(
            LinguisticToken(
                token_id=f"t{i}",
                sentence_id="s1",
                text=word,
                start=start,
                end=end,
                lemma="welcome" if i == 6 else word,
                part_of_speech=UniversalPartOfSpeech(pos),
                dependency_relation=dep,
                head_token_id=f"t{parent}" if parent else None,
            )
        )
    return LinguisticAnalysis(
        hashlib.sha256(TEXT.encode()).hexdigest(),
        "fixture",
        "fixture",
        "1",
        "f" * 64,
        tuple(tokens),
    )


def _mentions(self: object, proposal_input: MentionProposalInput) -> MentionProposalBatch:
    return MentionProposalBatch(
        "fixture:1",
        "names",
        "1",
        (),
        0,
        0,
        tuple(
            MentionProposal(
                proposal_input.source_segments[0].label,
                n,
                TEXT.index(n),
                TEXT.index(n) + len(n),
                ("organization",),
                0.98,
            )
            for n in NAMES
        ),
    )


def test_joint_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        operator,
        "PDF_FIXTURE",
        Path(__file__).parent / "fixtures/source_files/coordinated-subjects.pdf",
    )
    monkeypatch.setattr(fixtures, "VERB", "welcomed")
    monkeypatch.setattr(fixtures.ChosenAnalyzer, "analyze", _analysis)
    monkeypatch.setattr(_FixtureMentionProposer, "propose", _mentions)
    fixtures.install_ingestion_fixtures(monkeypatch, subjects=NAMES)
    j = operator.Journey(tmp_path)
    j.prepare()
    result = j.ingest()
    assert result.ingestion_code == 0
    j.run_id = result.ingestion_run_id
    j.event_id = result.composition_records[0].event_id
    capsys.readouterr()

    def command(action: str, *args: str, expected: int = 0) -> dict[str, Any]:
        status = cli.main(
            [
                "--config",
                str(j.config),
                "review",
                action,
                "--run",
                j.run_id,
                "--event",
                j.event_id,
                *args,
            ]
        )
        captured = capsys.readouterr()
        assert status == expected, captured.err
        return json.loads(captured.out) if not status else {}

    packet = command("event-packet")
    assert [m["text"] for m in packet["subject_members"]] == list(NAMES)
    assert packet["statement"]["text"] == TEXT[:-1]

    def decide(
        first: str, second: str | None = None, identity: str | None = None, expected: int = 0
    ) -> dict[str, Any]:
        extra = (
            [
                "--also-subject",
                second,
                str(TEXT.index(second)),
                "actor",
                identity or "new:" + second,
            ]
            if second
            else []
        )
        return command(
            "decide",
            "--candidate-text",
            first,
            "--candidate-start",
            str(TEXT.index(first)),
            "--identity-kind",
            "actor",
            "--identity",
            "new:" + first,
            "--predicate",
            "welcomed",
            "--assertion-type",
            "reported_observation",
            "--source-authority",
            "secondary",
            "--attribution-basis",
            "direct_document",
            "--reviewer",
            "operator",
            *extra,
            expected=expected,
        )

    left, right = NAMES
    decide(left, expected=2)
    decide(left, left, expected=2)
    decide(left, right, "existing:act_missing", expected=2)
    decide(left, right, "new:" + left, expected=2)
    with sqlite_ledger_transaction(j.ledger) as ledger:
        assert (
            not ledger.list_identity_occurrences() and not ledger.list_event_construction_reviews()
        )
        (before,) = (
            p for p in ledger.list_proposed_changes() if p.proposed_json["record_type"] == "Event"
        )
    receipt = decide(left, right)
    assert decide(right, left) == receipt
    decide(left, right, "new:Someone else", expected=2)

    def fail(*args: object) -> None:
        raise RuntimeError("Simulated Assertion write failure")

    with monkeypatch.context() as failure:
        failure.setattr(event_review_workflow, "_upsert_assertion_proposal", fail)
        with pytest.raises(RuntimeError, match="Simulated"):
            j.recompose()
    with sqlite_ledger_transaction(j.ledger) as ledger:
        assert ledger.get_proposed_change(before.id) == before

    output = command("recompose")
    assert command("recompose") == output
    record = CompositionOutcomeStore(j.state / "composition-outcomes").load(j.event_id)
    assert record and record.assertion
    assert record.assertion.subject_value == "Mrs. Reynolds and Mr. Darcy"
    assert (
        record.assertion.subject_entity_id is None
        and record.assertion.object_value == "the visitors"
    )
    with sqlite_ledger_transaction(j.ledger) as ledger:
        (review,) = ledger.list_event_construction_reviews()
        assert len(ledger.list_identity_occurrences()) == 2
        assert not ledger.list_assertions() and not ledger.list_events()
        for ref, name in zip(review.subjects, NAMES, strict=True):
            target = ledger.get_evidence_target(ref.evidence_target_id)
            assert target and target.exact_text == name
        changes = ledger.list_proposed_changes()
        (proposal,) = (p for p in changes if p.proposed_json["record_type"] == "Event")
        (assertion,) = (p for p in changes if p.proposed_json["record_type"] == "Assertion")
        assert proposal.id == before.id and matches_reviewed_event(
            proposal, before.proposed_json, ledger
        )
        assert proposal.review_status == assertion.review_status == ReviewStatus.PENDING
        event = Event.model_validate_json(json.dumps(proposal.proposed_json["record"]))
        assert len(event.mentions) == 1
        assert (
            list(event.participant_actor_ids)
            == [x.identity_id for x in review.subjects]
            == output["subject_ids"]
        )
        assert output["event_record_id"] == event.id == record.assertion.qualifiers["event_id"]
        assert record.assertion.evidence_target_ids == (review.statement_evidence_target_id,)
        run = ledger.get_ingestion_run(j.run_id)
        assert run is not None
        wiki = plan_candidate_wiki(build_candidate_knowledge_view(run, ledger))
        (page,) = (p for p in wiki.pages if p.page_kind == "event")
        assert page.record_id == event.id
        participants = [d for d in page.details if d.label == "Participant"]
        assert tuple(d.value for d in participants) == NAMES
        assert {d.relative_path for d in participants} == {
            p.relative_path for p in wiki.pages if p.record_id in event.participant_actor_ids
        }
