"""Offline CLI regression for a reporting Event with a quoted characterization."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import json
from dataclasses import replace
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_application import (
    HybridExtractionPreview,
    LinguisticAnalysis,
    LinguisticAnalysisInput,
    ModelTaskRequest,
    ModelTaskResponse,
    record_event_construction_decision,
)
from kotekomi_application.event_construction_review import offer_source_subject_review
from kotekomi_application.mention_proposer import MentionProposalBatch, MentionProposalInput
from kotekomi_domain import AssertionStatus, ProposedAssertion, ReviewStatus
from kotekomi_pipelines.event_review_workflow import _upsert_assertion_proposal
from kotekomi_pipelines.hybrid_document_ingestion import _FixtureMentionProposer
from kotekomi_pipelines.ingestion_run_inputs import load_ingestion_run_inputs
from kotekomi_pipelines.ingestion_token_artifact import (
    load_ingestion_token_artifact,
    write_ingestion_token_artifact,
)
from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow
from kotekomi_pipelines.model_runtime import FixtureModelTaskRuntime

from packages.adapters.tests.fixtures.pdf.generate_project_fixtures import _serialize_pdf, _stream
from packages.pipelines.tests.support.operator_journey_fixtures import (
    ChosenAnalyzer,
    dependency_analysis,
    install_ingestion_analysis_fixtures,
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
                ("available", "ADJ", "advcl", 11),
                ("at", "ADP", "case", 7),
                ("River", "PROPN", "compound", 7),
                ("Hall", "PROPN", "obl", 4),
                (",", "PUNCT", "punct", 4),
                ("but", "CCONJ", "cc", 11),
                ("officials", "NOUN", "nsubj", 11),
                ("called", "VERB", "root", 0),
                ("the", "DET", "det", 13),
                ("project", "NOUN", "obj", 11),
                ('"', "PUNCT", "punct", 17),
                ("a", "DET", "det", 17),
                ("fresh", "ADJ", "amod", 17),
                ("start", "NOUN", "xcomp", 11),
                ('"', "PUNCT", "punct", 17),
                ("and", "CCONJ", "cc", 21),
                ("supporters", "NOUN", "nsubj", 21),
                ("applauded", "VERB", "conj", 11),
                ("the", "DET", "det", 23),
                ("decision", "NOUN", "obj", 21),
                (".", "PUNCT", "punct", 11),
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
    root: Path, monkeypatch: pytest.MonkeyPatch, names: tuple[str, ...] = SUBJECTS
) -> tuple[Journey, dict[str, str]]:
    install_ingestion_fixtures(
        monkeypatch,
        analyzer=_ReportingAnalyzer(),
        subjects=names,
        event_verb=("called", "applauded"),
    )
    original = _FixtureMentionProposer.propose

    def propose(
        provider: _FixtureMentionProposer, request: MentionProposalInput
    ) -> MentionProposalBatch:
        if REPORT in request.source_segments[0].exact_text:
            return named_mentions(names, request)
        return original(provider, request)

    monkeypatch.setattr(_FixtureMentionProposer, "propose", propose)
    journey = Journey(root)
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


@pytest.mark.parametrize(
    ("prefix", "opening", "subject", "verb", "lemma", "ending", "expected_scope"),
    [
        ("", "", "Volunteers", "greeted", "greet", ".", True),
        ("Officials said ", "", "Supporters", "applauded", "applaud", ".", False),
        (
            "Officials said visitors arrived and ",
            "",
            "Supporters",
            "applauded",
            "applaud",
            ".",
            False,
        ),
        ("", "may", "Supporters", "applaud", "applaud", ".", False),
        ("", "will", "Supporters", "applaud", "applaud", ".", False),
        ("", "did not", "Supporters", "applaud", "applaud", ".", False),
        ("", "", "Supporters", "applauded", "applaud", "?", False),
    ],
    ids=(
        "independent",
        "attributed",
        "opaque-conjunct",
        "modal",
        "prospective",
        "negated",
        "question",
    ),
)
def test_source_only_review_checks_the_whole_predicate_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    prefix: str,
    opening: str,
    subject: str,
    verb: str,
    lemma: str,
    ending: str,
    expected_scope: bool,
) -> None:
    text = f"{prefix}{subject} {opening + ' ' if opening else ''}{verb} the visitors{ending}"
    pdf = tmp_path / "scope.pdf"
    pdf.write_bytes(
        _serialize_pdf(
            (
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                _stream(f"BT /F1 14 Tf 72 720 Td ({text}) Tj ET\n".encode()),
            )
        )
    )

    class Analyzer(ChosenAnalyzer):
        def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
            predicate = 2 + len(opening.split()) + len(prefix.split())
            rows = (
                [("Officials", "NOUN", "nsubj", 2), ("said", "VERB", "root", 0)] if prefix else []
            )
            relation = "ccomp" if prefix else "root"
            if prefix.endswith("and "):
                relation = "conj"
                rows += [
                    ("visitors", "NOUN", "nsubj", 4),
                    ("arrived", "VERB", "ccomp", 2),
                    ("and", "CCONJ", "cc", predicate),
                ]
            rows += [(subject, "NOUN", "nsubj", predicate)]
            rows += [
                (
                    word,
                    "ADV" if word == "not" else "AUX",
                    "advmod" if word == "not" else "aux",
                    predicate,
                )
                for word in opening.split()
            ]
            rows += [
                (verb, "VERB", relation, 2 if prefix else 0),
                ("the", "DET", "det", predicate + 2),
                ("visitors", "NOUN", "obj", predicate),
                (ending, "PUNCT", "punct", predicate),
            ]
            analysis = dependency_analysis(request.source_text, rows, lemma)
            return replace(
                analysis,
                tokens=tuple(
                    replace(token, lemma="say") if token.text == "said" else token
                    for token in analysis.tokens
                ),
            )

    install_ingestion_analysis_fixtures(monkeypatch, analyzer=Analyzer(), event_verb=verb)
    journey = Journey(tmp_path)
    journey.prepare()
    ingestion = journey.ingest(source_file_path=pdf)
    assert ingestion.ingestion_code == 0 and ingestion.ingestion_run_id
    journey.run_id = ingestion.ingestion_run_id
    for item in ingestion.composition_records:
        journey.event_id = item.event_id
        reopened = _fresh_review_cli(journey, "event-packet")
        assert reopened.returncode == 0, reopened.stderr
        packet = json.loads(reopened.stdout)
        if packet["trigger"]["text"] == verb:
            break
    else:
        pytest.fail("The synthetic Source did not produce the target Event.")
    assert packet["subject"]["text"] == subject and packet["candidates"] == []
    option = packet.get("source_subject_option")
    assert (option is not None) == expected_scope
    before = journey.ledger.read_bytes()
    reviewed = _fresh_review_cli(
        journey,
        "decide",
        "--candidate-text",
        subject,
        "--candidate-start",
        str(len(prefix)),
        "--source-subject-option",
        option["id"] if option else "sro_missing",
        "--identity-kind",
        "actor",
        "--identity",
        f"new:{subject}",
        "--predicate",
        lemma,
        "--assertion-type",
        "reported_observation",
        "--source-authority",
        "secondary",
        "--attribution-basis",
        "direct_document",
        "--reviewer",
        "operator",
    )
    recomposed = _fresh_review_cli(journey, "recompose")
    if expected_scope:
        assert reviewed.returncode == recomposed.returncode == 0, (
            reviewed.stderr,
            recomposed.stderr,
        )
        reopened = _fresh_review_cli(journey, "event-packet")
        assert reopened.returncode == 0, reopened.stderr
        reopened_packet = json.loads(reopened.stdout)
        assert reopened_packet["existing_review_id"] == json.loads(reviewed.stdout)["review_id"]
        assert reopened_packet["source_subject_option"] == option
        assert json.loads(recomposed.stdout)["status"] == "composed"
        (proposal,) = journey.assertion_proposals()
        record = ProposedAssertion.model_validate_json(json.dumps(proposal.proposed_json["record"]))
        assert proposal.review_status is ReviewStatus.PENDING
        assert (record.relation_label, record.object_value) == (lemma, "the visitors")
        with sqlite_ledger_transaction(journey.ledger, create=False) as ledger:
            assert len(ledger.list_identity_occurrences()) == 1 and ledger.list_assertions() == ()
            review = ledger.get_event_construction_review_for_event(journey.event_id)
            assert review is not None and review.source_subject_option_id == option["id"]
        stale = journey.copy_to(tmp_path / "obsolete-option")
        with sqlite_ledger_transaction(stale.ledger, create=False) as ledger:
            # Represent a saved review whose proof an updated scope policy no longer offers.
            ledger.save_event_construction_review(
                review.model_copy(update={"source_subject_option_id": "sro_" + "0" * 24})
            )
        snapshot = stale.ledger.read_bytes()
        retry = _fresh_review_cli(stale, "recompose")
        assert retry.returncode == 0, retry.stderr
        assert json.loads(retry.stdout)["hold_reason"] == "source_subject_scope_unavailable"
        refused = _fresh_review_command(
            stale,
            "approve",
            "--proposed-change-id",
            proposal.id,
            "--reviewer",
            "operator",
            "--canonical-predicate",
            lemma,
        )
        assert refused.returncode == 2 and "source subject scope is unavailable" in refused.stderr
        assert stale.ledger.read_bytes() == snapshot
    else:
        assert reviewed.returncode == 2 and "does not match this Event" in reviewed.stderr
        assert recomposed.returncode == 2 and "no approved construction review" in recomposed.stderr
        assert journey.ledger.read_bytes() == before


def test_review_cli_offers_the_source_local_response_subject_omitted_at_hp1(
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
    result = _fresh_review_cli(journey, "event-packet")
    assert result.returncode == 0, result.stderr
    packet = json.loads(result.stdout)
    assert packet["subject"] == {"start": 90, "end": 100, "text": "supporters"}
    assert packet["trigger"] == {"start": 101, "end": 110, "text": "applauded"}
    assert packet["object"] == {"start": 111, "end": 123, "text": "the decision"}
    assert packet["statement"] == {
        "start": 90,
        "end": 123,
        "text": "supporters applauded the decision",
    }
    assert all(candidate["exact_text"] != "supporters" for candidate in packet["candidates"])
    (paragraph,) = load_ingestion_run_inputs(
        journey.ledger, journey.archive, ingestion_run_id=journey.run_id
    )
    mentions = paragraph.stage_outputs["hp1_mentions"]
    assert isinstance(mentions, HybridExtractionPreview)
    assert {item.text for item in mentions.observations} == {"River Hall", "officials"}
    assert packet["hold_reason"] == "assertion_inputs_unavailable"
    assert packet["accepted_identity_ids"] == []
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
        "operator",
    )
    before = journey.ledger.read_bytes()
    refused = _fresh_review_cli(journey, "decide", *choice)
    assert refused.returncode == 2 and "No review candidate matches" in refused.stderr
    assert journey.ledger.read_bytes() == before
    option = packet["source_subject_option"]
    assert option["identity_kind"] == "actor"
    assert option["occurrence"] == packet["subject"]
    assert option["predicate_token_id"] == "t21"
    assert journey.ledger.read_bytes() == before

    def decide(*, expected_error: str | None = None, option_id: str = option["id"], **changes: str):
        args: dict[str, str] = dict(zip(choice[::2], choice[1::2], strict=True))
        args.update(("--" + key.replace("_", "-"), value) for key, value in changes.items())
        args["--source-subject-option"] = option_id
        result = _fresh_review_cli(
            journey, "decide", *(part for pair in args.items() for part in pair)
        )
        if expected_error is not None:
            assert result.returncode == 2 and expected_error in result.stderr
            assert journey.ledger.read_bytes() == before
        else:
            assert result.returncode == 0, result.stderr
        return result

    decide(
        expected_error="does not match this Event",
        candidate_text="the decision",
        candidate_start="111",
    )
    decide(expected_error="exact reported Event predicate", predicate="call")
    decide(expected_error="explicit new identity", identity_kind="organization")
    decide(expected_error="explicit new identity", identity="existing:act_elsewhere")
    journey.event_id = events["called"]
    decide(expected_error="does not match this Event")
    journey.event_id = events["applauded"]

    artifact_path = journey.state / "token-artifacts" / f"{packet['paragraph_node_id']}.json"
    saved_artifact = artifact_path.read_bytes()
    artifact = load_ingestion_token_artifact(artifact_path, paragraph_text=packet["source_text"])
    typed_packet = journey.packet()
    head = next(token for token in artifact.tokens if token.token_id == "t21")
    for token_id, update in (
        ("t20", {"part_of_speech": "PRON"}),
        ("t23", {"dependency_relation": "nsubj"}),
        ("t23", {"dependency_relation": "conj", "head_token_id": "t20"}),
        ("t3", {"dependency_relation": "aux", "head_token_id": "t11"}),
        ("t10", {"dependency_relation": "dep"}),
    ):
        changed = tuple(
            token.model_copy(update=update) if token.token_id == token_id else token
            for token in artifact.tokens
        )
        assert offer_source_subject_review(typed_packet, head, changed) is None
    for marks in (('"', '"'), ("“", "”")):
        # Bracket the same statement without changing its paragraph-local offsets.
        left = artifact.tokens[18]
        right = artifact.tokens[-1]
        quoted = (
            *artifact.tokens[:18],
            left.model_copy(update={"text": marks[0], "end": left.start + 1}),
            *artifact.tokens[19:-1],
            right.model_copy(update={"text": marks[1]}),
        )
        assert offer_source_subject_review(typed_packet, head, quoted) is None
    tokens = tuple(
        token.model_copy(update={"lemma": "the-project"}) if token.text == "project" else token
        for token in artifact.tokens
    )
    write_ingestion_token_artifact(artifact_path, artifact.model_copy(update={"tokens": tokens}))
    decide(expected_error="does not match this Event")
    artifact_path.write_bytes(saved_artifact)

    reviewed = decide()
    assert decide().stdout == reviewed.stdout
    replay = _fresh_review_cli(journey, "recompose")
    assert replay.returncode == 0, replay.stderr
    result = json.loads(replay.stdout)
    assert result["status"] == "composed" and result["assertion_id"] is not None
    assert _fresh_review_cli(journey, "recompose").stdout == replay.stdout
    (proposal,) = journey.assertion_proposals()
    assert proposal.review_status is ReviewStatus.PENDING
    record = ProposedAssertion.model_validate_json(json.dumps(proposal.proposed_json["record"]))
    assert (record.relation_label, record.object_value) == ("applaud", "the decision")
    with sqlite_ledger_transaction(journey.ledger, create=False) as ledger:
        (occurrence,) = ledger.list_identity_occurrences()
        actor = ledger.get_actor(occurrence.identity_id)
        assert actor is not None and actor.name == "supporters"
        assert record.subject_entity_id == actor.id
        target = ledger.get_evidence_target(occurrence.evidence_target_id)
        (statement_id,) = record.evidence_target_ids
        statement = ledger.get_evidence_target(statement_id)
        assert target is not None and statement is not None
        assert (
            target.exact_text == "supporters"
            and statement.exact_text == packet["statement"]["text"]
        )
        assert (target.start_char, target.end_char, statement.end_char) == (90, 100, 123)
        assert target.text_view_id == statement.text_view_id == typed_packet.text_view_id
        assert (
            target.text_view_digest == statement.text_view_digest == typed_packet.text_view_digest
        )
        assert target.source_id == statement.source_id == packet["source_id"]
        assert ledger.list_assertions() == ()

    prior = (journey.run_id, journey.event_id)
    other = run_ingestion_workflow(
        config_path=journey.config,
        source_file_path=FIXTURE,
        source_url="https://example.test/another-response-source",
        stdout=StringIO(),
        stderr=StringIO(),
    )
    assert other.ingestion_code == 0 and other.ingestion_run_id is not None
    journey.run_id = other.ingestion_run_id
    for item in other.composition_records:
        journey.event_id = item.event_id
        new_packet = journey.packet()
        if new_packet.relation_label == "applaud":
            break
    else:
        pytest.fail("The second Source has no applause Event.")
    assert new_packet.source_id != packet["source_id"]
    assert new_packet.paragraph_node_id != packet["paragraph_node_id"]
    new_option = new_packet.source_subject_option
    assert new_option is not None and new_option.occurrence.text == "supporters"
    assert new_option.id != option["id"]
    before = journey.ledger.read_bytes()
    decide(expected_error="does not match this Event")
    other_review = json.loads(decide(option_id=new_option.id).stdout)
    assert other_review["subject_identity_id"] != actor.id
    with sqlite_ledger_transaction(journey.ledger, create=False) as ledger:
        assert len(ledger.list_identity_occurrences()) == 2
        assert ledger.list_assertions() == ()
    journey.run_id, journey.event_id = prior
    assert journey.assertion_proposals() == [proposal]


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
    assert "source_subject_option" not in ordinary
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
