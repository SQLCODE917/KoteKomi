"""The complete community invitation through real review and pending proposal."""

from __future__ import annotations

from io import StringIO
from pathlib import Path

import pytest
from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_adapters.docling_pdf_parser import DoclingPdfParserConfig
from kotekomi_domain import AttributionBasis
from kotekomi_pipelines import ingestion_workflow
from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow

from packages.application.tests import test_community_invitation as invitation
from packages.pipelines.tests.support.operator_journey_fixtures import (
    PDF_FIXTURE,
    install_ingestion_fixtures,
)
from packages.pipelines.tests.test_operator_journey import Journey
from packages.pipelines.tests.test_quoted_subject_review import (
    Quotation,
    QuotationAnalyzer,
    QuotationPdfParser,
)


def test_reviewed_invitation_keeps_the_audience_and_participation_actions_together(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = Quotation(
        invitation.SOURCE,
        invitation._tokens(),  # pyright: ignore[reportPrivateUsage]
        "invites",
        invitation.SUBJECT,
        "invites",
        "invite",
        "invited",
        invitation.OBJECT,
    )
    analyzer = QuotationAnalyzer(case)
    install_ingestion_fixtures(monkeypatch, analyzer=analyzer, event_verb=case.trigger)
    journey = Journey(tmp_path)
    journey.prepare()

    def parser(_config: DoclingPdfParserConfig) -> QuotationPdfParser:
        return QuotationPdfParser(case.source)

    monkeypatch.setattr(ingestion_workflow, "DoclingPdfParser", parser)
    stderr = StringIO()
    ingest = run_ingestion_workflow(
        config_path=journey.config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/community-invitation",
        stdout=StringIO(),
        stderr=stderr,
    )
    assert ingest.ingestion_code == 0, stderr.getvalue()
    assert ingest.ingestion_run_id is not None
    journey.run_id = ingest.ingestion_run_id
    for record in ingest.composition_records:
        journey.event_id = record.event_id
        packet = journey.packet()
        if packet.source_text[packet.trigger_start : packet.trigger_end] == case.trigger:
            break
    else:
        pytest.fail(f"The fixture did not generate the invitation Event: {stderr.getvalue()}")

    assert packet.continued_quote is None
    assert packet.relation_label == case.relation_label
    assert packet.subject_text == case.subject
    assert packet.object_text == case.complement
    assert packet.time_qualifier_text is None
    assert packet.candidates[0].exact_text == case.subject

    review = journey.decide(packet, predicate=case.predicate)
    result = journey.recompose()

    assert review.subject_identity_id is not None
    assert result.assertion is not None
    assert result.assertion.subject_entity_id == review.subject_identity_id
    assert result.assertion.subject_value is None
    assert result.assertion.predicate == case.predicate
    assert result.assertion.object_value == case.complement
    assert result.assertion.attribution_basis is AttributionBasis.DIRECT_DOCUMENT
    with sqlite_ledger_transaction(journey.ledger) as repository:
        assert repository.list_assertions() == ()
        proposals = tuple(
            change
            for change in repository.list_proposed_changes()
            if change.proposed_json.get("record_type") == "Assertion"
        )
        assert len(proposals) == 1
        proposed = proposals[0].proposed_json["record"]
        assert isinstance(proposed, dict)
        assert proposed["subject_entity_id"] == review.subject_identity_id
        assert proposed["subject_value"] is None
        assert proposed["relation_label"] == case.predicate
        assert proposed["object_value"] == case.complement
        assert proposed["attribution_basis"] == "direct_document"
