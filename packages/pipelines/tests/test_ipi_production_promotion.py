"""Captured-input review regressions; no ingestion, model calls, or accuracy claim.

Only captured ingestion records seed the disposable Ledger and Archive.
Review prerequisites and composition outcomes come from the supported workflow.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from kotekomi_adapters import LocalArchiveStore, SQLiteLedgerInitializer, sqlite_ledger_transaction
from kotekomi_adapters.composition_outcome_store import CompositionOutcomeStore
from kotekomi_application import (
    EventCompositionStatus,
    EventConstructionDecisionInput,
    EventReviewPacket,
)
from kotekomi_application.composition_inspection import composition_inspection_records
from kotekomi_application.document_entity_reconciliation import (
    GRAPH_IDENTITY_RECONCILIATION_POLICY_ID,
)
from kotekomi_application.evidence_targets import validate_evidence_target_record
from kotekomi_application.hybrid_document_orchestration import (
    IngestionParagraphCheckpoint,
    VerifiedInspectionCoverage,
    hybrid_document_coverage_report_from_bytes,
    hybrid_paragraph_receipt_from_bytes,
    load_hybrid_pipeline_policy_manifest,
    validate_hybrid_paragraph_receipt,
)
from kotekomi_application.hybrid_mention_interpretation import HybridExtractionPreview
from kotekomi_application.ingestion_inspection import ParagraphSnapshot, build_profile
from kotekomi_application.ingestion_inspection_reader import load_run_inspection_paragraphs
from kotekomi_domain import (
    AnalysisPlanArtifact,
    AnalysisRun,
    AssertionType,
    AttributionBasis,
    Document,
    DocumentRepresentationBundle,
    EventConstructionReview,
    EvidenceTarget,
    EvidenceValidationAttempt,
    IdentityOccurrenceKind,
    IngestionChangeSet,
    IngestionRun,
    IngestionRunStatus,
    ProcessingTaskFingerprint,
    ProposedChange,
    ProvenanceActivity,
    RawBlob,
    Source,
    SourceAuthority,
)
from kotekomi_pipelines.replay_reader.live import create_inspection_session
from kotekomi_pipelines.replay_reader.transport import load_paragraph_inputs

from packages.pipelines.tests.test_operator_journey import NOW, Journey

FIXTURE = Path(__file__).parent / "fixtures" / "ipi_promotion"
RUN = "igr_c4b8a09978114e49bb63e8c7df73a005"
AUTHORIZATION_OBJECT = (
    "its  workers  to  use  commercial  artificial  intelligence  systems,  including "
    "Anthropic's  Claude,  until  May  2025"
)
CASES = (
    ("agreement", "Anthropic", "with the AI Safety Institute", "In the Biden administration"),
    ("participated", "Anthropic", "in a nuclear information safety evaluation", None),
    ("partnered", "Anthropic", "with Palantir and Amazon Web Services", "By November 2024"),
    (
        "announced",
        "Anthropic",
        "that it would allow national security customers to use Claude Gov.",
        "The following month",
    ),
    ("authorized", "The Department of Homeland Security", AUTHORIZATION_OBJECT, None),
    (
        "established",
        "The  Department  of  Defense",
        "a  policy  on  the  use  of  artificial intelligence",
        "in  2012",
    ),
    ("criticized", "Amodei", "Trump's approach to export restrictions on semiconductors", None),
    ("integrated", "the Trump administration", "Anthropic's services", "Prior to the dispute"),
)


def _seed_capture(journey: Journey, *, overlay: Path | None = None) -> None:
    """Load declared Domain Core records through SQLite's typed fixture methods."""
    data: dict[str, list[dict[str, Any]]] = json.loads((FIXTURE / "ledger.json").read_text())
    if overlay is not None:
        extra: dict[str, list[dict[str, Any]]] = json.loads((overlay / "ledger.json").read_text())
        assert set(extra) == {
            "EvidenceTarget",
            "EvidenceValidationAttempt",
            "ProposedChange",
            "IngestionChangeSet",
            "IngestionRun",
        }
        for kind, rows in extra.items():
            if kind in {"IngestionChangeSet", "IngestionRun"}:
                data[kind] = rows
            else:
                existing = {row["id"]: row for row in data[kind]}
                for row in rows:
                    assert row["id"] not in existing or existing[row["id"]] == row
                    existing[row["id"]] = row
                data[kind] = list(existing.values())
    assert set(data) == {
        "Source",
        "Document",
        "ProvenanceActivity",
        "DocumentRepresentationBundle",
        "EvidenceTarget",
        "EvidenceValidationAttempt",
        "AnalysisRun",
        "AnalysisPlanArtifact",
        "IngestionRun",
        "IngestionChangeSet",
        "ProposedChange",
        "ProcessingTaskFingerprint",
        "RawBlob",
    }
    journey.state.mkdir()
    shutil.copytree(FIXTURE / "archive", journey.archive)
    shutil.copytree(FIXTURE / "token-artifacts", journey.state / "token-artifacts")
    if overlay is not None:
        shutil.copytree(overlay / "archive", journey.archive, dirs_exist_ok=True)
        shutil.copytree(
            overlay / "token-artifacts", journey.state / "token-artifacts", dirs_exist_ok=True
        )
    SQLiteLedgerInitializer(journey.ledger).initialize()
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        for row in data["ProvenanceActivity"]:
            ledger.save_provenance_activity(ProvenanceActivity.model_validate_json(json.dumps(row)))
        for row in data["Source"]:
            ledger.save_source(Source.model_validate_json(json.dumps(row)))
        for row in data["Document"]:
            ledger.save_document(Document.model_validate_json(json.dumps(row)))
        for row in data["RawBlob"]:
            blob = RawBlob.model_validate_json(json.dumps(row))
            raw = (journey.archive / blob.storage_locator).read_bytes()
            assert len(raw) == blob.byte_length
            assert hashlib.sha256(raw).hexdigest() == blob.digest
            ledger.save_raw_blob(blob)
        for row in data["ProcessingTaskFingerprint"]:
            ledger.ensure_processing_task_fingerprint(
                ProcessingTaskFingerprint.model_validate_json(json.dumps(row))
            )
        for row in data["DocumentRepresentationBundle"]:
            ledger.commit_document_representation_bundle(
                DocumentRepresentationBundle.model_validate_json(json.dumps(row))
            )
        for row in data["EvidenceTarget"]:
            target = EvidenceTarget.model_validate_json(json.dumps(row))
            validate_evidence_target_record(target, ledger)
            ledger.save_evidence_target(target)
        for row in data["EvidenceValidationAttempt"]:
            ledger.save_evidence_validation_attempt(
                EvidenceValidationAttempt.model_validate_json(json.dumps(row))
            )
        for row in data["AnalysisPlanArtifact"]:
            ledger.save_analysis_plan_artifact(
                AnalysisPlanArtifact.model_validate_json(json.dumps(row))
            )
        for row in data["AnalysisRun"]:
            ledger.save_analysis_run(AnalysisRun.model_validate_json(json.dumps(row)))
        for row in data["ProposedChange"]:
            ledger.save_proposed_change(ProposedChange.model_validate_json(json.dumps(row)))
        terminal = IngestionRun.model_validate_json(json.dumps(data["IngestionRun"][0]))
        running = IngestionRun(
            id=terminal.id,
            requested_path=terminal.requested_path,
            display_filename=terminal.display_filename,
            requested_source_url=terminal.requested_source_url,
            status=IngestionRunStatus.RUNNING,
            started_at=terminal.started_at,
        )
        ledger.create_ingestion_run(running)
        for row in data["IngestionChangeSet"]:
            ledger.save_ingestion_change_set(
                IngestionChangeSet.model_validate_json(json.dumps(row))
            )
        assert ledger.complete_ingestion_run_if_running(terminal)
        assert ledger.list_identity_occurrences() == ()
        assert ledger.list_event_construction_reviews() == ()
        assert ledger.list_assertions() == ()
    assert not (journey.state / "composition-outcomes").exists()
    journey.run_id = RUN


