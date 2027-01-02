"""IRA-05: the operator journey from normal ingestion to a proposed Assertion.

One real path: normal ingestion, review packet, reviewed decision, explicit
recomposition, replay reload, and the pending Assertion ProposedChange.
Nothing here seeds composition outcomes or accepted identity occurrences.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from typing import Any, Literal

import pytest
from kotekomi_adapters import SQLiteLedgerRepository, sqlite_ledger_transaction
from kotekomi_adapters.composition_outcome_store import CompositionOutcomeStore
from kotekomi_application import (
    EventCompositionRecord,
    EventCompositionStatus,
    EventConstructionDecisionInput,
    EventConstructionReviewConflict,
    EventConstructionReviewError,
    EventReviewPacket,
    IdentityOccurrenceProposalInput,
    accept_identity_occurrence,
)
from kotekomi_application.event_construction_review import decision_sha256
from kotekomi_application.graph_patch_review_commands import (
    ReviewPatchCommandService,
    ReviewPatchCommitCommandInput,
)
from kotekomi_application.graph_patch_review_commit import ReviewPatchDecisionReceipt
from kotekomi_application.graph_patch_review_held import HeldReviewPatchPlan
from kotekomi_application.graph_patch_review_plan import ReviewPatchPlanInput
from kotekomi_application.held_event_construction import held_event_packet_sha256
from kotekomi_application.identity_occurrence_acceptance import propose_reviewed_identity_occurrence
from kotekomi_application.proposed_change_review import ReviewProposedChangeInput
from kotekomi_domain import (
    AssertionType,
    AttributionBasis,
    IdentityOccurrenceKind,
    ProposedChange,
    SourceAuthority,
)
from kotekomi_pipelines import cli
from kotekomi_pipelines.event_review_workflow import (
    build_event_review_packet,
    preview_held_event_construction,
    recompose_reviewed_event,
    record_review_decision,
)
from kotekomi_pipelines.ingestion_token_artifact import (
    ingestion_token_artifact_digest,
    load_ingestion_token_artifact,
    write_ingestion_token_artifact,
)
from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow

from packages.pipelines.tests.support.operator_journey_fixtures import (
    PDF_FIXTURE,
    choose_held_fixture_subject,
    install_ingestion_fixtures,
    load_release_share_paragraph,
    write_fixture_ingestion_config,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)
SOURCE_URL = "https://example.test/pdf"


class Journey:
    """One ingested development run with its selected Event."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.state = root / "state"
        self.ledger = self.state / "kotekomi.db"
        self.archive = self.state / "archive"
        self.run_id = ""
        self.event_id = ""

    def prepare(self) -> None:
        self.config = write_fixture_ingestion_config(self.root)

    def copy_to(self, root: Path) -> Journey:
        """Give a review its own writable Ledger, Archive, and config."""
        copy = Journey(root)
        copy.prepare()
        shutil.copytree(self.state, copy.state)
        copy.run_id = self.run_id
        copy.event_id = self.event_id
        return copy

    def ingest(self, *, source_file_path: Path = PDF_FIXTURE) -> Any:
        output, errors = StringIO(), StringIO()
        result = run_ingestion_workflow(
            config_path=self.config,
            source_file_path=source_file_path,
            source_url=SOURCE_URL,
            stdout=output,
            stderr=errors,
        )
        if result.ingestion_code != 0 or result.composition_error is not None:
            print(output.getvalue(), errors.getvalue(), file=sys.stderr)
        return result

    def packet(self) -> EventReviewPacket:
        return build_event_review_packet(
            ledger_path=self.ledger,
            archive_path=self.archive,
            ingestion_run_id=self.run_id,
            event_id=self.event_id,
        )

    @staticmethod
    def decision(
        packet: EventReviewPacket,
        *,
        predicate: str = "shared",
        reviewer: str = "operator",
        identity_kind: IdentityOccurrenceKind = IdentityOccurrenceKind.ORGANIZATION,
    ) -> EventConstructionDecisionInput:
        candidate = packet.candidates[0]
        return EventConstructionDecisionInput(
            candidate_start=candidate.start,
            candidate_end=candidate.end,
            exact_text=candidate.exact_text,
            identity_kind=identity_kind,
            identity_decision="new_identity",
            identity_name=candidate.identity_name,
            existing_identity_id=None,
            predicate=predicate,
            assertion_type=AssertionType.REPORTED_OBSERVATION,
            source_authority=SourceAuthority.SECONDARY,
            attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
            reviewer=reviewer,
        )

    def decide(
        self,
        packet: EventReviewPacket,
        *,
        predicate: str = "shared",
        reviewer: str = "operator",
        identity_kind: IdentityOccurrenceKind = IdentityOccurrenceKind.ORGANIZATION,
    ):
        return record_review_decision(
            ledger_path=self.ledger,
            archive_path=self.archive,
            ingestion_run_id=self.run_id,
            event_id=self.event_id,
            decision=self.decision(
                packet, predicate=predicate, reviewer=reviewer, identity_kind=identity_kind
            ),
            now=NOW,
        )

    def recompose(self):
        return recompose_reviewed_event(
            ledger_path=self.ledger,
            archive_path=self.archive,
            ingestion_run_id=self.run_id,
            event_id=self.event_id,
            now=NOW,
        )

    def assertion_proposals(self) -> list[ProposedChange]:
        with sqlite_ledger_transaction(self.ledger) as repository:
            return [
                change
                for change in repository.list_proposed_changes()
                if change.proposed_json.get("record_type") == "Assertion"
            ]


def seed_held_event_fixture(root: Path) -> Journey:
    runner = Journey(root)
    runner.prepare()
    with pytest.MonkeyPatch.context() as monkeypatch:
        install_ingestion_fixtures(monkeypatch)
        result = runner.ingest()
    assert result.ingestion_code == 0
    assert result.ingestion_run_id is not None
    runner.run_id = result.ingestion_run_id
    assert result.composition_records
    runner.event_id = result.composition_records[0].event_id
    return runner


@pytest.fixture(scope="module")
def terminal_journey(tmp_path_factory: pytest.TempPathFactory) -> Journey:
    return seed_held_event_fixture(tmp_path_factory.mktemp("terminal-operator-journey"))


@pytest.fixture
def journey(tmp_path: Path, terminal_journey: Journey) -> Journey:
    """Start each review with its own copy of the same completed ingestion."""
    return terminal_journey.copy_to(tmp_path)


def test_normal_ingestion_persists_event_candidate_and_hold(journey: Journey) -> None:
    """IRA-01-B/C: prerequisites and the visible hold precede any review."""
    packet = journey.packet()

    target = load_release_share_paragraph(journey.ledger, journey.archive)
    assert packet.paragraph_node_id == target.paragraph_node_id
    assert packet.subject_text == "HealthyJoCo"
    assert (packet.subject_start, packet.subject_end) == (49, 60)
    assert packet.object_text == "Plan"
    assert (packet.object_start, packet.object_end) == (114, 118)
    assert packet.relation_label == "share"
    assert packet.candidates
    assert packet.candidates[0].subject_role is True
    assert packet.candidates[0].exact_text == "HealthyJoCo"
    assert packet.hold_reason == "assertion_inputs_unavailable"
    assert set(packet.required_decisions) == {
        "identity",
        "predicate",
        "assertion_type",
        "source_authority",
        "attribution_basis",
    }
    assert packet.accepted_identity_ids == ()

    # A fresh ingestion creates no accepted prerequisite and no Assertion proposal.
    with sqlite_ledger_transaction(journey.ledger) as repository:
        assert repository.list_identity_occurrences() == ()
        assert repository.list_event_construction_reviews() == ()
        assert [
            change
            for change in repository.list_proposed_changes()
            if change.proposed_json.get("record_type") in {"IdentityOccurrence", "Assertion"}
        ] == []

    stored = CompositionOutcomeStore(journey.state / "composition-outcomes").load(journey.event_id)
    assert stored.status is EventCompositionStatus.HELD
    assert stored.hold_reason == "assertion_inputs_unavailable"


