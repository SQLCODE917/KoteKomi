"""Ordinary changed-policy document replay must not duplicate active pending evidence."""

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from typing import Literal

import pytest
from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_application import ModelTaskRequest, ModelTaskResponse
from kotekomi_application.proposed_change_review import (
    ReviewProposedChangeInput,
    approve_proposed_change,
    edit_proposed_change,
    reject_proposed_change,
)
from kotekomi_domain import ProposedChange, ReviewStatus
from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow
from kotekomi_pipelines.model_runtime import FixtureModelTaskRuntime

from packages.pipelines.tests.support.operator_journey_fixtures import (
    PDF_FIXTURE,
    install_ingestion_analysis_fixtures,
    write_fixture_ingestion_config,
)
from packages.pipelines.tests.test_p14_implicit_standing_evidence import (
    ROWS,
    SOURCE,
    AppositionAnalyzer,
    _install_apposition_source,  # pyright: ignore[reportPrivateUsage]
)


def _claim_key(change: ProposedChange) -> str:
    body = change.proposed_json
    reconciliation = body.get("identity_reconciliation")
    return json.dumps(
        [
            change.source_id,
            change.document_id,
            body.get("record_type"),
            body.get("stable_label"),
            body.get("record"),
            body.get("evidence_links"),
            body.get("evidence"),
            body.get("event_mention_evidence"),
            reconciliation.get("mention_evidence") if isinstance(reconciliation, dict) else None,
        ],
        sort_keys=True,
    )