@pytest.mark.parametrize(
    "fault", ["orphan_raw", "current_run", "committed_checkpoint", "fabricated_scope"]
)
def test_legacy_reduced_capture_cannot_hide_partial_or_required_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    journey = Journey(tmp_path)
    _seed_capture(journey)
    archive = LocalArchiveStore(journey.archive)
    paragraphs = load_paragraph_inputs(journey.ledger, journey.archive, ingestion_run_id=RUN)
    paragraph = paragraphs[0]
    preview = paragraph.stage_outputs["hp1_mentions"]
    assert isinstance(preview, HybridExtractionPreview) and preview.model_run_ids
    context = paragraph.context
    assert context is not None and context.receipt_id is not None

    with sqlite_ledger_transaction(journey.ledger, create=False) as ledger:
        run = ledger.get_ingestion_run(RUN)
        assert run is not None and run.document_reconciliation_policy_id is None
        assert not ledger.list_ingestion_paragraph_checkpoints(RUN)
        assert all(ledger.get_model_run(run_id) is None for run_id in preview.model_run_ids)
        if fault == "orphan_raw":
            # A reduced capture must never silently discard present execution evidence.
            raw = b"unbound synthetic raw payload"
            archive.put_model_run_output(
                preview.model_run_ids[0], raw, hashlib.sha256(raw).hexdigest()
            )
        elif fault == "current_run":
            # No checkpoint or execution assembly can be omitted by a current closure.
            current = run.model_copy(
                update={
                    "document_reconciliation_policy_id": GRAPH_IDENTITY_RECONCILIATION_POLICY_ID
                }
            )

            def current_run(record_id: str) -> IngestionRun | None:
                return current if record_id == RUN else None

            monkeypatch.setattr(ledger, "get_ingestion_run", current_run)
        elif fault == "fabricated_scope":
            # Direct typed callers cannot invent a legacy Run/ChangeSet authority.
            assert run.ingestion_change_set_id is not None
            change_set = ledger.get_ingestion_change_set(run.ingestion_change_set_id)
            assert change_set is not None
            report_id = archive.find_hybrid_document_coverage_report_by_sha256(
                change_set.coverage_report_digest
            )
            assert report_id is not None
            report = hybrid_document_coverage_report_from_bytes(
                archive.read_hybrid_document_coverage_report(report_id)
            )
            receipt = hybrid_paragraph_receipt_from_bytes(
                archive.read_hybrid_paragraph_receipt(context.receipt_id)
            )
            manifest = load_hybrid_pipeline_policy_manifest(report.policy_manifest_id, archive)
            work = next(
                item
                for item in manifest.work_items
                if item.paragraph_node_id == paragraph.paragraph_node_id
            )
            forged_run = run.model_copy(update={"id": "igr_fabricated"})
            forged_change = change_set.model_copy(update={"ingestion_run_id": forged_run.id})
            with pytest.raises(ValueError, match="Static HP1 evidence differs"):
                validate_hybrid_paragraph_receipt(
                    receipt,
                    manifest,
                    work,
                    ledger,
                    archive,
                    inspection_scope=VerifiedInspectionCoverage(forged_run, forged_change, report),
                )
            return
        else:
            # Scope-only inspection does not authorize a committed receipt with missing execution.
            receipt = archive.read_hybrid_paragraph_receipt(context.receipt_id)
            checkpoint = IngestionParagraphCheckpoint(
                RUN,
                paragraph.ordinal,
                paragraph.paragraph_node_id,
                context.receipt_id,
                hashlib.sha256(receipt).hexdigest(),
            )

            def committed_prefix(run_id: str) -> tuple[IngestionParagraphCheckpoint, ...]:
                return (checkpoint,) if run_id == RUN else ()

            monkeypatch.setattr(ledger, "list_ingestion_paragraph_checkpoints", committed_prefix)
        with pytest.raises(ValueError, match="Static HP1 evidence differs"):
            load_run_inspection_paragraphs(RUN, str(journey.state), ledger, archive)


