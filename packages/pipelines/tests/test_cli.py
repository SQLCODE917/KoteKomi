import hashlib
import json
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import kotekomi_pipelines.cli as cli
import kotekomi_pipelines.event_review_workflow as event_review_workflow
import pytest
from kotekomi_adapters import LocalArchiveStore, SQLiteLedgerInitializer
from kotekomi_application import (
    EntityLinkingInput,
    EntityLinkingPort,
    EventConstructionDecisionInput,
    EventReviewPacket,
    EventSemanticRoute,
    HybridEntityGroundingCommand,
    HybridEntityGroundingResult,
    HybridEntityGroundingStatus,
    HybridEventSemanticsCommand,
    HybridEventSemanticsPreview,
    HybridEventSemanticsResult,
    HybridEventSemanticsStatus,
    HybridEventTriggerCommand,
    HybridEventTriggerPrompts,
    HybridEventTriggerResult,
    HybridEventTriggerStatus,
    HybridMentionPreviewResult,
    HybridPreviewStatus,
    HybridProposalResult,
    HybridReferencePreviewCommand,
    HybridReferencePreviewResult,
    ListModelRunLogsInput,
    ListModelRunLogsResult,
    ModelRunLogEntry,
    ModelRunLogLedger,
    ModelRuntimeStatus,
    ReviewActionPlan,
    ReviewActionPlanInputRequirement,
    ReviewCandidateIdentity,
    ReviewNextResult,
    ReviewPacket,
    ReviewPacketMetadata,
    build_hybrid_entity_grounding_preview_record,
    build_hybrid_event_semantics_preview,
    build_hybrid_event_trigger_preview,
    build_hybrid_extraction_preview,
    build_hybrid_proposal_plan_record,
    build_hybrid_reference_preview_record,
    canonical_hybrid_event_semantics_preview_bytes,
    hybrid_entity_grounding_preview_sha256,
    hybrid_event_semantics_preview_sha256,
    hybrid_event_trigger_preview_sha256,
    hybrid_extraction_preview_sha256,
    hybrid_reference_preview_sha256,
)
from kotekomi_domain import (
    AssertionType,
    AttributionBasis,
    EventConstructionReview,
    IdentityOccurrenceKind,
    ReviewStatus,
    SourceAuthority,
    hybrid_event_semantics_profile_sha256,
)
from kotekomi_pipelines.cli import main
from kotekomi_pipelines.config import (
    CheckoutBuildIdentityError,
    EntityLinkingConfig,
    ModelExecutionConfig,
    PipelineConfig,
    checkout_artifact_digest,
    derive_checkout_build_identity,
    load_config,
    load_processing_storage_config,
)

USER_INGEST_FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "source_files"
    / "anthropic_model_release_review.md"
)


def test_review_commands_expose_optional_canonical_predicate() -> None:
    parser = cli.build_parser()

    approve = parser.parse_args(
        [
            "review",
            "approve",
            "--proposed-change-id",
            "pcg_assertion",
            "--reviewer",
            "analyst",
            "--canonical-predicate",
            "has_policy_conflict_with",
        ]
    )
    run_next = parser.parse_args(
        [
            "review",
            "run-next",
            "--decision",
            "approve",
            "--reviewer",
            "analyst",
            "--canonical-predicate",
            "has_policy_conflict_with",
        ]
    )
    edit = parser.parse_args(
        [
            "review",
            "edit",
            "--proposed-change-id",
            "pcg_assertion",
            "--reviewer",
            "analyst",
            "--accepted-record-json",
            "accepted.json",
            "--canonical-predicate",
            "has_policy_conflict_with",
        ]
    )

    ui = parser.parse_args(
        ["review", "ui", "--ingestion-run", "igr_review", "--reviewer", "analyst"]
    )
    assert ui.ingestion_run_id == "igr_review" and ui.reviewer == "analyst"
    assert approve.canonical_predicate == "has_policy_conflict_with"
    assert run_next.canonical_predicate == "has_policy_conflict_with"
    assert edit.canonical_predicate == "has_policy_conflict_with"


def test_review_next_text_renders_scoped_copyable_action_templates() -> None:
    packet = _fixture_review_packet("Organization", "org_example")
    action_plans = (
        _fixture_review_action_plan("approve", ("reviewer",)),
        _fixture_review_action_plan("reject", ("reviewer", "reason")),
        _fixture_review_action_plan(
            "edit",
            ("reviewer", "accepted_record_json"),
        ),
    )

    rendered = cli.review_next_text(
        ReviewNextResult(True, None, packet, action_plans),
        config_path=Path("/tmp/kotekomi.toml"),
        ledger_path_override=Path("/tmp/kotekomi.db"),
    )

    assert "uv run kotekomi \\" in rendered
    assert "--config /tmp/kotekomi.toml \\" in rendered
    assert "--decision approve \\" in rendered
    assert "--reviewer <REVIEWER_NAME> \\" in rendered
    assert "--reason <REJECTION_REASON>" in rendered
    assert "--accepted-record-json <PATH_TO_CORRECTED_RECORD_JSON>" in rendered
    assert "--record-type Organization \\" in rendered
    assert "--source-id src_example \\" in rendered
    assert "--document-id doc_example \\" in rendered
    assert "--ledger-path /tmp/kotekomi.db" in rendered
    assert "Replace placeholders before running:" in rendered
    assert "missing reviewer" not in rendered
    assert (
        "--decision approve \\\n"
        "      --record-type Organization \\\n"
        "      --source-id src_example \\\n"
        "      --document-id doc_example \\\n"
        "      --ledger-path /tmp/kotekomi.db \\\n"
        "      --reviewer <REVIEWER_NAME>"
    ) in rendered
    reject_section = rendered.split("  reject:\n", maxsplit=1)[1].split("  edit:\n", maxsplit=1)[0]
    assert reject_section.index("--document-id") < reject_section.index("--reviewer")
    assert reject_section.index("--reviewer") < reject_section.index("--reason")


def test_review_next_assertion_template_requests_canonical_predicate() -> None:
    packet = _fixture_review_packet("Assertion", "ast_example")
    action_plan = _fixture_review_action_plan(
        "approve",
        ("reviewer", "canonical_predicate"),
    )

    rendered = cli.review_next_text(
        ReviewNextResult(True, None, packet, (action_plan,)),
        config_path=None,
        ledger_path_override=None,
    )

    assert "--canonical-predicate <LOWER_SNAKE_CASE_PREDICATE>" in rendered
    assert "--config" not in rendered
    assert rendered.index("--document-id") < rendered.index("--reviewer")
    assert rendered.index("--reviewer") < rendered.index("--canonical-predicate")


_VALID_REVIEW_DECIDE_ARGUMENTS = [
    "review",
    "decide",
    "--run",
    "igr_fixture",
    "--event",
    "sge_fixture",
    "--candidate-text",
    "Amodei",
    "--identity-kind",
    "actor",
    "--identity",
    "new:Amodei",
    "--predicate",
    "criticized",
    "--assertion-type",
    "reported_observation",
    "--source-authority",
    "secondary",
    "--attribution-basis",
    "direct_document",
    "--reviewer",
    "analyst",
]


def _review_decide_arguments(**overrides: str) -> list[str]:
    arguments = list(_VALID_REVIEW_DECIDE_ARGUMENTS)
    for flag, value in overrides.items():
        position = arguments.index(flag)
        arguments[position + 1] = value
    return arguments


def _review_decide_config(tmp_path: Path) -> PipelineConfig:
    return PipelineConfig(
        ledger_path=tmp_path / "ledger.sqlite",
        archive_path=tmp_path / "archive",
        model_execution=ModelExecutionConfig(
            adapter="fixture",
            endpoint="fixture://local",
            model="fixture",
            timeout_seconds=1.0,
            context_tokens=1024,
            max_output_tokens=128,
        ),
        embedding_profiles={},
        document_retrieval_embedding_profile_id=None,
    )