@pytest.mark.parametrize("reviewed_organization", ["none", "edited", "approved"])
def test_same_source_changed_policy_keeps_one_active_pending_per_exact_record_and_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reviewed_organization: Literal["none", "edited", "approved"],
) -> None:
    analyzer = AppositionAnalyzer(SOURCE, ROWS, "announce")
    install_ingestion_analysis_fixtures(
        monkeypatch, analyzer=analyzer, event_verb="announced", subjects=("Mira",)
    )
    _install_apposition_source(monkeypatch, SOURCE, ("Mira", "Beacon"))
    previous = FixtureModelTaskRuntime.run_model_task

    def supported(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        response = previous(runtime, task)
        if task.task_type == "hybrid_semantic_source_support":
            return replace(
                response, raw_output=b"outcome: directly_supported\nreason: Exact source fixture."
            )
        return response

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", supported)
    config = write_fixture_ingestion_config(tmp_path)
    state = tmp_path / "state"

    def ingest() -> str:
        err = StringIO()
        outcome = run_ingestion_workflow(
            config_path=config,
            source_file_path=PDF_FIXTURE,
            analyzer=analyzer,
            source_url="https://example.test/replay-policy",
            stdout=StringIO(),
            stderr=err,
        )
        assert outcome.ingestion_code == 0, err.getvalue()
        assert outcome.ingestion_run_id is not None
        return outcome.ingestion_run_id

    first = ingest()
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        first_run = ledger.get_ingestion_run(first)
        assert first_run is not None and first_run.ingestion_change_set_id is not None
        initial = ledger.list_proposed_changes()
        assert initial and any(p.proposed_json.get("record_type") == "Assertion" for p in initial)
        assert all(p.review_status is ReviewStatus.PENDING for p in initial)
        assert not ledger.list_assertions()
        first_creation = ledger.get_provenance_activity(initial[0].provenance_activity_id or "")
        assert first_creation is not None
        reviewed_name_id: str | None = None
        if reviewed_organization != "none":
            (org,) = [p for p in initial if p.proposed_json.get("record_type") == "Organization"]
            (assertion,) = [p for p in initial if p.proposed_json.get("record_type") == "Assertion"]
            body = org.proposed_json["record"]
            assert isinstance(body, dict)
            if reviewed_organization == "edited":
                edit_proposed_change(
                    ReviewProposedChangeInput(
                        org.id,
                        "test-review",
                        datetime.now(UTC),
                        accepted_record_json={**body, "name": "Mira (reviewed)"},
                    ),
                    ledger,
                )
            else:
                approve_proposed_change(
                    ReviewProposedChangeInput(org.id, "test-review", datetime.now(UTC)), ledger
                )
            reject_proposed_change(
                ReviewProposedChangeInput(assertion.id, "test-review", datetime.now(UTC)), ledger
            )
            reviewed_name_id = str(body["id"])
            initial = ledger.list_proposed_changes()
        closed = {_claim_key(p) for p in initial if p.review_status is not ReviewStatus.PENDING}

    # Change only the ordinary runtime policy. The Source and parser/build are identical.
    config.write_text(config.read_text() + "\n[runtime_profiles.fixture]\ntimeout_seconds = 2.0\n")
    second = ingest()
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        second_run = ledger.get_ingestion_run(second)
        assert second_run is not None and second_run.ingestion_change_set_id is not None
        assert second_run.representation_id == first_run.representation_id
        assert second_run.analysis_run_id != first_run.analysis_run_id
        second_set = ledger.get_ingestion_change_set(second_run.ingestion_change_set_id)
        assert second_set is not None
        proposals = ledger.list_proposed_changes()
        current = [p for p in proposals if p.id in second_set.proposed_change_ids]
        assert set(p.id for p in current).isdisjoint(p.id for p in initial)
        prior_keys = {_claim_key(p) for p in initial}
        current_keys = {_claim_key(p) for p in current}
        common = prior_keys & current_keys
        assert common, "The fixture must repeat exact stable record/evidence."
        assert (
            prior_keys - current_keys and current_keys - prior_keys
        )  # distinct new Event remains reviewable
        pending = [p for p in proposals if p.review_status is ReviewStatus.PENDING]
        assert len(pending) == len((prior_keys | current_keys) - closed), (
            f"Changed-policy replay duplicated {len(common)} exact record/evidence keys: "
            f"{len(pending)} active instead of {len((prior_keys | current_keys) - closed)}."
        )
        assert len({_claim_key(p) for p in pending}) == len(pending)
        assert not ledger.list_assertions()
        assert ledger.get_provenance_activity(first_creation.id) == first_creation
        stored = {p.id: p for p in proposals}
        for prior in initial:
            if _claim_key(prior) not in common or prior.review_status is not ReviewStatus.PENDING:
                assert stored[prior.id] == prior
            else:
                assert stored[prior.id].review_status is ReviewStatus.SUPERSEDED
                assert stored[prior.id].proposed_json == prior.proposed_json
        for p in current:
            if _claim_key(p) in closed:
                assert p.review_status is ReviewStatus.SUPERSEDED
            else:
                assert p.review_status is ReviewStatus.PENDING
        for stale in [p for p in proposals if p.review_status is ReviewStatus.SUPERSEDED]:
            with pytest.raises(ValueError, match="ProposedChange is not pending"):
                approve_proposed_change(
                    ReviewProposedChangeInput(stale.id, "test-review", datetime.now(UTC)), ledger
                )
        if reviewed_name_id is not None:
            accepted_org = ledger.get_organization(reviewed_name_id)
            expected_name = "Mira (reviewed)" if reviewed_organization == "edited" else "Mira"
            assert accepted_org is not None and accepted_org.name == expected_name
        before_exact_replay = ledger.list_proposed_changes()
        before_activities = tuple(
            a
            for a in ledger.list_provenance_activities()
            if a.activity_type
            in {"reconciled_document_proposal_batch_submitted", "proposed_change_superseded"}
        )

    third = ingest()
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        final_run = ledger.get_ingestion_run(third)
        assert final_run is not None and final_run.ingestion_change_set_id is not None
        final_set = ledger.get_ingestion_change_set(final_run.ingestion_change_set_id)
        assert (
            final_set is not None
            and final_set.proposed_change_ids == second_set.proposed_change_ids
        )
        assert ledger.list_proposed_changes() == before_exact_replay
        assert (
            tuple(
                a
                for a in ledger.list_provenance_activities()
                if a.activity_type
                in {"reconciled_document_proposal_batch_submitted", "proposed_change_superseded"}
            )
            == before_activities
        )


@pytest.mark.parametrize("prior_rejected", [False, True])
def test_specialist_replay_only_ignores_execution_wrappers_with_same_verified_proof(
    tmp_path: Path, prior_rejected: bool
) -> None:
    from kotekomi_adapters import SQLiteLedgerInitializer
    from kotekomi_application.document_proposal_replay import (
        exact_document_proposal_key,
        plan_document_replay_supersessions,
    )
    from kotekomi_domain import ProvenanceActivity

    path = tmp_path / "replay.db"
    SQLiteLedgerInitializer(path).initialize()
    now = datetime.now(UTC)
    activity_type, agent = "reconciled_document_proposal_batch_submitted", "kotekomi_application"

    def proposal(label: str) -> ProposedChange:
        return ProposedChange(
            id=f"pcg_{label}",
            review_status=ReviewStatus.PENDING,
            proposed_json={
                "record_type": "Assertion",
                "stable_label": "ast_fixture",
                "record": {
                    "id": "ast_fixture",
                    "relation_label": "see",
                    "object_value": "regulation",
                },
                "identity_reconciliation": {"preview_id": f"erp_{label}"},
                "hybrid_lineage": {
                    "predicate_argument_trace_id": "xst_"
                    + hashlib.sha256(f"role:{label}".encode()).hexdigest()[:24],
                    "presentation_trace_id": "xst_"
                    + hashlib.sha256(f"presentation:{label}".encode()).hexdigest()[:24],
                    "specialist_semantic_proof_sha256": "a" * 64,
                    "role_reference_decision_ids": ["rfd_fixture"],
                },
            },
            source_id="src_fixture",
            document_id="doc_fixture",
            provenance_activity_id=f"prv_{label}",
            created_at=now,
            updated_at=now,
        )

    def activity(change: ProposedChange, label: str) -> ProvenanceActivity:
        return ProvenanceActivity(
            id=f"prv_{label}",
            activity_type=activity_type,
            agent=agent,
            input_ids=(f"erp_{label}",),
            output_ids=(change.id,),
            occurred_at=now,
        )

    old, current = proposal("old"), proposal("current")
    with sqlite_ledger_transaction(path) as ledger:
        ledger.commit_hybrid_proposal_batch(
            provenance_activity=activity(old, "old"), proposed_changes=(old,)
        )
        if prior_rejected:
            reject_proposed_change(ReviewProposedChangeInput(old.id, "test-only", now), ledger)
        prior = ledger.get_proposed_change(old.id)
        assert prior is not None
        supersessions = plan_document_replay_supersessions(
            (current,),
            ledger,
            now=now,
            activity_type=activity_type,
            activity_agent=agent,
        )
        assert len(supersessions) == 1
        assert supersessions[0].pending.id == (current.id if prior_rejected else old.id)
        assert supersessions[0].replacement.id == (old.id if prior_rejected else current.id)
        ledger.commit_hybrid_proposal_batch(
            provenance_activity=activity(current, "current"),
            proposed_changes=(current,),
            supersessions=supersessions,
        )
        active = [
            x for x in ledger.list_proposed_changes() if x.review_status is ReviewStatus.PENDING
        ]
        assert len(active) == (0 if prior_rejected else 1)
        stored_prior = ledger.get_proposed_change(old.id)
        assert stored_prior is not None and stored_prior.proposed_json == prior.proposed_json
        if prior_rejected:
            assert stored_prior == prior
        base = current.proposed_json
        lineage = base["hybrid_lineage"]
        assert isinstance(lineage, dict)
        for delta in (
            {"specialist_semantic_proof_sha256": "b" * 64},
            {"role_reference_decision_ids": ["rfd_other"]},
            {"unknown_role_evidence": "changed"},
            {"specialist_semantic_proof_sha256": "not-a-digest"},
        ):
            other = current.model_copy(
                update={"proposed_json": {**base, "hybrid_lineage": {**lineage, **delta}}}
            )
            assert exact_document_proposal_key(other) != exact_document_proposal_key(current)