@dataclass(frozen=True)
class _CapturedEventInput:
    state: Path
    event_ids: dict[str, tuple[str, ...]]


@pytest.fixture(scope="module")
def captured_event_input(tmp_path_factory: pytest.TempPathFactory) -> _CapturedEventInput:
    capture = Journey(tmp_path_factory.mktemp("ipi-captured-event-input"))
    _seed_capture(capture)
    paragraphs = load_paragraph_inputs(capture.ledger, capture.archive, ingestion_run_id=RUN)
    matches: dict[str, list[str]] = {}
    for paragraph in paragraphs:
        profile = build_profile(
            text=paragraph.text,
            representation_id=paragraph.representation_id,
            paragraph_node_id=paragraph.paragraph_node_id,
            node_start_char=paragraph.node_start_char,
            stage_outputs=paragraph.stage_outputs,
            bundle=paragraph.bundle,
        )
        for event in profile.events:
            matches.setdefault(event.trigger_span.text, []).append(event.event_id)

    return _CapturedEventInput(
        capture.state, {trigger: tuple(ids) for trigger, ids in matches.items()}
    )


def _journey(tmp_path: Path, trigger: str, captured: _CapturedEventInput) -> Journey:
    journey = Journey(tmp_path)
    shutil.copytree(captured.state, journey.state)
    journey.run_id = RUN
    ids = captured.event_ids.get(trigger, ())
    assert len(ids) == 1, (trigger, ids)
    journey.event_id = ids[0]
    return journey


def _decide(journey: Journey, predicate: str, packet: EventReviewPacket) -> EventConstructionReview:
    from kotekomi_pipelines.event_review_workflow import record_review_decision

    candidate_text = {
        "announced": "Anthropic",
        "partnered": "Anthropic",
        "agreement": "Anthropic",
        "participated": "Anthropic",
        "established": "Department  of  Defense",
        "criticized": "Amodei",
        "integrated": "Trump administration",
        "authorized": "Department of Homeland Security",
    }[predicate]
    candidate = next(
        candidate
        for candidate in packet.candidates
        if candidate.exact_text == candidate_text
        and (candidate_text != "Anthropic" or candidate.start == packet.subject_start)
    )
    return record_review_decision(
        ledger_path=journey.ledger,
        archive_path=journey.archive,
        ingestion_run_id=RUN,
        event_id=journey.event_id,
        now=NOW,
        decision=EventConstructionDecisionInput(
            candidate_start=candidate.start,
            candidate_end=candidate.end,
            exact_text=candidate.exact_text,
            identity_kind=IdentityOccurrenceKind.ACTOR
            if predicate == "criticized"
            else IdentityOccurrenceKind.ORGANIZATION,
            identity_decision="new_identity",
            existing_identity_id=None,
            identity_name="Anthropic" if candidate_text == "Anthropic" else candidate.identity_name,
            predicate=predicate,
            assertion_type=AssertionType.REPORTED_OBSERVATION,
            source_authority=SourceAuthority.SECONDARY,
            attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
            reviewer="captured-input-regression",
        ),
    )