def test_review_packet_rejects_an_event_from_another_run(journey: Journey) -> None:
    """IRA-02-C: a packet cannot bind an Event from a different run."""
    with pytest.raises(EventConstructionReviewError):
        build_event_review_packet(
            ledger_path=journey.ledger,
            archive_path=journey.archive,
            ingestion_run_id="igr_00000000000000000000000000000000",
            event_id=journey.event_id,
        )
    with pytest.raises(EventConstructionReviewError):
        build_event_review_packet(
            ledger_path=journey.ledger,
            archive_path=journey.archive,
            ingestion_run_id=journey.run_id,
            event_id="sge_000000000000000000000000",
        )


@pytest.mark.parametrize(
    ("changes", "diagnostic"),
    (
        ({"event_id": "sge_other_saved_event"}, "filename and Event ID disagree"),
        ({"source_text_sha256": "0" * 64}, "source digest differs from the paragraph"),
    ),
    ids=("wrong-event", "stale-source"),
)
def test_packet_refuses_a_misbound_saved_hold(
    tmp_path: Path, terminal_journey: Journey, changes: dict[str, str], diagnostic: str
) -> None:
    journey = Journey(tmp_path)
    journey.state.mkdir()
    journey.archive = terminal_journey.archive
    journey.run_id = terminal_journey.run_id
    journey.event_id = terminal_journey.event_id
    shutil.copy2(terminal_journey.ledger, journey.ledger)
    for directory in ("token-artifacts", "composition-outcomes"):
        shutil.copytree(terminal_journey.state / directory, journey.state / directory)

    def archive_bytes() -> dict[Path, bytes]:
        return {path: path.read_bytes() for path in journey.archive.rglob("*") if path.is_file()}

    original_archive = archive_bytes()
    store = CompositionOutcomeStore(journey.state / "composition-outcomes")
    saved = store.load(journey.event_id)
    assert saved.hold_reason == journey.packet().hold_reason == "assertion_inputs_unavailable"
    path = store.root / f"{journey.event_id}.json"
    store.save_at(path, EventCompositionRecord.model_validate(saved.model_dump() | changes))
    original_ledger, original_record = journey.ledger.read_bytes(), path.read_bytes()

    with pytest.raises(EventConstructionReviewError, match=diagnostic):
        journey.packet()

    assert journey.ledger.read_bytes() == original_ledger
    assert path.read_bytes() == original_record
    assert archive_bytes() == original_archive


def test_decision_refuses_token_evidence_changed_after_candidate_selection(
    journey: Journey,
) -> None:
    before = journey.ledger.read_bytes()

    def choose(packet: EventReviewPacket) -> EventConstructionDecisionInput:
        decision = journey.decision(packet)
        path = journey.state / "token-artifacts" / f"{packet.paragraph_node_id}.json"
        artifact = json.loads(path.read_bytes())
        subject = next(t for t in artifact["tokens"] if t["start"] == decision.candidate_start)
        assert subject["dependency_relation"] == "nsubj"
        subject["dependency_relation"] = "obl"
        path.write_text(json.dumps(artifact), encoding="utf-8")
        return decision

    with pytest.raises(EventConstructionReviewError, match="evidence changed while preparing"):
        record_review_decision(
            ledger_path=journey.ledger,
            archive_path=journey.archive,
            ingestion_run_id=journey.run_id,
            event_id=journey.event_id,
            decision=choose,
            now=NOW,
        )
    assert journey.ledger.read_bytes() == before


def test_decision_accepts_prerequisites_and_is_idempotent(journey: Journey) -> None:
    """IRA-03-A/B/D: one decision, one occurrence, one review on retry."""
    packet = journey.packet()
    review = journey.decide(packet)

    assert review.reviewer == "operator"
    assert review.predicate == "shared"
    assert review.identity_occurrence_id
    assert review.subject_identity_id is not None
    assert review.subject_identity_id.startswith("org_")

    again = journey.decide(packet)
    assert again.id == review.id

    with sqlite_ledger_transaction(journey.ledger) as repository:
        identities = [actor.id for actor in repository.list_actors()] + [
            org.id for org in repository.list_organizations()
        ]
        occurrences = repository.list_identity_occurrences()
        reviews = repository.list_event_construction_reviews()
        proposals = [
            change
            for change in repository.list_proposed_changes()
            if change.proposed_json.get("record_type") == "IdentityOccurrence"
        ]
    assert identities.count(review.subject_identity_id) == 1
    assert len(occurrences) == 1
    assert len(reviews) == 1
    assert len(proposals) == 1


def test_decision_rejects_a_candidate_outside_the_packet(journey: Journey) -> None:
    """IRA-03-C: a rejected decision writes nothing."""

    packet = journey.packet()
    decision = EventConstructionDecisionInput(
        candidate_start=0,
        candidate_end=4,
        exact_text="IOWA",
        identity_kind=IdentityOccurrenceKind.ORGANIZATION,
        identity_decision="new_identity",
        identity_name="IOWA",
        existing_identity_id=None,
        predicate="shared",
        assertion_type=AssertionType.REPORTED_OBSERVATION,
        source_authority=SourceAuthority.SECONDARY,
        attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
        reviewer="operator",
    )
    from kotekomi_application import record_event_construction_decision

    with sqlite_ledger_transaction(journey.ledger) as repository:
        with pytest.raises(EventConstructionReviewError):
            record_event_construction_decision(packet, decision, repository, now=NOW)

    assert journey.packet().existing_review_id is None
    with sqlite_ledger_transaction(journey.ledger) as repository:
        assert repository.list_identity_occurrences() == ()


def test_conflicting_decision_is_rejected(journey: Journey) -> None:
    """IRA-03-C/D: a different decision cannot overwrite an approved one."""
    packet = journey.packet()
    journey.decide(packet)

    with pytest.raises(EventConstructionReviewConflict):
        journey.decide(packet, predicate="viewed")

    with sqlite_ledger_transaction(journey.ledger) as repository:
        reviews = repository.list_event_construction_reviews()
    assert len(reviews) == 1
    assert reviews[0].predicate == "shared"


def test_recomposition_proposes_assertion_and_replay_shows_it(journey: Journey) -> None:
    """IRA-04: replay shows one pending Assertion, including after a stale readback."""
    packet = journey.packet()
    review = journey.decide(packet)
    record = journey.recompose()

    assert record.status is EventCompositionStatus.COMPOSED
    assertion = record.assertion
    assert assertion is not None
    assert assertion.status.value == "proposed"
    assert assertion.predicate == "shared"
    assert assertion.subject_entity_id == review.subject_identity_id
    assert assertion.object_value == "Plan"
    assert assertion.qualifiers == {"polarity": "affirmed", "modality": "actual"}
    assert assertion.assertion_type is AssertionType.REPORTED_OBSERVATION
    assert assertion.source_authority is SourceAuthority.SECONDARY
    assert assertion.attribution_basis is AttributionBasis.DIRECT_DOCUMENT
    assert record.supporting_subject_span is not None
    assert record.supporting_subject_span.text == "HealthyJoCo"
    assert record.supporting_object_span is not None
    assert record.supporting_object_span.text == "Plan"

    store = CompositionOutcomeStore(journey.state / "composition-outcomes")
    annotations = store.annotations((journey.event_id,))
    assert [item.status for item in annotations] == ["composed"]
    assert annotations[0].span is not None
    assert annotations[0].span.text == "HealthyJoCo"

    proposals = journey.assertion_proposals()
    assert len(proposals) == 1
    assert proposals[0].review_status.value == "pending"
    assert proposals[0].proposed_json["stable_label"] == assertion.id
    proposed_record = proposals[0].proposed_json["record"]
    assert isinstance(proposed_record, dict)
    assert proposed_record["relation_label"] == "shared"

    with sqlite_ledger_transaction(journey.ledger) as repository:
        statement_target = repository.get_evidence_target(assertion.evidence_target_ids[0])
    assert statement_target is not None
    assert statement_target.exact_text == (
        "HealthyJoCo is excited to share the Community Health Improvement Plan"
    )

    store.save(record.model_copy(update={"source_text_sha256": "0" * 64}))
    with pytest.raises(
        EventConstructionReviewError, match="source digest differs from the paragraph"
    ):
        journey.packet()
    assert journey.recompose() == record == store.load(journey.event_id)
    assert journey.assertion_proposals() == proposals
    with sqlite_ledger_transaction(journey.ledger, create=False) as repository:
        assert repository.list_assertions() == ()


