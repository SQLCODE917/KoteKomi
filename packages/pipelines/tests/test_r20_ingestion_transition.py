"""R20 normal-ingestion -> hold -> approval -> recomposition -> replay transition.

WORK IN PROGRESS. The test-local analyzer and model responses are deterministic
fixtures that stand in for external analyzer/model output only. They never seed a
composition result; production selection, composition, acceptance, and replay
logic run unchanged.
"""

# pyright: reportPrivateUsage=false, reportMissingParameterType=false
# pyright: reportUnknownParameterType=false, reportUnknownMemberType=false
# pyright: reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any, cast

from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_adapters.composition_outcome_store import CompositionOutcomeStore
from kotekomi_application import (
    EventCompositionStatus,
    IdentityOccurrenceProposalInput,
    LinguisticAnalysisInput,
    UniversalPartOfSpeech,
    accept_identity_occurrence,
    ingested_grounding_candidates,
    propose_identity_occurrence,
)
from kotekomi_application.ingestion_execution import IngestionProcessRequest
from kotekomi_application.ingestion_inspection import build_profile
from kotekomi_application.parser_constituent_candidate_generation import (
    build_constituent_candidate_inventory,
)
from kotekomi_domain import (
    AssertionType,
    AttributionBasis,
    IdentityOccurrenceKind,
    SourceAuthority,
)
from kotekomi_pipelines.ingestion_composition_command import (
    RecompositionRequest,
    run_recomposition,
)
from kotekomi_pipelines.ingestion_token_artifact import (
    load_ingestion_token_artifact,
)
from kotekomi_pipelines.replay_reader.ingestion_worker import run_ingestion_worker
from pytest import MonkeyPatch

from packages.pipelines.tests.support.operator_journey_fixtures import (
    PDF_FIXTURE,
    SUBJECT,
    ChosenAnalyzer,
    install_ingestion_analysis_fixtures,
    load_release_share_paragraph,
    write_fixture_ingestion_config,
)

NOW = datetime(2026, 10, 30, tzinfo=UTC)
ROUTE_MARKER = "HealthyJoCo"


class _ChosenAnalyzer(ChosenAnalyzer):
    producer_id = "r20-chosen-analyzer"
    model_id = "r20-chosen-model"
    resource_identity = "c" * 64


class _ChosenEntityLinker:
    """Deterministic entity linker: one knowledge-base candidate for the subject."""

    def __init__(self) -> None:
        from kotekomi_application import EntityLinkerIdentity

        self.identity = EntityLinkerIdentity(
            producer_id="r20-chosen-linker",
            model_id="r20-chosen-linker-model",
            model_revision="1",
            entity_set="r20-fixture-entities",
            package_revision="1",
            resource_manifest_sha256="d" * 64,
            runtime_identity="fixture",
            timeout_seconds=1.0,
        )

    def link(self, request):
        from kotekomi_application import (
            EntityLinkCandidate,
            EntityLinkCandidateKind,
            EntityLinkerEvidence,
            EntityLinkingBatch,
            EntityLinkingExecution,
            LinkedEntityClassEvidence,
        )

        evidences = []
        for mention in request.mentions:
            if mention.text != SUBJECT:
                continue
            evidences.append(
                EntityLinkerEvidence(
                    candidate_id=mention.candidate_id,
                    returned_text=mention.text,
                    start=mention.start,
                    end=mention.end,
                    coarse_mention_type="ORGANIZATION",
                    candidates=(
                        EntityLinkCandidate(
                            rank=1,
                            kind=EntityLinkCandidateKind.KNOWLEDGE_BASE_ENTITY,
                            wikidata_id="Q1000001",
                            wikipedia_title=SUBJECT,
                            label=SUBJECT,
                            score=0.93,
                        ),
                    ),
                    linked_entity_classes=LinkedEntityClassEvidence(
                        wikidata_id="Q1000001", classes=()
                    ),
                )
            )
        batch = EntityLinkingBatch(
            identity=self.identity,
            load_elapsed_ms=0,
            inference_elapsed_ms=0,
            evidences=tuple(evidences),
        )
        return EntityLinkingExecution(batch=batch, raw_output=batch.model_dump_json().encode())


def _install_fixtures(monkeypatch: MonkeyPatch) -> None:
    from kotekomi_pipelines.hybrid_document_ingestion import _RuntimeResources

    install_ingestion_analysis_fixtures(
        monkeypatch, analyzer=_ChosenAnalyzer(), subjects=(SUBJECT,)
    )
    monkeypatch.setattr(_RuntimeResources, "linker", property(lambda self: _ChosenEntityLinker()))


class _RecordingConnection:
    """Minimal transport stand-in that records the worker's event frames."""

    def __init__(self) -> None:
        self.frames: list[bytes] = []

    def send_bytes(self, payload: bytes) -> None:
        self.frames.append(payload)

    def close(self) -> None:
        return None

    def finished_code(self) -> int:
        for frame in self.frames:
            payload = json.loads(frame)
            if payload["kind"] == "finished":
                return int(payload["code"])
        raise AssertionError("the worker never reported a terminal frame")