def _overlay_capture_token(
    journey: Journey, *, token_id: str, dependency_relation: str, head_token_id: str
) -> None:
    """Rewrite one disposable capture token to exercise a focused boundary shape."""
    path = journey.state / "token-artifacts" / "nod_f1e64380625a2f2c533fc277_0011.json"
    payload: dict[str, Any] = json.loads(path.read_text())
    token = next(item for item in payload["tokens"] if item["token_id"] == token_id)
    token["dependency_relation"] = dependency_relation
    token["head_token_id"] = head_token_id
    path.write_text(json.dumps(payload))


@pytest.mark.parametrize(("predicate", "subject", "object_text", "time"), CASES)
def test_captured_input_packet_to_replay(
    tmp_path: Path,
    captured_event_input: _CapturedEventInput,
    predicate: str,
    subject: str,
    object_text: str,
    time: str | None,
) -> None:
    journey = _journey(tmp_path, predicate, captured_event_input)
    packet = journey.packet()
    assert packet.subject_text == subject
    if predicate == "agreement":
        assert packet.hold_reason is None
        assert (packet.trigger_start, packet.trigger_end) == (287, 296)
        assert (packet.subject_start, packet.subject_end) == (262, 271)
        assert (packet.object_start, packet.object_end) == (297, 325)
        assert (packet.statement_start, packet.statement_end) == (233, 325)
        assert packet.source_text[233:325] == (
            "In the Biden administration, Anthropic had reached an agreement "
            "with the AI Safety Institute"
        )
        # A second leading oblique makes the time ambiguous without changing the selected parties.
        artifact = journey.state / "token-artifacts" / f"{packet.paragraph_node_id}.json"
        original = artifact.read_bytes()
        try:
            _overlay_capture_token(
                journey, token_id="t42", dependency_relation="obl", head_token_id="t45"
            )
            blocked = journey.packet()
        finally:
            artifact.write_bytes(original)
        assert blocked.hold_reason == "unsupported_time_place"
        assert blocked.time_qualifier_text is None
        assert (blocked.subject_start, blocked.subject_end) == (262, 271)
        assert (blocked.object_start, blocked.object_end) == (297, 325)
    if predicate == "participated":
        assert packet.hold_reason is None
        assert (packet.subject_start, packet.subject_end) == (262, 271)
        assert (packet.object_start, packet.object_end) == (347, 389)
        assert (packet.statement_start, packet.statement_end) == (262, 389)
        assert packet.source_text[packet.statement_start : packet.statement_end] == (
            "Anthropic had reached an agreement with the AI Safety Institute "
            "and had participated in a nuclear information safety evaluation"
        )
    if predicate == "partnered":
        assert packet.hold_reason is None
        assert (packet.subject_start, packet.subject_end) == (102, 111)
        assert (packet.object_start, packet.object_end) == (134, 171)
        assert (packet.statement_start, packet.statement_end) == (84, 171)
    if predicate == "announced":
        assert packet.hold_reason is None
        assert (packet.subject_start, packet.subject_end) == (817, 826)
        assert (packet.object_start, packet.object_end) == (837, 903)
        assert (packet.statement_start, packet.statement_end) == (796, 903)
    if predicate == "authorized":
        assert packet.event_id == "sge_988e0f4478a351967c708e3e"
        assert packet.hold_reason is None
        assert packet.object_completion is not None
        assert packet.object_completion.selected_object_range.text == "its  workers"
        assert (packet.object_start, packet.object_end) == (445, 564)
        assert (packet.statement_start, packet.statement_end) == (396, 564)
    assert packet.object_text == object_text
    assert packet.time_qualifier_text == time
    assert packet.accepted_identity_ids == ()
    if time is not None:
        assert packet.time_qualifier_start is not None and packet.time_qualifier_end is not None
        assert packet.source_text[packet.time_qualifier_start : packet.time_qualifier_end] == time
        assert packet.statement_start <= packet.time_qualifier_start
        assert packet.time_qualifier_end <= packet.statement_end
    review = _decide(journey, predicate, packet)
    assert _decide(journey, predicate, packet).id == review.id
    first = journey.recompose()
    assert first.status is EventCompositionStatus.COMPOSED
    assertion = first.assertion
    assert assertion is not None
    assert assertion.predicate == predicate
    assert assertion.subject_entity_id == review.subject_identity_id
    assert assertion.object_value == object_text
    assert assertion.qualifiers == {
        "polarity": "affirmed",
        "modality": "actual",
        **({"time": time} if time else {}),
        **({"predicate_phrase": "reached an agreement"} if predicate == "agreement" else {}),
        **({"partners": ["Palantir", "Amazon Web Services"]} if predicate == "partnered" else {}),
    }
    assert assertion.status.value == "proposed"
    assert (
        first.supporting_subject_span is not None and first.supporting_subject_span.text == subject
    )
    assert (
        first.supporting_object_span is not None
        and first.supporting_object_span.text == object_text
    )
    assert journey.recompose().assertion == assertion

    with sqlite_ledger_transaction(journey.ledger) as ledger:
        assert ledger.list_assertions() == ()
        if predicate in {"agreement", "participated", "partnered"}:
            assert assertion.object_entity_id is None
            assert len(ledger.list_identity_occurrences()) == 1
            assert (
                sum(
                    p.proposed_json.get("record_type") == "Assertion"
                    for p in ledger.list_proposed_changes()
                )
                == 1
            )
        if predicate == "agreement":
            # The normal review above owns the nominal proposition. Retained
            # token geometry also proves the actual nominal ownership rule
            # that the review context uses if both heads were retained.
            from kotekomi_application.nominal_predicate import supporting_verb_spans
            from kotekomi_pipelines.ingestion_token_artifact import load_ingestion_token_artifact

            artifact = load_ingestion_token_artifact(
                journey.state / "token-artifacts" / f"{packet.paragraph_node_id}.json",
                paragraph_text=packet.source_text,
            )
            verb, noun = (276, 283), (287, 296)
            assert supporting_verb_spans(
                artifact.tokens, packet.source_text, frozenset((verb, noun))
            ) == {verb}
            assert not supporting_verb_spans(artifact.tokens, packet.source_text, frozenset({verb}))
        if predicate in {"agreement", "participated", "partnered", "announced"}:
            assert review.subject_identity_id is not None
            organization = ledger.get_organization(review.subject_identity_id)
            assert organization is not None and organization.name == "Anthropic"
        proposals = [
            p
            for p in ledger.list_proposed_changes()
            if p.proposed_json.get("record_type") == "Assertion"
            and p.proposed_json.get("stable_label") == assertion.id
        ]
        assert len(proposals) == 1
        proposal = proposals[0]
        assert proposal.review_status.value == "pending"
        proposed: Any = proposal.proposed_json["record"]
        assert proposed["qualifiers"] == assertion.qualifiers
        assert proposed["object_value"] == object_text
        assert ledger.get_provenance_activity(review.provenance_activity_id) is not None
        for target_id in assertion.evidence_target_ids:
            target = ledger.get_evidence_target(target_id)
            assert target is not None
            validate_evidence_target_record(target, ledger)
            assert (
                target.exact_text
                == packet.source_text[packet.statement_start : packet.statement_end]
            )
            assert subject in target.exact_text and object_text in target.exact_text
            if time is not None:
                assert time in target.exact_text
    store = CompositionOutcomeStore(journey.state / "composition-outcomes")
    assert store.load(journey.event_id) == first
    annotations = store.annotations((journey.event_id,))
    assert annotations[0].assertion == assertion
    # Reload source records through the actual saved-replay boundary as well.
    paragraphs = load_paragraph_inputs(journey.ledger, journey.archive, ingestion_run_id=RUN)
    assert any(p.text == packet.source_text for p in paragraphs)

    snapshots: list[ParagraphSnapshot] = []
    session = create_inspection_session(journey.ledger, on_snapshot=snapshots.append)
    session.replay_stored(paragraphs, None, 0.0, Event())
    assert not session.presentation_failed
    records = [
        record
        for snapshot in snapshots
        for record in composition_inspection_records(snapshot.profile)
        if record.record_id == assertion.id
    ]
    assert records
    assert records[-1].data["object"] == object_text
    assert records[-1].data["qualifiers"] == assertion.qualifiers
    assert records[-1].data["proposals"] == [{"id": proposal.id, "review_status": "pending"}]


