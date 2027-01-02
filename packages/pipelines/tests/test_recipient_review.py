"""Review both participants and a separate object on one pending Event."""

# pyright: reportPrivateUsage=false
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_adapters.composition_outcome_store import CompositionOutcomeStore
from kotekomi_application import LinguisticAnalysis, LinguisticAnalysisInput
from kotekomi_application.event_participants import matches_reviewed_event
from kotekomi_application.event_review_readiness import event_review_readiness
from kotekomi_application.mention_proposer import MentionProposalBatch, MentionProposalInput
from kotekomi_application.proposed_change_review import (
    ReviewProposedChangeInput,
    approve_proposed_change,
    edit_proposed_change,
)
from kotekomi_application.source_grounded_reference_composition import EventCompositionRecord
from kotekomi_domain import Event, ReviewStatus
from kotekomi_pipelines import cli, event_review_workflow
from kotekomi_pipelines.hybrid_document_ingestion import _FixtureMentionProposer
from kotekomi_pipelines.replay_reader.live import main as replay_main

from packages.adapters.tests.fixtures.pdf.generate_project_fixtures import _serialize_pdf, _stream
from packages.pipelines.tests import test_operator_journey as operator
from packages.pipelines.tests.support import operator_journey_fixtures as fixtures


def test_review_recipient(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pdf = tmp_path / "letter.pdf"
    pdf.write_bytes(
        _serialize_pdf(
            (
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
                b"/Encoding /WinAnsiEncoding >>",
                _stream(b"BT /F1 14 Tf 72 720 Td (Maya gave Atlas a letter.) Tj ET\n"),
            )
        )
    )

    def analyze(self: object, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        return fixtures.dependency_analysis(
            request.source_text,
            [
                ("Maya", "PROPN", "nsubj", 2),
                ("gave", "VERB", "root", 0),
                ("Atlas", "PROPN", "iobj", 2),
                ("a", "DET", "det", 5),
                ("letter", "NOUN", "obj", 2),
                (".", "PUNCT", "punct", 2),
            ],
            "give",
        )

    names = ("Maya", "Atlas")

    def mentions(self: object, proposal_input: MentionProposalInput) -> MentionProposalBatch:
        return fixtures.named_mentions(names, proposal_input)

    monkeypatch.setattr(fixtures.ChosenAnalyzer, "analyze", analyze)
    monkeypatch.setattr(_FixtureMentionProposer, "propose", mentions)
    fixtures.install_ingestion_fixtures(monkeypatch, subjects=names, event_verb="gave")
    j = operator.Journey(tmp_path)
    j.prepare()
    result = j.ingest(source_file_path=pdf)
    assert result.ingestion_code == 0
    j.run_id = result.ingestion_run_id
    (record,) = result.composition_records
    j.event_id = record.event_id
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
    assert packet["recipient_candidate"] == {
        "predicate": "gave",
        "name": {"start": 10, "end": 15, "text": "Atlas"},
    }
    assert packet["object"]["text"] == "a letter"
    assert packet["statement"]["text"] == "Maya gave Atlas a letter"
    offered = j.packet()
    assert event_review_readiness(offered).status == "ready"
    subject_only = tuple(candidate for candidate in offered.candidates if candidate.subject_role)
    assert event_review_readiness(replace(offered, candidates=subject_only)).blocker == (
        "recipient_identity_unavailable"
    )
    (recipient_option,) = (
        candidate for candidate in offered.candidates if not candidate.subject_role
    )
    ambiguous = replace(offered, candidates=(*offered.candidates, recipient_option))
    assert event_review_readiness(ambiguous).blocker == "recipient_identity_unavailable"
    assert event_review_readiness(replace(offered, required_decisions=())).blocker == (
        "review_decisions_unavailable"
    )
    args = [
        "--candidate-text",
        "Maya",
        "--candidate-start",
        "0",
        "--identity-kind",
        "actor",
        "--identity",
        "new:Maya",
        "--assertion-type",
        "reported_observation",
        "--source-authority",
        "secondary",
        "--attribution-basis",
        "direct_document",
        "--reviewer",
        "operator",
        "--predicate",
        "gave",
    ]
    other = ["--recipient", "Atlas", "10", "organization", "new:Atlas"]
    command("decide", *args, expected=2)
    command("decide", *args, "--recipient", "Maya", "0", "actor", "new:Maya", expected=2)
    command("decide", *args, *other[:-1], "existing:org_missing", expected=2)
    command("decide", *args[:-1], "received", *other, expected=2)
    with sqlite_ledger_transaction(j.ledger) as ledger:
        assert (
            not ledger.list_identity_occurrences() and not ledger.list_event_construction_reviews()
        )
        (before,) = (
            x for x in ledger.list_proposed_changes() if x.proposed_json["record_type"] == "Event"
        )
    from kotekomi_application.graph_patch_review import ReviewPatchBoard

    def read_board() -> ReviewPatchBoard:
        assert (
            cli.main(
                [
                    "--config",
                    str(j.config),
                    "review",
                    "board",
                    "--run",
                    j.run_id,
                ]
            )
            == 0
        )
        return ReviewPatchBoard.model_validate_json(capsys.readouterr().out)

    original_board = read_board()
    receipt = command("decide", *args, *other)
    assert event_review_readiness(j.packet()).status == "reviewed"
    assert command("decide", *args, *other) == receipt
    command("decide", *args, *other[:-1], "new:Other", expected=2)

    def fail(*args: object) -> None:
        raise RuntimeError("simulated proposal write failure")

    with monkeypatch.context() as failure:
        failure.setattr(event_review_workflow, "_upsert_assertion_proposal", fail)
        with pytest.raises(RuntimeError, match="simulated"):
            j.recompose()
    with sqlite_ledger_transaction(j.ledger) as ledger:
        assert ledger.get_proposed_change(before.id) == before
    output = command("recompose")
    assert command("recompose") == output
    assert output["object"] == "a letter" and output["recipient_text"] == "Atlas"
    changed_board = read_board()
    original_member = next(m for m in original_board.members if m.proposal_id == before.id)
    changed_member = next(m for m in changed_board.members if m.proposal_id == before.id)
    assert changed_board != original_board
    assert original_member.proposed_body == changed_member.proposed_body == before.proposed_json
    assert changed_member.current_body_sha256 != original_member.current_body_sha256
    assert changed_member.current_body != changed_member.proposed_body
    assert changed_member.current_updated_at != original_member.current_updated_at
    assert changed_member.held_reason == "current_proposal_body_changed"
    replay_args = ["--state-root", str(j.state), "--ingestion-run", j.run_id, "--plain"]
    assert replay_main(replay_args) == 0
    replay = capsys.readouterr()
    assert replay.err == ""
    assert f"Assertion: {output['assertion_id']}\n" in replay.out
    assert "Assertion state: proposed\nReview: pending\n" in replay.out
    assert (
        'Linked source spans:\n0:4 "Maya"\n5:9 "gave"\n10:15 "Atlas"\n16:24 "a letter"'
        in replay.out
    )
    store = CompositionOutcomeStore(j.state / "composition-outcomes")
    outcome = store.load(j.event_id)
    with sqlite_ledger_transaction(j.ledger) as ledger:
        (review,) = ledger.list_event_construction_reviews()
        assert len(review.subjects) == 1 and review.recipient
        assert len(ledger.list_identity_occurrences()) == 2
        assert not ledger.list_events() and not ledger.list_assertions()
        for ref, name in zip(review.participants, names, strict=True):
            evidence = ledger.get_evidence_target(ref.evidence_target_id)
            assert evidence and evidence.exact_text == name
        changes = ledger.list_proposed_changes()
        (proposal,) = (x for x in changes if x.proposed_json["record_type"] == "Event")
        (assertion,) = (x for x in changes if x.proposed_json["record_type"] == "Assertion")
        assert proposal.review_status == assertion.review_status == ReviewStatus.PENDING
        assert proposal.id == before.id and matches_reviewed_event(
            proposal, before.proposed_json, ledger
        )
        # The graph read boundary admits only this authenticated reviewer delta,
        # not a new machine-qualified participant claim or arbitrary row change.
        from kotekomi_application.document_entity_reconciliation import _committed_change
        from kotekomi_application.hybrid_proposed_changes import PlannedProposedChange
        from kotekomi_domain import ProposedChange

        assert before.source_id and before.document_id and before.provenance_activity_id
        planned = PlannedProposedChange(
            id=before.id,
            source_id=before.source_id,
            document_id=before.document_id,
            provenance_activity_id=before.provenance_activity_id,
            proposed_json=before.proposed_json,
        )
        assert _committed_change(planned, ledger) == proposal
        forged_body = dict(proposal.proposed_json)
        forged_body["stable_label"] = "evt_" + "f" * 24
        forged = proposal.model_copy(update={"proposed_json": forged_body})
        lookup = ledger.get_proposed_change

        def forged_lookup(record_id: str) -> ProposedChange | None:
            return forged if record_id == forged.id else lookup(record_id)

        with monkeypatch.context() as tamper:
            tamper.setattr(ledger, "get_proposed_change", forged_lookup)
            with pytest.raises(ValueError, match="committed Plan proposal"):
                _committed_change(planned, ledger)
        event = Event.model_validate_json(json.dumps(proposal.proposed_json["record"]))
        assert event.participant_actor_ids == (review.subject_identity_id,)
        assert event.participant_organization_ids == (review.recipient.identity_id,)
        assert output["event_record_id"] == event.id
        accept = ReviewProposedChangeInput(
            assertion.id, "operator", operator.NOW, canonical_predicate="gave"
        )
        with pytest.raises(ValueError, match="matching Event"):
            approve_proposed_change(accept, ledger)
        source = outcome.assertion
        assert source
        edited = source.model_dump(mode="json")
        edited["qualifiers"] = {"polarity": "affirmed", "modality": "actual"}
        with pytest.raises(ValueError, match="remove the recipient review"):
            edit_proposed_change(replace(accept, accepted_record_json=edited), ledger)
        edited["qualifiers"] = {**source.qualifiers, "recipient_id": "act_other"}
        with pytest.raises(ValueError, match="differs from its review"):
            edit_proposed_change(replace(accept, accepted_record_json=edited), ledger)
        approve_proposed_change(
            ReviewProposedChangeInput(proposal.id, "operator", operator.NOW), ledger
        )
        with pytest.raises(ValueError, match="differs from its review"):
            approve_proposed_change(replace(accept, canonical_predicate="received"), ledger)
        approve_proposed_change(accept, ledger)
    with sqlite_ledger_transaction(j.ledger) as ledger:
        (saved,) = ledger.list_assertions()
        assert (
            saved.qualifiers["recipient_id"]
            == receipt["recipient"]["identity_id"]
            == output["recipient_id"]
        )
        assert saved.subject_entity_id == receipt["subject_identity_id"]
        assert saved.object_value == "a letter" and saved.predicate == "gave"
        assert saved.object_entity_id is None
        assert not ledger.list_relationships()
        evidence = tuple(ledger.get_evidence_target(item) for item in saved.evidence_target_ids)
        assert any(
            target is not None and target.exact_text == "Maya gave Atlas a letter"
            for target in evidence
        )

    # Outcome baseline: both independently reviewed roles reach the SAME
    # accepted statement and source, not reciprocal or duplicated relations.
    # The unidentifiable literal remains readable but has no object-side node.
    graph_args = ["--ledger-path", str(j.ledger), "--format", "json"]
    assert cli.main(["retrieval", "build-graph", *graph_args]) == 0
    capsys.readouterr()
    for seed, entity_id in (
        ("Maya", saved.subject_entity_id),
        ("Atlas", saved.qualifiers["recipient_id"]),
    ):
        assert (
            cli.main(
                [
                    "retrieval",
                    "query-graph",
                    *graph_args,
                    "--seed",
                    seed,
                    "--maximum-hops",
                    "1",
                    "--maximum-hits",
                    "5",
                    "--context-profile",
                    "retrieval-validation-v1",
                ]
            )
            == 0
        )
        result = json.loads(capsys.readouterr().out)
        assert result["selected_record_ids"] == [saved.id]
        (hit,) = result["hits"]
        assert hit["source_record_id"] == saved.id
        assert not saved.source_locators
        assert "source_evidence" not in hit
        assert set(hit["terminal_evidence_target_ids"]) == set(saved.evidence_target_ids)
        assert hit["traversal_path"]["node_ids"] == [entity_id, saved.id]
    assert (
        cli.main(
            [
                "retrieval",
                "query-graph",
                *graph_args,
                "--seed",
                "a letter",
                "--maximum-hops",
                "1",
                "--maximum-hits",
                "5",
                "--context-profile",
                "retrieval-validation-v1",
            ]
        )
        == 0
    )
    unresolved = json.loads(capsys.readouterr().out)
    # A lexical match to the existing Event label is not object-side
    # identity or a claim hit.
    assert [candidate["node_type"] for candidate in unresolved["seed_candidates"]] == ["Event"]
    assert not unresolved["hits"] and not unresolved["selected_record_ids"]
    with sqlite_ledger_transaction(j.ledger) as ledger:
        assert ledger.list_assertions() == (saved,)
        assert not ledger.list_relationships()

    altered = outcome.model_dump()
    altered["assertion"]["qualifiers"]["recipient_start"] += 1
    store.save(EventCompositionRecord.model_validate(altered))
    before_replay = {path: path.read_bytes() for path in j.state.rglob("*") if path.is_file()}

    assert replay_main([*replay_args, "--delay", "0.001"]) == 1
    refused = capsys.readouterr()
    assert refused.out == ""
    assert (
        refused.err
        == "Presentation error: Composition recipient span does not match the source action.\n"
    )
    assert {
        path: path.read_bytes() for path in j.state.rglob("*") if path.is_file()
    } == before_replay