def test_normal_worker_persists_the_hold_then_recomposition_composes(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The worker alone produces the hold; approval plus recomposition composes."""
    _install_fixtures(monkeypatch)
    # Session setup belongs to the spawned worker; in-process it is a no-op shim.
    monkeypatch.setattr(os, "setsid", lambda: None)
    config_path = write_fixture_ingestion_config(tmp_path)
    state = tmp_path / "state"

    connection = _RecordingConnection()
    run_ingestion_worker(
        IngestionProcessRequest(
            config_path=str(config_path),
            source_path=str(PDF_FIXTURE),
            source_url="https://example.test/pdf",
            ledger_path=str(state / "kotekomi.db"),
            ingestion_run_id="igr_r20_worker",
            paragraph_ordinal=None,
        ),
        cast("Connection[Any, Any]", connection),
    )
    assert connection.finished_code() == 0

    # Paragraph coverage and the Event exist before any composition assertion.
    target = load_release_share_paragraph(state / "kotekomi.db", state / "archive")
    profile = build_profile(
        text=target.text,
        representation_id=target.representation_id,
        paragraph_node_id=target.paragraph_node_id,
        node_start_char=target.node_start_char,
        stage_outputs=target.stage_outputs,
        bundle=target.bundle,
    )
    assert profile.events

    # The worker, not the test, produced the token artifact and the hold.
    artifact = load_ingestion_token_artifact(
        state / "token-artifacts" / f"{target.paragraph_node_id}.json",
        paragraph_text=target.text,
    )
    event = profile.events[0]
    event_id = event.event_id
    replay_before = CompositionOutcomeStore(state / "composition-outcomes").annotations((event_id,))
    assert len(replay_before) == 1
    assert replay_before[0].status == "held"
    assert replay_before[0].hold_reason == "assertion_inputs_unavailable"

    # Approve the candidate ingestion persisted, then recompose explicitly.
    ingested_candidates = ingested_grounding_candidates(
        text=target.text,
        representation_id=target.representation_id,
        paragraph_node_id=target.paragraph_node_id,
        stage_outputs=target.stage_outputs,
    )
    assert ingested_candidates, "ingestion must persist a review-selectable candidate"
    assert all(
        item.candidate.candidate_kind == "knowledge_base_entity" for item in ingested_candidates
    )
    subject_token = next(token for token in artifact.tokens if token.dependency_relation == "nsubj")
    chosen = next(
        item
        for item in ingested_candidates
        if item.start == subject_token.start and item.exact_text == SUBJECT
    )
    assert chosen.candidate.identity_name == SUBJECT
    local = chosen.start
    assert target.bundle is not None
    text_view = next(view for view in target.bundle.text_views if view.id == artifact.text_view_id)
    bundle_document_id = target.bundle.representation.document_id
    with sqlite_ledger_transaction(state / "kotekomi.db") as source_repository:
        source_document = source_repository.get_document(bundle_document_id)
        assert source_document is not None
        source_id = source_document.source_id
    from kotekomi_adapters import LocalArchiveStore
    from kotekomi_application.local_identity_projection import project_local_identities

    archive = LocalArchiveStore(state / "archive")
    with sqlite_ledger_transaction(state / "kotekomi.db") as repository:
        initial = project_local_identities("igr_r20_worker", repository, archive)
        checkpoints_before = repository.list_ingestion_paragraph_checkpoints("igr_r20_worker")
        assert initial == project_local_identities("igr_r20_worker", repository, archive)
        assert len(initial.receipt_ids) == len(checkpoints_before)
        assert target.ordinal < len(checkpoints_before) - 1, (
            "approval is later than another paragraph"
        )
        (early,) = (
            item
            for item in initial.mentions
            if item.occurrence.evidence.location.start_char == target.node_start_char + chosen.start
            and item.occurrence.evidence.exact_text == chosen.exact_text
        )
        assert early.current_entity_id == early.provisional_entity_id
        assert early.authority.value == "provisional"
        assert not repository.list_identity_occurrences()
        run = repository.get_ingestion_run("igr_r20_worker")
        assert run is not None and run.completed_at is not None
        late_now = datetime.now(UTC)
        assert late_now >= run.completed_at

    proposal_input = IdentityOccurrenceProposalInput(
        identity_kind=IdentityOccurrenceKind.ACTOR,
        decision="new_identity",
        existing_identity_id=None,
        identity_name=chosen.candidate.identity_name,
        source_id=source_id,
        document_id=bundle_document_id,
        representation_id=target.representation_id,
        text_view_id=text_view.id,
        text_view_digest=text_view.content_digest,
        start_char=target.node_start_char + local,
        end_char=target.node_start_char + chosen.end,
        exact_text=chosen.exact_text,
        node_id=target.paragraph_node_id,
    )
    # This fixture's machine-admitted mention is Organization, whereas its
    # historical recomposition exercises operator-selected Actor. Verify both
    # exact same-kind approval and wrong-kind refusal without changing that journey.
    from dataclasses import replace
    from shutil import copy2

    assert early.occurrence.record_type == "Organization"
    positive_db = tmp_path / "local-identity-positive.db"
    copy2(state / "kotekomi.db", positive_db)
    with sqlite_ledger_transaction(positive_db) as repository:
        same_kind = propose_identity_occurrence(
            chosen.candidate,
            replace(proposal_input, identity_kind=IdentityOccurrenceKind.ORGANIZATION),
            proposal_id="pcg_local_same_kind",
            now=late_now,
        )
        repository.save_proposed_change(same_kind)
        approved = accept_identity_occurrence(
            same_kind, repository, agent="fixture-reviewer", now=late_now
        )
        current = project_local_identities("igr_r20_worker", repository, archive)
        (updated,) = (item for item in current.mentions if item.mention_id == early.mention_id)
        assert updated.provisional_entity_id == early.provisional_entity_id
        assert updated.occurrence == early.occurrence
        assert updated.current_entity_id == approved.identity_id
        assert updated.authority.value == "accepted_occurrence"
        (redirect,) = (
            item for item in current.redirects if item.from_entity_id == early.provisional_entity_id
        )
        assert redirect.to_entity_id == approved.identity_id
        assert redirect.accepted_occurrence_id == approved.id
        assert redirect.authority_occurred_at == late_now
        assert initial.mentions[initial.mentions.index(early)] == early
        assert current.receipt_ids == initial.receipt_ids
        assert (
            repository.list_ingestion_paragraph_checkpoints("igr_r20_worker") == checkpoints_before
        )
        assert project_local_identities("igr_r20_worker", repository, archive) == current

    proposal = propose_identity_occurrence(
        chosen.candidate, proposal_input, proposal_id="pcg_r20_worker", now=late_now
    )
    with sqlite_ledger_transaction(state / "kotekomi.db") as repository:
        repository.save_proposed_change(proposal)
        occurrence = accept_identity_occurrence(
            proposal, repository, agent="kotekomi_agent", now=late_now
        )
        wrong_kind = project_local_identities("igr_r20_worker", repository, archive)
        (held,) = (item for item in wrong_kind.mentions if item.mention_id == early.mention_id)
        assert held.provisional_entity_id == held.current_entity_id == early.provisional_entity_id
        assert held.authority.value == "held" and held.hold_reason == "identity_kind_mismatch"
        assert not wrong_kind.redirects
        assert wrong_kind.receipt_ids == initial.receipt_ids
        record = run_recomposition(
            RecompositionRequest(
                event_id=event_id,
                source_text=target.text,
                source_text_sha256=artifact.source_text_sha256,
                inventory=build_constituent_candidate_inventory(
                    source_text=target.text,
                    event_id=event_id,
                    tokens=artifact.tokens,
                    event_expression_start=event.trigger_span.start,
                    event_expression_end=event.trigger_span.end,
                ),
                trigger_head_start=event.trigger_span.start,
                trigger_head_end=event.trigger_span.end,
                tokens=artifact.tokens,
                representation_id=target.representation_id,
                text_view_id=artifact.text_view_id,
                node_start_char=target.node_start_char,
                predicate_by_label={"share": "shared"},
                identity_by_entity={occurrence.identity_id: occurrence.identity_id},
                assertion_type=AssertionType.REPORTED_OBSERVATION,
                source_authority=SourceAuthority.SECONDARY,
                attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
                source_id=source_id,
                evidence_target_id=occurrence.evidence_target_id,
            ),
            repository,
        )
        CompositionOutcomeStore(state / "composition-outcomes").save(record)

    assert record.status is EventCompositionStatus.COMPOSED
    assert record.assertion is not None
    assert record.assertion.subject_entity_id == occurrence.identity_id
    assert record.assertion.predicate == "shared"
    assert record.supporting_subject_span is not None
    assert record.supporting_subject_span.text == SUBJECT

    replay_after = CompositionOutcomeStore(state / "composition-outcomes").annotations((event_id,))
    assert len(replay_after) == 1
    assert replay_after[0].status == "composed"
    assert replay_after[0].span is not None
    assert replay_after[0].span.text == SUBJECT
    assert replay_after[0].assertion is not None
    assert replay_after[0].assertion.subject_entity_id == occurrence.identity_id


def test_chosen_analyzer_emits_valid_tokens() -> None:
    """The deterministic analyzer fixture satisfies the production token DTOs."""
    text = "HealthyJoCo is excited to share the Plan."
    analysis = _ChosenAnalyzer().analyze(LinguisticAnalysisInput(text))

    assert analysis.source_text_sha256 == hashlib.sha256(text.encode()).hexdigest()
    assert all(text[token.start : token.end] == token.text for token in analysis.tokens)
    verb = next(
        token for token in analysis.tokens if token.part_of_speech is UniversalPartOfSpeech.VERB
    )
    assert verb.dependency_relation == "root"
    assert any(token.dependency_relation == "nsubj" for token in analysis.tokens)
    assert any(token.dependency_relation == "obj" for token in analysis.tokens)
    assert analysis.producer_id == "r20-chosen-analyzer"