def test_disconnected_authorization_holds_to_saved_replay(
    tmp_path: Path, captured_event_input: _CapturedEventInput
) -> None:
    """A token inside the action attached elsewhere must prevent completion."""
    journey = _journey(tmp_path, "authorized", captured_event_input)
    _overlay_capture_token(
        journey, token_id="t76", dependency_relation="advmod", head_token_id="t71"
    )
    packet = journey.packet()

    assert packet.event_id == "sge_988e0f4478a351967c708e3e"
    assert packet.subject_text == "The Department of Homeland Security"
    assert packet.object_text == "its  workers"
    assert packet.time_qualifier_text is None
    assert set(packet.required_decisions) == {
        "identity",
        "predicate",
        "assertion_type",
        "source_authority",
        "attribution_basis",
    }
    assert packet.accepted_identity_ids == ()
    assert packet.hold_reason == "unsupported_predicate_complement"
    # The statement evidence explains the hold: the permitted action and its limit.
    assert packet.statement_start == 396
    assert packet.statement_end == 564
    statement = packet.source_text[packet.statement_start : packet.statement_end]
    assert statement.startswith("The Department of Homeland Security")
    assert "to  use  commercial  artificial  intelligence  systems" in statement
    assert "Anthropic's  Claude" in statement
    assert statement.endswith("until  May  2025")
    assert "[8]" not in statement and "[9]" not in statement

    review = _decide(journey, "authorized", packet)
    assert _decide(journey, "authorized", packet).id == review.id

    first = journey.recompose()
    assert first.status is EventCompositionStatus.HELD
    assert first.hold_reason == "unsupported_predicate_complement"
    assert first.assertion is None
    assert first.object_text is None
    assert first.supporting_object_span is None

    with sqlite_ledger_transaction(journey.ledger) as ledger:
        assert ledger.list_assertions() == ()
        assert not [
            change
            for change in ledger.list_proposed_changes()
            if change.proposed_json.get("record_type") == "Assertion"
        ]
        target = ledger.get_evidence_target(review.statement_evidence_target_id)
        assert target is not None
        validate_evidence_target_record(target, ledger)
        assert target.end_char == packet.node_start_char + 564
        assert target.exact_text == statement
        review_count = len(ledger.list_event_construction_reviews())
        target_count = len(ledger.list_evidence_targets())
        proposal_count = len(ledger.list_proposed_changes())

    retry = journey.recompose()
    assert retry == first
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        assert len(ledger.list_event_construction_reviews()) == review_count
        assert len(ledger.list_evidence_targets()) == target_count
        assert len(ledger.list_proposed_changes()) == proposal_count
        stored_review = ledger.get_event_construction_review_for_event(journey.event_id)
        assert stored_review is not None and stored_review.id == review.id
        assert ledger.list_assertions() == ()

    store = CompositionOutcomeStore(journey.state / "composition-outcomes")
    assert store.load(journey.event_id) == first
    annotation = store.annotations((journey.event_id,))[0]
    assert annotation.assertion is None
    assert annotation.hold_reason == "unsupported_predicate_complement"

    paragraphs = load_paragraph_inputs(journey.ledger, journey.archive, ingestion_run_id=RUN)
    snapshots: list[ParagraphSnapshot] = []
    session = create_inspection_session(journey.ledger, on_snapshot=snapshots.append)
    session.replay_stored(paragraphs, None, 0.0, Event())
    assert not session.presentation_failed
    records = [
        record
        for snapshot in snapshots
        for record in composition_inspection_records(snapshot.profile)
        if record.record_id == journey.event_id
    ]
    assert records
    assert records[-1].data["status"] == "held"
    assert records[-1].data["hold_reason"] == "unsupported_predicate_complement"
    assert records[-1].data.get("assertion_status") is None


