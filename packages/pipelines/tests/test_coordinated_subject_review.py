"""Review a single or joint action while keeping the original pending Event."""

# pyright: reportPrivateUsage=false
import json
from collections.abc import Callable
from dataclasses import replace
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_adapters.composition_outcome_store import CompositionOutcomeStore
from kotekomi_application import (
    EventConstructionReviewError,
    LinguisticAnalysis,
    LinguisticAnalysisInput,
)
from kotekomi_application.candidate_wiki import build_candidate_knowledge_view, plan_candidate_wiki
from kotekomi_application.event_participants import matches_reviewed_event
from kotekomi_application.event_review_readiness import event_review_readiness
from kotekomi_application.ledger_retrieval import (
    build_ledger_exact_lexical_representation,
    build_ledger_retrieval_units,
)
from kotekomi_application.mention_proposer import (
    MentionProposalBatch,
    MentionProposalInput,
)
from kotekomi_application.proposed_change_review import (
    ReviewProposedChangeInput,
    approve_proposed_change,
)
from kotekomi_domain import Event, IdentityOccurrenceKind, ReviewStatus
from kotekomi_pipelines import cli, event_review_workflow
from kotekomi_pipelines.hybrid_document_ingestion import _FixtureMentionProposer

from packages.pipelines.tests import test_operator_journey as operator
from packages.pipelines.tests.support import operator_journey_fixtures as fixtures

_JOINT_CASES = {
    "led": ("led-the-way.pdf", ("Mrs. Reynolds", "Mr. Darcy"), "led the way"),
    "made": ("made-progress.pdf", ("Caleb", "Miriam"), "made progress"),
    "welcomed": (
        "coordinated-subjects.pdf",
        ("Mrs. Reynolds", "Mr. Darcy"),
        "welcomed the visitors",
    ),
}


def _analysis(self: object, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
    text = request.source_text
    if text.endswith("made progress."):
        rows = [
            ("Caleb", "PROPN", "nsubj", 4),
            ("and", "CCONJ", "cc", 3),
            ("Miriam", "PROPN", "conj", 1),
            ("made", "VERB", "root", 0),
            ("progress", "NOUN", "obj", 4),
            (".", "PUNCT", "punct", 4),
        ]
        return fixtures.dependency_analysis(text, rows, "make")
    if text.endswith("took charge."):
        rows = [
            ("Miss", "PROPN", "nsubj", 3),
            ("Pross", "PROPN", "flat", 1),
            ("took", "VERB", "root", 0),
            ("charge", "NOUN", "obj", 3),
            (".", "PUNCT", "punct", 3),
        ]
        return fixtures.dependency_analysis(text, rows, "take")
    verb, lemma, noun = (
        ("led", "lead", "way")
        if text.endswith("led the way.")
        else ("welcomed", "welcome", "visitors")
    )
    # The dependency tree captured at the previous blind review.
    rows = [
        ("Mrs.", "PROPN", "nmod:desc", 2),
        ("Reynolds", "PROPN", "nsubj", 6),
        ("and", "CCONJ", "cc", 5),
        ("Mr.", "PROPN", "nmod:desc", 5),
        ("Darcy", "PROPN", "conj", 2),
        (verb, "VERB", "root", 0),
        ("the", "DET", "det", 8),
        (noun, "NOUN", "obj", 6),
        (".", "PUNCT", "punct", 6),
    ]
    return fixtures.dependency_analysis(text, rows, lemma)


def _ingest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    verb: str,
    names: tuple[str, ...],
) -> operator.Journey:
    def mentions(self: object, proposal_input: MentionProposalInput) -> MentionProposalBatch:
        return fixtures.named_mentions(names, proposal_input)

    monkeypatch.setattr(fixtures.ChosenAnalyzer, "analyze", _analysis)
    monkeypatch.setattr(_FixtureMentionProposer, "propose", mentions)
    fixtures.install_ingestion_fixtures(monkeypatch, subjects=names, event_verb=verb)
    j = operator.Journey(tmp_path)
    j.prepare()
    result = j.ingest(source_file_path=Path(__file__).parent / "fixtures/source_files" / filename)
    assert result.ingestion_code == 0
    j.run_id = result.ingestion_run_id
    (record,) = result.composition_records
    j.event_id = record.event_id
    return j


def test_one_subject_recovers_action_from_selected_noun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    j = _ingest(tmp_path, monkeypatch, "took-charge.pdf", "took", ("Miss Pross",))
    packet = j.packet()
    assert packet.source_text[packet.trigger_start : packet.trigger_end] == "charge"
    assert packet.subject_text == "Miss Pross"
    assert packet.suggested_predicate == "took_charge"
    assert packet.existing_review_id is None
    with sqlite_ledger_transaction(j.ledger) as ledger:
        assert not ledger.list_event_construction_reviews()
        assert all(
            c.proposed_json["record_type"] != "Assertion" for c in ledger.list_proposed_changes()
        )
    j.decide(packet, predicate="took_charge", identity_kind=IdentityOccurrenceKind.ACTOR)
    # Reject a changed grammatical link before recomposition can use it.
    path = j.state / "token-artifacts" / f"{packet.paragraph_node_id}.json"
    saved = path.read_bytes()
    payload = json.loads(saved)
    noun = next(t for t in payload["tokens"] if t["text"] == "charge")
    noun["dependency_relation"] = "obl"
    path.write_text(json.dumps(payload))
    with pytest.raises(EventConstructionReviewError, match="Reviewed token analysis has changed"):
        j.recompose()
    path.write_bytes(saved)
    result = j.recompose()
    assert result.assertion and result.assertion.predicate == "took_charge"
    assert result.assertion.qualifiers["predicate_phrase"] == "took charge"
    assert result.supporting_object_span is None and result.assertion.object_value is None


