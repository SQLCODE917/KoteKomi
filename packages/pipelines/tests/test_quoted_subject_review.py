"""The source-exact later quotation through the real operator review and ledger."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from io import StringIO
from pathlib import Path

import pytest
from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_adapters.docling_pdf_parser import DoclingPdfParserConfig
from kotekomi_application import (
    EventCompositionStatus,
    EventConstructionReviewError,
    LinguisticAnalysis,
    LinguisticAnalysisInput,
    LinguisticToken,
    PdfParseInput,
    PdfParseResult,
    ReviewProposedChangeInput,
    UniversalPartOfSpeech,
    edit_proposed_change,
)
from kotekomi_application.quoted_subject_review import QuotedSubjectDecision
from kotekomi_domain import (
    Actor,
    AttributionBasis,
    EvidenceTarget,
    IdentityOccurrence,
    IdentityOccurrenceKind,
    ProvenanceActivity,
    RepresentationAnalyzability,
    SourceAuthority,
)
from kotekomi_pipelines import cli
from kotekomi_pipelines.event_review_workflow import record_review_decision
from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow
from pydantic_core import to_jsonable_python

from packages.adapters.tests.test_pdf_production_path import (
    FixturePdfParser,
    _representation_bundle,
)
from packages.application.tests.test_continued_quoted_statement import (
    OBJECT,
    SOURCE,
    SUBJECT,
    _tokens,
)
from packages.pipelines.tests.support.operator_journey_fixtures import (
    PDF_FIXTURE,
    ChosenAnalyzer,
    install_ingestion_fixtures,
)
from packages.pipelines.tests.test_operator_journey import NOW, Journey


class QuotationAnalyzer(ChosenAnalyzer):
    """Fixed dependencies for the same source used by the Application regression."""

    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        offset = SOURCE.find(request.source_text)
        if offset < 0:
            return super().analyze(request)
        tokens = tuple(
            token
            for token in _tokens()
            if offset <= token.start < token.end <= offset + len(request.source_text)
        )
        if not tokens:
            return super().analyze(request)
        ids = {t.token_id: f"t{i}" for i, t in enumerate(tokens, 1)}
        sentences = {
            sentence: f"s{i}"
            for i, sentence in enumerate(dict.fromkeys(t.sentence_id for t in tokens), 1)
        }
        return LinguisticAnalysis(
            hashlib.sha256(request.source_text.encode()).hexdigest(),
            "quotation-fixture",
            "quotation-fixture",
            "1",
            "f" * 64,
            tuple(
                LinguisticToken(
                    token_id=ids[t.token_id],
                    sentence_id=sentences[t.sentence_id],
                    text=t.text,
                    start=t.start - offset,
                    end=t.end - offset,
                    lemma=t.lemma,
                    part_of_speech=UniversalPartOfSpeech(t.part_of_speech),
                    dependency_relation=t.dependency_relation,
                    head_token_id=ids.get(t.head_token_id) if t.head_token_id else None,
                )
                for t in tokens
            ),
        )


class QuotationPdfParser(FixturePdfParser):
    """Supply the captured paragraph at the PDF adapter port."""

    def parse(self, parse_input: PdfParseInput) -> PdfParseResult:
        return replace(
            super().parse(parse_input),
            representation_bundle=_representation_bundle(
                parse_input,
                analyzability=RepresentationAnalyzability.ACCEPTABLE,
                document_id=parse_input.document.id,
                text=SOURCE,
            ),
        )


def test_reviewed_quotation_carries_value_and_speaker_into_pending_proposal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install_ingestion_fixtures(monkeypatch, analyzer=QuotationAnalyzer(), event_verb="build")
    journey = Journey(tmp_path)
    journey.prepare()

    def parser(_config: DoclingPdfParserConfig) -> QuotationPdfParser:
        return QuotationPdfParser()

    monkeypatch.setattr(cli, "DoclingPdfParser", parser)
    stderr = StringIO()
    ingest = run_ingestion_workflow(
        config_path=journey.config,
        source_file_path=PDF_FIXTURE,
        analyzer=QuotationAnalyzer(),
        source_url="https://example.test/quotation",
        stdout=StringIO(),
        stderr=stderr,
    )
    assert ingest.ingestion_code == 0, stderr.getvalue()
    assert ingest.ingestion_run_id is not None
    journey.run_id = ingest.ingestion_run_id
    for record in ingest.composition_records:
        journey.event_id = record.event_id
        packet = journey.packet()
        if packet.relation_label == "build":
            break
    else:
        pytest.fail(f"The fixture did not generate a build Event: {stderr.getvalue()}")

    quote = packet.continued_quote
    assert quote is not None
    raw = json.loads(json.dumps(to_jsonable_python(packet)))
    for role in ("speaker", "carrier", "continuation"):
        span = raw["continued_quote"][role]
        assert raw["source_text"][span["start"] : span["end"]] == span["text"]
    assert raw["quoted_reporter_occurrence_ids"] == []
    assert quote.speaker.text == "Jamie Gade"
    assert packet.subject_text == SUBJECT
    assert packet.object_text == OBJECT
    assert packet.time_qualifier_text is None
    assert packet.subject_start is not None
    speaker_target = EvidenceTarget(
        id="etg_quoted_speaker",
        source_id=packet.source_id,
        document_id=packet.document_id,
        representation_id=packet.representation_id,
        text_view_id=packet.text_view_id,
        text_view_digest=packet.text_view_digest,
        start_char=packet.node_start_char + quote.speaker.start,
        end_char=packet.node_start_char + quote.speaker.end,
        exact_text=quote.speaker.text,
        normalization_policy="utf8_identity_v1",
        node_ids=(packet.paragraph_node_id,),
    )
    decision = QuotedSubjectDecision(
        text=SUBJECT,
        start=packet.subject_start,
        reporter_occurrence_id="ioc_jamie_gade",
        predicate="build_upon",
        source_authority=SourceAuthority.SECONDARY,
        reviewer="operator",
    )

    def decide(choice: QuotedSubjectDecision = decision):
        return record_review_decision(
            ledger_path=journey.ledger,
            archive_path=journey.archive,
            ingestion_run_id=journey.run_id,
            event_id=journey.event_id,
            decision=choice,
            now=NOW,
        )

    with pytest.raises(EventConstructionReviewError, match="accepted occurrence"):
        decide()
    with sqlite_ledger_transaction(journey.ledger) as repository:
        repository.save_actor(Actor(id="act_jamie_gade", name="Jamie Gade"))
        repository.save_evidence_target(speaker_target)
        repository.save_provenance_activity(
            ProvenanceActivity(
                id="prv_reviewed_speaker",
                activity_type="fixture_accepted_speaker",
                agent="operator",
                occurred_at=NOW,
            )
        )
        repository.save_identity_occurrence(
            IdentityOccurrence(
                id="ioc_jamie_gade",
                identity_id="act_jamie_gade",
                evidence_target_id=speaker_target.id,
                identity_kind=IdentityOccurrenceKind.ACTOR,
                provenance_activity_id="prv_reviewed_speaker",
            )
        )
    assert (
        cli.main(
            [
                "--config",
                str(journey.config),
                "review",
                "decide",
                "--run",
                journey.run_id,
                "--event",
                journey.event_id,
                "--candidate-text",
                SUBJECT,
                "--candidate-start",
                str(packet.subject_start),
                "--reporter-occurrence",
                decision.reporter_occurrence_id,
                "--predicate",
                "build_upon",
                "--assertion-type",
                "reported_observation",
                "--source-authority",
                "secondary",
                "--attribution-basis",
                "quoted_statement",
                "--reviewer",
                "operator",
            ]
        )
        == 0
    )
    cli_review = json.loads(capsys.readouterr().out)
    review = decide()
    assert cli_review["id"] == review.id
    with pytest.raises(EventConstructionReviewError, match="exact offered quoted subject"):
        decide(replace(decision, start=decision.start + 1))
    with pytest.raises(EventConstructionReviewError, match="accepted occurrence"):
        decide(replace(decision, reporter_occurrence_id="ioc_unreviewed"))
    assert decide() == review
    assert journey.packet().existing_review_id == review.id
    assert review.subject_identity_id is None
    assert review.quoted_subject_value == SUBJECT
    result = journey.recompose()
    assert result.status is EventCompositionStatus.COMPOSED, result.hold_reason
    assert result.assertion is not None
    assert result.assertion.subject_value == SUBJECT
    assert result.assertion.object_value == OBJECT
    assert result.assertion.attributed_to_id == "act_jamie_gade"
    assert result.assertion.attribution_basis is AttributionBasis.QUOTED_STATEMENT
    assert result.assertion.qualifiers["quoted_value_review_id"] == review.id
    assert journey.recompose().assertion == result.assertion
    with sqlite_ledger_transaction(journey.ledger) as repository:
        assert repository.list_assertions() == ()
        (proposal,) = (
            change
            for change in repository.list_proposed_changes()
            if change.proposed_json.get("record_type") == "Assertion"
        )
        edited = result.assertion.model_dump(mode="json")
        edited["attributed_to_id"] = "act_another_speaker"
        approval = ReviewProposedChangeInput(
            proposal.id,
            "operator",
            NOW,
            canonical_predicate="build_upon",
            accepted_record_json=edited,
        )
        with pytest.raises(ValueError, match="differs from its review"):
            edit_proposed_change(approval, repository)
        edited["attributed_to_id"] = "act_jamie_gade"
        edited["qualifiers"] = {
            key: value
            for key, value in result.assertion.qualifiers.items()
            if key != "quoted_value_review_id"
        }
        with pytest.raises(ValueError, match="remove the quoted value review"):
            edit_proposed_change(approval, repository)
        assert repository.list_assertions() == ()