def test_mixed_blocker_keeps_the_earlier_hold_authoritative(
    tmp_path: Path, captured_event_input: _CapturedEventInput
) -> None:
    """An unsupported trigger oblique remains authoritative over the new preview."""
    journey = _journey(tmp_path, "authorized", captured_event_input)
    _overlay_capture_token(journey, token_id="t64", dependency_relation="obl", head_token_id="t71")
    packet = journey.packet()

    assert packet.hold_reason == "unsupported_time_place"
    assert packet.object_text == "its  workers"
    assert packet.time_qualifier_text is None
    assert packet.statement_end == 564
    statement = packet.source_text[packet.statement_start : packet.statement_end]
    assert "to  use  commercial  artificial  intelligence  systems" in statement
    assert statement.endswith("until  May  2025")

    review = _decide(journey, "authorized", packet)
    assert review.identity_occurrence_id
    assert review.statement_evidence_target_id

    first = journey.recompose()
    assert first.status is EventCompositionStatus.HELD
    assert first.hold_reason == "unsupported_time_place"
    assert first.assertion is None

    readback = journey.packet()
    assert readback.hold_reason == "unsupported_time_place"
    assert readback.statement_end == 564
    assert readback.existing_review_id == review.id

    with sqlite_ledger_transaction(journey.ledger) as ledger:
        assert ledger.list_assertions() == ()
        assert not [
            change
            for change in ledger.list_proposed_changes()
            if change.proposed_json.get("record_type") == "Assertion"
        ]
        target = ledger.get_evidence_target(review.statement_evidence_target_id)
        assert target is not None
        validate_evidence_target_record(target, ledger)
        assert target.end_char == packet.node_start_char + 564

    store = CompositionOutcomeStore(journey.state / "composition-outcomes")
    assert store.load(journey.event_id) == first
    annotation = store.annotations((journey.event_id,))[0]
    assert annotation.assertion is None
    assert annotation.hold_reason == "unsupported_time_place"

    paragraphs = load_paragraph_inputs(journey.ledger, journey.archive, ingestion_run_id=RUN)
    snapshots: list[ParagraphSnapshot] = []
    session = create_inspection_session(journey.ledger, on_snapshot=snapshots.append)
    session.replay_stored(paragraphs, None, 0.0, Event())
    assert not session.presentation_failed
    records = [
        record
        for snapshot in snapshots
        for record in composition_inspection_records(snapshot.profile)
        if record.record_id == journey.event_id
    ]
    assert records
    assert records[-1].data["hold_reason"] == "unsupported_time_place"
    assert records[-1].data.get("assertion_status") is None


def test_indirect_object_selection_does_not_activate_the_governed_action_hold(
    tmp_path: Path,
    captured_event_input: _CapturedEventInput,
) -> None:
    """An indirect-object-only selection keeps the existing composition behavior."""
    journey = _journey(tmp_path, "authorized", captured_event_input)
    _overlay_capture_token(journey, token_id="t73", dependency_relation="iobj", head_token_id="t71")
    packet = journey.packet()

    assert packet.object_text == "its  workers"
    assert packet.hold_reason is None
    assert packet.time_qualifier_text is None
    assert packet.statement_end == 457

    _decide(journey, "authorized", packet)
    record = journey.recompose()
    assert record.status is EventCompositionStatus.COMPOSED
    assert record.assertion is not None
    assert record.assertion.object_value == "its  workers"
    assert record.assertion.qualifiers == {"polarity": "affirmed", "modality": "actual"}

    with sqlite_ledger_transaction(journey.ledger) as ledger:
        proposals = [
            change
            for change in ledger.list_proposed_changes()
            if change.proposed_json.get("record_type") == "Assertion"
        ]
        assert len(proposals) == 1


