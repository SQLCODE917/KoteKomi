"""The saved HP-6 scope prerequisite protects real offline review commands."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from hashlib import sha256
from io import StringIO
from pathlib import Path

import pytest
from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction
from kotekomi_application import LinguisticAnalysis, LinguisticAnalysisInput, LinguisticToken
from kotekomi_application.hybrid_event_semantics import source_grounded_event_record_id
from kotekomi_application.mention_proposer import MentionProposalBatch, MentionProposalInput
from kotekomi_domain import ReviewStatus
from kotekomi_pipelines.hybrid_document_ingestion import _FixtureMentionProposer
from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow

from packages.adapters.tests.fixtures.pdf.generate_project_fixtures import _serialize_pdf, _stream
from packages.pipelines.tests.support.operator_journey_fixtures import (
    ChosenAnalyzer,
    dependency_analysis,
    install_ingestion_fixtures,
    named_mentions,
)
from packages.pipelines.tests.test_operator_journey import Journey
from packages.pipelines.tests.test_quoted_subject_review import (
    _fresh_review_cli,
    _fresh_review_command,
)


def test_governed_action_requires_resolved_scope_before_event_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "scope.pdf"
    pdf.write_bytes(
        _serialize_pdf(
            (
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                _stream(
                    b"BT /F1 14 Tf 55 720 Td "
                    b"(Leaders threatened to close the depot. "
                    b"Inspectors opposed the closure.) Tj ET\n"
                ),
            )
        )
    )

    class Analyzer(ChosenAnalyzer):
        def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
            specs = {
                "Leaders threatened to close the depot.": (
                    "threaten",
                    [
                        ("Leaders", "NOUN", "nsubj", 2),
                        ("threatened", "VERB", "root", 0),
                        ("to", "PART", "mark", 4),
                        ("close", "VERB", "xcomp", 2),
                        ("the", "DET", "det", 6),
                        ("depot", "NOUN", "obj", 4),
                        (".", "PUNCT", "punct", 2),
                    ],
                ),
                "Inspectors opposed the closure.": (
                    "oppose",
                    [
                        ("Inspectors", "NOUN", "nsubj", 2),
                        ("opposed", "VERB", "root", 0),
                        ("the", "DET", "det", 4),
                        ("closure", "NOUN", "obj", 2),
                        (".", "PUNCT", "punct", 2),
                    ],
                ),
            }
            tokens: list[LinguisticToken] = []
            for sentence, (lemma, rows) in specs.items():
                offset = request.source_text.find(sentence)
                if offset < 0:
                    continue
                analysis = dependency_analysis(sentence, rows, lemma)
                index = len(tokens)
                sentence_id = "s2" if tokens else "s1"
                tokens.extend(
                    replace(
                        token,
                        sentence_id=sentence_id,
                        lemma="close" if token.text == "close" else token.lemma,
                        token_id=f"t{index + int(token.token_id[1:])}",
                        head_token_id=(
                            f"t{index + int(token.head_token_id[1:])}"
                            if token.head_token_id
                            else None
                        ),
                        start=token.start + offset,
                        end=token.end + offset,
                    )
                    for token in analysis.tokens
                )
            return replace(
                dependency_analysis(request.source_text, [], ""),
                tokens=tuple(tokens),
            )

    def mentions(
        self: _FixtureMentionProposer, request: MentionProposalInput
    ) -> MentionProposalBatch:
        batches = [
            named_mentions(
                (segment.exact_text.split()[0],), replace(request, source_segments=(segment,))
            )
            for segment in request.source_segments
        ]
        return replace(
            batches[0], proposals=tuple(item for batch in batches for item in batch.proposals)
        )

    install_ingestion_fixtures(
        monkeypatch,
        analyzer=Analyzer(),
        subjects=("Leaders", "Inspectors"),
        event_verb=("threatened", "close", "opposed"),
    )
    monkeypatch.setattr(_FixtureMentionProposer, "propose", mentions)
    journey = Journey(tmp_path)
    journey.prepare()
    ingestion = journey.ingest(source_file_path=pdf)
    assert ingestion.ingestion_code == 0 and ingestion.ingestion_run_id is not None
    journey.run_id = ingestion.ingestion_run_id
    events: dict[str, str] = {}
    for record in ingestion.composition_records:
        journey.event_id = record.event_id
        packet = journey.packet()
        trigger = packet.source_text[packet.trigger_start : packet.trigger_end]
        events[trigger] = record.event_id
        if trigger == "close":
            assert record.hold_reason == "event_scope_unresolved"
    assert set(events) == {"threatened", "close", "opposed"}
    journey.event_id = events["close"]
    opened = _fresh_review_cli(journey, "event-packet")
    assert opened.returncode == 0, opened.stderr
    enclosed = json.loads(opened.stdout)
    assert enclosed["trigger"]["text"] == "close"
    assert enclosed["hold_reason"] == "event_scope_unresolved"
    receipt = enclosed["scope_prerequisite"]
    assert receipt["governor"] == {"start": 8, "end": 18, "text": "threatened"}
    assert receipt["action"] == {"start": 22, "end": 27, "text": "close"}
    assert enclosed["required_decisions"] == []
    evidence = enclosed["governed_action_evidence"]
    assert evidence["scope_prerequisite_id"] == receipt["id"]
    assert "controller_reference" not in evidence
    assert evidence["controller"] == {"start": 0, "end": 7, "text": "Leaders"}
    assert evidence["governing_clause"] == {
        "start": 0,
        "end": 37,
        "text": "Leaders threatened to close the depot",
    }
    assert (
        evidence["support"]["text"]
        == enclosed["source_text"][evidence["support"]["start"] : evidence["support"]["end"]]
    )
    assert enclosed["statement"]["text"] == "close the depot"
    assert enclosed["subject"]["text"] is None
    reopened = _fresh_review_cli(journey, "event-packet")
    assert reopened.returncode == 0, reopened.stderr
    assert json.loads(reopened.stdout) == enclosed

    other = run_ingestion_workflow(
        config_path=journey.config,
        source_file_path=pdf,
        source_url="https://example.test/another-report",
        stdout=StringIO(),
        stderr=StringIO(),
    )
    assert other.ingestion_code == 0 and other.ingestion_run_id is not None
    with sqlite_ledger_transaction(journey.ledger, create=False) as ledger:
        first_run = ledger.get_ingestion_run(journey.run_id)
        second_run = ledger.get_ingestion_run(other.ingestion_run_id)
        assert first_run is not None and second_run is not None
        assert first_run.source_id != second_run.source_id
        assert first_run.ingestion_change_set_id and second_run.ingestion_change_set_id
        first_changes = ledger.get_ingestion_change_set(first_run.ingestion_change_set_id)
        second_changes = ledger.get_ingestion_change_set(second_run.ingestion_change_set_id)
        assert first_changes is not None and second_changes is not None
        first_ids = set(first_changes.proposed_change_ids)
        second_ids = set(second_changes.proposed_change_ids)
        assert first_ids and second_ids and first_ids.isdisjoint(second_ids)

    def saved_state() -> dict[Path, str]:
        return {
            path: sha256(path.read_bytes()).hexdigest()
            for path in journey.state.rglob("*")
            if path.is_file()
        }

    state = saved_state()
    args = ("--run", journey.run_id, "--record-type", "Event", "--format", "json")
    queue = _fresh_review_command(journey, "list", *args)
    assert queue.returncode == 0, queue.stderr
    ordinary = _fresh_review_command(journey, "list", *args[2:])
    assert ordinary.returncode == 0, ordinary.stderr
    items = json.loads(queue.stdout)["items"]
    global_items = json.loads(ordinary.stdout)["items"]
    assert global_items == sorted(
        global_items, key=lambda item: (item["stable_label"], item["proposed_change_id"])
    )
    global_ids = {item["proposed_change_id"] for item in global_items}
    assert global_ids & first_ids and global_ids & second_ids
    assert all("event_review" not in item for item in global_items)
    assert {item["proposed_change_id"] for item in items} == global_ids & first_ids
    plain_items = [item for item in global_items if item["proposed_change_id"] in first_ids]
    other_queue = _fresh_review_command(journey, "list", "--run", other.ingestion_run_id, *args[2:])
    assert other_queue.returncode == 0, other_queue.stderr
    assert {item["proposed_change_id"] for item in json.loads(other_queue.stdout)["items"]} == (
        global_ids & second_ids
    )
    assert _fresh_review_command(journey, "list", *args[2:]).stdout == ordinary.stdout
    assert [item["event_review"]["status"] for item in items] == ["ready", "ready", "blocked"]
    assert items[-1]["event_review"]["event_id"] == events["close"]
    assert items[-1]["event_review"]["blocker"] == "event_scope_unresolved"
    assert [item["proposed_change_id"] for item in items[:2]] == [
        item["proposed_change_id"]
        for item in plain_items
        if item["proposed_change_id"] != items[-1]["proposed_change_id"]
    ]
    assert _fresh_review_command(journey, "list", *args).stdout == queue.stdout
    viewer = subprocess.run(
        [
            str(Path(sys.executable).with_name("kotekomi-live-replay")),
            "--state-root",
            str(journey.state),
            "--ingestion-run",
            journey.run_id,
            "--plain",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert viewer.returncode == 0, viewer.stderr
    assert viewer.stdout.count("Event review: ready") == 2
    assert "Event review: blocked (event_scope_unresolved)" in viewer.stdout
    assert saved_state() == state

    before = journey.ledger.read_bytes()
    rejected = _fresh_review_cli(
        journey,
        "decide",
        "--candidate-text",
        "Leaders",
        "--candidate-start",
        "0",
        "--identity-kind",
        "actor",
        "--identity",
        "new:Leaders",
        "--predicate",
        "close",
        "--assertion-type",
        "reported_observation",
        "--source-authority",
        "secondary",
        "--attribution-basis",
        "direct_document",
        "--reviewer",
        "operator",
    )
    assert rejected.returncode == 2 and "source scope" in rejected.stderr
    held = _fresh_review_cli(journey, "recompose")
    assert (
        held.returncode == 0 and json.loads(held.stdout)["hold_reason"] == "event_scope_unresolved"
    )
    assert journey.ledger.read_bytes() == before

    with sqlite_ledger_transaction(journey.ledger, create=False) as ledger:
        (proposal,) = (
            item
            for item in ledger.list_proposed_changes()
            if item.proposed_json.get("record_type") == "Event"
            and item.proposed_json.get("stable_label")
            == source_grounded_event_record_id(events["close"])
        )
        assert proposal.review_status is ReviewStatus.PENDING
        assert ledger.list_identity_occurrences() == () and ledger.list_assertions() == ()
    lineage = proposal.proposed_json["hybrid_lineage"]
    assert isinstance(lineage, dict) and lineage["scope_prerequisite_id"] == receipt["id"]
    hp6_id = lineage["hp6_preview_id"]
    assert isinstance(hp6_id, str)
    _, hp6 = LocalArchiveStore(journey.archive).read_hybrid_event_semantics_preview(hp6_id)
    (draft,) = (draft for draft in hp6.source_grounded_events if draft.id == journey.event_id)
    scope = draft.scope_prerequisite
    assert scope is not None and scope.model_dump(mode="json") == receipt
    assert evidence["support_evidence_target_id"] == draft.mention.support_evidence_target_id
    replacement = tmp_path / "event.json"
    replacement.write_text(json.dumps(proposal.proposed_json["record"]))
    for action, extra in (("approve", ()), ("edit", ("--accepted-record-json", str(replacement)))):
        refused = _fresh_review_command(
            journey,
            action,
            "--proposed-change-id",
            proposal.id,
            "--reviewer",
            "operator",
            *extra,
        )
        assert refused.returncode == 2 and "source scope" in refused.stderr
        assert journey.ledger.read_bytes() == before

    for altered, message in (
        ({"scope_prerequisite_id": "esp_" + "0" * 24}, "does not replay"),
        ({}, "independently resolved source scope"),
    ):
        older_lineage = {
            key: value
            for key, value in lineage.items()
            if key not in {"hp6_preview_id", "scope_prerequisite_id"} or altered
        }
        with sqlite_ledger_transaction(journey.ledger, create=False) as ledger:
            ledger.save_proposed_change(
                proposal.model_copy(
                    update={
                        "proposed_json": {
                            **proposal.proposed_json,
                            "hybrid_lineage": {**older_lineage, **altered},
                        }
                    }
                )
            )
        variant_bytes = journey.ledger.read_bytes()
        refused = _fresh_review_command(
            journey, "approve", "--proposed-change-id", proposal.id, "--reviewer", "operator"
        )
        assert refused.returncode == 2 and message in refused.stderr
        assert journey.ledger.read_bytes() == variant_bytes
    with sqlite_ledger_transaction(journey.ledger, create=False) as ledger:
        ledger.save_proposed_change(proposal)

    for trigger, name, lemma in (
        ("threatened", "Leaders", "threaten"),
        ("opposed", "Inspectors", "oppose"),
    ):
        journey.event_id = events[trigger]
        opened = _fresh_review_cli(journey, "event-packet")
        assert opened.returncode == 0, opened.stderr
        packet = json.loads(opened.stdout)
        assert "scope_prerequisite" not in packet
        assert "governed_action_evidence" not in packet
        candidate = next(item for item in packet["candidates"] if item["exact_text"] == name)
        review = _fresh_review_cli(
            journey,
            "decide",
            "--candidate-text",
            name,
            "--candidate-start",
            str(candidate["start"]),
            "--identity-kind",
            "actor",
            "--identity",
            f"new:{name}",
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
        assert review.returncode == 0, review.stderr
        composed = _fresh_review_cli(journey, "recompose")
        assert composed.returncode == 0 and json.loads(composed.stdout)["status"] == "composed"
    assert len(journey.assertion_proposals()) == 2
    with sqlite_ledger_transaction(journey.ledger, create=False) as ledger:
        (independent,) = (
            item.id
            for item in ledger.list_proposed_changes()
            if item.proposed_json.get("record_type") == "Event"
            and item.proposed_json.get("stable_label")
            == source_grounded_event_record_id(events["opposed"])
        )
        assert ledger.list_assertions() == ()
    approved = _fresh_review_command(
        journey, "approve", "--proposed-change-id", independent, "--reviewer", "operator"
    )
    assert approved.returncode == 0, approved.stderr
    state = saved_state()
    approved_queue = _fresh_review_command(journey, "list", *args, "--review-status", "approved")
    assert approved_queue.returncode == 0, approved_queue.stderr
    (approved_event,) = json.loads(approved_queue.stdout)["items"]
    assert approved_event["proposed_change_id"] == independent
    assert approved_event["event_review"]["status"] == "reviewed"
    assert saved_state() == state
