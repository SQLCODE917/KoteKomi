"""Ordinary source-disjoint local identity authority, not a name-matching registry."""

import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest
from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction
from kotekomi_application import (
    LinguisticAnalysis,
    LinguisticAnalysisInput,
    ModelTaskRequest,
    ModelTaskResponse,
    pin_accepted_graph_base,
)
from kotekomi_application.accepted_graph_base import PinnedIdentityReadLedger
from kotekomi_application.identity_occurrence_acceptance import (
    IdentityOccurrenceHold,
    IdentityOccurrenceProposalInput,
    IdentityOccurrenceReader,
    accept_identity_occurrence,
    ingested_grounding_candidates,
    propose_reviewed_identity_occurrence,
)
from kotekomi_application.ingestion_execution import AssignedIngestionRunIdFactory
from kotekomi_application.ingestion_inspection_reader import load_committed_paragraph_receipts
from kotekomi_application.local_identity_projection import (
    _fold_local_identity_receipts,  # pyright: ignore[reportPrivateUsage]
    project_local_identities,
    project_working_graph,
)
from kotekomi_domain import (
    Actor,
    IdentityOccurrence,
    IdentityOccurrenceKind,
    IngestionRun,
    IngestionRunStatus,
    Organization,
    ProposedChange,
)
from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow, run_user_ingestion
from kotekomi_pipelines.model_runtime import FixtureModelTaskRuntime

from packages.pipelines.tests.support.operator_journey_fixtures import (
    PDF_FIXTURE,
    ChosenAnalyzer,
    dependency_analysis,
    install_ingestion_fixtures,
    write_fixture_ingestion_config,
)
from packages.pipelines.tests.test_p14_implicit_standing_evidence import (
    _install_apposition_source,  # pyright: ignore[reportPrivateUsage]
)