@pytest.mark.parametrize("failure_stage", ["decision", "proposal", "outcome"])
def test_captured_time_journey_preserves_transaction_failures(
    tmp_path: Path,
    captured_event_input: _CapturedEventInput,
    monkeypatch: pytest.MonkeyPatch,
    failure_stage: str,
) -> None:
    from kotekomi_adapters.sqlite_ledger import SQLiteLedgerRepository

    journey = _journey(tmp_path, "established", captured_event_input)
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        target_count = len(ledger.list_evidence_targets())
        proposal_ids = {p.id for p in ledger.list_proposed_changes()}
    packet = journey.packet()

    if failure_stage == "decision":

        def fail_review(self: Any, record: Any) -> None:
            raise OSError("injected review failure")

        with monkeypatch.context() as patch:
            patch.setattr(SQLiteLedgerRepository, "save_event_construction_review", fail_review)
            with pytest.raises(OSError, match="injected review failure"):
                _decide(journey, "established", packet)
        with sqlite_ledger_transaction(journey.ledger) as ledger:
            assert ledger.list_identity_occurrences() == ()
            assert ledger.list_event_construction_reviews() == ()
            assert len(ledger.list_evidence_targets()) == target_count
            assert {p.id for p in ledger.list_proposed_changes()} == proposal_ids
        return

    _decide(journey, "established", packet)
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        validation_count = len(ledger.list_evidence_validation_attempts())
    if failure_stage == "proposal":
        original = SQLiteLedgerRepository.save_proposed_change

        def fail_proposal(self: SQLiteLedgerRepository, record: ProposedChange) -> None:
            if record.proposed_json.get("record_type") == "Assertion":
                raise OSError("injected proposal failure")
            original(self, record)

        with monkeypatch.context() as patch:
            patch.setattr(SQLiteLedgerRepository, "save_proposed_change", fail_proposal)
            with pytest.raises(OSError, match="injected proposal failure"):
                journey.recompose()
        with sqlite_ledger_transaction(journey.ledger) as ledger:
            assert len(ledger.list_evidence_validation_attempts()) == validation_count
            assert not [
                p
                for p in ledger.list_proposed_changes()
                if p.proposed_json.get("record_type") == "Assertion"
            ]
    else:

        def fail_outcome(self: Any, record: Any) -> None:
            raise OSError("injected outcome failure")

        with monkeypatch.context() as patch:
            patch.setattr(CompositionOutcomeStore, "save", fail_outcome)
            with pytest.raises(OSError, match="injected outcome failure"):
                journey.recompose()
        with sqlite_ledger_transaction(journey.ledger) as ledger:
            proposals = [
                p
                for p in ledger.list_proposed_changes()
                if p.proposed_json.get("record_type") == "Assertion"
            ]
            assert len(proposals) == 1
            assert len(ledger.list_evidence_validation_attempts()) == validation_count + 1

    assert not (journey.state / "composition-outcomes" / f"{journey.event_id}.json").exists()
    record = journey.recompose()
    assert record.status is EventCompositionStatus.COMPOSED
    assert record.assertion is not None and record.assertion.qualifiers["time"] == "in  2012"
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        proposals = [
            p
            for p in ledger.list_proposed_changes()
            if p.proposed_json.get("record_type") == "Assertion"
            and p.proposed_json.get("stable_label") == record.assertion.id
        ]
        assert len(proposals) == 1
        assert proposals[0].review_status.value == "pending"
        assert ledger.list_assertions() == ()
        assert len(ledger.list_evidence_validation_attempts()) == validation_count + 1