def test_recomposition_requires_the_reviewed_run_with_shared_receipts(
    journey: Journey, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_packet = journey.packet()
    with monkeypatch.context() as fixtures:
        install_ingestion_fixtures(fixtures)
        retry = journey.ingest()
    assert retry.ingestion_code == 0
    assert retry.ingestion_run_id and retry.ingestion_run_id != journey.run_id
    retry_packet = build_event_review_packet(
        ledger_path=journey.ledger,
        archive_path=journey.archive,
        ingestion_run_id=retry.ingestion_run_id,
        event_id=journey.event_id,
    )
    assert replace(retry_packet, ingestion_run_id=journey.run_id) == original_packet

    review = journey.decide(original_packet)
    outcome = journey.state / "composition-outcomes" / f"{journey.event_id}.json"
    before = journey.ledger.read_bytes(), outcome.read_bytes()
    base = ["--config", str(journey.config), "review", "recompose", "--event", journey.event_id]
    with pytest.raises(EventConstructionReviewError, match=f"--run {review.ingestion_run_id}"):
        cli.main([*base, "--run", retry.ingestion_run_id])
    assert (journey.ledger.read_bytes(), outcome.read_bytes()) == before

    assert cli.main([*base, "--run", journey.run_id]) == 0
    (proposal,) = journey.assertion_proposals()
    assert proposal.review_status.value == "pending"
    with sqlite_ledger_transaction(journey.ledger, create=False) as repository:
        assert repository.list_assertions() == ()


def test_cli_recomposition_refuses_changed_analysis_of_same_source(
    journey: Journey, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    packet = journey.packet()
    review = journey.decide(packet)
    control = journey.copy_to(tmp_path / "control")
    args = ["review", "recompose", "--event", journey.event_id, "--run", journey.run_id]
    assert cli.main(["--config", str(control.config), *args]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "composed"
    (proposal,) = control.assertion_proposals()
    record = proposal.proposed_json["record"]
    assert isinstance(record, dict)
    assert record["qualifiers"] == {"polarity": "affirmed", "modality": "actual"}
    assert record["evidence_target_ids"] == [review.statement_evidence_target_id]

    path = journey.state / "token-artifacts" / f"{packet.paragraph_node_id}.json"
    artifact = load_ingestion_token_artifact(path, paragraph_text=packet.source_text)
    assert review.token_artifact_sha256 == ingestion_token_artifact_digest(artifact)
    head = next(
        token
        for token in artifact.tokens
        if (token.start, token.end) == (packet.trigger_start, packet.trigger_end)
    )
    dependent = next(
        token
        for token in artifact.tokens
        if token.head_token_id == head.token_id
        and token.dependency_relation == "dep"
        and token.sentence_id == head.sentence_id
    )
    changed = dependent.model_copy(update={"dependency_relation": "neg"})
    write_ingestion_token_artifact(
        path,
        artifact.model_copy(
            update={
                "tokens": tuple(
                    changed if token == dependent else token for token in artifact.tokens
                )
            }
        ),
    )
    replacement = load_ingestion_token_artifact(path, paragraph_text=packet.source_text)
    assert replacement.source_text_sha256 == review.source_text_sha256
    assert ingestion_token_artifact_digest(replacement) != ingestion_token_artifact_digest(artifact)
    outcome = journey.state / "composition-outcomes" / f"{journey.event_id}.json"
    before = journey.ledger.read_bytes(), outcome.read_bytes()

    refused = subprocess.run(
        [
            sys.executable,
            "-c",
            "from kotekomi_pipelines.cli import entrypoint; entrypoint()",
            "--config",
            str(journey.config),
            *args,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert refused.returncode == 2, (refused.stdout, refused.stderr)
    assert "Reviewed token analysis has changed" in refused.stderr

    assert (journey.ledger.read_bytes(), outcome.read_bytes()) == before
    assert journey.assertion_proposals() == []


def test_cli_renews_legacy_review_only_after_explicit_decide(
    journey: Journey, capsys: pytest.CaptureFixture[str]
) -> None:
    packet = journey.packet()
    choice = journey.decision(packet)
    reviewed = journey.decide(packet)
    assert journey.recompose().status is EventCompositionStatus.COMPOSED
    (pending,) = journey.assertion_proposals()
    digest = decision_sha256(packet, choice)
    legacy = reviewed.model_copy(
        update={
            "id": "ecr_" + digest[:24],
            "decision_sha256": digest,
            "token_artifact_sha256": None,
        }
    )
    assertion_id = pending.proposed_json["stable_label"]
    proposal_key = f"assertion_proposal:{journey.event_id}:{digest}:{assertion_id}"
    historical = pending.model_copy(
        update={"id": "pcg_" + hashlib.sha256(proposal_key.encode()).hexdigest()[:24]}
    )
    # Model the historical payloads in this disposable Ledger only,
    # including the identity proposal keyed by the pre-token decision digest.
    with sqlite_ledger_transaction(journey.ledger, create=False) as repository:
        identity = repository.get_proposed_change("pcg_" + reviewed.decision_sha256[:24])
        assert identity is not None
        historical_identity = identity.model_copy(update={"id": "pcg_" + digest[:24]})
    with sqlite3.connect(journey.ledger) as connection:
        connection.execute(
            "UPDATE event_construction_reviews SET id = ?, payload_json = ? WHERE id = ?",
            (legacy.id, legacy.model_dump_json(), reviewed.id),
        )
        connection.execute(
            "UPDATE proposed_changes SET id = ?, payload_json = ? WHERE id = ?",
            (historical.id, historical.model_dump_json(), pending.id),
        )
        assert (
            connection.execute(
                "UPDATE proposed_changes SET id = ?, payload_json = ? WHERE id = ?",
                (historical_identity.id, historical_identity.model_dump_json(), identity.id),
            ).rowcount
            == 1
        )
    base = ["--config", str(journey.config), "review"]
    event = ["--run", journey.run_id, "--event", journey.event_id]
    recompose = [*base, "recompose", *event]
    outcome = journey.state / "composition-outcomes" / f"{journey.event_id}.json"
    before = journey.ledger.read_bytes(), outcome.read_bytes()
    with pytest.raises(EventConstructionReviewError, match="predates token analysis binding"):
        cli.main(recompose)
    assert (journey.ledger.read_bytes(), outcome.read_bytes()) == before

    assert choice.identity_kind is not None
    decide = [
        *base,
        "decide",
        *event,
        "--candidate-text",
        choice.exact_text,
        "--candidate-start",
        str(choice.candidate_start),
        "--identity-kind",
        choice.identity_kind.value,
        "--identity",
        f"new:{choice.identity_name}",
        "--predicate",
        choice.predicate,
        "--assertion-type",
        choice.assertion_type.value,
        "--source-authority",
        choice.source_authority.value,
        "--attribution-basis",
        choice.attribution_basis.value,
        "--reviewer",
        choice.reviewer,
    ]
    assert cli.main([*decide, "--predicate", "other"]) == 2
    assert "different decision" in capsys.readouterr().err
    assert journey.ledger.read_bytes() == before[0]
    assert cli.main(decide) == 0
    renewed_id = json.loads(capsys.readouterr().out)["review_id"]
    assert renewed_id != legacy.id
    assert journey.assertion_proposals() == [historical]
    with sqlite_ledger_transaction(journey.ledger, create=False) as repository:
        renewed = repository.get_event_construction_review_for_event(journey.event_id)
        assert renewed is not None and renewed.id == renewed_id
        assert renewed.token_artifact_sha256 == packet.token_artifact_sha256
        assert renewed.identity_occurrence_id == legacy.identity_occurrence_id
        assert repository.get_event_construction_review(legacy.id) == legacy
        activity = repository.get_provenance_activity(renewed.provenance_activity_id)
        assert activity is not None and activity.input_ids == (legacy.id,)

    ledger = journey.ledger.read_bytes()
    assert cli.main(decide) == 0
    assert json.loads(capsys.readouterr().out)["review_id"] == renewed_id
    assert journey.ledger.read_bytes() == ledger
    assert cli.main(recompose) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "composed"
    proposals = journey.assertion_proposals()
    assert proposals == [historical]
    assert cli.main(recompose) == 0
    assert journey.assertion_proposals() == proposals
    assert (
        cli.main(
            [
                *base,
                "approve",
                "--proposed-change-id",
                historical.id,
                "--reviewer",
                "operator",
            ]
        )
        == 0
    )
    with sqlite_ledger_transaction(journey.ledger, create=False) as repository:
        accepted = repository.get_proposed_change(historical.id)
        assert accepted is not None and accepted.accepted_json is not None
        assert repository.get_event_construction_review(legacy.id) == legacy
        assert repository.get_event_construction_review(renewed_id) == renewed


def test_recomposition_refuses_a_different_occurrence_of_the_reviewed_identity(
    journey: Journey,
) -> None:
    packet = journey.packet()
    decision = journey.decision(packet)
    subject = packet.select_candidate(decision.exact_text, decision.candidate_start)
    (other,) = [
        candidate
        for candidate in packet.candidates
        if candidate.exact_text == subject.exact_text and candidate.start != subject.start
    ]
    review = record_review_decision(
        ledger_path=journey.ledger,
        archive_path=journey.archive,
        ingestion_run_id=journey.run_id,
        event_id=journey.event_id,
        decision=replace(decision, candidate_start=other.start, candidate_end=other.end),
        now=NOW,
    )
    assert journey.recompose().status is EventCompositionStatus.HELD

    assert decision.identity_kind is not None
    proposal = propose_reviewed_identity_occurrence(
        subject,
        IdentityOccurrenceProposalInput(
            identity_kind=decision.identity_kind,
            decision="existing_identity",
            identity_name=None,
            existing_identity_id=review.subject_identity_id,
            source_id=packet.source_id,
            document_id=packet.document_id,
            representation_id=packet.representation_id,
            text_view_id=packet.text_view_id,
            text_view_digest=packet.text_view_digest,
            start_char=packet.node_start_char + subject.start,
            end_char=packet.node_start_char + subject.end,
            exact_text=subject.exact_text,
            node_id=packet.paragraph_node_id,
        ),
        node_start_char=packet.node_start_char,
        proposal_id="pcg_separate_reviewed_occurrence",
        now=NOW,
    )
    with sqlite_ledger_transaction(journey.ledger) as repository:
        repository.save_proposed_change(proposal)
        accepted = accept_identity_occurrence(proposal, repository, agent="operator", now=NOW)
        assert accepted.identity_id == review.subject_identity_id
        assert accepted.evidence_target_id != review.evidence_target_id

    with pytest.raises(EventConstructionReviewError, match="reviewed occurrence.*subject"):
        journey.recompose()

    assert journey.assertion_proposals() == []
    outcome = CompositionOutcomeStore(journey.state / "composition-outcomes").load(journey.event_id)
    assert outcome.status is EventCompositionStatus.HELD


def test_recomposition_without_a_review_keeps_the_hold(journey: Journey) -> None:
    """IRA-03-C/IRA-04: no review means no Assertion and no proposal."""
    with pytest.raises(EventConstructionReviewError):
        journey.recompose()

    stored = CompositionOutcomeStore(journey.state / "composition-outcomes").load(journey.event_id)
    assert stored.status is EventCompositionStatus.HELD
    assertions = journey.assertion_proposals()
    assert assertions == []


@pytest.mark.parametrize(
    "field",
    ("representation_id", "text_view_id", "paragraph_node_id", "node_start_char", "node_end_char"),
)
def test_recomposition_rejects_token_artifact_with_mismatched_source_binding(
    journey: Journey, field: str
) -> None:
    packet = journey.packet()
    journey.decide(packet)
    path = journey.state / "token-artifacts" / f"{packet.paragraph_node_id}.json"
    artifact = json.loads(path.read_text())
    value = artifact[field]
    artifact[field] = value + 1 if isinstance(value, int) else f"{value}_different"
    path.write_text(json.dumps(artifact), encoding="utf-8")
    store = CompositionOutcomeStore(journey.state / "composition-outcomes")
    earlier = store.load(journey.event_id)

    with pytest.raises(EventConstructionReviewError, match="token artifact does not match"):
        journey.recompose()

    assert store.load(journey.event_id) == earlier
    assert journey.assertion_proposals() == []


def test_cli_commands_drive_the_journey_without_json_authoring(
    journey: Journey, capsys: pytest.CaptureFixture[str]
) -> None:
    """IRA-02-A/IRA-03-A/IRA-04-A: the supported commands drive the journey."""
    base = ["--config", str(journey.config)]

    assert (
        cli.main(
            base
            + [
                "review",
                "event-packet",
                "--run",
                journey.run_id,
                "--event",
                journey.event_id,
            ]
        )
        == 0
    )
    packet_json = json.loads(capsys.readouterr().out)
    assert packet_json["hold_reason"] == "assertion_inputs_unavailable"
    subject = packet_json["subject"]
    assert subject == {"text": "HealthyJoCo", "start": 49, "end": 60}
    mentions = [c for c in packet_json["candidates"] if c["exact_text"] == subject["text"]]
    assert len(mentions) == 2
    (selected,) = [c for c in mentions if c["start"] == subject["start"]]
    assert selected["end"] == subject["end"]
    assert selected["type_consistency"] == "conflicting"
    assert selected["type_evidence"]["failed_class_check"] is True
    assert selected["type_evidence"]["predicted_types"][0]["confidence"] == 0.86
    assert selected["linked_entity_classes"]["wikidata_id"] == "Q1000001"
    assert "alternatives" not in selected

    assert (
        cli.main(
            base
            + [
                "review",
                "decide",
                "--run",
                journey.run_id,
                "--event",
                journey.event_id,
                "--candidate-text",
                selected["exact_text"],
                "--candidate-start",
                str(selected["start"]),
                "--identity-kind",
                "organization",
                "--identity",
                "new:HealthyJoCo",
                "--predicate",
                "shared",
                "--assertion-type",
                "reported_observation",
                "--source-authority",
                "secondary",
                "--attribution-basis",
                "direct_document",
                "--reviewer",
                "operator",
            ]
        )
        == 0
    )
    decided = json.loads(capsys.readouterr().out)
    assert decided["predicate"] == "shared"
    paragraph_start = journey.packet().node_start_char
    with sqlite_ledger_transaction(journey.ledger) as repository:
        evidence = repository.get_evidence_target(decided["evidence_target_id"])
        assert evidence is not None
        assert evidence.exact_text == subject["text"]
        assert evidence.start_char == paragraph_start + subject["start"]
        assert evidence.end_char == paragraph_start + subject["end"]

    assert (
        cli.main(
            base
            + [
                "review",
                "recompose",
                "--run",
                journey.run_id,
                "--event",
                journey.event_id,
            ]
        )
        == 0
    )
    recomposed = json.loads(capsys.readouterr().out)
    assert recomposed["status"] == "composed"
    assert recomposed["assertion_status"] == "proposed"
    assert recomposed["predicate"] == "shared"


def test_decision_rollback_on_a_write_failure(
    journey: Journey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """IRA-03-D: a failure after earlier writes rolls every acceptance write back."""
    from kotekomi_adapters.sqlite_ledger import SQLiteLedgerRepository

    packet = journey.packet()
    with sqlite_ledger_transaction(journey.ledger) as repository:
        target_count_before = len(repository.list_evidence_targets())

    def fail_review(self: Any, record: Any) -> None:
        raise OSError("simulated review write failure")

    monkeypatch.setattr(SQLiteLedgerRepository, "save_event_construction_review", fail_review)
    with pytest.raises(OSError, match="simulated review write failure"):
        journey.decide(packet)

    with sqlite_ledger_transaction(journey.ledger) as repository:
        assert repository.list_identity_occurrences() == ()
        assert repository.list_event_construction_reviews() == ()
        assert len(repository.list_evidence_targets()) == target_count_before
        assert [
            change
            for change in repository.list_proposed_changes()
            if change.proposed_json.get("record_type") == "IdentityOccurrence"
        ] == []


def test_proposal_storage_failure_keeps_the_event_held(
    journey: Journey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """IRA-04-E: canonical proposal state commits before the derived outcome."""
    from kotekomi_adapters.sqlite_ledger import SQLiteLedgerRepository

    journey.decide(journey.packet())
    original = SQLiteLedgerRepository.save_proposed_change

    def fail_assertion_proposal(self: Any, record: Any) -> None:
        if record.proposed_json.get("record_type") == "Assertion":
            raise OSError("simulated proposal write failure")
        return original(self, record)

    monkeypatch.setattr(SQLiteLedgerRepository, "save_proposed_change", fail_assertion_proposal)
    with pytest.raises(OSError, match="simulated proposal write failure"):
        journey.recompose()

    stored = CompositionOutcomeStore(journey.state / "composition-outcomes").load(journey.event_id)
    assert stored.status is EventCompositionStatus.HELD
    proposals = journey.assertion_proposals()
    assert proposals == []


def test_outcome_write_failure_recovers_with_one_proposal(
    journey: Journey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """IRA-04-E: a failed derived write recovers on retry without duplicates."""
    journey.decide(journey.packet())
    original = CompositionOutcomeStore.save
    state = {"calls": 0}

    def fail_first(self: Any, record: Any) -> None:
        state["calls"] += 1
        if state["calls"] == 1:
            raise OSError("simulated outcome write failure")
        return original(self, record)

    monkeypatch.setattr(CompositionOutcomeStore, "save", fail_first)
    with pytest.raises(OSError, match="simulated outcome write failure"):
        journey.recompose()

    first = journey.assertion_proposals()
    assert len(first) == 1

    record = journey.recompose()
    assert record.status is EventCompositionStatus.COMPOSED
    second = journey.assertion_proposals()
    assert len(second) == 1
    assert second[0].id == first[0].id


def test_role_boundaries_use_the_complete_selected_span() -> None:
    """P2: statement spans reuse the selector's complete role boundaries."""
    from kotekomi_application import (
        DecontextualizationRoleKind,
        SourceGroundedConjunctSelection,
        SourceGroundedRoleSelection,
        SourceGroundedSelectionResult,
        SourceGroundedSelectionStatus,
        SourceRange,
    )
    from kotekomi_application.source_grounded_selection import role_boundary_ranges

    selection = SourceGroundedSelectionResult.model_construct(
        event_id="sge_multitoken",
        status=SourceGroundedSelectionStatus.SELECTED,
        answer=__import__("kotekomi_application").ConstituentSelectionAnswer.model_construct(),
        realized_roles=(
            SourceGroundedRoleSelection(
                role=DecontextualizationRoleKind.SUBJECT,
                argument_head_token_id="t2",
                conjuncts=(
                    SourceGroundedConjunctSelection(
                        selected_label="C1",
                        canonical_boundary=SourceRange(start=0, end=9, text="Mira Chen"),
                    ),
                ),
            ),
            SourceGroundedRoleSelection(
                role=DecontextualizationRoleKind.OBJECT,
                argument_head_token_id="t5",
                conjuncts=(
                    SourceGroundedConjunctSelection(
                        selected_label="C2",
                        canonical_boundary=SourceRange(start=19, end=32, text="the agreement"),
                    ),
                ),
            ),
        ),
    )

    ranges = role_boundary_ranges(selection, "Mira Chen supports the agreement")

    assert ranges[DecontextualizationRoleKind.SUBJECT] == SourceRange(
        start=0, end=9, text="Mira Chen"
    )
    assert ranges[DecontextualizationRoleKind.OBJECT] == SourceRange(
        start=19, end=32, text="the agreement"
    )


def test_held_event_preview_does_not_commit_prerequisites(
    journey: Journey, monkeypatch: pytest.MonkeyPatch
) -> None:
    packet = journey.packet()
    before = journey.ledger.read_bytes()
    outcome_path = journey.state / "composition-outcomes" / f"{journey.event_id}.json"
    outcome_before = outcome_path.read_bytes()
    decision = journey.decision(packet)

    def archive_digest() -> dict[Path, str]:
        return {
            p.relative_to(journey.archive): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in journey.archive.rglob("*")
            if p.is_file()
        }

    archive_before = archive_digest()

    def preview(choice: EventConstructionDecisionInput = decision):
        return preview_held_event_construction(
            ledger_path=journey.ledger,
            archive_path=journey.archive,
            ingestion_run_id=journey.run_id,
            event_id=journey.event_id,
            decision=choice,
            expected_packet_sha256=held_event_packet_sha256(packet),
            now=NOW,
        )

    first = preview()
    assert first.review.subject_identity_id
    assert first.composition.assertion is not None
    assert first.prepared_assertion.accepted_record.id == first.composition.assertion.id
    assert first.identity_proposal is not None
    assert first.identity_proposal.review_status.value == "approved"
    assert first.assertion_proposal.review_status.value == "pending"
    assert first.revision_sha256 == preview().revision_sha256
    # The same retained bytes and derived outcome remain unchanged.
    assert journey.ledger.read_bytes() == before
    assert outcome_path.read_bytes() == outcome_before
    with pytest.raises(EventConstructionReviewError):
        preview(replace(decision, candidate_end=decision.candidate_end + 1))
    assert journey.ledger.read_bytes() == before
    assert outcome_path.read_bytes() == outcome_before

    def fail_after_staged_construction(
        review_input: ReviewProposedChangeInput, repository: SQLiteLedgerRepository
    ) -> None:
        assert repository.list_event_construction_reviews()
        assert repository.list_identity_occurrences()
        assert repository.get_proposed_change(review_input.proposed_change_id) is not None
        raise RuntimeError("late staged acceptance fault")

    monkeypatch.setattr(
        "kotekomi_pipelines.event_review_workflow.prepare_proposed_change_approval",
        fail_after_staged_construction,
    )
    with pytest.raises(RuntimeError, match="late staged acceptance fault"):
        preview()
    assert journey.ledger.read_bytes() == before
    assert outcome_path.read_bytes() == outcome_before
    assert archive_digest() == archive_before
    with sqlite_ledger_transaction(journey.ledger) as repository:
        assert repository.list_identity_occurrences() == ()
        assert repository.list_event_construction_reviews() == ()
        assert repository.list_assertions() == ()


def _held_patch_request(journey: Journey) -> tuple[ReviewPatchCommandService, ReviewPatchPlanInput]:
    from kotekomi_application.graph_patch_review_commands import (
        ReviewPatchRunInput,
        ReviewPatchShowInput,
    )
    from kotekomi_application.graph_patch_review_plan import ReviewPatchPlanInput
    from kotekomi_pipelines.config import load_config
    from kotekomi_pipelines.graph_patch_review_service import create_review_patch_command_service

    service = create_review_patch_command_service(
        load_config(
            config_path=journey.config,
            ledger_path_override=journey.ledger,
            archive_path_override=journey.archive,
        )
    )
    board = service.board(ReviewPatchRunInput(ingestion_run_id=journey.run_id))
    (member,) = tuple(
        m
        for m in board.members
        if m.record_type == "Event"
        and isinstance(lineage := m.proposed_body.get("hybrid_lineage"), dict)
        and lineage.get("source_grounded_event_id") == journey.event_id
    )
    assert member.disposition == "held"
    view = service.show(
        ReviewPatchShowInput(ingestion_run_id=journey.run_id, patch_id=member.proposal_id)
    )
    assert view.held_choices is not None and view.held_choices.supported
    assert view.patch.root_proposal_ids == (member.proposal_id,)
    assert view.patch.proofs == ()
    packet = journey.packet()
    decision = journey.decision(packet)
    held_choice = choose_held_fixture_subject(view.held_choices, decision)
    request = ReviewPatchPlanInput(
        ingestion_run_id=journey.run_id,
        patch_id=member.proposal_id,
        proof_proposal_id=member.proposal_id,
        expected_revision_sha256=view.revision_sha256,
        reviewer=decision.reviewer,
        reviewed_at=NOW,
        canonical_predicate=decision.predicate,
        held_choice=held_choice,
    )
    return service, request


def _held_commit_input(
    plan: HeldReviewPatchPlan, action: Literal["approve", "reject"]
) -> ReviewPatchCommitCommandInput:
    from kotekomi_application.graph_patch_review_commands import ReviewPatchCommitCommandInput
    from kotekomi_application.graph_patch_review_commit import ReviewPatchCommitInput

    request = plan.request
    return ReviewPatchCommitCommandInput(
        displayed_plan=plan,
        decision=ReviewPatchCommitInput(
            patch_id=request.patch_id,
            proof_proposal_id=request.proof_proposal_id,
            expected_board_revision_sha256=request.expected_revision_sha256,
            expected_plan_revision_sha256=plan.revision_sha256,
            decision=action,
            reason="mechanical held review" if action == "reject" else None,
        ),
    )


def test_held_patch_offers_exact_pending_subject_identity(journey: Journey) -> None:
    from kotekomi_application.graph_patch_review_commands import (
        ReviewPatchCommandError,
        ReviewPatchRunInput,
        ReviewPatchShowInput,
    )

    service, request = _held_patch_request(journey)
    board = service.board(ReviewPatchRunInput(ingestion_run_id=journey.run_id))
    (source_identity,) = tuple(
        member
        for member in board.members
        if member.record_type == "Organization"
        and isinstance(body := member.proposed_body.get("record"), dict)
        and body.get("name") == "HealthyJoCo"
    )
    assert source_identity.review_status.value == "pending"
    view = service.show(
        ReviewPatchShowInput(ingestion_run_id=journey.run_id, patch_id=request.patch_id)
    )
    assert view.held_choices is not None
    offered = view.held_choices.model_dump(mode="json").get("pending_subject_identities", [])
    assert len(offered) == 1
    assert offered[0]["proposal_id"] == source_identity.proposal_id
    assert offered[0]["record_id"] == source_identity.record_id
    before = journey.ledger.read_bytes()
    assert request.held_choice is not None
    assert request.held_choice.pending_subject_proposal_id == source_identity.proposal_id
    assert request.held_choice.decision.existing_identity_id == source_identity.record_id
    preview = service.plan_held(request)
    assert preview.construction.identity is not None
    assert preview.construction.identity.id == source_identity.record_id
    assert preview.construction.pending_subject_acceptance is not None
    assert journey.ledger.read_bytes() == before
    foreign = request.held_choice.model_copy(
        update={"pending_subject_proposal_id": request.patch_id}
    )
    with pytest.raises(ReviewPatchCommandError, match="exact displayed source choice"):
        service.plan_held(request.model_copy(update={"held_choice": foreign}))
    duplicate = request.held_choice.model_copy(
        update={
            "pending_subject_proposal_id": None,
            "decision": journey.decision(journey.packet()),
        }
    )
    with pytest.raises(ReviewPatchCommandError, match="creating a duplicate"):
        service.plan_held(request.model_copy(update={"held_choice": duplicate}))
    assert journey.ledger.read_bytes() == before


def test_held_patch_rejected_pending_source_identity_cannot_be_recreated(journey: Journey) -> None:
    from kotekomi_application.graph_patch_review_commands import (
        ReviewPatchCommandError,
        ReviewPatchWorkspaceInput,
    )
    from kotekomi_application.proposed_change_review import reject_proposed_change

    service, request = _held_patch_request(journey)
    assert request.held_choice is not None and request.held_choice.pending_subject_proposal_id
    displayed = service.plan_held(request)
    scan_request = ReviewPatchWorkspaceInput(
        ingestion_run_id=request.ingestion_run_id,
        patch_id=request.patch_id,
        inspect_held_choices=True,
    )
    original_summary = service.workspace(scan_request).queue.held_choice_summary
    assert original_summary is not None
    assert original_summary.revision_sha256 == displayed.request.expected_revision_sha256
    selected = request.held_choice.pending_subject_proposal_id
    with sqlite_ledger_transaction(journey.ledger, immediate=True) as ledger:
        reject_proposed_change(
            ReviewProposedChangeInput(selected, "other-reviewer", NOW, reason="Reject identity"),
            ledger,
        )
    before = journey.ledger.read_bytes()
    with pytest.raises(ReviewPatchCommandError):
        service.commit(_held_commit_input(displayed, "approve"))
    refreshed_service, refreshed = _held_patch_request(journey)
    refreshed_summary = refreshed_service.workspace(scan_request).queue.held_choice_summary
    assert refreshed_summary is not None
    assert refreshed_summary.revision_sha256 != original_summary.revision_sha256
    assert refreshed_summary.revision_sha256 == refreshed.expected_revision_sha256
    assert refreshed.held_choice is not None
    assert refreshed.held_choice.pending_subject_proposal_id is None
    with pytest.raises(
        ReviewPatchCommandError, match="exact source identity is changed or rejected"
    ):
        refreshed_service.plan_held(refreshed)
    assert journey.ledger.read_bytes() == before
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        rejected = ledger.get_proposed_change(selected)
        assert rejected is not None and rejected.review_status.value == "rejected"
        assert not ledger.list_organizations() and not ledger.list_identity_occurrences()
        assert not ledger.list_assertions()


def test_held_patch_atomic_approval_edit_retry_and_late_failure(
    journey: Journey,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from kotekomi_application.graph_patch_review_commands import (
        ReviewPatchCommandError,
        ReviewPatchCommitCommandInput,
    )
    from kotekomi_application.graph_patch_review_held import HeldReviewPatchPlan
    from kotekomi_application.held_event_construction import HeldEventChoice

    before = journey.ledger.read_bytes()
    service, request = _held_patch_request(journey)
    original = service.plan_held(request)
    assert request.held_choice is not None
    assert request.held_choice.pending_subject_proposal_id is not None
    pending = original.construction.pending_subject_acceptance
    assert (
        pending is not None
        and pending.reviewed_change.id == request.held_choice.pending_subject_proposal_id
    )
    assert original.construction.identity is not None
    assert original.construction.identity.id == pending.accepted_record.id
    from pydantic import ValidationError

    for invalid in (
        {"candidate_start": str(request.held_choice.decision.candidate_start)},
        {"foreign": True},
    ):
        payload = request.held_choice.model_dump(mode="json")
        payload["decision"].update(invalid)
        with pytest.raises(ValidationError):
            HeldEventChoice.model_validate_json(json.dumps(payload))
    choice_file = journey.root / "held-choice.json"
    choice_file.write_text(request.held_choice.model_dump_json(), encoding="utf-8")

    def cli_command(args: list[str]) -> str:
        assert (
            cli.main(
                [
                    "--config",
                    str(journey.config),
                    "review",
                    *args,
                    "--ledger-path",
                    str(journey.ledger),
                    "--archive-path",
                    str(journey.archive),
                ]
            )
            == 0
        )
        return capsys.readouterr().out

    cli_plan = HeldReviewPatchPlan.model_validate_json(
        cli_command(
            [
                "plan",
                "--run",
                request.ingestion_run_id,
                "--patch",
                request.patch_id,
                "--proof",
                request.proof_proposal_id,
                "--revision",
                request.expected_revision_sha256,
                "--reviewer",
                request.reviewer,
                "--reviewed-at",
                request.reviewed_at.isoformat(),
                "--canonical-predicate",
                request.held_choice.decision.predicate,
                "--held-choice",
                str(choice_file),
            ]
        )
    )
    assert cli_plan == original
    with pytest.raises(ReviewPatchCommandError):
        service.plan_held(request.model_copy(update={"expected_revision_sha256": "0" * 64}))
    with pytest.raises(ReviewPatchCommandError, match="timezone-aware review timestamp"):
        service.plan_held(request.model_copy(update={"reviewed_at": NOW.replace(tzinfo=None)}))
    assert journey.ledger.read_bytes() == before
    edited = replace(request.held_choice.decision, predicate="shared_plan")
    revised_request = request.model_copy(
        update={
            "canonical_predicate": edited.predicate,
            "held_choice": request.held_choice.model_copy(update={"decision": edited}),
        }
    )
    revised = service.plan_held(revised_request)
    assert revised.revision_sha256 != original.revision_sha256
    assert revised.construction.occurrence == original.construction.occurrence
    assert revised.construction.composition.assertion is not None
    assert revised.construction.composition.assertion.predicate == "shared_plan"
    assert journey.ledger.read_bytes() == before
    assert HeldReviewPatchPlan.model_validate_json(revised.model_dump_json()) == revised
    command = _held_commit_input(revised, "approve")
    original_save = SQLiteLedgerRepository.save_review_patch_decision_receipt

    def fail_after_receipt(
        repository: SQLiteLedgerRepository, receipt: ReviewPatchDecisionReceipt
    ) -> None:
        original_save(repository, receipt)
        assert (
            repository.list_identity_occurrences()
            and repository.list_events()
            and repository.list_assertions()
        )
        assert repository.list_review_patch_decision_receipts()
        staged = repository.get_proposed_change(pending.reviewed_change.id)
        assert staged is not None and staged.review_status.value == "approved"
        assert repository.get_organization(pending.accepted_record.id) is not None
        raise RuntimeError("held decision late failure")

    with monkeypatch.context() as scoped:
        scoped.setattr(
            SQLiteLedgerRepository, "save_review_patch_decision_receipt", fail_after_receipt
        )
        with pytest.raises(RuntimeError, match="held decision late failure"):
            service.commit(command)
    assert journey.ledger.read_bytes() == before
    receipt = service.commit(
        ReviewPatchCommitCommandInput.model_validate_json(command.model_dump_json())
    )
    durable = journey.ledger.read_bytes()
    assert service.commit(command) == receipt
    plan_file = journey.root / "held-plan.json"
    plan_file.write_text(revised.model_dump_json(), encoding="utf-8")
    cli_receipt = ReviewPatchDecisionReceipt.model_validate_json(
        cli_command(
            [
                "commit",
                "--plan",
                str(plan_file),
                "--patch",
                request.patch_id,
                "--proof",
                request.proof_proposal_id,
                "--revision",
                request.expected_revision_sha256,
                "--plan-revision",
                revised.revision_sha256,
                "--decision",
                "approve",
            ]
        )
    )
    assert cli_receipt == receipt
    assert journey.ledger.read_bytes() == durable
    forged_receipt = receipt.model_dump(mode="json")
    forged_receipt["receipt_sha256"] = ""
    forged_receipt["results"][0]["proposal_id"] = "pcg_" + "0" * 24
    with pytest.raises(ValidationError, match="exact pending identity choice"):
        ReviewPatchDecisionReceipt.model_validate_json(json.dumps(forged_receipt))
    with pytest.raises(ReviewPatchCommandError):
        service.commit(_held_commit_input(original, "approve"))
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        (event,) = ledger.list_events()
        (organization,) = ledger.list_organizations()
        (assertion,) = ledger.list_assertions()
        assert event.participant_organization_ids == (organization.id,)
        assert (
            assertion.subject_entity_id == organization.id and assertion.predicate == "shared_plan"
        )
        assert ledger.list_review_patch_decision_receipts() == (receipt,)
        assert len(ledger.list_identity_occurrences()) == 1
        assert receipt.results[0].proposal_id == pending.reviewed_change.id
        assert receipt.results[0].record_id == organization.id == pending.accepted_record.id
        assert len(receipt.results) == 4
        assert receipt.results[-1].proposal_id == request.proof_proposal_id
        assert receipt.results[-1].disposition == "edited"


def test_held_patch_reject_selected_root_without_prerequisites(journey: Journey) -> None:
    service, request = _held_patch_request(journey)
    plan = service.plan_held(request)
    command = _held_commit_input(plan, "reject")
    receipt = service.commit(command)
    assert len(receipt.results) == 1 and receipt.results[0].disposition == "rejected"
    assert service.commit(command) == receipt
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        assert not ledger.list_identity_occurrences() and not ledger.list_assertions()
        assert not ledger.list_events() and not ledger.list_organizations()
        assert not ledger.list_event_construction_reviews()
        assert request.held_choice is not None and request.held_choice.pending_subject_proposal_id
        pending = ledger.get_proposed_change(request.held_choice.pending_subject_proposal_id)
        assert pending is not None and pending.review_status.value == "pending"
        root = ledger.get_proposed_change(request.proof_proposal_id)
        assert root is not None and root.review_status.value == "rejected"


def test_held_patch_refuses_pending_event_with_existing_accepted_id(journey: Journey) -> None:
    from kotekomi_application.graph_patch_review_commands import ReviewPatchCommandError
    from kotekomi_application.proposed_change_review import approve_proposed_change
    from kotekomi_pipelines.event_review_workflow import validate_event_proposal_acceptance

    service, request = _held_patch_request(journey)
    displayed = service.plan_held(request)
    root_id = request.proof_proposal_id
    other_id = (
        "pcg_" + hashlib.sha256(("separate-event-review:" + root_id).encode()).hexdigest()[:24]
    )
    with sqlite_ledger_transaction(journey.ledger, immediate=True) as ledger:
        root = ledger.get_proposed_change(root_id)
        assert root is not None
        # A distinct ordinary review legitimately accepts this exact Event record
        # after the ingestion's pinned base; the held root remains pending.
        ledger.save_proposed_change(root.model_copy(update={"id": other_id}))
        approved = approve_proposed_change(
            ReviewProposedChangeInput(
                other_id,
                "other-reviewer",
                NOW,
                validate_acceptance=validate_event_proposal_acceptance(
                    journey.ledger, journey.archive, ledger
                ),
            ),
            ledger,
        )
        prior = ledger.get_event(displayed.selected_member.record_id)
        assert prior is not None and approved.accepted_record_id == prior.id
        assert not prior.participant_organization_ids
        assert ledger.get_proposed_change(root_id) == root
    durable = journey.ledger.read_bytes()
    # The original displayed revision is stale, but refreshing must not turn
    # the already accepted Event into an overwriteable pending operation.
    with pytest.raises(ReviewPatchCommandError):
        service.commit(_held_commit_input(displayed, "approve"))
    refreshed_service, refreshed = _held_patch_request(journey)
    with pytest.raises(
        ReviewPatchCommandError, match="Pending member already has an accepted record"
    ):
        refreshed_service.plan_held(refreshed)
    # Even a content-rehashed displayed plan on the fresh board must repeat
    # the accepted-ID absence check in the write owner.
    from kotekomi_application.graph_patch_review_commands import ReviewPatchRunInput

    current_board = refreshed_service.board(
        ReviewPatchRunInput(ingestion_run_id=refreshed.ingestion_run_id)
    )
    forged_payload = displayed.model_dump(mode="json")
    forged_payload["revision_sha256"] = ""
    forged_payload["request"] = refreshed.model_dump(mode="json")
    forged_payload["current_head_sha256"] = current_board.current_head_sha256
    forged = HeldReviewPatchPlan.model_validate_json(json.dumps(forged_payload))
    with pytest.raises(
        ReviewPatchCommandError, match="Pending member already has an accepted record"
    ):
        refreshed_service.commit(_held_commit_input(forged, "approve"))
    assert journey.ledger.read_bytes() == durable
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        assert ledger.get_event(prior.id) == prior
        assert ledger.get_proposed_change(root_id) == root
        other = ledger.get_proposed_change(other_id)
        assert other is not None and other.review_status.value == "approved"
        assert not ledger.list_identity_occurrences() and not ledger.list_assertions()


def _accept_prior_held_identity(journey: Journey, displayed: HeldReviewPatchPlan) -> str:
    from kotekomi_application.proposed_change_review import approve_proposed_change
    from kotekomi_domain import Organization

    identity = displayed.construction.identity
    assert isinstance(identity, Organization)
    proposal_id = (
        "pcg_" + hashlib.sha256(("separate-identity:" + identity.id).encode()).hexdigest()[:24]
    )
    with sqlite_ledger_transaction(journey.ledger, immediate=True) as ledger:
        ledger.save_proposed_change(
            ProposedChange(
                id=proposal_id,
                proposed_json={
                    "record_type": "Organization",
                    "stable_label": identity.id,
                    "record": identity.model_dump(mode="json"),
                },
                source_id=displayed.construction.review.source_id,
                document_id=displayed.construction.review.document_id,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        result = approve_proposed_change(
            ReviewProposedChangeInput(proposal_id, "other-reviewer", NOW), ledger
        )
        assert result.accepted_record_id == identity.id
    return identity.id


def _explicit_existing_held_identity(
    request: ReviewPatchPlanInput, identity_id: str
) -> ReviewPatchPlanInput:
    from kotekomi_application.held_event_construction import HeldEventChoice

    assert request.held_choice is not None
    decision = replace(
        request.held_choice.decision,
        identity_decision="existing_identity",
        existing_identity_id=identity_id,
        identity_name=None,
    )
    return request.model_copy(
        update={
            "held_choice": HeldEventChoice(
                packet_sha256=request.held_choice.packet_sha256, decision=decision
            )
        }
    )


def test_held_patch_new_identity_requires_explicit_existing_selection(journey: Journey) -> None:
    from kotekomi_application.graph_patch_review_commands import ReviewPatchCommandError

    service, request = _held_patch_request(journey)
    displayed = service.plan_held(request)
    identity_id = _accept_prior_held_identity(journey, displayed)
    durable = journey.ledger.read_bytes()
    refreshed_service, refreshed = _held_patch_request(journey)
    from kotekomi_application.graph_patch_review_commands import ReviewPatchShowInput

    view = refreshed_service.show(
        ReviewPatchShowInput(
            ingestion_run_id=refreshed.ingestion_run_id, patch_id=refreshed.patch_id
        )
    )
    assert view.held_choices is not None
    assert any(choice.id == identity_id for choice in view.held_choices.accepted_identities)
    with pytest.raises(
        ReviewPatchCommandError, match="Select the existing accepted identity explicitly"
    ):
        refreshed_service.plan_held(refreshed)
    selected = refreshed_service.plan_held(_explicit_existing_held_identity(refreshed, identity_id))
    assert selected.construction.identity is not None
    assert selected.construction.identity.id == identity_id
    assert selected.request.held_choice is not None
    assert selected.request.held_choice.decision.identity_decision == "existing_identity"
    assert journey.ledger.read_bytes() == durable


def test_held_patch_refuses_existing_assertion_id(journey: Journey) -> None:
    from kotekomi_application.evidence_targets import (
        EvidenceValidationInput,
        ensure_evidence_target,
        validate_evidence_target,
    )
    from kotekomi_application.graph_patch_review_commands import ReviewPatchCommandError
    from kotekomi_application.proposed_change_review import approve_proposed_change

    service, request = _held_patch_request(journey)
    displayed = service.plan_held(request)
    identity_id = _accept_prior_held_identity(journey, displayed)
    staged = displayed.construction
    # A separate explicitly reviewed source Assertion uses the same deterministic
    # record id, but a distinct predicate mapping, evidence validation and provenance.
    proposal_id = (
        "pcg_"
        + hashlib.sha256(
            ("separate-assertion:" + staged.assertion_proposal.id).encode()
        ).hexdigest()[:24]
    )
    attempt_id = (
        "eva_"
        + hashlib.sha256(
            ("separate-validation:" + staged.statement_evidence.id).encode()
        ).hexdigest()[:24]
    )
    with sqlite_ledger_transaction(journey.ledger, immediate=True) as ledger:
        ensure_evidence_target(staged.statement_evidence, ledger)
        validation = validate_evidence_target(
            EvidenceValidationInput(
                evidence_target_id=staged.statement_evidence.id,
                attempt_id=attempt_id,
                validator_version="ordinary_review_test_v1",
                validated_at=NOW,
            ),
            ledger,
        )
        assert validation.valid
        body = json.loads(json.dumps(staged.assertion_proposal.proposed_json))
        body["evidence_links"][0]["validation_attempt_id"] = attempt_id
        ledger.save_proposed_change(
            staged.assertion_proposal.model_copy(update={"id": proposal_id, "proposed_json": body})
        )
        approved = approve_proposed_change(
            ReviewProposedChangeInput(
                proposal_id, "other-reviewer", NOW, canonical_predicate="shared_before"
            ),
            ledger,
        )
        prior = ledger.get_assertion(approved.accepted_record_id or "")
        assert prior is not None and prior.id == staged.prepared_assertion.accepted_record.id
        assert prior.predicate == "shared_before"
        root = ledger.get_proposed_change(request.proof_proposal_id)
        assert root is not None and root.review_status.value == "pending"
    durable = journey.ledger.read_bytes()
    refreshed_service, refreshed = _held_patch_request(journey)
    selected = _explicit_existing_held_identity(refreshed, identity_id)
    with pytest.raises(
        ReviewPatchCommandError, match="Pending member already has an accepted record"
    ):
        refreshed_service.plan_held(selected)
    assert journey.ledger.read_bytes() == durable
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        assert ledger.get_assertion(prior.id) == prior
        assert ledger.get_proposed_change(request.proof_proposal_id) == root
        assert not ledger.list_identity_occurrences()
        assert not ledger.list_event_construction_reviews()
