"""The source-exact later quotation through the real operator review and ledger."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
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
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.quoted_subject_review import QuotedSubjectDecision
from kotekomi_domain import (
    Actor,
    AttributionBasis,
    EvidenceTarget,
    IdentityOccurrence,
    IdentityOccurrenceKind,
    Organization,
    ProvenanceActivity,
    RepresentationAnalyzability,
    SourceAuthority,
)
from kotekomi_pipelines import cli
from kotekomi_pipelines.event_review_workflow import record_review_decision
from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow

from packages.adapters.tests.test_pdf_production_path import (
    FixturePdfParser,
    _representation_bundle,
)
from packages.application.tests import test_continued_quoted_statement as build
from packages.application.tests import test_quoted_collaboration_statement as collaboration
from packages.application.tests import test_quoted_plan_description as plan
from packages.pipelines.tests.support.operator_journey_fixtures import (
    PDF_FIXTURE,
    ChosenAnalyzer,
    install_ingestion_fixtures,
)
from packages.pipelines.tests.test_operator_journey import NOW, Journey


@dataclass(frozen=True)
class Quotation:
    source: str
    tokens: tuple[EventEntityLinguisticToken, ...]
    trigger: str
    subject: str
    relation_text: str
    relation_label: str
    predicate: str
    complement: str


class QuotationAnalyzer(ChosenAnalyzer):
    """Fixed dependencies for the same source used by the Application regression."""

    def __init__(self, case: Quotation) -> None:
        self.case = case

    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        offset = self.case.source.find(request.source_text)
        if offset < 0:
            return super().analyze(request)
        tokens = tuple(
            token
            for token in self.case.tokens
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

    def __init__(self, source: str) -> None:
        super().__init__()
        self.source = source

    def parse(self, parse_input: PdfParseInput) -> PdfParseResult:
        return replace(
            super().parse(parse_input),
            representation_bundle=_representation_bundle(
                parse_input,
                analyzability=RepresentationAnalyzability.ACCEPTABLE,
                document_id=parse_input.document.id,
                text=self.source,
            ),
        )


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            Quotation(
                build.SOURCE,
                build._tokens(),
                "build",
                build.SUBJECT,
                "build",
                "build",
                "build_upon",
                build.OBJECT,
            ),
            id="build-upon",
        ),
        pytest.param(
            Quotation(
                plan.SOURCE,
                plan._tokens(),
                "harnessing",
                plan.SUBJECT,
                "is",
                "be",
                "be",
                plan.OBJECT,
            ),
            id="plan-description",
        ),
        pytest.param(
            Quotation(
                collaboration.SOURCE,
                collaboration._tokens(),  # pyright: ignore[reportPrivateUsage]
                "step",
                collaboration.SUBJECT,
                "is",
                "be",
                "be",
                collaboration.OBJECT,
            ),
            id="collaboration-statement",
        ),
    ],
)
def test_reviewed_quotation_carries_value_and_speaker_into_pending_proposal(
    case: Quotation,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_ingestion_fixtures(
        monkeypatch, analyzer=QuotationAnalyzer(case), event_verb=case.trigger
    )
    journey = Journey(tmp_path)
    journey.prepare()

    def parser(_config: DoclingPdfParserConfig) -> QuotationPdfParser:
        return QuotationPdfParser(case.source)

    monkeypatch.setattr(cli, "DoclingPdfParser", parser)
    stderr = StringIO()
    ingest = run_ingestion_workflow(
        config_path=journey.config,
        source_file_path=PDF_FIXTURE,
        analyzer=QuotationAnalyzer(case),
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
        if packet.source_text[packet.trigger_start : packet.trigger_end] == case.trigger:
            break
    else:
        pytest.fail(f"The fixture did not generate a {case.trigger} Event: {stderr.getvalue()}")

    quote = packet.continued_quote
    assert quote is not None
    assert quote.speaker.text == "Jamie Gade"
    assert packet.subject_text == case.subject
    assert packet.object_text == case.complement
    assert packet.time_qualifier_text is None
    assert packet.subject_start is not None
    # Start with a fixture-only accepted occurrence at the captured name.
    speaker_start = case.source.index("Jamie Gade")
    assert quote.speaker.start == speaker_start
    assert quote.speaker.end == speaker_start + len("Jamie Gade")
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
        text=case.subject,
        start=packet.subject_start,
        reporter_occurrence_id="ioc_jamie_gade",
        predicate=case.predicate,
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
        if case.trigger == "build":
            # An accepted Organization in the carrier is distinct from its quoted speaker.
            name = "Social Determinants of Health"
            start = packet.node_start_char + case.source.index(name)
            repository.save_organization(Organization(id="org_health_program", name=name))
            repository.save_evidence_target(
                speaker_target.model_copy(
                    update={
                        "id": "etg_carrier_organization",
                        "start_char": start,
                        "end_char": start + len(name),
                        "exact_text": name,
                    }
                )
            )
            repository.save_identity_occurrence(
                IdentityOccurrence(
                    id="ioc_health_program",
                    identity_id="org_health_program",
                    evidence_target_id="etg_carrier_organization",
                    identity_kind=IdentityOccurrenceKind.ORGANIZATION,
                    provenance_activity_id="prv_reviewed_speaker",
                )
            )
    base = ["--config", str(journey.config), "review"]
    event = ["--run", journey.run_id, "--event", journey.event_id]
    assert cli.main(base + ["event-packet"] + event) == 0
    offered = json.loads(capsys.readouterr().out)
    assert offered["trigger"]["text"] == case.trigger
    assert offered["quoted_reporter_occurrence_ids"] == [decision.reporter_occurrence_id]
    assert (
        cli.main(
            base
            + ["decide"]
            + event
            + [
                "--candidate-text",
                offered["subject"]["text"],
                "--candidate-start",
                str(offered["subject"]["start"]),
                "--reporter-occurrence",
                decision.reporter_occurrence_id,
                "--predicate",
                case.predicate,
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
    assert cli.main(base + ["recompose"] + event) == 0
    composed = json.loads(capsys.readouterr().out)
    assert composed["status"] == "composed", composed
    assert composed["hold_reason"] is None
    assert composed["assertion_id"]
    assert composed["assertion_status"] == "proposed"
    assert composed["predicate"] == case.predicate
    assert offered["relation_label"] == case.relation_label
    with sqlite_ledger_transaction(journey.ledger) as repository:
        assert repository.list_assertions() == ()
        (proposal,) = (
            change
            for change in repository.list_proposed_changes()
            if change.proposed_json.get("stable_label") == composed["assertion_id"]
        )
        assert proposal.review_status.value == "pending"
        assert proposal.proposed_json["record_type"] == "Assertion"
        record = proposal.proposed_json["record"]
        assert isinstance(record, dict)
        assert record["id"] == composed["assertion_id"]
        assert record["subject_value"] == case.subject
        assert record["relation_label"] == case.predicate
        assert record["object_value"] == case.complement
        assert record["attributed_to_id"] == "act_jamie_gade"
        assert record["attribution_basis"] == "quoted_statement"
        review = repository.get_event_construction_review(cli_review["id"])
        assert review is not None and review.quoted_reporter is not None
        assert review.quoted_reporter.occurrence_id == decision.reporter_occurrence_id
        assert (
            repository.get_evidence_target(review.quoted_reporter.evidence_target_id)
            == speaker_target
        )
        assert record["evidence_target_ids"] == [review.statement_evidence_target_id]
        target = repository.get_evidence_target(review.statement_evidence_target_id)
        assert target is not None
        statement = f"{case.subject} {case.relation_text} {case.complement}"
        assert target.exact_text == statement
        assert target.start_char == packet.node_start_char + case.source.index(statement)
        assert target.end_char == target.start_char + len(statement)
        assert target.text_view_id == packet.text_view_id
        assert target.text_view_digest == packet.text_view_digest
        assert target.source_id == packet.source_id
        assert target.document_id == packet.document_id
        assert target.representation_id == packet.representation_id
        activity = repository.get_provenance_activity(review.provenance_activity_id)
        assert activity is not None
        assert activity.input_ids == (decision.reporter_occurrence_id, speaker_target.id)
        assert review.id in activity.output_ids
    with pytest.raises(EventConstructionReviewError, match="exact offered quoted subject"):
        decide(replace(decision, start=decision.start + 1))
    with pytest.raises(EventConstructionReviewError, match="accepted occurrence"):
        decide(replace(decision, reporter_occurrence_id="ioc_unreviewed"))
    assert decide() == review
    assert journey.packet().existing_review_id == review.id
    assert review.subject_identity_id is None
    assert review.quoted_subject_value == case.subject
    result = journey.recompose()
    assert result.status is EventCompositionStatus.COMPOSED, result.hold_reason
    assert result.assertion is not None
    assert result.assertion.subject_value == case.subject
    assert result.assertion.object_value == case.complement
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
            canonical_predicate=case.predicate,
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
