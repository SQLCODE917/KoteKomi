"""One source-bound quoted title through the offline, persisted review workflow."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import pytest
from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_application import (
    EventConstructionReviewError,
    LinguisticAnalysis,
    LinguisticAnalysisInput,
)
from kotekomi_application.mention_proposer import MentionProposalBatch, MentionProposalInput
from kotekomi_domain import ReviewStatus
from kotekomi_pipelines.event_review_workflow import validate_event_proposal_acceptance
from kotekomi_pipelines.hybrid_document_ingestion import _FixtureMentionProposer

from packages.adapters.tests.fixtures.pdf.generate_project_fixtures import _serialize_pdf, _stream
from packages.pipelines.tests.support.operator_journey_fixtures import (
    ChosenAnalyzer,
    choose_held_fixture_subject,
    dependency_analysis,
    install_ingestion_fixtures,
    named_mentions,
)
from packages.pipelines.tests.test_operator_journey import Journey
from packages.pipelines.tests.test_quoted_subject_review import _fresh_review_cli


class _SigningAnalyzer(ChosenAnalyzer):
    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        if 'Mira signed a resolution "Improving Bus Access".' not in request.source_text:
            return super().analyze(request)
        return dependency_analysis(
            request.source_text,
            [
                ("Mira", "PROPN", "nsubj", 2),
                ("signed", "VERB", "root", 0),
                ("a", "DET", "det", 4),
                ("resolution", "NOUN", "obj", 2),
                ('"', "PUNCT", "punct", 6),
                ("Improving", "VERB", "advcl", 2),
                ("Bus", "NOUN", "compound", 8),
                ("Access", "NOUN", "obj", 6),
                ('"', "PUNCT", "punct", 6),
                (".", "PUNCT", "punct", 2),
            ],
            "sign",
        )


@dataclass(frozen=True)
class _SigningCapture:
    journey: Journey
    decision: tuple[str, ...]
    title_choice: str
    complete_object: str


@dataclass(frozen=True)
class _SigningReview(_SigningCapture):
    initial_review_id: str
    narrow_stdout: str


def seed_signing_fixture(root: Path) -> Journey:
    """Capture one source-disjoint signing Event through ordinary ingestion."""
    root.mkdir(parents=True, exist_ok=True)
    source = root / "signing.pdf"
    source.write_bytes(
        _serialize_pdf(
            (
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792 "
                b"] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                _stream(
                    b"BT /F1 14 Tf 55 720 Td "
                    b'(Mira signed a resolution "Improving Bus Access".) Tj ET'
                ),
            )
        )
    )
    with pytest.MonkeyPatch.context() as monkeypatch:
        install_ingestion_fixtures(
            monkeypatch, analyzer=_SigningAnalyzer(), subjects=("Mira",), event_verb="signed"
        )
        original = _FixtureMentionProposer.propose

        def propose(
            provider: _FixtureMentionProposer, request: MentionProposalInput
        ) -> MentionProposalBatch:
            if "Mira signed" in request.source_segments[0].exact_text:
                return named_mentions(("Mira",), request)
            return original(provider, request)

        monkeypatch.setattr(_FixtureMentionProposer, "propose", propose)
        journey = Journey(root)
        journey.prepare()
        ingestion = journey.ingest(source_file_path=source)
    assert ingestion.ingestion_code == 0 and ingestion.ingestion_run_id is not None
    journey.run_id = ingestion.ingestion_run_id
    signing_events: list[str] = []
    for outcome in ingestion.composition_records:
        journey.event_id = outcome.event_id
        candidate_packet = journey.packet()
        if (
            candidate_packet.source_text[
                candidate_packet.trigger_start : candidate_packet.trigger_end
            ]
            == "signed"
        ):
            signing_events.append(outcome.event_id)
    (journey.event_id,) = signing_events
    return journey


@pytest.fixture(scope="module")
def captured_signing(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_SigningCapture]:
    """Capture one exact source; every human review uses its own disposable copy."""
    journey = seed_signing_fixture(tmp_path_factory.mktemp("captured-signing"))
    packet_result = _fresh_review_cli(journey, "event-packet")
    assert packet_result.returncode == 0, packet_result.stderr
    packet = json.loads(packet_result.stdout)
    assert packet["object"]["text"] == "a resolution"
    assert "reviewed_object_title_id" not in packet
    offer = packet["object_title_option"]
    assert offer["quoted_title"]["text"] == '"Improving Bus Access"'
    choice = offer["choice_id"]
    actor = next(candidate for candidate in packet["candidates"] if candidate["subject_role"])
    decision = (
        "--candidate-text",
        "Mira",
        "--candidate-start",
        str(actor["start"]),
        "--identity-kind",
        "actor",
        "--identity",
        "new:Mira",
        "--predicate",
        "signed",
        "--assertion-type",
        "reported_observation",
        "--source-authority",
        "secondary",
        "--attribution-basis",
        "direct_document",
        "--reviewer",
        "operator",
    )
    pristine_ledger = journey.ledger.read_bytes()
    yield _SigningCapture(journey, decision, choice, offer["completed_range"]["text"])
    assert journey.ledger.read_bytes() == pristine_ledger


@pytest.fixture(scope="module")
def reviewed_signing(
    tmp_path_factory: pytest.TempPathFactory, captured_signing: _SigningCapture
) -> Iterator[_SigningReview]:
    """Retain the existing legacy narrow review for renewal scenarios."""
    captured = captured_signing
    journey = captured.journey.copy_to(tmp_path_factory.mktemp("reviewed-signing"))
    initial = _fresh_review_cli(journey, "decide", *captured.decision)
    assert initial.returncode == 0, initial.stderr
    narrow = _fresh_review_cli(journey, "recompose")
    assert narrow.returncode == 0, narrow.stderr
    pristine_ledger = journey.ledger.read_bytes()
    yield _SigningReview(
        journey=journey,
        decision=captured.decision,
        title_choice=captured.title_choice,
        complete_object=captured.complete_object,
        initial_review_id=json.loads(initial.stdout)["review_id"],
        narrow_stdout=narrow.stdout,
    )
    assert journey.ledger.read_bytes() == pristine_ledger


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_fresh_held_title_patch_requires_exact_human_choice(
    tmp_path: Path,
    captured_signing: _SigningCapture,
    monkeypatch: pytest.MonkeyPatch,
    action: Literal["approve", "reject"],
) -> None:
    from dataclasses import replace
    from datetime import UTC, datetime

    from kotekomi_adapters import LocalArchiveStore
    from kotekomi_adapters.sqlite_ledger import SQLiteLedgerRepository
    from kotekomi_application.event_construction_review import EventConstructionDecisionInput
    from kotekomi_application.graph_patch_review_commands import (
        ReviewPatchCommandError,
        ReviewPatchCommitCommandInput,
        ReviewPatchRunInput,
        ReviewPatchShowInput,
    )
    from kotekomi_application.graph_patch_review_commit import (
        ReviewPatchCommitInput,
        ReviewPatchDecisionReceipt,
    )
    from kotekomi_application.graph_patch_review_held import (
        HeldReviewPatchPlan,
        VerifiedHeldEventSource,
        held_event_id,
    )
    from kotekomi_application.graph_patch_review_plan import ReviewPatchPlanInput
    from kotekomi_application.hybrid_document_orchestration import HybridStageId
    from kotekomi_domain import (
        Assertion,
        AssertionType,
        AttributionBasis,
        IdentityOccurrenceKind,
        IngestionRun,
        SourceAuthority,
    )
    from kotekomi_pipelines.config import load_config
    from kotekomi_pipelines.graph_patch_review_service import create_review_patch_command_service

    journey = captured_signing.journey.copy_to(tmp_path)
    config = load_config(
        config_path=journey.config, ledger_path_override=None, archive_path_override=None
    )
    service = create_review_patch_command_service(config)
    board = service.board(ReviewPatchRunInput(ingestion_run_id=journey.run_id))
    (held,) = tuple(
        member
        for member in board.members
        if member.record_type == "Event"
        and member.disposition == "held"
        and held_event_id(member) == journey.event_id
    )
    from kotekomi_application import ingestion_inspection_reader as reader

    full_reads: list[str] = []
    full_reader = reader._load_covered_run_paragraphs

    def count_full_reader(run: IngestionRun, *args: Any, **kwargs: Any):
        full_reads.append(run.id)
        return full_reader(run, *args, **kwargs)

    monkeypatch.setattr(reader, "_load_covered_run_paragraphs", count_full_reader)
    from kotekomi_application import graph_patch_review_held as held_reader

    selected_cold_reads: list[str] = []
    load_cold = reader.load_inspection_paragraph

    def count_selected_cold(input: Any, *args: Any, **kwargs: Any):
        selected_cold_reads.append(input.paragraph_node_id)
        return load_cold(input, *args, **kwargs)

    monkeypatch.setattr(held_reader, "load_inspection_paragraph", count_selected_cold)
    view = service.show(
        ReviewPatchShowInput(ingestion_run_id=journey.run_id, patch_id=held.proposal_id)
    )
    if action == "approve":
        assert full_reads == [], "The exact held view already verified this Run's committed source."
    choices = view.held_choices
    assert choices is not None and choices.supported
    title = choices.object_title_choice
    assert title is not None and title.choice_id == captured_signing.title_choice
    assert title.evidence.selected_object_range.text == "a resolution"
    assert (
        title.evidence.quoted_title is not None
        and title.evidence.quoted_title.text == '"Improving Bus Access"'
    )
    assert title.evidence.completed_range.text == captured_signing.complete_object
    (subject,) = choices.subject_choices
    decision = EventConstructionDecisionInput(
        candidate_start=subject.start,
        candidate_end=subject.end,
        exact_text=subject.exact_text,
        identity_kind=IdentityOccurrenceKind.ACTOR,
        identity_decision="new_identity",
        identity_name="Mira",
        existing_identity_id=None,
        predicate="signed",
        assertion_type=AssertionType.REPORTED_OBSERVATION,
        source_authority=SourceAuthority.SECONDARY,
        attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
        reviewer="fixture",
        object_title_choice_id=title.choice_id,
    )
    # The fixture's native name classifier intentionally supplies an Organization.
    # An explicit human Actor correction does not approve that wrong-kind proposal.
    (wrong_kind,) = choices.pending_subject_identities
    assert wrong_kind.identity_kind is IdentityOccurrenceKind.ORGANIZATION
    choice = choose_held_fixture_subject(choices, decision)
    assert choice.pending_subject_proposal_id is None
    decision = choice.decision
    request = ReviewPatchPlanInput(
        ingestion_run_id=journey.run_id,
        patch_id=held.proposal_id,
        proof_proposal_id=held.proposal_id,
        expected_revision_sha256=view.revision_sha256,
        reviewer=decision.reviewer,
        reviewed_at=datetime(2026, 12, 30, 4, 0, tzinfo=UTC),
        canonical_predicate=decision.predicate,
        held_choice=choice,
    )
    before = journey.ledger.read_bytes()
    for invalid in (None, "0" * 64):
        changed = replace(decision, object_title_choice_id=invalid)
        with pytest.raises(ReviewPatchCommandError):
            service.plan_held(
                request.model_copy(
                    update={"held_choice": choice.model_copy(update={"decision": changed})}
                )
            )
        assert journey.ledger.read_bytes() == before
    with pytest.raises(ReviewPatchCommandError):
        service.plan_held(
            request.model_copy(
                update={"held_choice": choice.model_copy(update={"packet_sha256": "0" * 64})}
            )
        )
    assert journey.ledger.read_bytes() == before
    full_reads.clear()
    selected_cold_reads.clear()
    plan = service.plan_held(request)
    assert len(selected_cold_reads) == 1, (
        "Only the independent post-staging selected cold revalidation should replay lower evidence."
    )
    assert "pending_subject_proposal_id" not in choice.model_dump(mode="json")
    assert "pending_subject_acceptance" not in plan.model_dump(mode="json")["construction"]
    assert full_reads == [], (
        "The held plan already verified the board; only its selected source needs revalidation."
    )
    assert plan.construction.review.reviewed_object_title_id == title.choice_id
    prepared = plan.construction.prepared_assertion.accepted_record
    assert isinstance(prepared, Assertion) and prepared.predicate == "signed"
    assert prepared.object_value == captured_signing.complete_object
    assert captured_signing.complete_object in plan.construction.statement_evidence.exact_text
    assert journey.ledger.read_bytes() == before
    forged = plan.model_dump(mode="json", exclude={"revision_sha256"})
    forged["construction"]["review"]["reviewed_object_title_id"] = "0" * 64
    with pytest.raises(ValueError, match="exact displayed human construction"):
        HeldReviewPatchPlan.model_validate_json(json.dumps(forged))
    command = ReviewPatchCommitCommandInput(
        displayed_plan=plan,
        decision=ReviewPatchCommitInput(
            patch_id=held.proposal_id,
            proof_proposal_id=held.proposal_id,
            expected_board_revision_sha256=request.expected_revision_sha256,
            expected_plan_revision_sha256=plan.revision_sha256,
            decision=action,
            reason="not the selected title" if action == "reject" else None,
        ),
    )
    if action == "approve":
        archive = LocalArchiveStore(journey.archive)
        receipt_path = journey.archive / archive.ingestion_evidence_path(
            "HybridParagraphReceipt", held.source_receipt_ids[0]
        )
        receipt_bytes = receipt_path.read_bytes()
        stage = next(
            row
            for row in json.loads(receipt_bytes)["stages"]
            if row["stage_id"] == HybridStageId.HP6_EVENT_SEMANTICS.value
        )
        stage_path = journey.archive / archive.ingestion_evidence_path(
            stage["stage_id"], stage["output_id"]
        )
        # The same selected paragraph contains a legitimate model abstention
        # with a retained raw response; absence of a semantic proposal is not
        # permission to accept changed execution bytes.
        hp1 = next(
            row
            for row in json.loads(receipt_bytes)["stages"]
            if row["stage_id"] == HybridStageId.HP1_MENTIONS.value
        )
        hp1_path = journey.archive / archive.ingestion_evidence_path(
            hp1["stage_id"], hp1["output_id"]
        )
        from hashlib import sha256

        with sqlite_ledger_transaction(journey.ledger, create=False) as repository:
            abstained = next(
                run
                for run_id in json.loads(hp1_path.read_bytes())["model_run_ids"]
                if (run := repository.get_model_run(run_id)) is not None
                and run.status.value == "abstained"
                and run.output_digest is not None
            )
        abstained_path = journey.archive / archive.ingestion_evidence_path(
            "ModelRunOutput", abstained.id
        )
        assert sha256(abstained_path.read_bytes()).hexdigest() == abstained.output_digest
        load_selected = VerifiedHeldEventSource.load_paragraph
        project_selected = VerifiedHeldEventSource.project_verified_paragraph
        token_path = (
            journey.ledger.parent
            / "token-artifacts"
            / (json.loads(receipt_bytes)["paragraph_node_id"] + ".json")
        )
        for target, missing, after_effects in (
            (receipt_path, False, False),
            (receipt_path, True, False),
            (stage_path, False, True),
            (token_path, False, True),
            (abstained_path, False, True),
            (abstained_path, True, True),
        ):
            original_bytes = target.read_bytes()
            selected_reads = 0

            def changed_source(
                source: VerifiedHeldEventSource,
                *args: Any,
                target: Path = target,
                missing: bool = missing,
                after_effects: bool = after_effects,
                original_bytes: bytes = original_bytes,
                **kwargs: Any,
            ):
                nonlocal selected_reads
                selected_reads += 1
                if after_effects:
                    # The independently cold acceptance owner still rechecks
                    # selected lower bytes after provisional identity/review effects.
                    repository = args[0]
                    assert repository.list_identity_occurrences()
                    assert repository.list_event_construction_reviews()
                if missing:
                    target.unlink()
                elif target == token_path:
                    token_artifact = json.loads(original_bytes)
                    signed = next(t for t in token_artifact["tokens"] if t["text"] == "signed")
                    signed["lemma"] = "altered"
                    target.write_text(json.dumps(token_artifact))
                else:
                    target.write_bytes(original_bytes + b"\n")
                read = load_selected if after_effects else project_selected
                return read(source, *args, **kwargs)

            try:
                with monkeypatch.context() as fault:
                    fault.setattr(
                        VerifiedHeldEventSource,
                        "load_paragraph" if after_effects else "project_verified_paragraph",
                        changed_source,
                    )
                    try:
                        service.plan_held(request)
                    except ReviewPatchCommandError:
                        pass
                    else:
                        pytest.fail(f"Selected proof tamper was not refused: {target.name}")
            finally:
                # The token artifact is opened after the paragraph reader
                # returns. Restore the fixture only after the command ends.
                target.write_bytes(original_bytes)
            assert selected_reads == 1
            assert journey.ledger.read_bytes() == before
            assert target.read_bytes() == original_bytes

        def foreign_source(source: VerifiedHeldEventSource, *args: Any, **kwargs: Any):
            foreign = replace(
                source,
                member=source.member.model_copy(update={"source_receipt_ids": ("hpr_foreign",)}),
            )
            return project_selected(foreign, *args, **kwargs)

        with monkeypatch.context() as fault:
            fault.setattr(VerifiedHeldEventSource, "project_verified_paragraph", foreign_source)
            with pytest.raises(ReviewPatchCommandError, match="selected receipt"):
                service.plan_held(request)
        assert journey.ledger.read_bytes() == before

        def mutated_projection(source: VerifiedHeldEventSource, *args: Any, **kwargs: Any):
            bindings = tuple(
                (
                    checkpoint,
                    replace(
                        validated,
                        stage_outputs={
                            **validated.stage_outputs,
                            HybridStageId.HP6_EVENT_SEMANTICS: None,
                        },
                    )
                    if checkpoint.receipt_id == held.source_receipt_ids[0]
                    else validated,
                )
                for checkpoint, validated in source.source.bindings
            )
            changed = replace(source, source=replace(source.source, bindings=bindings))
            return project_selected(changed, *args, **kwargs)

        with monkeypatch.context() as fault:
            fault.setattr(VerifiedHeldEventSource, "project_verified_paragraph", mutated_projection)
            with pytest.raises(ReviewPatchCommandError, match="selected receipt"):
                service.plan_held(request)
        assert journey.ledger.read_bytes() == before

        def mutated_bundle(source: VerifiedHeldEventSource, *args: Any, **kwargs: Any):
            validated = next(
                item
                for checkpoint, item in source.source.bindings
                if checkpoint.receipt_id == held.source_receipt_ids[0]
            )
            metrics = validated.bundle.quality_report.metric_values
            assert "review_projection_poison" not in metrics
            metrics["review_projection_poison"] = True
            try:
                return project_selected(source, *args, **kwargs)
            finally:
                del metrics["review_projection_poison"]

        with monkeypatch.context() as fault:
            fault.setattr(VerifiedHeldEventSource, "project_verified_paragraph", mutated_bundle)
            with pytest.raises(ReviewPatchCommandError, match="selected receipt"):
                service.plan_held(request)
        assert journey.ledger.read_bytes() == before
        save_receipt = SQLiteLedgerRepository.save_review_patch_decision_receipt

        def fail_after_title(
            repository: SQLiteLedgerRepository, receipt: ReviewPatchDecisionReceipt
        ) -> None:
            save_receipt(repository, receipt)
            (review,) = repository.list_event_construction_reviews()
            assert review.reviewed_object_title_id == title.choice_id
            assert (
                repository.list_assertions()
                and repository.list_events()
                and repository.list_identity_occurrences()
            )
            raise RuntimeError("late title patch failure")

        with monkeypatch.context() as fault:
            fault.setattr(
                SQLiteLedgerRepository, "save_review_patch_decision_receipt", fail_after_title
            )
            with pytest.raises(RuntimeError, match="late title patch failure"):
                service.commit(command)
        assert journey.ledger.read_bytes() == before
    receipt = service.commit(command)
    assert service.commit(command) == receipt
    with sqlite_ledger_transaction(journey.ledger, create=False) as ledger:
        proposal = ledger.get_proposed_change(held.proposal_id)
        assert proposal is not None
        if action == "reject":
            assert proposal.review_status is ReviewStatus.REJECTED
            assert (
                not ledger.list_assertions()
                and not ledger.list_actors()
                and not ledger.list_events()
            )
            assert (
                not ledger.list_event_construction_reviews()
                and not ledger.list_identity_occurrences()
            )
            assert len(receipt.results) == 1
        else:
            (assertion,) = ledger.list_assertions()
            (event,) = ledger.list_events()
            (actor,) = ledger.list_actors()
            (review,) = ledger.list_event_construction_reviews()
            assert assertion.subject_entity_id == actor.id and assertion.predicate == "signed"
            assert assertion.object_value == captured_signing.complete_object
            assert event.participant_actor_ids == (actor.id,)
            assert not ledger.list_organizations()
            wrong_proposal = ledger.get_proposed_change(wrong_kind.proposal_id)
            assert (
                wrong_proposal is not None and wrong_proposal.review_status is ReviewStatus.PENDING
            )
            assert review.reviewed_object_title_id == title.choice_id
            assert proposal.review_status is ReviewStatus.EDITED and len(receipt.results) == (
                4 if choice.pending_subject_proposal_id else 3
            )


@pytest.mark.parametrize("retained_proposal_id", [False, True], ids=["current", "retained-id"])
def test_exact_title_refines_only_an_explicit_signing_review(
    tmp_path: Path, reviewed_signing: _SigningReview, retained_proposal_id: bool
) -> None:
    journey = reviewed_signing.journey.copy_to(tmp_path)
    decision = reviewed_signing.decision
    choice = reviewed_signing.title_choice
    (old_proposal,) = journey.assertion_proposals()
    old_record = old_proposal.proposed_json["record"]
    assert isinstance(old_record, dict) and old_record["object_value"] == "a resolution"
    if not retained_proposal_id:
        with sqlite_ledger_transaction(journey.ledger, create=False) as ledger:
            validate = validate_event_proposal_acceptance(journey.ledger, journey.archive, ledger)
            validate(old_proposal)
            forged = {
                **old_proposal.proposed_json,
                "record": {**old_record, "object_value": reviewed_signing.complete_object},
            }
            with pytest.raises(EventConstructionReviewError, match="object or support differs"):
                validate(old_proposal.model_copy(update={"proposed_json": forged}))
    if retained_proposal_id:
        original_id = old_proposal.id
        old_proposal = old_proposal.model_copy(update={"id": "pcg_" + "f" * 24})
        with sqlite3.connect(journey.ledger) as connection:
            connection.execute(
                "UPDATE proposed_changes SET id=?, payload_json=? WHERE id=?",
                (old_proposal.id, old_proposal.model_dump_json(), original_id),
            )
        assert _fresh_review_cli(journey, "recompose").stdout == reviewed_signing.narrow_stdout
        assert [proposal.id for proposal in journey.assertion_proposals()] == [old_proposal.id]
    initial_ledger = journey.ledger.read_bytes()
    wrong = _fresh_review_cli(journey, "decide", *decision, "--object-title-choice", "0" * 64)
    assert wrong.returncode == 2 and "does not match this Event" in wrong.stderr
    assert journey.ledger.read_bytes() == initial_ledger
    fresh = _fresh_review_cli(journey, "decide", *decision, "--object-title-choice", choice)
    assert fresh.returncode == 0, fresh.stderr
    assert json.loads(fresh.stdout)["reviewed_object_title_id"] == choice
    assert (
        _fresh_review_cli(journey, "decide", *decision, "--object-title-choice", choice).stdout
        == fresh.stdout
    )
    if not retained_proposal_id:
        with sqlite_ledger_transaction(journey.ledger, create=False) as ledger:
            validate = validate_event_proposal_acceptance(journey.ledger, journey.archive, ledger)
            with pytest.raises(EventConstructionReviewError, match="older signing review"):
                validate(old_proposal)
    first = _fresh_review_cli(journey, "recompose")
    assert first.returncode == 0 and json.loads(first.stdout)["status"] == "composed", first.stderr
    assert _fresh_review_cli(journey, "recompose").stdout == first.stdout
    with sqlite_ledger_transaction(journey.ledger) as ledger:
        review = ledger.get_event_construction_review_for_event(journey.event_id)
        assert review is not None and review.reviewed_object_title_id == choice
        assert ledger.get_event_construction_review(reviewed_signing.initial_review_id) is not None
        assert len(ledger.list_identity_occurrences()) == 1
        assert ledger.list_assertions() == ()
        prior = ledger.get_proposed_change(old_proposal.id)
        assert prior is not None and prior.review_status is ReviewStatus.SUPERSEDED
        target = ledger.get_evidence_target(review.statement_evidence_target_id)
        assert target is not None
        assert target.exact_text == 'Mira signed a resolution "Improving Bus Access"'
    (pending,) = [
        p for p in journey.assertion_proposals() if p.review_status is ReviewStatus.PENDING
    ]
    record = pending.proposed_json["record"]
    assert isinstance(record, dict)
    assert record["object_value"] == 'a resolution "Improving Bus Access"'
    assert record["evidence_target_ids"] == [target.id]
    with sqlite_ledger_transaction(journey.ledger, create=False) as ledger:
        validate = validate_event_proposal_acceptance(journey.ledger, journey.archive, ledger)
        validate(pending)
        forged = {
            **pending.proposed_json,
            "record": {**record, "evidence_target_ids": old_record["evidence_target_ids"]},
        }
        with pytest.raises(EventConstructionReviewError, match="object or support differs"):
            validate(pending.model_copy(update={"proposed_json": forged}))
