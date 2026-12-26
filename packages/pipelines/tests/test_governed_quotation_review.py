"""Offline CLI regression for a reporting Event with a quoted characterization."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_application import (
    LinguisticAnalysis,
    LinguisticAnalysisInput,
    ModelTaskRequest,
    ModelTaskResponse,
    record_event_construction_decision,
)
from kotekomi_application.event_construction_review import EventConstructionReviewError
from kotekomi_application.event_review_readiness import event_review_readiness
from kotekomi_application.identity_occurrence_acceptance import source_local_actor_id
from kotekomi_application.mention_proposer import MentionProposalBatch, MentionProposalInput
from kotekomi_domain import AssertionStatus, ProposedAssertion, ReviewStatus
from kotekomi_pipelines.event_review_workflow import (
    _upsert_assertion_proposal,
    validate_event_proposal_acceptance,
)
from kotekomi_pipelines.hybrid_document_ingestion import _FixtureMentionProposer
from kotekomi_pipelines.model_runtime import FixtureModelTaskRuntime

from packages.pipelines.tests.support.operator_journey_fixtures import (
    ChosenAnalyzer,
    dependency_analysis,
    install_ingestion_fixtures,
    named_mentions,
)
from packages.pipelines.tests.test_operator_journey import NOW, Journey
from packages.pipelines.tests.test_quoted_subject_review import (
    _fresh_review_cli,
    _fresh_review_command,
)

FIXTURE = Path(__file__).parent / "fixtures" / "source_files" / "event-standing-routing.pdf"
SUBJECTS = ("officials", "supporters")
REPORT = 'officials called the project "a fresh start"'


class _ReportingAnalyzer(ChosenAnalyzer):
    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        if REPORT not in request.source_text:
            return super().analyze(request)
        analysis = dependency_analysis(
            request.source_text,
            [
                ("The", "DET", "det", 2),
                ("plan", "NOUN", "nsubj", 4),
                ("is", "AUX", "cop", 4),
                ("available", "ADJ", "root", 0),
                ("at", "ADP", "case", 7),
                ("River", "PROPN", "compound", 7),
                ("Hall", "PROPN", "obl", 4),
                (",", "PUNCT", "punct", 11),
                ("but", "CCONJ", "cc", 11),
                ("officials", "NOUN", "nsubj", 11),
                ("called", "VERB", "conj", 4),
                ("the", "DET", "det", 13),
                ("project", "NOUN", "obj", 11),
                ('"', "PUNCT", "punct", 17),
                ("a", "DET", "det", 17),
                ("fresh", "ADJ", "amod", 17),
                ("start", "NOUN", "xcomp", 11),
                ('"', "PUNCT", "punct", 17),
                ("and", "CCONJ", "cc", 21),
                ("supporters", "NOUN", "nsubj", 21),
                ("applauded", "VERB", "conj", 4),
                ("the", "DET", "det", 23),
                ("decision", "NOUN", "obj", 21),
                (".", "PUNCT", "punct", 4),
            ],
            "call",
        )
        return replace(
            analysis,
            tokens=tuple(
                replace(token, lemma="applaud") if token.text == "applauded" else token
                for token in analysis.tokens
            ),
        )


def _ingest_reporting_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, names: tuple[str, ...] = SUBJECTS
) -> tuple[Journey, dict[str, str]]:
    analyzer = _ReportingAnalyzer()
    install_ingestion_fixtures(
        monkeypatch, analyzer=analyzer, subjects=names, event_verb=("called", "applauded")
    )
    original = _FixtureMentionProposer.propose

    def propose(
        provider: _FixtureMentionProposer, request: MentionProposalInput
    ) -> MentionProposalBatch:
        if REPORT in request.source_segments[0].exact_text:
            return named_mentions(names, request)
        return original(provider, request)

    monkeypatch.setattr(_FixtureMentionProposer, "propose", propose)
    journey = Journey(tmp_path)
    journey.prepare()
    ingestion = journey.ingest(source_file_path=FIXTURE)
    assert ingestion.ingestion_code == 0 and ingestion.ingestion_run_id is not None
    journey.run_id = ingestion.ingestion_run_id
    events: dict[str, str] = {}
    for item in ingestion.composition_records:
        journey.event_id = item.event_id
        packet = journey.packet()
        events[packet.source_text[packet.trigger_start : packet.trigger_end]] = item.event_id

    return journey, events


def test_review_cli_cannot_propose_a_report_without_its_governed_quote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    journey, events = _ingest_reporting_pdf(tmp_path, monkeypatch)

    def inspect(trigger: str) -> dict[str, Any]:
        journey.event_id = events[trigger]
        result = _fresh_review_cli(journey, "event-packet")
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    def decide(subject: str, packet: dict[str, Any], predicate: str):
        candidate = next(item for item in packet["candidates"] if item["exact_text"] == subject)
        return _fresh_review_cli(
            journey,
            "decide",
            "--candidate-text",
            subject,
            "--candidate-start",
            str(candidate["start"]),
            "--identity-kind",
            "organization",
            "--identity",
            f"new:{subject}",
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
        )

    ordinary = inspect("applauded")
    assert ordinary["statement"]["text"] == "supporters applauded the decision"
    accepted_review = decide("supporters", ordinary, "applaud")
    assert accepted_review.returncode == 0, accepted_review.stderr
    replay = _fresh_review_cli(journey, "recompose")
    assert replay.returncode == 0 and json.loads(replay.stdout)["status"] == "composed"
    assert _fresh_review_cli(journey, "recompose").stdout == replay.stdout
    (ordinary_proposal,) = journey.assertion_proposals()
    ordinary_record = ordinary_proposal.proposed_json["record"]
    assert isinstance(ordinary_record, dict) and ordinary_record["object_value"] == "the decision"
    with sqlite_ledger_transaction(journey.ledger) as repository:
        review_record = repository.get_event_construction_review_for_event(journey.event_id)
        assert review_record is not None
        target = repository.get_evidence_target(review_record.statement_evidence_target_id)
        assert target is not None
        assert target.exact_text == ordinary["statement"]["text"]
        assert ordinary_record["evidence_target_ids"] == [target.id]

    report = inspect("called")
    packet = journey.packet()
    assert REPORT in packet.source_text
    quote_start = packet.source_text.index('"a fresh start"')
    assert quote_start > packet.trigger_end
    before = journey.ledger.read_bytes()
    queue = _fresh_review_command(journey, "list", "--run", journey.run_id, "--format", "json")
    assert queue.returncode == 0, queue.stderr
    (readiness,) = (
        item["event_review"]
        for item in json.loads(queue.stdout)["items"]
        if item.get("event_review", {}).get("event_id") == journey.event_id
    )
    assert readiness["status"] == "blocked"
    assert readiness["blocker"] == report["hold_reason"]
    review = decide("officials", report, "call")
    if review.returncode == 0:
        attempted = _fresh_review_cli(journey, "recompose")
        assert attempted.returncode == 0, attempted.stderr
    assert journey.assertion_proposals() == [ordinary_proposal], report["statement"]
    assert report["hold_reason"] == "unrepresented_governed_quotation"
    assert report["required_decisions"] == []
    assert review.returncode == 2 and "governed quotation" in review.stderr
    assert journey.ledger.read_bytes() == before
    with sqlite_ledger_transaction(journey.ledger) as repository:
        assert repository.list_assertions() == ()

    historical = journey.copy_to(tmp_path / "historical-review")
    approval = _fresh_review_command(
        historical,
        "approve",
        "--proposed-change-id",
        ordinary_proposal.id,
        "--reviewer",
        "operator",
        "--canonical-predicate",
        "applaud",
    )
    assert approval.returncode == 0, approval.stderr
    with sqlite_ledger_transaction(historical.ledger) as repository:
        # Retain the approved review a pre-fix operator could record from the truncated packet.
        legacy_packet = replace(packet, hold_reason=None)
        legacy_review = record_event_construction_decision(
            legacy_packet,
            historical.decision(legacy_packet, predicate="call"),
            repository,
            now=NOW,
        )
        legacy_statement = repository.get_evidence_target(
            legacy_review.statement_evidence_target_id
        )
        assert (
            legacy_statement is not None
            and legacy_statement.exact_text == "officials called the project"
        )
        accepted = repository.list_assertions()
        assert len(accepted) == 1
        # Keep a byte-faithful legacy proposal with the old speaker/topic-only roles.
        legacy_assertion = accepted[0].model_copy(
            update={
                "id": "ast_legacy_characterization",
                "status": AssertionStatus.PROPOSED,
                "subject_entity_id": legacy_review.subject_identity_id,
                "predicate": "call",
                "object_value": "the project",
                "evidence_target_ids": (legacy_statement.id,),
            }
        )
        legacy_proposal = _upsert_assertion_proposal(
            legacy_assertion, legacy_review, repository, NOW
        )
    outcome = historical.state / "composition-outcomes" / f"{historical.event_id}.json"
    saved = historical.ledger.read_bytes(), outcome.read_bytes()
    held = _fresh_review_cli(historical, "recompose")
    assert held.returncode == 0, held.stderr
    result = json.loads(held.stdout)
    assert result["status"] == "held" and result["assertion_id"] is None
    assert result["hold_reason"] == "unrepresented_governed_quotation"
    assert _fresh_review_cli(historical, "recompose").stdout == held.stdout
    assert (historical.ledger.read_bytes(), outcome.read_bytes()) == saved

    corrected_json = historical.root / "edited-record.json"
    corrected_json.write_text(
        legacy_assertion.model_copy(
            update={"object_value": 'the project "a fresh start"'}
        ).model_dump_json()
    )
    for action, options in (
        ("approve", ("--proposed-change-id", legacy_proposal.id)),
        (
            "edit",
            (
                "--proposed-change-id",
                legacy_proposal.id,
                "--accepted-record-json",
                str(corrected_json),
            ),
        ),
        ("run-next", ("--decision", "approve", "--record-type", "Assertion")),
        (
            "drain",
            (
                "--decision",
                "edit",
                "--record-type",
                "Assertion",
                "--accepted-record-json",
                str(corrected_json),
                "--limit",
                "1",
                "--format",
                "json",
            ),
        ),
    ):
        refused = _fresh_review_command(
            historical, action, "--reviewer", "operator", "--canonical-predicate", "call", *options
        )
        if action == "drain":
            assert refused.returncode == 0, refused.stderr
            summary = json.loads(refused.stdout)
            assert (
                summary["executed_count"] == 0 and summary["stopped_reason"] == "validation_failed"
            )
            assert "omits a governed quotation" in summary["error_message"]
        else:
            assert refused.returncode == 2 and "omits a governed quotation" in refused.stderr
        assert (historical.ledger.read_bytes(), outcome.read_bytes()) == saved


def test_source_local_actor_review_preserves_the_independent_additive_clause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = FixtureModelTaskRuntime.run_model_task

    def run(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = original(runtime, task)
        if task.task_type == "hybrid_mention_proposal":
            return replace(reply, raw_output=b"mention: s1 | o6 | o7\nmention: s1 | o9 | o9\n")
        return reply

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", run)
    journey, events = _ingest_reporting_pdf(tmp_path, monkeypatch, ("River Hall", "officials"))
    journey.event_id = events["applauded"]
    packet = journey.packet()
    assert packet.subject_text == "supporters"
    assert all(c.exact_text != "supporters" for c in packet.candidates)
    assert event_review_readiness(packet).status == "ready"
    option = packet.source_subject_option
    assert option is not None
    assert (option.occurrence.start, option.occurrence.end, option.occurrence.text) == (
        90,
        100,
        "supporters",
    )
    assert not journey.assertion_proposals()
    choice = (
        "--candidate-text",
        "supporters",
        "--candidate-start",
        "90",
        "--identity-kind",
        "actor",
        "--identity",
        "new:supporters",
        "--predicate",
        "applaud",
        "--assertion-type",
        "reported_observation",
        "--source-authority",
        "secondary",
        "--attribution-basis",
        "direct_document",
        "--reviewer",
        "TEST-source-local-actor",
    )
    before = journey.ledger.read_bytes()
    for options in ((), ("--source-subject-option", "sro_" + "0" * 24)):
        refused = _fresh_review_cli(journey, "decide", *choice, *options)
        assert refused.returncode == 2, refused.stderr
    assert _fresh_review_cli(journey, "recompose").returncode == 2
    assert journey.ledger.read_bytes() == before
    option_args = ("--source-subject-option", option.id)
    for flag, wrong in (
        ("--identity-kind", "organization"),
        ("--identity", "new:other"),
        ("--identity", "existing:act_other"),
        ("--predicate", "endorse"),
        ("--candidate-start", "41"),
    ):
        refused = _fresh_review_cli(journey, "decide", *choice, flag, wrong, *option_args)
        assert refused.returncode == 2, refused.stderr
    assert journey.ledger.read_bytes() == before
    selected = _fresh_review_cli(journey, "decide", *choice, *option_args)
    assert selected.returncode == 0, selected.stderr
    assert json.loads(selected.stdout)["source_subject_option_id"] == option.id
    reviewed_bytes = journey.ledger.read_bytes()
    repeated = _fresh_review_cli(journey, "decide", *choice, *option_args)
    assert repeated.returncode == 0 and repeated.stdout == selected.stdout
    assert journey.ledger.read_bytes() == reviewed_bytes
    replay = _fresh_review_cli(journey, "recompose")
    assert replay.returncode == 0, replay.stderr
    assert _fresh_review_cli(journey, "recompose").stdout == replay.stdout
    (proposal,) = journey.assertion_proposals()
    record = ProposedAssertion.model_validate_json(json.dumps(proposal.proposed_json["record"]))
    assert proposal.review_status is ReviewStatus.PENDING
    assert (record.relation_label, record.object_value, record.attributed_to_id) == (
        "applaud",
        "the decision",
        None,
    )
    with sqlite_ledger_transaction(journey.ledger, create=False) as repository:
        review = repository.get_event_construction_review_for_event(journey.event_id)
        assert review is not None and review.source_subject_option_id == option.id
        assert review.subject_identity_id == source_local_actor_id(review.evidence_target_id)
        assert record.subject_entity_id == review.subject_identity_id
        target = repository.get_evidence_target(review.statement_evidence_target_id)
        assert target is not None and target.exact_text == "supporters applauded the decision"
        assert record.evidence_target_ids == (target.id,)
        assert repository.list_assertions() == ()
        validator = validate_event_proposal_acceptance(journey.ledger, journey.archive, repository)
        validator(proposal)
        forged = json.loads(json.dumps(proposal.proposed_json))
        forged["record"]["object_value"] = "the project"
        with pytest.raises(
            EventConstructionReviewError, match="differs from its exact reviewed Event"
        ):
            validator(proposal.model_copy(update={"proposed_json": forged}))
        repository.save_event_construction_review(
            review.model_copy(update={"source_subject_option_id": "sro_" + "0" * 24})
        )
    before = journey.ledger.read_bytes()
    refused = _fresh_review_cli(journey, "recompose")
    assert refused.returncode == 2 and "source subject no longer matches" in refused.stderr
    approval = _fresh_review_command(
        journey,
        "approve",
        "--proposed-change-id",
        proposal.id,
        "--reviewer",
        "TEST",
        "--canonical-predicate",
        "applaud",
    )
    assert approval.returncode == 2 and "source subject no longer matches" in approval.stderr
    assert journey.ledger.read_bytes() == before