@pytest.mark.parametrize("person", (False, True))
def test_ordinary_explicit_alias_and_homonyms_are_not_global_name_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, person: bool
) -> None:
    source = (
        "National Health Council (NHC) announced a plan. NHC announced a report. "
        "Mira announced a plan. Mira announced a report. Mira announced a draft."
    )

    class Analyzer(ChosenAnalyzer):
        def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
            text = request.source_text.strip()
            if text.startswith("National Health Council"):
                rows = [
                    ("National", "PROPN", "compound", 3),
                    ("Health", "PROPN", "compound", 3),
                    ("Council", "PROPN", "nsubj", 7),
                    ("(", "PUNCT", "punct", 3),
                    ("NHC", "PROPN", "appos", 3),
                    (")", "PUNCT", "punct", 3),
                    ("announced", "VERB", "root", 0),
                    ("a", "DET", "det", 9),
                    ("plan", "NOUN", "obj", 7),
                    (".", "PUNCT", "punct", 7),
                ]
                return dependency_analysis(request.source_text, rows, "announce")
            if text.startswith(("Mira announced", "NHC announced")):
                name, _, _, obj = text.rstrip(".").split()
                return dependency_analysis(
                    request.source_text,
                    [
                        (name, "PROPN", "nsubj", 2),
                        ("announced", "VERB", "root", 0),
                        ("a", "DET", "det", 4),
                        (obj, "NOUN", "obj", 2),
                        (".", "PUNCT", "punct", 2),
                    ],
                    "announce",
                )
            return super().analyze(request)

    analyzer = Analyzer()
    names = ("National Health Council", "NHC", "Mira")
    install_ingestion_fixtures(
        monkeypatch, analyzer=analyzer, event_verb="announced", subjects=names
    )
    _install_apposition_source(
        monkeypatch, source, names, kinds={"Mira": "person"} if person else None
    )
    if person:
        previous = FixtureModelTaskRuntime.run_model_task

        def person_response(
            runtime: FixtureModelTaskRuntime, task: ModelTaskRequest
        ) -> ModelTaskResponse:
            reply = previous(runtime, task)
            if (
                task.execution_spec.schema_id == "hybrid_mention_interpretation_text_v3"
                and b"candidate_text: Mira" in task.rendered_input
            ):
                return replace(
                    reply,
                    raw_output=(
                        b"referentiality: specific_entity\ncontextual_kind: person\n"
                        b"discourse_role: actor\nsupport: s1\n"
                    ),
                )
            return reply

        monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", person_response)
    config = write_fixture_ingestion_config(tmp_path)
    error = StringIO()
    run = run_ingestion_workflow(
        config_path=config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/local-identity",
        stdout=StringIO(),
        stderr=error,
    )
    assert run.ingestion_code == 0, error.getvalue()
    assert run.ingestion_run_id is not None
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        initial = project_local_identities(run.ingestion_run_id, ledger, archive)
        same_name = tuple(m for m in initial.mentions if m.occurrence.evidence.exact_text == "Mira")
        assert len(same_name) == 3
        assert len({m.mention_id for m in same_name}) == 3
        assert len({m.current_entity_id for m in same_name}) == 3
        assert all(m.authority.value == "provisional" for m in same_name)
        expanded = next(
            m
            for m in initial.mentions
            if m.occurrence.evidence.exact_text == "National Health Council"
        )
        aliases = tuple(m for m in initial.mentions if m.occurrence.evidence.exact_text == "NHC")
        assert aliases
        assert any(
            a.authority.value == "explicit_source_alias"
            and a.current_entity_id == expanded.provisional_entity_id
            for a in aliases
        ), initial
        assert not ledger.list_identity_occurrences() and not ledger.list_assertions()
        assert all(m.status == "legacy_batch_candidate" for m in initial.legacy_candidate_mappings)
        assert len(initial.legacy_candidate_mappings) == len(initial.mentions)
        assert project_local_identities(run.ingestion_run_id, ledger, archive) == initial

        real_candidates = ledger.list_proposed_changes_for_stable_labels
        for defect in ("foreign_scope", "wrong_type", "wrong_record_id", "wrong_body", "duplicate"):

            def changed_candidates(
                labels: tuple[str, ...], defect: str = defect
            ) -> tuple[ProposedChange, ...]:
                rows = real_candidates(labels)
                first = rows[0]
                if defect == "duplicate":
                    return (*rows, first)
                if defect == "foreign_scope":
                    changed = first.model_copy(
                        update={
                            "source_id": "src_foreign_control",
                            "document_id": "doc_foreign_control",
                        }
                    )
                else:
                    body = dict(first.proposed_json)
                    if defect == "wrong_type":
                        body["record_type"] = "Event"
                    else:
                        record = body["record"]
                        assert isinstance(record, dict)
                        body["record"] = (
                            {**record, "id": "org_" + "d" * 24}
                            if defect == "wrong_record_id"
                            else {**record, "name": "Foreign body"}
                        )
                    changed = first.model_copy(update={"proposed_json": body})
                return (changed, *rows[1:])

            with (
                patch.object(
                    ledger,
                    "list_proposed_changes_for_stable_labels",
                    side_effect=changed_candidates,
                ),
                pytest.raises(ValueError, match="Legacy identity candidate"),
            ):
                project_local_identities(run.ingestion_run_id, ledger, archive)
        assert project_local_identities(run.ingestion_run_id, ledger, archive) == initial

        receipts = load_committed_paragraph_receipts(run.ingestion_run_id, ledger, archive)
        once = _fold_local_identity_receipts(run.ingestion_run_id, receipts, ledger)
        assert (
            _fold_local_identity_receipts(run.ingestion_run_id, receipts + receipts, ledger) == once
        )
        raw_receipt = archive.read_hybrid_paragraph_receipt

        def changed_receipt(rid: str) -> bytes:
            return raw_receipt(rid) + b" "

        with (
            patch.object(archive, "read_hybrid_paragraph_receipt", side_effect=changed_receipt),
            pytest.raises(ValueError, match="receipt digest"),
        ):
            project_local_identities(run.ingestion_run_id, ledger, archive)
        original_rows = tuple(ledger.list_proposed_changes())
        # These are separate extant accepted identities in this disposable
        # review fixture. Neither the projector nor the grounding top ID creates one.
        if person:
            shared = Actor(id="act_" + "b" * 24, name="Mira")
            homonym = Actor(id="act_" + "c" * 24, name="Mira")
            ledger.save_actor(shared)
            ledger.save_actor(homonym)
        else:
            shared = Organization(
                id="org_" + "b" * 24, name="Mira", organization_type="organization"
            )
            homonym = Organization(
                id="org_" + "c" * 24, name="Mira", organization_type="organization"
            )
            ledger.save_organization(shared)
            ledger.save_organization(homonym)
        accepted: list[IdentityOccurrence] = []
        for index, member in enumerate(same_name):
            receipt = next(item for item in receipts if item.receipt.id == member.receipt_id)
            location = member.occurrence.evidence.location
            view = next(v for v in receipt.bundle.text_views if v.id == location.text_view_id)
            candidates = ingested_grounding_candidates(
                text=receipt.source_text,
                representation_id=location.representation_id,
                paragraph_node_id=receipt.node.id,
                stage_outputs={
                    stage.value: output for stage, output in receipt.stage_outputs.items()
                },
            )
            (choice,) = tuple(
                c
                for c in candidates
                if (
                    receipt.node.start_char + c.start,
                    receipt.node.start_char + c.end,
                    c.exact_text,
                )
                == (location.start_char, location.end_char, member.occurrence.evidence.exact_text)
            )
            identity = shared if index < 2 else homonym
            now = datetime.now(UTC)
            proposed = propose_reviewed_identity_occurrence(
                choice,
                IdentityOccurrenceProposalInput(
                    identity_kind=IdentityOccurrenceKind.ACTOR
                    if person
                    else IdentityOccurrenceKind.ORGANIZATION,
                    decision="existing_identity",
                    existing_identity_id=identity.id,
                    identity_name=None,
                    source_id=member.occurrence.evidence.source_id,
                    document_id=member.occurrence.evidence.document_id,
                    representation_id=location.representation_id,
                    text_view_id=location.text_view_id,
                    text_view_digest=view.content_digest,
                    start_char=location.start_char,
                    end_char=location.end_char,
                    exact_text=member.occurrence.evidence.exact_text,
                    node_id=receipt.node.id,
                ),
                node_start_char=receipt.node.start_char,
                proposal_id="pcg_" + str(index + 1) * 24,
                now=now,
            )
            ledger.save_proposed_change(proposed)
            accepted.append(
                accept_identity_occurrence(proposed, ledger, agent="fixture-reviewer", now=now)
            )

        identity_getter = "get_actor" if person else "get_organization"
        real_get = ledger.get_actor if person else ledger.get_organization
        with patch.object(ledger, identity_getter, wraps=real_get) as read_org:
            current = project_local_identities(run.ingestion_run_id, ledger, archive)
        assert sum(call.args == (shared.id,) for call in read_org.call_args_list) == 1
        assert sum(call.args == (homonym.id,) for call in read_org.call_args_list) == 1
        assert current.legacy_candidate_mappings == initial.legacy_candidate_mappings
        updated = tuple(
            next(row for row in current.mentions if row.mention_id == m.mention_id)
            for m in same_name
        )
        assert [m.current_entity_id for m in updated] == [shared.id, shared.id, homonym.id]
        assert [m.provisional_entity_id for m in updated] == [
            m.provisional_entity_id for m in same_name
        ]
        assert all(m.authority.value == "accepted_occurrence" for m in updated)
        assert tuple(m.occurrence for m in updated) == tuple(m.occurrence for m in same_name)
        assert all(ledger.get_proposed_change(row.id) == row for row in original_rows)

        # Foreign and competing occurrence rows never become trusted redirects.
        real_lookup = ledger.list_identity_occurrences_for_evidence

        def bad_bindings(target_id: str) -> tuple[IdentityOccurrence, ...]:
            if target_id == accepted[0].evidence_target_id:
                return (accepted[1],)
            if target_id == accepted[1].evidence_target_id:
                return (accepted[0], accepted[1])
            return tuple(real_lookup(target_id))

        with monkeypatch.context() as tamper:
            tamper.setattr(ledger, "list_identity_occurrences_for_evidence", bad_bindings)
            refused = project_local_identities(run.ingestion_run_id, ledger, archive)
        rows = [
            next(row for row in refused.mentions if row.mention_id == m.mention_id)
            for m in same_name
        ]
        assert [r.authority.value for r in rows] == ["held", "held", "accepted_occurrence"]
        assert [r.current_entity_id for r in rows[:2]] == [
            m.provisional_entity_id for m in same_name[:2]
        ]
        assert rows[2].current_entity_id == homonym.id
        assert project_local_identities(run.ingestion_run_id, ledger, archive) == current
        real_target = ledger.get_evidence_target

        def wrong_target(target_id: str):
            target = real_target(target_id)
            if target is not None and target_id == accepted[0].evidence_target_id:
                return target.model_copy(update={"normalization_policy": "foreign"})
            return target

        with patch.object(ledger, "get_evidence_target", side_effect=wrong_target):
            mismatched = project_local_identities(run.ingestion_run_id, ledger, archive)
        rejected = next(
            row for row in mismatched.mentions if row.mention_id == same_name[0].mention_id
        )
        assert rejected.authority.value == "held"
        assert rejected.current_entity_id == same_name[0].provisional_entity_id

    if not person:
        return

    # A normal second ingestion reuses the exact representation/receipts, but
    # its accepted working graph base must be pinned at its own admission.
    repeated = run_ingestion_workflow(
        config_path=config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/local-identity",
        stdout=StringIO(),
        stderr=error,
    )
    assert repeated.ingestion_code == 0, error.getvalue()
    assert repeated.ingestion_run_id is not None
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        (run_record,) = tuple(
            r for r in ledger.list_ingestion_runs() if r.id == repeated.ingestion_run_id
        )
        assert isinstance(shared, Actor)
        old_accepted = ledger.get_actor(shared.id)
        assert old_accepted == shared
        old_proofs = tuple(ledger.list_identity_occurrences())
        old_targets = tuple(
            ledger.get_evidence_target(row.evidence_target_id) for row in old_proofs
        )
        old_activities = tuple(
            ledger.get_provenance_activity(row.provenance_activity_id) for row in old_proofs
        )
        ledger.save_actor(
            shared.model_copy(
                update={"name": "Mira, revised after admission", "updated_at": datetime.now(UTC)}
            )
        )
        assert tuple(ledger.list_identity_occurrences()) == old_proofs
        assert (
            tuple(ledger.get_evidence_target(row.evidence_target_id) for row in old_proofs)
            == old_targets
        )
        assert (
            tuple(ledger.get_provenance_activity(row.provenance_activity_id) for row in old_proofs)
            == old_activities
        )

    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        pinned = project_working_graph(repeated.ingestion_run_id, ledger, archive)
        assert run_record.accepted_graph_base_sha256 == pinned.base_sha256
        assert old_accepted in pinned.base.records
        assert ledger.get_actor(shared.id) not in pinned.base.records
        assert pinned.current_head_sha256 != pinned.base_sha256
        assert pinned.identities.authority_view == "pinned_accepted_base"
        pinned_mira = [
            m for m in pinned.identities.mentions if m.occurrence.evidence.exact_text == "Mira"
        ]
        assert [m.current_entity_id for m in pinned_mira] == [shared.id, shared.id, homonym.id]
        assert pinned.identities.legacy_candidate_mappings == current.legacy_candidate_mappings
        occupied = accepted[0].evidence_target_id
        target = next(value for value in pinned.base.evidence_targets if value.id == occupied)
        proof_reader = IdentityOccurrenceReader(PinnedIdentityReadLedger(pinned.base))
        with pytest.raises(IdentityOccurrenceHold, match="different identity kind"):
            proof_reader.read(target, IdentityOccurrenceKind.ORGANIZATION)
        with pytest.raises(IdentityOccurrenceHold, match="Stored EvidenceTarget"):
            proof_reader.read(
                target.model_copy(update={"text_view_digest": "a" * 64}),
                IdentityOccurrenceKind.ACTOR,
            )
        real_target = ledger.get_evidence_target

        def forged_source(target_id: str):
            evidence = real_target(target_id)
            if evidence is not None and target_id == occupied:
                return evidence.model_copy(update={"text_view_digest": "a" * 64})
            return evidence

        with patch.object(ledger, "get_evidence_target", side_effect=forged_source):
            with pytest.raises(
                ValueError, match="Accepted graph base cannot replay EvidenceTarget"
            ):
                pin_accepted_graph_base(ledger, archive)

        assert any(
            m.current_entity_id == shared.id and m.display_name == "Mira"
            for m in pinned.identities.mentions
        )
        assert any(m.authority.value == "provisional" for m in pinned.identities.mentions)
        latest = project_local_identities(repeated.ingestion_run_id, ledger, archive)
        assert any(
            m.current_entity_id == shared.id and m.display_name == "Mira, revised after admission"
            for m in latest.mentions
        )
        with patch.object(
            ledger, "get_actor", side_effect=AssertionError("pinned body must not be read live")
        ):
            assert project_working_graph(repeated.ingestion_run_id, ledger, archive) == pinned
        assert project_working_graph(repeated.ingestion_run_id, ledger, archive) == pinned
        actual_head_records = ledger.list_accepted_graph_records()
        corrupt = tuple(
            row.model_copy(update={"organization_ids": ("org_missing_head_control",)})
            if row.id == shared.id
            else row
            for row in actual_head_records
        )
        for status, side_effect in (
            ("validation_failed", lambda: corrupt),
            (
                "storage_unavailable",
                sqlite3.OperationalError("fixture current graph read unavailable"),
            ),
        ):
            with patch.object(ledger, "list_accepted_graph_records", side_effect=side_effect):
                historical = project_working_graph(repeated.ingestion_run_id, ledger, archive)
            assert historical.base == pinned.base and historical.base_sha256 == pinned.base_sha256
            assert historical.identities == pinned.identities
            assert (
                historical.current_head_sha256 is None and historical.current_head_status == status
            )
        assert project_working_graph(repeated.ingestion_run_id, ledger, archive) == pinned
        assert pin_accepted_graph_base(ledger, archive) == pinned.current_head_sha256
        # A new admission after the review must pin a different exact base.
        old_record = ledger.get_ingestion_run(run.ingestion_run_id)
        assert old_record is not None
        assert old_record.accepted_graph_base_sha256 != pinned.base_sha256
        legacy = IngestionRun(
            id="igr_legacy_unpinned",
            requested_path="old.txt",
            display_filename="old.txt",
            requested_source_url="https://example.test/old",
            status=IngestionRunStatus.RUNNING,
            started_at=datetime.now(UTC),
        )
        ledger.create_ingestion_run(legacy)
        with pytest.raises(ValueError, match="historical view unavailable"):
            project_working_graph(legacy.id, ledger, archive)

    # Existing content-addressed base cannot fall back to the new live body.
    base_file = state / "archive" / "graph" / "accepted-bases" / f"agb_{pinned.base_sha256}.json"
    old_bytes = base_file.read_bytes()
    try:
        base_file.unlink()
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            with pytest.raises(ValueError, match="unavailable"):
                project_working_graph(repeated.ingestion_run_id, ledger, archive)
        base_file.write_bytes(old_bytes + b" ")
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            with pytest.raises(ValueError, match="digest"):
                project_working_graph(repeated.ingestion_run_id, ledger, archive)
    finally:
        base_file.write_bytes(old_bytes)

    third = run_ingestion_workflow(
        config_path=config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/local-identity",
        stdout=StringIO(),
        stderr=error,
    )
    assert third.ingestion_code == 0, error.getvalue()
    assert third.ingestion_run_id is not None
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        new = project_working_graph(third.ingestion_run_id, ledger, archive)
        assert new.base_sha256 == pinned.current_head_sha256 == new.current_head_sha256
        assert new.base_sha256 != pinned.base_sha256
        assert ledger.get_actor(shared.id) in new.base.records
        assert any(
            m.current_entity_id == shared.id and m.display_name == "Mira, revised after admission"
            for m in new.identities.mentions
        )
        assert new.base.identity_occurrences == pinned.base.identity_occurrences
        assert new.base.evidence_targets == pinned.base.evidence_targets
        assert new.base.provenance_activities == pinned.base.provenance_activities

    unrelated_file = tmp_path / "unrelated.txt"
    unrelated_file.write_text("A separate source deposit.", encoding="utf-8")
    unrelated = run_user_ingestion(
        config_path=config,
        source_file_path=unrelated_file,
        source_url="https://example.test/unrelated-source",
        stdout=StringIO(),
        stderr=StringIO(),
    )
    assert unrelated.code == 0 and unrelated.run is not None
    assert unrelated.run.source_id is not None and unrelated.run.source_id != run_record.source_id
    assert unrelated.run.accepted_graph_base_sha256 == new.base_sha256
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        assert (
            project_working_graph(third.ingestion_run_id, ledger, archive).current_head_sha256
            == new.base_sha256
        )
        assert project_working_graph(repeated.ingestion_run_id, ledger, archive) == pinned
        run_count = len(ledger.list_ingestion_runs())

    # Real archive failure and SQLite duplicate-ID failure cannot admit an unpinned Run.
    blocked_archive = state / "not-an-archive"
    blocked_archive.write_text("ordinary file", encoding="utf-8")
    blocked_config = tmp_path / "blocked.toml"
    blocked_config.write_text(
        config.read_text().replace(str(state / "archive"), str(blocked_archive)), encoding="utf-8"
    )
    for admission_config, id_factory in (
        (blocked_config, None),
        (config, AssignedIngestionRunIdFactory(third.ingestion_run_id)),
    ):
        refused = run_user_ingestion(
            config_path=admission_config,
            source_file_path=PDF_FIXTURE,
            source_url="https://example.test/local-identity",
            stdout=StringIO(),
            stderr=StringIO(),
            ingestion_run_id_factory=id_factory,
        )
        assert refused.code != 0 and refused.run is None
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            assert len(ledger.list_ingestion_runs()) == run_count
            assert project_working_graph(third.ingestion_run_id, ledger, archive) == new