def _review_decide_packet() -> EventReviewPacket:
    from kotekomi_application.hybrid_entity_grounding import EntityGroundingEligibilityStatus

    source_text = "Amodei criticized the policy."
    digest = hashlib.sha256(source_text.encode()).hexdigest()
    return EventReviewPacket(
        ingestion_run_id="igr_fixture",
        event_id="sge_fixture",
        paragraph_node_id="nod_fixture",
        representation_id="rep_fixture",
        text_view_id="tvw_fixture",
        text_view_digest=digest,
        source_text_sha256=digest,
        token_artifact_sha256="a" * 64,
        source_id="src_fixture",
        document_id="doc_fixture",
        node_start_char=0,
        source_text=source_text,
        trigger_start=7,
        trigger_end=17,
        relation_label="criticize",
        subject_start=0,
        subject_end=6,
        subject_text="Amodei",
        object_start=18,
        object_end=28,
        object_text="the policy",
        statement_start=0,
        statement_end=len(source_text),
        candidates=(
            ReviewCandidateIdentity(
                start=0,
                end=6,
                exact_text="Amodei",
                eligibility=EntityGroundingEligibilityStatus.ELIGIBLE,
                alternatives=(),
                subject_role=True,
            ),
        ),
        accepted_identity_ids=(),
        required_decisions=(),
        hold_reason=None,
        existing_review_id=None,
        evidence_target_id=None,
    )


def test_review_decide_requires_one_matching_occurrence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from dataclasses import replace

    packet = _review_decide_packet()
    text = packet.source_text + " Amodei responded."
    start = text.rindex("Amodei")
    digest = hashlib.sha256(text.encode()).hexdigest()
    (first,) = packet.candidates
    second = first.model_copy(update={"start": start, "end": start + 6, "subject_role": False})
    repeated = replace(
        packet,
        source_text=text,
        source_text_sha256=digest,
        text_view_digest=digest,
        candidates=(first, second),
    )

    def fake_config(**_: object) -> PipelineConfig:
        return _review_decide_config(tmp_path)

    def reject_record(*, decision: Callable[[EventReviewPacket], object], **_: object) -> None:
        decision(repeated)
        pytest.fail("invalid selection reached storage")

    monkeypatch.setattr(cli, "load_config", fake_config)
    monkeypatch.setattr(event_review_workflow, "record_review_decision", reject_record)
    assert repeated.select_candidate("Amodei", 0) == first
    assert repeated.select_candidate("Amodei", start) == second
    assert main(_review_decide_arguments()) == 2
    assert "--candidate-start" in capsys.readouterr().err
    for offset in ("-1", "1", str(len(text))):
        assert main([*_review_decide_arguments(), "--candidate-start", offset]) == 2
        assert "No review candidate" in capsys.readouterr().err


def test_review_decide_classification_parser_offers_only_supported_choices() -> None:
    parser = cli.build_parser()

    parsed = parser.parse_args(_review_decide_arguments())

    assert parsed.assertion_type == "reported_observation"
    assert parsed.source_authority == "secondary"
    assert parsed.attribution_basis == "direct_document"
    assert parsed.object_title_choice is None
    assert (
        parser.parse_args(
            [*_review_decide_arguments(), "--object-title-choice", "a" * 64]
        ).object_title_choice
        == "a" * 64
    )
    assert AssertionType(parsed.assertion_type) is AssertionType.REPORTED_OBSERVATION
    assert SourceAuthority(parsed.source_authority) is SourceAuthority.SECONDARY
    assert AttributionBasis(parsed.attribution_basis) is AttributionBasis.DIRECT_DOCUMENT
    assert parsed.subject_reference_choice is None
    assert (
        parser.parse_args(
            [*_review_decide_arguments(), "--subject-reference-choice", "b" * 64]
        ).subject_reference_choice
        == "b" * 64
    )

    for authority in ("primary", "secondary", "tertiary", "unknown"):
        parsed = parser.parse_args(_review_decide_arguments(**{"--source-authority": authority}))
        assert SourceAuthority(parsed.source_authority) is SourceAuthority(authority)

    for flag, value in (
        ("--assertion-type", "reported_claim"),
        ("--attribution-basis", "second_hand_report"),
        ("--attribution-basis", "anonymous_report"),
        ("--attribution-basis", "unknown"),
        ("--assertion-type", "made_up"),
        ("--source-authority", "made_up"),
        ("--attribution-basis", "made_up"),
    ):
        with pytest.raises(SystemExit) as error:
            parser.parse_args(_review_decide_arguments(**{flag: value}))
        assert error.value.code == 2


def test_review_decide_classification_rejects_unsupported_values_before_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    accessed: list[str] = []

    def reject_config(
        *,
        config_path: Path | None,
        ledger_path_override: Path | None,
        archive_path_override: Path | None,
        **_: object,
    ) -> PipelineConfig:
        accessed.append("config")
        raise AssertionError("configuration accessed before argument validation")

    def reject_record(**_: object) -> EventConstructionReview:
        accessed.append("record")
        raise AssertionError("review storage accessed before argument validation")

    monkeypatch.setattr(cli, "load_config", reject_config)
    monkeypatch.setattr(event_review_workflow, "record_review_decision", reject_record)

    for flag, value in (
        ("--assertion-type", "reported_claim"),
        ("--attribution-basis", "second_hand_report"),
        ("--attribution-basis", "anonymous_report"),
        ("--attribution-basis", "unknown"),
        ("--assertion-type", "made_up"),
        ("--source-authority", "made_up"),
        ("--attribution-basis", "made_up"),
    ):
        with pytest.raises(SystemExit) as error:
            main(_review_decide_arguments(**{flag: value}))
        assert error.value.code == 2

    assert accessed == []


def test_review_decide_classification_preserves_valid_command_arguments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    captured: list[tuple[str, str, EventConstructionDecisionInput]] = []

    def capture_decision(
        *,
        ledger_path: Path,
        archive_path: Path,
        ingestion_run_id: str,
        event_id: str,
        decision: Callable[[EventReviewPacket], event_review_workflow.ReviewDecision],
        now: datetime,
    ) -> EventConstructionReview:
        packet = _review_decide_packet()
        selected = decision(packet)
        assert isinstance(selected, EventConstructionDecisionInput)
        captured.append((ingestion_run_id, event_id, selected))
        return EventConstructionReview(
            id="ecr_fixture",
            event_id=event_id,
            ingestion_run_id=ingestion_run_id,
            paragraph_node_id=packet.paragraph_node_id,
            representation_id=packet.representation_id,
            text_view_id=packet.text_view_id,
            source_text_sha256=packet.source_text_sha256,
            token_artifact_sha256=packet.token_artifact_sha256,
            source_id=packet.source_id,
            document_id=packet.document_id,
            evidence_target_id="etg_fixture",
            statement_evidence_target_id="etg_statement_fixture",
            identity_occurrence_id="ioc_fixture",
            subject_identity_id="act_fixture",
            subject_identity_kind=selected.identity_kind,
            predicate=selected.predicate,
            assertion_type=selected.assertion_type,
            source_authority=selected.source_authority,
            attribution_basis=selected.attribution_basis,
            reviewer=selected.reviewer,
            reviewed_subject_reference_id=selected.subject_reference_choice_id,
            reviewed_object_title_id=selected.object_title_choice_id,
            source_subject_option_id=selected.source_subject_option_id,
            decision_sha256=packet.source_text_sha256,
            provenance_activity_id="prv_fixture",
            created_at=now,
            updated_at=now,
        )

    def fake_config(**_: object) -> PipelineConfig:
        return _review_decide_config(tmp_path)

    monkeypatch.setattr(cli, "load_config", fake_config)
    monkeypatch.setattr(event_review_workflow, "record_review_decision", capture_decision)

    assert main(_review_decide_arguments()) == 0

    run_id, event_id, decision = captured[0]
    assert run_id == "igr_fixture"
    assert event_id == "sge_fixture"
    assert decision.candidate_start == 0
    assert decision.candidate_end == 6
    assert decision.exact_text == "Amodei"
    assert decision.identity_kind is IdentityOccurrenceKind.ACTOR
    assert decision.identity_decision == "new_identity"
    assert decision.identity_name == "Amodei"
    assert decision.existing_identity_id is None
    assert decision.predicate == "criticized"
    assert decision.assertion_type is AssertionType.REPORTED_OBSERVATION
    assert decision.source_authority is SourceAuthority.SECONDARY
    assert decision.attribution_basis is AttributionBasis.DIRECT_DOCUMENT
    assert decision.reviewer == "analyst"
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "review_id": "ecr_fixture",
        "event_id": "sge_fixture",
        "subject_identity_id": "act_fixture",
        "evidence_target_id": "etg_fixture",
        "predicate": "criticized",
    }

    choice = "a" * 64
    assert main([*_review_decide_arguments(), "--object-title-choice", choice]) == 0
    assert captured[-1][2].object_title_choice_id == choice
    assert json.loads(capsys.readouterr().out)["reviewed_object_title_id"] == choice


