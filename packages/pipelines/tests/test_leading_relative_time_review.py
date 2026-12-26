"""Preserve the exact leading time clause through the governing Event's review."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest
from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_application import LinguisticAnalysis, LinguisticAnalysisInput
from kotekomi_application.event_construction_review import ensure_packet_evidence
from kotekomi_application.mention_proposer import MentionProposalBatch, MentionProposalInput
from kotekomi_domain import ReviewStatus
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

TIME = "Before counsel responded"
STATEMENT = f"{TIME}, Mira threatened to close the depot"


class _ThreatAnalyzer(ChosenAnalyzer):
    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        if STATEMENT not in request.source_text:
            return super().analyze(request)
        result = dependency_analysis(
            request.source_text,
            [
                ("Before", "SCONJ", "mark", 3),
                ("counsel", "NOUN", "nsubj", 3),
                ("responded", "VERB", "advcl", 6),
                (",", "PUNCT", "punct", 3),
                ("Mira", "PROPN", "nsubj", 6),
                ("threatened", "VERB", "root", 0),
                ("to", "PART", "mark", 8),
                ("close", "VERB", "xcomp", 6),
                ("the", "DET", "det", 10),
                ("depot", "NOUN", "obj", 8),
                (".", "PUNCT", "punct", 6),
            ],
            "threaten",
        )
        lemmas = {"responded": "respond", "close": "close"}
        return replace(
            result,
            tokens=tuple(replace(t, lemma=lemmas.get(t.text, t.lemma)) for t in result.tokens),
        )


def test_review_keeps_relative_time_on_the_governor_and_requires_full_old_support(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "threat.pdf"
    pdf.write_bytes(
        _serialize_pdf(
            (
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792 "
                b"] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                _stream(f"BT /F1 14 Tf 55 720 Td ({STATEMENT}.) Tj ET".encode()),
            )
        )
    )
    install_ingestion_fixtures(
        monkeypatch,
        analyzer=_ThreatAnalyzer(),
        subjects=("Mira",),
        event_verb=("threatened", "close"),
    )
    original = _FixtureMentionProposer.propose

    def propose(
        provider: _FixtureMentionProposer, request: MentionProposalInput
    ) -> MentionProposalBatch:
        if STATEMENT in request.source_segments[0].exact_text:
            return named_mentions(("Mira",), request)
        return original(provider, request)

    monkeypatch.setattr(_FixtureMentionProposer, "propose", propose)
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
    journey.event_id = events["close"]
    child = _fresh_review_cli(journey, "recompose")
    assert child.returncode == 0
    assert json.loads(child.stdout)["hold_reason"] == "event_scope_unresolved"

    journey.event_id = events["threatened"]
    governor = _fresh_review_cli(journey, "event-packet")
    assert governor.returncode == 0, governor.stderr
    packet = journey.packet()
    assert packet.time_qualifier_text == TIME
    assert packet.object_text == "to close the depot"
    assert packet.source_text[packet.statement_start : packet.statement_end] == STATEMENT
    assert packet.subject_start is not None
    assert json.loads(governor.stdout)["time_qualifier"]["text"] == TIME
    assert "subject_reference_option" not in json.loads(governor.stdout)
    decision = (
        "--candidate-text",
        "Mira",
        "--candidate-start",
        str(packet.subject_start),
        "--identity-kind",
        "actor",
        "--identity",
        "new:Mira",
        "--predicate",
        "threatened",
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
    foreign = _fresh_review_cli(
        journey, "decide", *decision, "--subject-reference-choice", "0" * 64
    )
    assert foreign.returncode == 2 and "exact subject reference choice" in foreign.stderr
    assert journey.ledger.read_bytes() == before
    result = _fresh_review_cli(journey, "decide", *decision)
    assert result.returncode == 0, result.stderr

    # Recreate the legitimate narrower support of a prior approval for the same analysis.
    legacy = journey.copy_to(tmp_path / "narrow-review")
    with sqlite_ledger_transaction(legacy.ledger) as ledger:
        prior = ledger.get_event_construction_review_for_event(legacy.event_id)
        assert prior is not None
        narrow = ensure_packet_evidence(packet, packet.subject_start, packet.trigger_end, ledger)
        narrow_review = prior.model_copy(update={"statement_evidence_target_id": narrow.id})
    with sqlite3.connect(legacy.ledger) as db:
        db.execute(
            "UPDATE event_construction_reviews SET payload_json=? WHERE id=?",
            (narrow_review.model_dump_json(), narrow_review.id),
        )
    before = legacy.ledger.read_bytes()
    refused = _fresh_review_cli(legacy, "recompose")
    assert refused.returncode == 2 and "reviewed statement evidence" in refused.stderr
    assert legacy.ledger.read_bytes() == before
    assert legacy.assertion_proposals() == []

    composed = _fresh_review_cli(journey, "recompose")
    assert composed.returncode == 0 and json.loads(composed.stdout)["status"] == "composed", (
        composed.stderr
    )
    assert _fresh_review_cli(journey, "recompose").stdout == composed.stdout
    (pending,) = journey.assertion_proposals()
    assert pending.review_status is ReviewStatus.PENDING
    record = pending.proposed_json["record"]
    assert isinstance(record, dict) and record["object_value"] == "to close the depot"
    assert record["relation_label"] == "threatened"
    assert record["qualifiers"] == {
        "modality": "actual",
        "polarity": "affirmed",
        "time": TIME,
        "action_complement": {"scope": "content_only", "verb": "close"},
    }
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        review = ledger.get_event_construction_review_for_event(journey.event_id)
        assert review is not None
        target = ledger.get_evidence_target(review.statement_evidence_target_id)
        assert target is not None and target.exact_text == STATEMENT
        assert record["evidence_target_ids"] == [target.id]
        assert ledger.list_assertions() == ()