def test_shared_occurrence_across_events(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from kotekomi_pipelines import cli

    journey = Journey(tmp_path)
    journey.prepare()
    _seed_capture(journey)
    agreement = "sge_674397629c985a79dfe04fff"
    participated = "sge_9ca65e5cc36e7f3e0665b235"

    def decide(event: str, identity: str, reviewer: str) -> int:
        return cli.main(
            [
                "--config",
                str(journey.config),
                "review",
                "decide",
                "--run",
                RUN,
                "--event",
                event,
                "--candidate-text",
                "Anthropic",
                "--candidate-start",
                "262",
                "--identity-kind",
                "organization",
                "--identity",
                identity,
                "--predicate",
                "agreement" if event == agreement else "participated",
                "--assertion-type",
                "reported_observation",
                "--source-authority",
                "secondary",
                "--attribution-basis",
                "direct_document",
                "--reviewer",
                reviewer,
            ]
        )

    journey.event_id = agreement
    expected_start = journey.packet().node_start_char + 262
    assert decide(agreement, "new:Anthropic", "first") == 0
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        (occurrence,) = ledger.list_identity_occurrences()
        target = ledger.get_evidence_target(occurrence.evidence_target_id)
        activity = ledger.get_provenance_activity(occurrence.provenance_activity_id)
        assert activity and activity.agent == "first"
        assert target and target.exact_text == "Anthropic"
        assert (target.start_char, target.end_char) == (expected_start, expected_start + 9)
        before = ledger.list_proposed_changes()
        (proposal,) = [
            c for c in before if c.proposed_json.get("record_type") == "IdentityOccurrence"
        ]
        assert proposal.proposed_json["basis"] == "operator"
        assert proposal.proposed_json["identity_name"] == "Anthropic"
        organizations = ledger.list_organizations()

    assert decide(participated, "new:Other", "second") == 2
    assert "occurrence_conflict" in capsys.readouterr().err
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        assert ledger.get_event_construction_review_for_event(participated) is None
        assert ledger.list_proposed_changes() == before
        assert ledger.list_organizations() == organizations

    for _ in range(2):
        assert decide(participated, f"existing:{occurrence.identity_id}", "second") == 0
        with sqlite_ledger_transaction(journey.ledger) as ledger:
            reviews = ledger.list_event_construction_reviews()
            assert len(reviews) == 2
            assert {r.identity_occurrence_id for r in reviews} == {occurrence.id}
            assert {r.evidence_target_id for r in reviews} == {target.id}
            assert {r.reviewer for r in reviews} == {"first", "second"}
            assert len({r.provenance_activity_id for r in reviews}) == 2
            for review in reviews:
                audit = ledger.get_provenance_activity(review.provenance_activity_id)
                assert audit and audit.agent == review.reviewer and review.id in audit.output_ids
            assert ledger.list_identity_occurrences() == (occurrence,)
            assert ledger.get_evidence_target(target.id) == target
            assert ledger.get_provenance_activity(activity.id) == activity
            assert ledger.list_assertions() == ()


def test_wikidata_snapshot_only_supplements_the_packet(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from kotekomi_pipelines import cli

    journey = Journey(tmp_path)
    journey.prepare()
    _seed_capture(journey)
    base = ["--config", str(journey.config), "review"]
    scope = ["--run", RUN, "--event", "sge_674397629c985a79dfe04fff"]
    assert cli.main([*base, "event-packet", *scope]) == 0
    packet = json.loads(capsys.readouterr().out)
    assert sum(c["exact_text"] == "Anthropic" for c in packet["candidates"]) == 8
    snapshot = tmp_path / "entities.csv"
    snapshot.write_text(
        "item,itemLabel,itemDescription,alias\n"
        "http://www.wikidata.org/entity/Q116758847,Anthropic,AI company,Anthropic PBC\n"
        "http://www.wikidata.org/entity/Q240581,Anthropic principle,principle,Anthropic\n"
    )
    assert cli.main([*base, "event-packet", *scope, "--wikidata-snapshot", str(snapshot)]) == 0
    enriched = json.loads(capsys.readouterr().out)
    assert (
        enriched.pop("wikidata_snapshot_sha256")
        == hashlib.sha256(snapshot.read_bytes()).hexdigest()
    )
    for c in enriched["candidates"]:
        extra = c.pop("supplemental_candidates")
        if c["exact_text"] == "Anthropic":
            assert [item["wikidata_id"] for item in extra] == ["Q116758847"]
            assert extra[0]["matched_name"] == "Anthropic"
            assert "score" not in extra[0]
        else:
            assert extra == []
    assert enriched == packet
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        assert ledger.list_event_construction_reviews() == ()
        assert ledger.list_identity_occurrences() == ()
        assert ledger.list_assertions() == ()


def test_announcement_requires_reviewed_evidence_for_the_full_clause(
    tmp_path: Path, captured_event_input: _CapturedEventInput, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reopening a shorter pre-change review must not extend its approved evidence."""
    from kotekomi_application import EventConstructionReviewError
    from kotekomi_application.trigger_time_qualifier import TriggerArguments
    from kotekomi_pipelines import event_review_workflow

    def absent_in_old_packet(**_kwargs: object) -> None:
        return None

    journey = _journey(tmp_path, "announced", captured_event_input)
    with monkeypatch.context() as old:
        old.setattr(event_review_workflow, "derive_clause_content", absent_in_old_packet)

        def old_arguments(**_kwargs: object) -> TriggerArguments:
            return TriggerArguments()

        old.setattr(event_review_workflow, "derive_trigger_arguments", old_arguments)
        review = _decide(journey, "announced", journey.packet())

    with pytest.raises(EventConstructionReviewError, match="reviewed statement evidence"):
        journey.recompose()
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        evidence = ledger.get_evidence_target(review.statement_evidence_target_id)
        assert evidence is not None and evidence.exact_text == "Anthropic announced"
        assert ledger.list_assertions() == ()
        assert not any(
            change.proposed_json.get("record_type") == "Assertion"
            for change in ledger.list_proposed_changes()
        )