def test_review_decide_classification_help_and_operator_guide_match_parser(
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = cli.build_parser()

    with pytest.raises(SystemExit) as error:
        parser.parse_args(["review", "decide", "--help"])

    assert error.value.code == 0
    help_text = capsys.readouterr().out
    for supported in (
        "reported_observation",
        "primary",
        "secondary",
        "tertiary",
        "unknown",
        "direct_document",
    ):
        assert supported in help_text
    for unsupported in ("reported_claim", "second_hand_report", "anonymous_report"):
        assert unsupported not in help_text

    guide = (Path(__file__).resolve().parents[3] / "docs" / "operator-ingestion.md").read_text(
        encoding="utf-8"
    )
    for supported in (
        "`reported_observation`",
        "`primary`",
        "`secondary`",
        "`tertiary`",
        "`unknown`",
        "`direct_document`",
    ):
        assert supported in guide
    for unsupported in ("reported_claim", "second_hand_report", "anonymous_report"):
        assert unsupported not in guide


def _fixture_review_packet(record_type: str, stable_label: str) -> ReviewPacket:
    timestamp = datetime(2026, 9, 4, tzinfo=UTC)
    return ReviewPacket(
        proposed_change_id="pcg_example",
        review_status=ReviewStatus.PENDING,
        record_type=record_type,
        stable_label=stable_label,
        proposed_record_json={"id": stable_label},
        metadata=ReviewPacketMetadata(
            source_id="src_example",
            document_id="doc_example",
            model_name=None,
            prompt_id=None,
            provenance_activity_id="prv_example",
            created_at=timestamp,
            updated_at=timestamp,
        ),
        evidence_contexts=(),
        reference_contexts=(),
        assertion_context=None,
    )


def _fixture_review_action_plan(
    action: str,
    requirement_names: tuple[str, ...],
) -> ReviewActionPlan:
    descriptions = {
        "accepted_record_json": "Path to accepted record JSON.",
        "canonical_predicate": "Reviewer-selected canonical predicate.",
        "reason": "Reason for rejecting the ProposedChange.",
        "reviewer": "Reviewer name for the review ProvenanceActivity.",
    }
    return ReviewActionPlan(
        action=action,
        command=f"kotekomi review run-next --decision {action}",
        argv=(),
        ready_to_execute=False,
        missing_inputs=tuple(
            ReviewActionPlanInputRequirement(
                name=name,
                kind="string",
                required=True,
                description=descriptions[name],
            )
            for name in requirement_names
        ),
        blockers=(),
    )


def test_hybrid_mention_preview_command_routes_explicit_source_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = PipelineConfig(
        ledger_path=tmp_path / "kotekomi.db",
        archive_path=tmp_path / "archive",
        model_execution=ModelExecutionConfig(
            "fixture",
            "fixture://local",
            "qwen2.5-fixture",
            300.0,
            16_384,
            512,
        ),
        embedding_profiles={},
        document_retrieval_embedding_profile_id=None,
    )
    received: list[tuple[PipelineConfig, str, str]] = []

    def fake_load_model_config(**kwargs: object) -> PipelineConfig:
        del kwargs
        return config

    def fake_preview_hybrid_mentions(
        *, config: PipelineConfig, representation_id: str, paragraph_node_id: str
    ) -> int:
        received.append((config, representation_id, paragraph_node_id))
        return 0

    monkeypatch.setattr(cli, "_load_model_config", fake_load_model_config)
    monkeypatch.setattr(cli, "preview_hybrid_mentions", fake_preview_hybrid_mentions)

    assert (
        main(
            [
                "extraction",
                "preview-mentions",
                "--representation-id",
                "rep_fixture",
                "--node-id",
                "nod_fixture",
            ]
        )
        == 0
    )
    assert received == [(config, "rep_fixture", "nod_fixture")]


def test_hybrid_mention_preview_prints_exact_portable_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = PipelineConfig(
        ledger_path=tmp_path / "kotekomi.db",
        archive_path=tmp_path / "archive",
        model_execution=ModelExecutionConfig(
            "fixture",
            "fixture://local",
            "qwen2.5-fixture",
            300.0,
            16_384,
            512,
        ),
        embedding_profiles={},
        document_retrieval_embedding_profile_id=None,
    )
    preview = build_hybrid_extraction_preview(
        representation_id="rep_fixture",
        paragraph_node_id="nod_fixture",
        context_manifest_id="ctx_fixture",
        ontology_card_sha256="a" * 64,
        terminal_status=HybridPreviewStatus.COMPLETE,
    )
    digest = hybrid_extraction_preview_sha256(preview)

    class FakeArchive:
        def __init__(self, archive_path: Path) -> None:
            assert archive_path == config.archive_path

        def initialize(self) -> None:
            pass

    @contextmanager
    def fake_transaction(ledger_path: Path) -> Generator[object]:
        assert ledger_path == config.ledger_path
        yield object()

    def fake_run(**kwargs: object) -> HybridMentionPreviewResult:
        assert kwargs["proposal_prompt_bytes"]
        assert kwargs["boundary_adjudication_prompt_bytes"]
        assert kwargs["interpretation_prompt_bytes"]
        assert kwargs["ontology_card_bytes"]
        return HybridMentionPreviewResult(
            preview,
            digest,
            f"extraction/previews/{preview.id}.json",
        )

    def fake_build_runtime(config_value: object) -> object:
        del config_value
        return object()

    def fake_gliner(**_kwargs: object) -> object:
        return object()

    monkeypatch.setattr(cli, "LocalArchiveStore", FakeArchive)
    monkeypatch.setattr(cli, "sqlite_ledger_transaction", fake_transaction)
    monkeypatch.setattr(cli, "build_model_task_runtime", fake_build_runtime)
    monkeypatch.setattr(cli, "GlinerMentionProposer", fake_gliner)
    monkeypatch.setattr(cli, "run_hybrid_mention_preview", fake_run)

    assert (
        cli.preview_hybrid_mentions(
            config=config,
            representation_id="rep_fixture",
            paragraph_node_id="nod_fixture",
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {
        "archive_path": f"extraction/previews/{preview.id}.json",
        "preview_id": preview.id,
        "sha256": digest,
        "status": "complete",
    }


def test_hybrid_reference_command_routes_parent_preview_without_model_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = PipelineConfig(
        ledger_path=tmp_path / "kotekomi.db",
        archive_path=tmp_path / "archive",
        model_execution=ModelExecutionConfig(
            "fixture", "fixture://local", "fixture", 300.0, 1024, 64
        ),
        embedding_profiles={},
        document_retrieval_embedding_profile_id=None,
    )
    received: list[tuple[PipelineConfig, str]] = []

    def fake_load_config(**kwargs: object) -> PipelineConfig:
        del kwargs
        return config

    def fake_resolve(*, config: PipelineConfig, parent_preview_id: str) -> int:
        received.append((config, parent_preview_id))
        return 0

    monkeypatch.setattr(cli, "load_config", fake_load_config)
    monkeypatch.setattr(cli, "resolve_hybrid_references", fake_resolve)

    assert main(["extraction", "resolve-references", "--preview-id", "hxp_fixture"]) == 0
    assert received == [(config, "hxp_fixture")]


def test_hybrid_reference_command_prints_exact_portable_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = PipelineConfig(
        ledger_path=tmp_path / "kotekomi.db",
        archive_path=tmp_path / "archive",
        model_execution=ModelExecutionConfig(
            "fixture", "fixture://local", "fixture", 300.0, 1024, 64
        ),
        embedding_profiles={},
        document_retrieval_embedding_profile_id=None,
    )
    parent = build_hybrid_extraction_preview(
        representation_id="rep_fixture",
        paragraph_node_id="nod_fixture",
        context_manifest_id="ctx_fixture",
        ontology_card_sha256="a" * 64,
        terminal_status=HybridPreviewStatus.COMPLETE,
    )
    preview = build_hybrid_reference_preview_record(
        parent_preview_id=parent.id,
        parent_preview_sha256=hybrid_extraction_preview_sha256(parent),
        representation_id="rep_fixture",
        alias_declarations=(),
        reference_decisions=(),
        traces=(),
    )
    digest = hybrid_reference_preview_sha256(preview)

    class FakeArchive:
        def __init__(self, archive_path: Path) -> None:
            assert archive_path == config.archive_path

        def initialize(self) -> None:
            pass

    @contextmanager
    def fake_transaction(ledger_path: Path) -> Generator[object]:
        assert ledger_path == config.ledger_path
        yield object()

    def fake_run(**kwargs: object) -> HybridReferencePreviewResult:
        assert kwargs["command"] == HybridReferencePreviewCommand(parent.id)
        return HybridReferencePreviewResult(
            preview,
            digest,
            f"extraction/reference-previews/{preview.id}.json",
        )

    monkeypatch.setattr(cli, "LocalArchiveStore", FakeArchive)
    monkeypatch.setattr(cli, "sqlite_ledger_transaction", fake_transaction)
    monkeypatch.setattr(cli, "run_hybrid_reference_preview", fake_run)

    assert cli.resolve_hybrid_references(config=config, parent_preview_id=parent.id) == 0
    assert json.loads(capsys.readouterr().out) == {
        "archive_path": f"extraction/reference-previews/{preview.id}.json",
        "parent_preview_id": parent.id,
        "preview_id": preview.id,
        "sha256": digest,
        "status": "complete",
    }


def test_hybrid_entity_grounding_command_routes_parent_preview(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = PipelineConfig(
        ledger_path=tmp_path / "kotekomi.db",
        archive_path=tmp_path / "archive",
        model_execution=ModelExecutionConfig(
            "fixture", "fixture://local", "fixture", 300.0, 1024, 64
        ),
        embedding_profiles={},
        document_retrieval_embedding_profile_id=None,
    )
    received: list[tuple[PipelineConfig, str]] = []

    def fake_load_config(**kwargs: object) -> PipelineConfig:
        del kwargs
        return config

    def fake_ground(*, config: PipelineConfig, parent_preview_id: str) -> int:
        received.append((config, parent_preview_id))
        return 1

    monkeypatch.setattr(cli, "load_config", fake_load_config)
    monkeypatch.setattr(cli, "ground_hybrid_entities", fake_ground)

    assert main(["extraction", "ground-entities", "--preview-id", "hrp_fixture"]) == 1
    assert received == [(config, "hrp_fixture")]


def test_hybrid_entity_grounding_prints_exact_portable_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = PipelineConfig(
        ledger_path=tmp_path / "kotekomi.db",
        archive_path=tmp_path / "archive",
        model_execution=ModelExecutionConfig(
            "fixture", "fixture://local", "fixture", 300.0, 1024, 64
        ),
        embedding_profiles={},
        document_retrieval_embedding_profile_id=None,
        entity_linking=EntityLinkingConfig(
            adapter="refined",
            timeout_seconds=300.0,
        ),
        model_resource_root=Path("/fixture/model-resources"),
    )
    preview = build_hybrid_entity_grounding_preview_record(
        parent_preview_id="hrp_" + "1" * 24,
        parent_preview_sha256="a" * 64,
        mention_preview_id="hxp_" + "2" * 24,
        mention_preview_sha256="b" * 64,
        representation_id="rep_fixture",
        eligibility=(),
        link_evidence=(),
        extraction_task_ids=(),
        model_run_ids=(),
        traces=(),
        terminal_status=HybridEntityGroundingStatus.COMPLETE,
        diagnostics=(),
    )
    digest = hybrid_entity_grounding_preview_sha256(preview)

    class FakeArchive:
        def __init__(self, archive_path: Path) -> None:
            assert archive_path == config.archive_path

        def initialize(self) -> None:
            pass

    class FakeAdapter:
        def __init__(self, adapter_config: object) -> None:
            del adapter_config

        def close(self) -> None:
            pass

    @contextmanager
    def fake_transaction(ledger_path: Path) -> Generator[object]:
        assert ledger_path == config.ledger_path
        yield object()

    def fake_run(**kwargs: object) -> HybridEntityGroundingResult:
        command = cast(HybridEntityGroundingCommand, kwargs["command"])
        assert command.parent_preview_id == preview.parent_preview_id
        return HybridEntityGroundingResult(
            preview,
            digest,
            f"extraction/entity-grounding-previews/{preview.id}.json",
        )

    monkeypatch.setattr(cli, "LocalArchiveStore", FakeArchive)
    monkeypatch.setattr(cli, "RefinedEntityLinkingAdapter", FakeAdapter)
    monkeypatch.setattr(cli, "sqlite_ledger_transaction", fake_transaction)
    monkeypatch.setattr(cli, "run_hybrid_entity_grounding_preview", fake_run)

    assert (
        cli.ground_hybrid_entities(config=config, parent_preview_id=preview.parent_preview_id) == 0
    )
    assert json.loads(capsys.readouterr().out) == {
        "archive_path": f"extraction/entity-grounding-previews/{preview.id}.json",
        "parent_preview_id": preview.parent_preview_id,
        "preview_id": preview.id,
        "sha256": digest,
        "status": "complete",
    }


def test_hybrid_entity_grounding_missing_runtime_publishes_blocked_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = PipelineConfig(
        ledger_path=tmp_path / "kotekomi.db",
        archive_path=tmp_path / "archive",
        model_execution=ModelExecutionConfig(
            "fixture", "fixture://local", "fixture", 300.0, 1024, 64
        ),
        embedding_profiles={},
        document_retrieval_embedding_profile_id=None,
        model_resource_root=(tmp_path / "model-resources").resolve(),
    )
    preview = build_hybrid_entity_grounding_preview_record(
        parent_preview_id="hrp_" + "1" * 24,
        parent_preview_sha256="a" * 64,
        mention_preview_id="hxp_" + "2" * 24,
        mention_preview_sha256="b" * 64,
        representation_id="rep_fixture",
        eligibility=(),
        link_evidence=(),
        extraction_task_ids=(),
        model_run_ids=(),
        traces=(),
        terminal_status=HybridEntityGroundingStatus.BLOCKED,
        diagnostics=("entity_linking_runtime_unavailable",),
    )
    digest = hybrid_entity_grounding_preview_sha256(preview)

    class FakeArchive:
        def __init__(self, archive_path: Path) -> None:
            assert archive_path == config.archive_path

        def initialize(self) -> None:
            pass

    @contextmanager
    def fake_transaction(ledger_path: Path) -> Generator[object]:
        assert ledger_path == config.ledger_path
        yield object()

    def fake_run(**kwargs: object) -> HybridEntityGroundingResult:
        linker = cast(EntityLinkingPort, kwargs["linker"])
        with pytest.raises(RuntimeError, match="unavailable"):
            linker.link(cast(EntityLinkingInput, object()))
        return HybridEntityGroundingResult(
            preview,
            digest,
            f"extraction/entity-grounding-previews/{preview.id}.json",
        )

    monkeypatch.setattr(cli, "LocalArchiveStore", FakeArchive)
    monkeypatch.setattr(cli, "sqlite_ledger_transaction", fake_transaction)
    monkeypatch.setattr(cli, "run_hybrid_entity_grounding_preview", fake_run)

    assert (
        cli.ground_hybrid_entities(config=config, parent_preview_id=preview.parent_preview_id) == 1
    )
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "blocked"
    assert captured.err == "entity_linking_runtime_unavailable\n"


def test_hybrid_event_trigger_command_routes_parent_preview(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = PipelineConfig(
        ledger_path=tmp_path / "kotekomi.db",
        archive_path=tmp_path / "archive",
        model_execution=ModelExecutionConfig(
            "fixture", "fixture://local", "fixture", 300.0, 1024, 64
        ),
        embedding_profiles={},
        document_retrieval_embedding_profile_id=None,
    )
    received: list[tuple[PipelineConfig, str]] = []

    def fake_load_model_config(**kwargs: object) -> PipelineConfig:
        del kwargs
        return config

    def fake_discover(*, config: PipelineConfig, parent_preview_id: str) -> int:
        received.append((config, parent_preview_id))
        return 0

    monkeypatch.setattr(cli, "_load_model_config", fake_load_model_config)
    monkeypatch.setattr(cli, "discover_hybrid_event_triggers", fake_discover)

    assert main(["extraction", "discover-event-triggers", "--preview-id", "hgp_fixture"]) == 0
    assert received == [(config, "hgp_fixture")]


def test_hybrid_event_trigger_command_prints_portable_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = PipelineConfig(
        ledger_path=tmp_path / "kotekomi.db",
        archive_path=tmp_path / "archive",
        model_execution=ModelExecutionConfig(
            "fixture", "fixture://local", "fixture", 300.0, 1024, 64
        ),
        embedding_profiles={},
        document_retrieval_embedding_profile_id=None,
    )
    preview = build_hybrid_event_trigger_preview(
        parent_preview_id="hgp_" + "1" * 24,
        parent_preview_sha256="a" * 64,
        reference_preview_id="hrp_" + "2" * 24,
        reference_preview_sha256="b" * 64,
        mention_preview_id="hxp_" + "3" * 24,
        mention_preview_sha256="c" * 64,
        representation_id="rep_fixture",
        paragraph_node_id="nod_fixture",
        context_manifest_ids=("ctx_trigger",),
        terminal_status=HybridEventTriggerStatus.COMPLETE,
    )
    digest = hybrid_event_trigger_preview_sha256(preview)

    class FakeArchive:
        def __init__(self, archive_path: Path) -> None:
            assert archive_path == config.archive_path

        def initialize(self) -> None:
            pass

    @contextmanager
    def fake_transaction(ledger_path: Path) -> Generator[object]:
        assert ledger_path == config.ledger_path
        yield object()

    def fake_run(**kwargs: object) -> HybridEventTriggerResult:
        command = cast(HybridEventTriggerCommand, kwargs["command"])
        assert command.parent_preview_id == preview.parent_preview_id
        prompts = cast(HybridEventTriggerPrompts, kwargs["prompts"])
        assert all(prompts.for_route(route) for route in EventSemanticRoute)
        assert kwargs["linguistic_analyzer"]
        assert kwargs["nominalization_analyzer"]
        return HybridEventTriggerResult(
            preview,
            digest,
            f"extraction/event-trigger-previews/{preview.id}.json",
        )

    def fake_runtime(runtime_config: ModelExecutionConfig) -> object:
        assert runtime_config == config.model_execution
        return object()

    monkeypatch.setattr(cli, "LocalArchiveStore", FakeArchive)
    monkeypatch.setattr(cli, "build_model_task_runtime", fake_runtime)
    monkeypatch.setattr(cli, "sqlite_ledger_transaction", fake_transaction)
    monkeypatch.setattr(cli, "run_hybrid_event_trigger_preview", fake_run)

    assert (
        cli.discover_hybrid_event_triggers(
            config=config,
            parent_preview_id=preview.parent_preview_id,
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {
        "archive_path": f"extraction/event-trigger-previews/{preview.id}.json",
        "parent_preview_id": preview.parent_preview_id,
        "preview_id": preview.id,
        "sha256": digest,
        "status": "complete",
        "trigger_count": 0,
    }


@pytest.mark.parametrize("direct_source_assertions", [False, True])
def test_hybrid_event_semantics_command_routes_model_and_format_arguments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    direct_source_assertions: bool,
) -> None:
    config = PipelineConfig(
        ledger_path=tmp_path / "kotekomi.db",
        archive_path=tmp_path / "archive",
        model_execution=ModelExecutionConfig(
            "fixture", "fixture://local", "fixture", 300.0, 1024, 64
        ),
        embedding_profiles={},
        document_retrieval_embedding_profile_id=None,
    )
    received: list[tuple[PipelineConfig, str, str, bool]] = []

    def fake_load_config(**kwargs: object) -> PipelineConfig:
        del kwargs
        return config

    def fake_build(
        *,
        config: PipelineConfig,
        parent_preview_id: str,
        output_format: str,
        direct_source_assertions: bool,
    ) -> int:
        received.append((config, parent_preview_id, output_format, direct_source_assertions))
        return 0

    monkeypatch.setattr(cli, "_load_model_config", fake_load_config)
    monkeypatch.setattr(cli, "build_hybrid_event_semantics", fake_build)

    assert (
        main(
            [
                "extraction",
                "build-event-semantics",
                "--preview-id",
                "htp_fixture",
                "--format",
                "json",
                *(["--direct-source-assertions"] if direct_source_assertions else []),
            ]
        )
        == 0
    )
    assert received == [(config, "htp_fixture", "json", direct_source_assertions)]


def _empty_event_semantics_preview(
    terminal_status: HybridEventSemanticsStatus, diagnostics: tuple[str, ...]
) -> HybridEventSemanticsPreview:
    return build_hybrid_event_semantics_preview(
        parent_preview_id="htp_" + "1" * 24,
        parent_preview_sha256="a" * 64,
        representation_id="rep_fixture",
        paragraph_node_id="nod_fixture",
        ontology_profile_id="hybrid_event_semantics_v4",
        ontology_profile_sha256=hybrid_event_semantics_profile_sha256(),
        frame_selection_prompt_sha256="b" * 64,
        frame_selection_schema_sha256="c" * 64,
        frame_fit_prompt_sha256="d" * 64,
        frame_fit_schema_sha256="e" * 64,
        role_selection_prompt_sha256="d" * 64,
        role_selection_schema_sha256="e" * 64,
        presentation_prompt_sha256="2" * 64,
        presentation_schema_sha256="3" * 64,
        support_prompt_sha256="f" * 64,
        support_schema_sha256="1" * 64,
        terminal_status=terminal_status,
        diagnostics=diagnostics,
    )


@pytest.mark.parametrize("output_format", ("json", "text"))
@pytest.mark.parametrize(
    ("terminal_status", "diagnostics", "expected_exit"),
    (
        (HybridEventSemanticsStatus.COMPLETE, (), 0),
        (HybridEventSemanticsStatus.PARTIAL, ("support_task_failed:fixture",), 1),
    ),
)
def test_hybrid_event_semantics_command_prints_typed_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    output_format: str,
    terminal_status: HybridEventSemanticsStatus,
    diagnostics: tuple[str, ...],
    expected_exit: int,
) -> None:
    config = PipelineConfig(
        ledger_path=tmp_path / "kotekomi.db",
        archive_path=tmp_path / "archive",
        model_execution=ModelExecutionConfig(
            "fixture", "fixture://local", "fixture", 300.0, 1024, 64
        ),
        embedding_profiles={},
        document_retrieval_embedding_profile_id=None,
    )
    preview = _empty_event_semantics_preview(terminal_status, diagnostics)
    digest = hybrid_event_semantics_preview_sha256(preview)

    @contextmanager
    def fake_transaction(ledger_path: Path) -> Generator[object]:
        assert ledger_path == config.ledger_path
        yield object()

    def fake_run(**kwargs: object) -> HybridEventSemanticsResult:
        command = cast(HybridEventSemanticsCommand, kwargs["command"])
        assert command.parent_preview_id == preview.parent_preview_id
        return HybridEventSemanticsResult(preview, digest)

    def fake_runtime(_config: ModelExecutionConfig) -> object:
        return object()

    monkeypatch.setattr(cli, "build_model_task_runtime", fake_runtime)
    monkeypatch.setattr(cli, "sqlite_ledger_transaction", fake_transaction)
    monkeypatch.setattr(cli, "run_hybrid_event_semantics_preview", fake_run)

    assert (
        cli.build_hybrid_event_semantics(
            config=config,
            parent_preview_id=preview.parent_preview_id,
            output_format=output_format,
        )
        == expected_exit
    )
    output = capsys.readouterr().out
    archive_path = f"extraction/event-semantic-previews/{preview.id}.json"
    assert hashlib.sha256((config.archive_path / archive_path).read_bytes()).hexdigest() == digest
    if output_format == "json":
        assert json.loads(output) == {
            "archive_path": archive_path,
            "assignment_count": 0,
            "diagnostics": list(diagnostics),
            "evidence_target_count": 0,
            "event_count": 0,
            "gap_count": 0,
            "judgment_count": 0,
            "model_run_count": 0,
            "ontology_profile_id": "hybrid_event_semantics_v4",
            "ontology_profile_sha256": hybrid_event_semantics_profile_sha256(),
            "outcome_counts": {
                "ambiguous": 0,
                "contradicted": 0,
                "directly_supported": 0,
                "partially_supported": 0,
                "unsupported": 0,
            },
            "parent_preview_id": preview.parent_preview_id,
            "preview_id": preview.id,
            "sha256": digest,
            "statement_count": 0,
            "status": terminal_status.value,
            "target_count": 0,
            "task_count": 0,
        }
    else:
        assert f"Preview: {preview.id}" in output
        assert f"Status: {terminal_status.value}" in output
        assert "Events: 0" in output
        assert "Assignments: 0" in output
        assert "Gaps: 0" in output
        assert "Statements: 0" in output
        assert "Judgments: 0" in output
        for diagnostic in diagnostics:
            assert diagnostic in output


@pytest.mark.parametrize("output_format", ("json", "text"))
def test_hybrid_proposal_command_accepts_a_valid_empty_plan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    output_format: str,
) -> None:
    config_path = tmp_path / "kotekomi.toml"
    config_path.write_text('ledger_path = "kotekomi.db"\narchive_path = "archive"\n')
    plan = build_hybrid_proposal_plan_record(
        parent_preview_id="hsp_" + "1" * 24,
        parent_preview_sha256="a" * 64,
        representation_id="rep_fixture",
        paragraph_node_id="nod_fixture",
        provenance_activity_id="prv_" + "2" * 24,
        diagnostics=("no_source_grounded_events",),
    )

    class FakeArchive:
        def __init__(self, archive_path: Path) -> None:
            assert archive_path == tmp_path / "archive"

        def initialize(self) -> None:
            pass

    @contextmanager
    def fake_transaction(ledger_path: Path) -> Generator[object]:
        assert ledger_path == tmp_path / "kotekomi.db"
        yield object()

    def fake_run(**kwargs: object) -> HybridProposalResult:
        assert kwargs["preview_id"] == plan.parent_preview_id
        return HybridProposalResult(
            plan,
            "b" * 64,
            f"extraction/proposal-plans/{plan.id}.json",
            "created",
        )

    monkeypatch.setattr(cli, "LocalArchiveStore", FakeArchive)
    monkeypatch.setattr(cli, "sqlite_ledger_transaction", fake_transaction)
    monkeypatch.setattr(cli, "run_hybrid_proposal_submission", fake_run)

    assert (
        main(
            [
                "--config",
                str(config_path),
                "extraction",
                "submit-event-changes",
                "--preview-id",
                plan.parent_preview_id,
                "--format",
                output_format,
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert not captured.err
    output = captured.out
    if output_format == "json":
        assert json.loads(output) == {
            "archive_path": f"extraction/proposal-plans/{plan.id}.json",
            "diagnostics": list(plan.diagnostics),
            "disposition_counts": {"proposed": 0},
            "parent_preview_id": plan.parent_preview_id,
            "plan_id": plan.id,
            "proposal_counts": {},
            "publication_disposition": "created",
            "sha256": "b" * 64,
            "status": "completed",
        }
    else:
        assert f"Plan: {plan.id}" in output
        assert "Events proposed: 0" in output
        assert "Pending proposals: 0" in output
        assert plan.diagnostics[0] in output
        assert "Next: kotekomi review next" in output


def test_hybrid_proposal_command_refuses_a_canonical_preview_under_another_identity(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = tmp_path / "kotekomi.toml"
    config_path.write_text('ledger_path = "kotekomi.db"\narchive_path = "custom-archive"\n')
    SQLiteLedgerInitializer(tmp_path / "kotekomi.db").initialize()
    archive_path = tmp_path / "custom-archive"
    LocalArchiveStore(archive_path).initialize()
    requested = _empty_event_semantics_preview(HybridEventSemanticsStatus.COMPLETE, ())
    sibling = _empty_event_semantics_preview(HybridEventSemanticsStatus.PARTIAL, ("fixture_gap",))
    assert requested.id != sibling.id
    staged = archive_path / "extraction" / "event-semantic-previews" / f"{requested.id}.json"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(canonical_hybrid_event_semantics_preview_bytes(sibling))
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}

    assert (
        main(
            [
                "--config",
                str(config_path),
                "extraction",
                "submit-event-changes",
                "--preview-id",
                requested.id,
                "--format",
                "json",
            ]
        )
        == 1
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "HP-7 proposal submission failed: "
        "Stored HybridEventSemanticsPreview failed canonical validation.\n"
    )
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before


def test_hybrid_event_trigger_command_returns_one_for_a_partial_preview(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = PipelineConfig(
        ledger_path=tmp_path / "kotekomi.db",
        archive_path=tmp_path / "archive",
        model_execution=ModelExecutionConfig(
            "fixture", "fixture://local", "fixture", 300.0, 1024, 64
        ),
        embedding_profiles={},
        document_retrieval_embedding_profile_id=None,
    )
    preview = build_hybrid_event_trigger_preview(
        parent_preview_id="hgp_" + "1" * 24,
        parent_preview_sha256="a" * 64,
        reference_preview_id="hrp_" + "2" * 24,
        reference_preview_sha256="b" * 64,
        mention_preview_id="hxp_" + "3" * 24,
        mention_preview_sha256="c" * 64,
        representation_id="rep_fixture",
        paragraph_node_id="nod_fixture",
        context_manifest_ids=("ctx_trigger",),
        terminal_status=HybridEventTriggerStatus.PARTIAL,
        diagnostics=("trigger_task_failed:fixture",),
    )

    class FakeArchive:
        def __init__(self, archive_path: Path) -> None:
            assert archive_path == config.archive_path

        def initialize(self) -> None:
            pass

    @contextmanager
    def fake_transaction(ledger_path: Path) -> Generator[object]:
        assert ledger_path == config.ledger_path
        yield object()

    def fake_runtime(runtime_config: ModelExecutionConfig) -> object:
        assert runtime_config == config.model_execution
        return object()

    def fake_run(**kwargs: object) -> HybridEventTriggerResult:
        del kwargs
        return HybridEventTriggerResult(
            preview,
            hybrid_event_trigger_preview_sha256(preview),
            f"extraction/event-trigger-previews/{preview.id}.json",
        )

    monkeypatch.setattr(cli, "LocalArchiveStore", FakeArchive)
    monkeypatch.setattr(cli, "build_model_task_runtime", fake_runtime)
    monkeypatch.setattr(cli, "sqlite_ledger_transaction", fake_transaction)
    monkeypatch.setattr(cli, "run_hybrid_event_trigger_preview", fake_run)

    assert (
        cli.discover_hybrid_event_triggers(
            config=config,
            parent_preview_id=preview.parent_preview_id,
        )
        == 1
    )
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "partial"
    assert captured.err == "trigger_task_failed:fixture\n"


def test_entrypoint_reports_application_validation_errors_without_traceback(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def failing_main(*, supervise_ingest: bool) -> int:
        assert supervise_ingest
        raise ValueError("Assertion review requires canonical_predicate.")

    monkeypatch.setattr(cli, "main", failing_main)

    with pytest.raises(SystemExit) as error:
        cli.entrypoint()

    assert error.value.code == 2
    assert capsys.readouterr().err == "Error: Assertion review requires canonical_predicate.\n"


def test_user_init_creates_xdg_config_and_no_config_ingestion_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_home = tmp_path / "config-home"
    data_home = tmp_path / "data-home"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    monkeypatch.chdir(tmp_path)

    assert main(["init"]) == 0
    initialized = capsys.readouterr()
    config_path = config_home / "kotekomi" / "kotekomi.toml"
    assert config_path.is_file()
    assert (data_home / "kotekomi" / "kotekomi.db").is_file()
    assert (data_home / "kotekomi" / "archive").is_dir()
    assert f"Created configuration: {config_path}" in initialized.out
    assert 'representation_policy_version = "deposited-source-v1"' in config_path.read_text()

    assert main(["ingestions", "list"]) == 0
    assert capsys.readouterr().out == ""


def test_user_init_is_idempotent_without_overwriting_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config-home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data-home"))
    monkeypatch.chdir(tmp_path)

    assert main(["init"]) == 0
    capsys.readouterr()
    config_path = tmp_path / "config-home" / "kotekomi" / "kotekomi.toml"
    first_contents = config_path.read_bytes()

    assert main(["init"]) == 0
    second = capsys.readouterr()
    assert config_path.read_bytes() == first_contents
    assert f"Using configuration: {config_path}" in second.out


def test_user_init_enables_no_config_ingest_and_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config-home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data-home"))
    monkeypatch.chdir(tmp_path)

    assert main(["init"]) == 0
    capsys.readouterr()
    config_path = tmp_path / "config-home" / "kotekomi" / "kotekomi.toml"
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            'runtime_profile = "lm-studio"', 'runtime_profile = "fixture"'
        ),
        encoding="utf-8",
    )
    assert (
        main(
            [
                "ingest",
                str(USER_INGEST_FIXTURE),
                "--url",
                "https://example.test/articles/anthropic-review",
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    output_lines = captured.out.splitlines()
    assert output_lines[0].startswith("Ingestion run: igr_")
    assert captured.err == ""
    assert output_lines[1:-2] == [
        f"Extraction paragraph {ordinal}/15: complete (executed)" for ordinal in range(1, 16)
    ]
    assert output_lines[-2].startswith("anthropic_model_release_review.md\t[CAPTURED]\t")
    assert "15/15 paragraphs complete; 0 gaps; 0 reused;" in output_lines[-1]
    ingestion_run_id = output_lines[0].removeprefix("Ingestion run: ")
    from kotekomi_adapters import sqlite_ledger_transaction

    with sqlite_ledger_transaction(
        tmp_path / "data-home/kotekomi/kotekomi.db", create=False
    ) as ledger:
        checkpoints = ledger.list_ingestion_paragraph_checkpoints(ingestion_run_id)
        assert tuple(c.ordinal for c in checkpoints) == tuple(range(15))
        assert all(c.graph_delta_sha256 for c in checkpoints)
    assert main(["ingestions", "list"]) == 0
    assert capsys.readouterr().out.startswith(
        f"{ingestion_run_id}\tanthropic_model_release_review.md\t[CAPTURED]\t"
    )
    assert main(["ingestions", "list", "--limit", "1", "--format", "json"]) == 0
    history = json.loads(capsys.readouterr().out)
    assert history["ingestions"][0]["ingestion_run_id"] == ingestion_run_id


def test_user_history_rejects_non_positive_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config-home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data-home"))
    monkeypatch.chdir(tmp_path)
    assert main(["init"]) == 0
    capsys.readouterr()

    assert main(["ingestions", "list", "--limit", "0"]) == 1
    assert "positive integer" in capsys.readouterr().err


def test_project_config_precedes_user_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_config = tmp_path / "config-home" / "kotekomi" / "kotekomi.toml"
    user_config.parent.mkdir(parents=True)
    user_config.write_text(
        'ledger_path = "user.db"\narchive_path = "user-archive"\n'
        '[processing]\nrepresentation_policy_version = "user-v1"\n',
        encoding="utf-8",
    )
    project_config = tmp_path / "project" / "kotekomi.toml"
    project_config.parent.mkdir()
    project_config.write_text(
        'ledger_path = "project.db"\narchive_path = "project-archive"\n'
        '[processing]\nrepresentation_policy_version = "project-v1"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config-home"))
    monkeypatch.chdir(project_config.parent)

    config = load_processing_storage_config(
        config_path=None,
        ledger_path_override=None,
        archive_path_override=None,
    )

    assert config.storage.ledger_path == (project_config.parent / "project.db").resolve()
    assert config.representation_policy_version == "project-v1"


def test_user_history_missing_config_is_actionable_and_creates_no_ledger(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config-home"))
    monkeypatch.chdir(tmp_path)

    assert main(["ingestions", "list"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "No KoteKomi configuration found at" in output.err
    assert "kotekomi init" in output.err
    assert not (tmp_path / "data").exists()


def test_user_history_does_not_require_processing_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = tmp_path / "kotekomi.toml"
    ledger_path = tmp_path / "kotekomi.db"
    config_path.write_text(
        f'ledger_path = "{ledger_path}"\n[processing]\nrepresentation_policy_version = "test-v1"\n',
        encoding="utf-8",
    )
    SQLiteLedgerInitializer(ledger_path).initialize()

    def fail_identity(_: str) -> object:
        raise CheckoutBuildIdentityError("identity unavailable")

    monkeypatch.setattr("kotekomi_pipelines.config.derive_checkout_build_identity", fail_identity)
    assert main(["--config", str(config_path), "ingestions", "list"]) == 0
    assert capsys.readouterr().out == ""


def test_model_runs_renders_safe_durable_diagnostics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = tmp_path / "kotekomi.toml"
    ledger_path = tmp_path / "kotekomi.db"
    config_path.write_text(
        f'ledger_path = "{ledger_path}"\n[processing]\nrepresentation_policy_version = "test-v1"\n',
        encoding="utf-8",
    )
    SQLiteLedgerInitializer(ledger_path).initialize()
    result = ListModelRunLogsResult(
        entries=(
            ModelRunLogEntry(
                model_run_id="mrn_fixture",
                extraction_task_id="ext_fixture",
                runtime_identity="lm_studio",
                status="succeeded",
                started_at="2026-08-24T12:00:00+00:00",
                completed_at="2026-08-24T12:00:01+00:00",
                requested_max_output_tokens=8192,
                runtime_reported_input_token_count=42,
                output_token_count=11,
                elapsed_milliseconds=1000,
                deadline_milliseconds=300000,
                first_response_event_milliseconds=250,
                error_code=None,
            ),
        )
    )

    def fake_list_model_run_logs(
        input: ListModelRunLogsInput,
        ledger_repository: ModelRunLogLedger,
    ) -> ListModelRunLogsResult:
        del input, ledger_repository
        return result

    monkeypatch.setattr(cli, "list_model_run_logs", fake_list_model_run_logs)

    assert main(["--config", str(config_path), "model", "runs", "--format", "json"]) == 0

    assert json.loads(capsys.readouterr().out) == {
        "model_runs": [
            {
                "completed_at": "2026-08-24T12:00:01+00:00",
                "deadline_milliseconds": 300000,
                "elapsed_milliseconds": 1000,
                "error_code": None,
                "extraction_task_id": "ext_fixture",
                "first_response_event_milliseconds": 250,
                "runtime_reported_input_token_count": 42,
                "model_run_id": "mrn_fixture",
                "output_token_count": 11,
                "requested_max_output_tokens": 8192,
                "runtime_identity": "lm_studio",
                "started_at": "2026-08-24T12:00:00+00:00",
                "status": "succeeded",
            }
        ]
    }


def test_model_runs_rejects_non_positive_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = tmp_path / "kotekomi.toml"
    ledger_path = tmp_path / "kotekomi.db"
    config_path.write_text(
        f'ledger_path = "{ledger_path}"\n[processing]\nrepresentation_policy_version = "test-v1"\n',
        encoding="utf-8",
    )
    SQLiteLedgerInitializer(ledger_path).initialize()

    assert main(["--config", str(config_path), "model", "runs", "--limit", "0"]) == 1

    assert "positive integer" in capsys.readouterr().err


def test_checkout_build_identity_is_stable_and_binds_current_source() -> None:
    first = derive_checkout_build_identity("test-v1")
    second = derive_checkout_build_identity("test-v1")

    assert first == second
    assert len(first.artifact_digest) == 64
    assert len(first.source_revision) == 40


def test_checkout_artifact_digest_changes_with_package_source(tmp_path: Path) -> None:
    package_source = tmp_path / "packages" / "pipelines" / "src" / "kotekomi_pipelines"
    package_source.mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n')
    (tmp_path / "packages" / "pipelines" / "pyproject.toml").write_text("[project]\n")
    source_file = package_source / "module.py"
    source_file.write_text("value = 1\n")

    first = checkout_artifact_digest(tmp_path)
    source_file.write_text("value = 2\n")

    assert checkout_artifact_digest(tmp_path) != first


def test_ledger_init_creates_ledger_and_archive_from_flags(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ledger_path = tmp_path / "ledger" / "kotekomi.db"
    archive_path = tmp_path / "archive"

    exit_code = main(
        [
            "ledger",
            "init",
            "--ledger-path",
            str(ledger_path),
            "--archive-path",
            str(archive_path),
        ]
    )

    output = capsys.readouterr().out
    assert exit_code == 0
    assert ledger_path.exists()
    assert archive_path.is_dir()
    assert "Applied migrations: 001" in output


def test_ledger_init_is_idempotent(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ledger_path = tmp_path / "kotekomi.db"
    archive_path = tmp_path / "archive"
    args = [
        "ledger",
        "init",
        "--ledger-path",
        str(ledger_path),
        "--archive-path",
        str(archive_path),
    ]

    assert main(args) == 0
    capsys.readouterr()
    assert main(args) == 0

    output = capsys.readouterr().out
    assert "Applied migrations: none" in output


def test_load_config_reads_paths_relative_to_config_file(tmp_path: Path) -> None:
    config_path = tmp_path / "kotekomi.toml"
    config_path.write_text('ledger_path = "state/kotekomi.db"\narchive_path = "state/archive"\n')

    config = load_config(
        config_path=config_path,
        ledger_path_override=None,
        archive_path_override=None,
    )

    assert config.ledger_path == (tmp_path / "state" / "kotekomi.db").resolve()
    assert config.archive_path == (tmp_path / "state" / "archive").resolve()


def test_load_config_allows_flag_overrides(tmp_path: Path) -> None:
    config_path = tmp_path / "kotekomi.toml"
    config_path.write_text('ledger_path = "state/kotekomi.db"\narchive_path = "state/archive"\n')

    config = load_config(
        config_path=config_path,
        ledger_path_override=Path("override.db"),
        archive_path_override=Path("override_archive"),
    )

    assert config.ledger_path == Path("override.db").resolve()
    assert config.archive_path == Path("override_archive").resolve()


def test_load_config_defaults_to_lm_studio_profile() -> None:
    config = load_config(
        config_path=None,
        ledger_path_override=None,
        archive_path_override=None,
    )

    assert config.model_execution.adapter == "lm_studio"
    assert config.model_execution.endpoint == "http://127.0.0.1:1234/v1"
    assert config.model_execution.model == "qwen2.5-14b-instruct"
    assert config.model_execution.context_tokens == 16384
    assert config.model_execution.max_output_tokens == 2048
    assert config.model_execution.profile_name == "lm-studio"


def test_load_config_reads_wsl_ollama_profile(tmp_path: Path) -> None:
    config_path = tmp_path / "kotekomi.toml"
    config_path.write_text(
        """
[model_runtime]
adapter = "ollama"
endpoint = "http://127.0.0.1:11434"
model = "qwen3:30b-a3b-instruct-2507-q4_K_M"
timeout_seconds = 240
context_tokens = 16384
max_output_tokens = 8192
"""
    )

    config = load_config(
        config_path=config_path,
        ledger_path_override=None,
        archive_path_override=None,
    )

    assert config.model_execution.adapter == "ollama"
    assert config.model_execution.endpoint == "http://127.0.0.1:11434"
    assert config.model_execution.model == "qwen3:30b-a3b-instruct-2507-q4_K_M"
    assert config.model_execution.timeout_seconds == 240
    assert config.model_execution.context_tokens == 16384


def test_load_config_selects_wsl_profile_without_redefining_model_runtime(tmp_path: Path) -> None:
    config_path = tmp_path / "kotekomi.toml"
    config_path.write_text('runtime_profile = "wsl-4090"\n', encoding="utf-8")

    config = load_config(
        config_path=config_path,
        ledger_path_override=None,
        archive_path_override=None,
    )

    assert config.model_execution.profile_name == "wsl-4090"
    assert config.model_execution.adapter == "ollama"
    assert config.model_execution.endpoint == "http://127.0.0.1:11434"


def test_runtime_profile_override_precedes_model_runtime_field_overrides(tmp_path: Path) -> None:
    config_path = tmp_path / "kotekomi.toml"
    config_path.write_text('runtime_profile = "macbook"\n', encoding="utf-8")

    config = load_config(
        config_path=config_path,
        ledger_path_override=None,
        archive_path_override=None,
        runtime_profile_override="wsl-4090",
        model_name_override="qwen3:custom",
    )

    assert config.model_execution.profile_name == "wsl-4090"
    assert config.model_execution.model == "qwen3:custom"


def test_load_config_rejects_unknown_model_runtime_key(tmp_path: Path) -> None:
    config_path = tmp_path / "kotekomi.toml"
    config_path.write_text('[model_runtime]\nmodel_nmae = "typo"\n')

    with pytest.raises(ValueError, match="Unknown model_runtime config keys: model_nmae"):
        load_config(
            config_path=config_path,
            ledger_path_override=None,
            archive_path_override=None,
        )


def test_load_config_reads_managed_resource_root_and_entity_linking_timeout(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config" / "kotekomi.toml"
    config_path.parent.mkdir()
    config_path.write_text(
        """
[entity_linking]
adapter = "refined"
timeout_seconds = 45

[model_resources]
root = "runtime/resources"
""".strip()
    )

    config = load_config(
        config_path=config_path,
        ledger_path_override=None,
        archive_path_override=None,
    )

    assert config.entity_linking == EntityLinkingConfig(
        adapter="refined",
        timeout_seconds=45.0,
    )
    assert config.model_resource_root == (config_path.parent / "runtime/resources").resolve()


def test_load_config_defaults_entity_linking_and_rejects_unknown_keys(
    tmp_path: Path,
) -> None:
    assert load_config(
        config_path=None,
        ledger_path_override=tmp_path / "ledger.db",
        archive_path_override=tmp_path / "archive",
    ).entity_linking == EntityLinkingConfig(
        adapter="refined",
        timeout_seconds=300.0,
    )
    config_path = tmp_path / "invalid.toml"
    config_path.write_text(
        """
[entity_linking]
adapter = "refined"
timeout_seconds = 45
worker_script = "/untrusted/worker.py"
""".strip()
    )

    with pytest.raises(ValueError, match="Unknown entity_linking"):
        load_config(
            config_path=config_path,
            ledger_path_override=None,
            archive_path_override=None,
        )


@pytest.mark.parametrize(
    ("table", "message"),
    [
        (
            """
[entity_linking]
adapter = "unknown"
timeout_seconds = 45
""",
            "adapter must be refined",
        ),
        (
            """
[entity_linking]
adapter = "refined"
""",
            "Missing entity_linking config keys: timeout_seconds",
        ),
        (
            """
[entity_linking]
adapter = "refined"
timeout_seconds = 0
""",
            "must be a positive",
        ),
    ],
)
def test_load_config_rejects_invalid_entity_linking_contract(
    tmp_path: Path,
    table: str,
    message: str,
) -> None:
    config_path = tmp_path / "invalid-entity-linking.toml"
    config_path.write_text(table.strip())

    with pytest.raises((TypeError, ValueError), match=message):
        load_config(
            config_path=config_path,
            ledger_path_override=None,
            archive_path_override=None,
        )


class FakeReadyRuntime:
    def check_readiness(self) -> ModelRuntimeStatus:
        return ModelRuntimeStatus(
            adapter="llama_server",
            endpoint="http://127.0.0.1:8080/v1",
            model="Qwen/Qwen3-14B-GGUF:Q4_K_M",
            reachable=True,
            model_available=True,
            model_state="loaded",
            idle_slots=1,
            total_slots=1,
            ready=True,
        )


def fake_build_model_runtime_readiness(config: ModelExecutionConfig) -> FakeReadyRuntime:
    del config
    return FakeReadyRuntime()


def test_model_status_emits_agent_json(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        "kotekomi_pipelines.cli.build_model_runtime_readiness",
        fake_build_model_runtime_readiness,
    )

    exit_code = main(["model", "status", "--format", "json"])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert '"ready": true' in output
    assert '"adapter": "llama_server"' in output


def test_model_server_status_emits_agent_json(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    from kotekomi_pipelines.managed_llama_server import ManagedLlamaServerStatus

    def fake_status(*, home_path: Path) -> ManagedLlamaServerStatus:
        del home_path
        return ManagedLlamaServerStatus(
            installed=True,
            loaded=True,
            path_guarded=True,
            agent_path=tmp_path / "llama-server.plist",
        )

    monkeypatch.setattr(
        "kotekomi_pipelines.cli.get_managed_llama_server_status",
        fake_status,
    )

    exit_code = main(["model", "server", "status", "--format", "json"])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert '"installed": true' in output
    assert '"loaded": true' in output
    assert '"path_guarded": true' in output