@pytest.fixture(scope="module")
def joint_capture(
    tmp_path_factory: pytest.TempPathFactory,
) -> Callable[[str], operator.Journey]:
    """Capture each source once before any review edits its copy."""

    @cache
    def capture(verb: str) -> operator.Journey:
        filename, names, _ = _JOINT_CASES[verb]
        with pytest.MonkeyPatch.context() as monkeypatch:
            return _ingest(
                tmp_path_factory.mktemp(f"joint-{verb}"), monkeypatch, filename, verb, names
            )

    return capture


@pytest.mark.parametrize(
    ("verb", "predicate", "obj"),
    [
        ("welcomed", "welcomed", "the visitors"),
        ("led", "led_the_way", None),
        ("made", "made_progress", None),
        ("led", "led", "the way"),
    ],
)
def test_joint_review(
    verb: str,
    predicate: str,
    obj: str | None,
    tmp_path: Path,
    joint_capture: Callable[[str], operator.Journey],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, names, action = _JOINT_CASES[verb]
    subject = " and ".join(names)
    text = f"{subject} {action}."
    j = joint_capture(verb).copy_to(tmp_path)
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
    assert [m["text"] for m in packet["subject_members"]] == list(names)
    assert [
        (candidate["exact_text"], candidate["start"], candidate["end"])
        for candidate in packet["candidates"]
        if candidate["subject_role"]
    ] == [(name, text.index(name), text.index(name) + len(name)) for name in names]
    assert packet["statement"]["text"] == text[:-1]
    if verb == "welcomed":
        offered = j.packet()
        assert event_review_readiness(offered).status == "ready"
        candidates = tuple(item for item in offered.candidates if item.exact_text != names[1])
        assert event_review_readiness(replace(offered, candidates=candidates)).blocker == (
            "unresolved_subject_identity"
        )
    assert packet["trigger"]["text"] == ("progress" if verb == "made" else verb)
    if verb in ("led", "made"):
        assert packet["predicate_candidate"] == {
            "predicate": action.replace(" ", "_"),
            "text": action,
            "start": text.index(verb),
            "end": len(text) - 1,
            "object": None,
        }
    else:
        assert "predicate_candidate" not in packet

    def decide(
        first: str, second: str | None = None, identity: str | None = None, expected: int = 0
    ) -> dict[str, Any]:
        extra = (
            [
                "--also-subject",
                second,
                str(text.index(second)),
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
            str(text.index(first)),
            "--identity-kind",
            "actor",
            "--identity",
            "new:" + first,
            "--predicate",
            predicate,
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

    left, right = names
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
    if obj is None:
        reviewed_packet = command("event-packet")
        assert reviewed_packet["predicate_phrase"] == action
        assert reviewed_packet["object"] is None
    assert record.assertion.subject_value == subject
    assert record.assertion.predicate == predicate
    assert record.object_text == obj
    assert (record.supporting_object_span is None) == (obj is None)
    assert record.assertion.subject_entity_id is None and record.assertion.object_value == obj
    with sqlite_ledger_transaction(j.ledger) as ledger:
        (review,) = ledger.list_event_construction_reviews()
        assert len(ledger.list_identity_occurrences()) == 2
        assert not ledger.list_assertions() and not ledger.list_events()
        for ref, name in zip(review.subjects, names, strict=True):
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
        assert tuple(d.value for d in participants) == names
        assert {d.relative_path for d in participants} == {
            p.relative_path for p in wiki.pages if p.record_id in event.participant_actor_ids
        }
        if obj is None:
            assert output["predicate_phrase"] == review.predicate_phrase == action
            assert output["object"] is None
            assert record.assertion.qualifiers["predicate_review_id"] == review.id
            evidence = ledger.get_evidence_target(review.statement_evidence_target_id)
            assert evidence and evidence.exact_text == text[:-1]
            with pytest.raises(ValueError, match="complete action"):
                approve_proposed_change(
                    ReviewProposedChangeInput(
                        assertion.id, "test", operator.NOW, canonical_predicate=verb
                    ),
                    ledger,
                )
            approve_proposed_change(
                ReviewProposedChangeInput(
                    assertion.id, "test", operator.NOW, canonical_predicate=predicate
                ),
                ledger,
            )
            units, _ = build_ledger_retrieval_units(ledger)
            (unit,) = (u for u in units if u.source_record_id == record.assertion.id)
            assert unit.predicate == predicate
            projection = build_ledger_exact_lexical_representation(unit, ledger)
            assert subject in projection.lexical_text and action in projection.lexical_text
            assert "null" not in projection.lexical_text
        else:
            assert (
                review.predicate_phrase is None
                and "predicate_review_id" not in record.assertion.qualifiers
            )
