"""One source-bound quoted title through the offline, persisted review workflow."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_application import (
    EventConstructionReviewError,
    LinguisticAnalysis,
    LinguisticAnalysisInput,
)
from kotekomi_application.mention_proposer import MentionProposalBatch, MentionProposalInput
from kotekomi_domain import ReviewStatus
from kotekomi_pipelines.event_review_workflow import validate_event_proposal_acceptance
from kotekomi_pipelines.hybrid_document_ingestion import _FixtureMentionProposer

from packages.adapters.tests.fixtures.pdf.generate_project_fixtures import _serialize_pdf, _stream
from packages.pipelines.tests.support.operator_journey_fixtures import (
    ChosenAnalyzer,
    dependency_analysis,
    install_ingestion_fixtures,
    named_mentions,
)
from packages.pipelines.tests.test_operator_journey import Journey
from packages.pipelines.tests.test_quoted_subject_review import _fresh_review_cli


class _SigningAnalyzer(ChosenAnalyzer):
    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        if 'Mira signed a resolution "Improving Bus Access".' not in request.source_text:
            return super().analyze(request)
        return dependency_analysis(
            request.source_text,
            [
                ("Mira", "PROPN", "nsubj", 2),
                ("signed", "VERB", "root", 0),
                ("a", "DET", "det", 4),
                ("resolution", "NOUN", "obj", 2),
                ('"', "PUNCT", "punct", 6),
                ("Improving", "VERB", "advcl", 2),
                ("Bus", "NOUN", "compound", 8),
                ("Access", "NOUN", "obj", 6),
                ('"', "PUNCT", "punct", 6),
                (".", "PUNCT", "punct", 2),
            ],
            "sign",
        )


@dataclass(frozen=True)
class _SigningReview:
    journey: Journey
    decision: tuple[str, ...]
    title_choice: str
    complete_object: str
    initial_review_id: str
    narrow_stdout: str


@pytest.fixture(scope="module")
def reviewed_signing(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_SigningReview]:
    """Capture and review once, then give each renewal scenario its own persisted copy."""
    root = tmp_path_factory.mktemp("reviewed-signing")
    source = root / "signing.pdf"
    source.write_bytes(
        _serialize_pdf(
            (
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792 "
                b"] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                _stream(
                    b"BT /F1 14 Tf 55 720 Td "
                    b'(Mira signed a resolution "Improving Bus Access".) Tj ET'
                ),
            )
        )
    )
    with pytest.MonkeyPatch.context() as monkeypatch:
        install_ingestion_fixtures(
            monkeypatch, analyzer=_SigningAnalyzer(), subjects=("Mira",), event_verb="signed"
        )
        original = _FixtureMentionProposer.propose

        def propose(
            provider: _FixtureMentionProposer, request: MentionProposalInput
        ) -> MentionProposalBatch:
            if "Mira signed" in request.source_segments[0].exact_text:
                return named_mentions(("Mira",), request)
            return original(provider, request)

        monkeypatch.setattr(_FixtureMentionProposer, "propose", propose)
        journey = Journey(root)
        journey.prepare()
        ingestion = journey.ingest(source_file_path=source)
    assert ingestion.ingestion_code == 0 and ingestion.ingestion_run_id is not None
    journey.run_id = ingestion.ingestion_run_id
    signing_events: list[str] = []
    for outcome in ingestion.composition_records:
        journey.event_id = outcome.event_id
        candidate_packet = journey.packet()
        if (
            candidate_packet.source_text[
                candidate_packet.trigger_start : candidate_packet.trigger_end
            ]
            == "signed"
        ):
            signing_events.append(outcome.event_id)
    (journey.event_id,) = signing_events

    packet_result = _fresh_review_cli(journey, "event-packet")
    assert packet_result.returncode == 0, packet_result.stderr
    packet = json.loads(packet_result.stdout)
    assert packet["object"]["text"] == "a resolution"
    assert "reviewed_object_title_id" not in packet
    offer = packet["object_title_option"]
    assert offer["quoted_title"]["text"] == '"Improving Bus Access"'
    choice = offer["choice_id"]
    actor = next(candidate for candidate in packet["candidates"] if candidate["subject_role"])
    decision = (
        "--candidate-text",
        "Mira",
        "--candidate-start",
        str(actor["start"]),
        "--identity-kind",
        "actor",
        "--identity",
        "new:Mira",
        "--predicate",
        "signed",
        "--assertion-type",
        "reported_observation",
        "--source-authority",
        "secondary",
        "--attribution-basis",
        "direct_document",
        "--reviewer",
        "operator",
    )
    initial = _fresh_review_cli(journey, "decide", *decision)
    assert initial.returncode == 0, initial.stderr
    narrow = _fresh_review_cli(journey, "recompose")
    assert narrow.returncode == 0, narrow.stderr
    pristine_ledger = journey.ledger.read_bytes()
    yield _SigningReview(
        journey=journey,
        decision=decision,
        title_choice=choice,
        complete_object=offer["completed_range"]["text"],
        initial_review_id=json.loads(initial.stdout)["review_id"],
        narrow_stdout=narrow.stdout,
    )
    assert journey.ledger.read_bytes() == pristine_ledger


@pytest.mark.parametrize("retained_proposal_id", [False, True], ids=["current", "retained-id"])
def test_exact_title_refines_only_an_explicit_signing_review(
    tmp_path: Path, reviewed_signing: _SigningReview, retained_proposal_id: bool
) -> None:
    journey = reviewed_signing.journey.copy_to(tmp_path)
    decision = reviewed_signing.decision
    choice = reviewed_signing.title_choice
    (old_proposal,) = journey.assertion_proposals()
    old_record = old_proposal.proposed_json["record"]
    assert isinstance(old_record, dict) and old_record["object_value"] == "a resolution"
    if not retained_proposal_id:
        with sqlite_ledger_transaction(journey.ledger, create=False) as ledger:
            validate = validate_event_proposal_acceptance(journey.ledger, journey.archive, ledger)
            validate(old_proposal)
            forged = {
                **old_proposal.proposed_json,
                "record": {**old_record, "object_value": reviewed_signing.complete_object},
            }
            with pytest.raises(EventConstructionReviewError, match="object or support differs"):
                validate(old_proposal.model_copy(update={"proposed_json": forged}))
    if retained_proposal_id:
        original_id = old_proposal.id
        old_proposal = old_proposal.model_copy(update={"id": "pcg_" + "f" * 24})
        with sqlite3.connect(journey.ledger) as connection:
            connection.execute(
                "UPDATE proposed_changes SET id=?, payload_json=? WHERE id=?",
                (old_proposal.id, old_proposal.model_dump_json(), original_id),
            )
        assert _fresh_review_cli(journey, "recompose").stdout == reviewed_signing.narrow_stdout
        assert [proposal.id for proposal in journey.assertion_proposals()] == [old_proposal.id]
    initial_ledger = journey.ledger.read_bytes()
    wrong = _fresh_review_cli(journey, "decide", *decision, "--object-title-choice", "0" * 64)
    assert wrong.returncode == 2 and "does not match this Event" in wrong.stderr
    assert journey.ledger.read_bytes() == initial_ledger
    fresh = _fresh_review_cli(journey, "decide", *decision, "--object-title-choice", choice)
    assert fresh.returncode == 0, fresh.stderr
    assert json.loads(fresh.stdout)["reviewed_object_title_id"] == choice
    assert (
        _fresh_review_cli(journey, "decide", *decision, "--object-title-choice", choice).stdout
        == fresh.stdout
    )
    if not retained_proposal_id:
        with sqlite_ledger_transaction(journey.ledger, create=False) as ledger:
            validate = validate_event_proposal_acceptance(journey.ledger, journey.archive, ledger)
            with pytest.raises(EventConstructionReviewError, match="older signing review"):
                validate(old_proposal)
    first = _fresh_review_cli(journey, "recompose")
    assert first.returncode == 0 and json.loads(first.stdout)["status"] == "composed", first.stderr
    assert _fresh_review_cli(journey, "recompose").stdout == first.stdout
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        review = ledger.get_event_construction_review_for_event(journey.event_id)
        assert review is not None and review.reviewed_object_title_id == choice
        assert ledger.get_event_construction_review(reviewed_signing.initial_review_id) is not None
        assert len(ledger.list_identity_occurrences()) == 1
        assert ledger.list_assertions() == ()
        prior = ledger.get_proposed_change(old_proposal.id)
        assert prior is not None and prior.review_status is ReviewStatus.SUPERSEDED
        target = ledger.get_evidence_target(review.statement_evidence_target_id)
        assert target is not None
        assert target.exact_text == 'Mira signed a resolution "Improving Bus Access"'
    (pending,) = [
        p for p in journey.assertion_proposals() if p.review_status is ReviewStatus.PENDING
    ]
    record = pending.proposed_json["record"]
    assert isinstance(record, dict)
    assert record["object_value"] == 'a resolution "Improving Bus Access"'
    assert record["evidence_target_ids"] == [target.id]
    with sqlite_ledger_transaction(journey.ledger, create=False) as ledger:
        validate = validate_event_proposal_acceptance(journey.ledger, journey.archive, ledger)
        validate(pending)
        forged = {
            **pending.proposed_json,
            "record": {**record, "evidence_target_ids": old_record["evidence_target_ids"]},
        }
        with pytest.raises(EventConstructionReviewError, match="object or support differs"):
            validate(pending.model_copy(update={"proposed_json": forged}))
