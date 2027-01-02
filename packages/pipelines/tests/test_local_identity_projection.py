"""Ordinary source-disjoint local identity authority, not a name-matching registry."""

import hashlib
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest
from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction
from kotekomi_adapters.sqlite_ledger import SQLiteLedgerRepository
from kotekomi_application import (
    LinguisticAnalysis,
    LinguisticAnalysisInput,
    ModelTaskRequest,
    ModelTaskResponse,
    pin_accepted_graph_base,
)
from kotekomi_application.accepted_graph_base import PinnedIdentityReadLedger
from kotekomi_application.committed_graph_delta import (
    CommittedGraphArchive,
    CommittedGraphDelta,
    CommittedGraphDeltaVersion,
    CommittedGraphFold,
    CommittedGraphLedger,
    CommittedGraphPrefix,
    canonical_committed_graph_delta_bytes,
    open_committed_graph_fold,
    read_committed_graph_prefix,
)
from kotekomi_application.hybrid_document_orchestration import (
    IngestionParagraphCheckpoint,
    ValidatedHybridParagraphReceipt,
)
from kotekomi_application.hybrid_document_references import NamedSourceJudgmentEvidence
from kotekomi_application.identity_occurrence_acceptance import (
    IdentityOccurrenceHold,
    IdentityOccurrenceProposalInput,
    IdentityOccurrenceReader,
    accept_identity_occurrence,
    ingested_grounding_candidates,
    propose_reviewed_identity_occurrence,
)
from kotekomi_application.ingestion_execution import AssignedIngestionRunIdFactory
from kotekomi_application.ingestion_inspection import HybridParagraphProgress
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

    source_file = PDF_FIXTURE
    paragraph_texts = None
    if person:
        paragraph_texts = (
            "National Health Council (NHC) announced a plan. Mira announced a plan.",
            "NHC announced a report. Mira announced a report.",
            "Mira announced a draft.",
        )
        source = "\n\n".join(paragraph_texts)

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
        monkeypatch,
        source,
        names,
        kinds={"Mira": "person"} if person else None,
        paragraph_texts=paragraph_texts,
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
    live_deltas: list[CommittedGraphPrefix] = []

    def committed_progress(event: HybridParagraphProgress) -> None:
        with sqlite_ledger_transaction(tmp_path / "state/kotekomi.db", create=False) as ledger:
            row = ledger.get_ingestion_paragraph_checkpoint(
                event.checkpoint.ingestion_run_id,
                ordinal=event.checkpoint.ordinal,
                paragraph_node_id=None,
            )
            assert (
                row is not None and row == event.checkpoint and row.graph_delta_sha256 is not None
            )
            live_run = ledger.get_ingestion_run(event.checkpoint.ingestion_run_id)
            assert live_run is not None and live_run.ingestion_change_set_id is None

            prefix = read_committed_graph_prefix(
                row.ingestion_run_id, ledger, LocalArchiveStore(tmp_path / "state/archive")
            )
            assert len(prefix.deltas) == row.ordinal + 1
            assert prefix.deltas[-1].identity.receipt_id == row.receipt_id
            if live_deltas:
                previous = live_deltas[-1]
                assert prefix.deltas[:-1] == previous.deltas
                assert prefix.delta_sha256s[:-1] == previous.delta_sha256s
                assert (
                    prefix.identities.mentions[: len(previous.identities.mentions)]
                    == previous.identities.mentions
                )
            live_deltas.append(prefix)

    live_fold_counts: list[tuple[CommittedGraphFold, list[int]]] = []

    def track_live_fold(
        run_id: str, ledger: SQLiteLedgerRepository, archive: LocalArchiveStore
    ) -> CommittedGraphFold:
        fold = open_committed_graph_fold(run_id, ledger, archive)
        counts = [0, 0]
        prepare = fold.prepare
        apply = fold.apply

        def counted_prepare(
            checkpoint: IngestionParagraphCheckpoint,
            validated: ValidatedHybridParagraphReceipt,
            *,
            source_id: str,
            ledger: CommittedGraphLedger,
            schema_version: CommittedGraphDeltaVersion | None = None,
            late_named_evidence: NamedSourceJudgmentEvidence | None = None,
            archive: CommittedGraphArchive | None = None,
        ) -> CommittedGraphDelta:
            counts[0] += 1
            return prepare(
                checkpoint,
                validated,
                source_id=source_id,
                ledger=ledger,
                schema_version=schema_version,
                late_named_evidence=late_named_evidence,
                archive=archive,
            )

        def counted_apply(delta: CommittedGraphDelta, digest: str) -> None:
            counts[1] += 1
            apply(delta, digest)

        monkeypatch.setattr(fold, "prepare", counted_prepare)
        monkeypatch.setattr(fold, "apply", counted_apply)
        live_fold_counts.append((fold, counts))
        return fold

    with monkeypatch.context() as instrument:
        instrument.setattr(
            "kotekomi_pipelines.hybrid_document_ingestion.open_committed_graph_fold",
            track_live_fold,
        )
        run = run_ingestion_workflow(
            config_path=config,
            source_file_path=source_file,
            analyzer=analyzer,
            source_url="https://example.test/local-identity",
            paragraph_progress=committed_progress,
            stdout=StringIO(),
            stderr=error,
        )
    assert run.ingestion_code == 0, error.getvalue()
    assert live_deltas and live_deltas[-1].identities.mentions
    assert len(live_fold_counts) == 1
    assert live_fold_counts[0][1] == [len(live_deltas), len(live_deltas)]
    assert live_fold_counts[0][0].snapshot() == live_deltas[-1]
    if person:
        assert len(live_deltas) == 3
        assert (
            len(
                {
                    row.provisional_entity_id
                    for row in live_deltas[-1].identities.mentions
                    if row.occurrence.evidence.exact_text == "Mira"
                }
            )
            == 3
        )
        assert any(
            row.occurrence.evidence.exact_text == "NHC"
            and row.paragraph_ordinal == 1
            and row.authority.value == "explicit_source_alias"
            for row in live_deltas[-1].identities.mentions
        )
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

        first_task_ids = tuple(item.id for item in ledger.list_extraction_tasks())
        first_model_ids = tuple(item.id for item in ledger.list_model_runs())
        first_durable = read_committed_graph_prefix(run.ingestion_run_id, ledger, archive)

    if not person:
        return

    # A normal second ingestion reuses the exact representation/receipts, but
    # its accepted working graph base must be pinned at its own admission.
    reused_progress: list[HybridParagraphProgress] = []
    repeated = run_ingestion_workflow(
        config_path=config,
        source_file_path=source_file,
        analyzer=analyzer,
        source_url="https://example.test/local-identity",
        paragraph_progress=reused_progress.append,
        stdout=StringIO(),
        stderr=error,
    )
    assert repeated.ingestion_code == 0, error.getvalue()
    assert repeated.ingestion_run_id is not None
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        (run_record,) = tuple(
            r for r in ledger.list_ingestion_runs() if r.id == repeated.ingestion_run_id
        )
        assert len(reused_progress) == len(first_durable.deltas) and all(
            event.receipt_reused for event in reused_progress
        )
        assert tuple(item.id for item in ledger.list_extraction_tasks()) == first_task_ids
        assert tuple(item.id for item in ledger.list_model_runs()) == first_model_ids
        replayed = read_committed_graph_prefix(repeated.ingestion_run_id, ledger, archive)
        assert replayed.base_sha256 != first_durable.base_sha256
        assert replayed.identities.receipt_ids == first_durable.identities.receipt_ids
        assert all(
            new.identity.receipt_sha256 == old.identity.receipt_sha256
            and new.stages == old.stages
            and new.planned_records == old.planned_records
            for old, new in zip(first_durable.deltas, replayed.deltas, strict=True)
        )
        assert not set(first_durable.delta_sha256s).intersection(replayed.delta_sha256s)
        assert read_committed_graph_prefix(run.ingestion_run_id, ledger, archive) == first_durable
        # Exact repeat is a no-op; wrong digest and foreign run chain cannot be rebound.
        first_checkpoint = ledger.list_ingestion_paragraph_checkpoints(run.ingestion_run_id)[0]
        original_checkpoint_rows = ledger.list_ingestion_paragraph_checkpoints(run.ingestion_run_id)
        ledger.save_ingestion_paragraph_checkpoint(
            first_checkpoint, representation_id=first_durable.deltas[0].identity.representation_id
        )
        with pytest.raises(ValueError, match="Cannot bind"):
            ledger.save_ingestion_paragraph_checkpoint(
                replace(first_checkpoint, graph_delta_sha256="a" * 64),
                representation_id=first_durable.deltas[0].identity.representation_id,
            )
        assert (
            ledger.list_ingestion_paragraph_checkpoints(run.ingestion_run_id)
            == original_checkpoint_rows
        )

        # Authentic other-run delta bytes have valid content identity but must not
        # qualify as this run's committed evidence, even for the same receipt.
        for changed, message in (
            (
                replace(first_checkpoint, graph_delta_sha256=replayed.delta_sha256s[0]),
                "exact validated paragraph proof",
            ),
            (replace(first_checkpoint, graph_delta_sha256=None), "legacy checkpoint"),
            (replace(first_checkpoint, ordinal=1), "ordered prefix"),
        ):
            with (
                patch.object(
                    ledger,
                    "list_ingestion_paragraph_checkpoints",
                    return_value=(changed, *original_checkpoint_rows[1:]),
                ),
                pytest.raises(ValueError, match=message),
            ):
                read_committed_graph_prefix(run.ingestion_run_id, ledger, archive)
        real_delta_read = archive.read_committed_graph_delta

        def damaged_delta(digest: str) -> bytes:
            return real_delta_read(digest) + b" "

        with (
            patch.object(archive, "read_committed_graph_delta", side_effect=damaged_delta),
            pytest.raises(ValueError, match="digest"),
        ):
            read_committed_graph_prefix(run.ingestion_run_id, ledger, archive)

        # In-memory replay also refuses a skipped ordinal or changed repeat.
        fold = open_committed_graph_fold(run.ingestion_run_id, ledger, archive)
        with pytest.raises(ValueError, match="cursor"):
            fold.apply(first_durable.deltas[1], first_durable.delta_sha256s[1])
        with pytest.raises(ValueError, match="exact prepared receipt"):
            fold.apply(first_durable.deltas[0], first_durable.delta_sha256s[0])
        prepared = fold.prepare(
            first_checkpoint,
            receipts[0],
            source_id=first_durable.deltas[0].source_id,
            ledger=ledger,
        )
        assert prepared == first_durable.deltas[0]
        fold.apply(prepared, first_durable.delta_sha256s[0])
        snapshot = fold.snapshot()
        fold.apply(first_durable.deltas[0], first_durable.delta_sha256s[0])
        assert fold.snapshot() == snapshot
        forged = first_durable.deltas[0].model_copy(update={"source_id": "src_foreign_control"})
        with pytest.raises(ValueError, match="Repeated committed graph delta"):
            fold.apply(
                forged, hashlib.sha256(canonical_committed_graph_delta_bytes(forged)).hexdigest()
            )
        assert fold.snapshot() == snapshot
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
        source_file_path=source_file,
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
        # The independent text deposit now has real paragraph work. Pin the
        # complete inventory before the injected failures, proving the new
        # tasks and executions come only from that distinct representation.
        assert unrelated.run.representation_id is not None
        assert len(ledger.list_ingestion_paragraph_checkpoints(unrelated.run.id)) == 1
        unrelated_contexts = {
            c.id
            for c in ledger.list_context_manifest_artifacts_for_representation(
                unrelated.run.representation_id
            )
        }
        tasks = ledger.list_extraction_tasks()
        model_runs = ledger.list_model_runs()
        pre_failure_task_ids = tuple(t.id for t in tasks)
        pre_failure_model_ids = tuple(m.id for m in model_runs)
        assert set(first_task_ids) <= set(pre_failure_task_ids)
        assert set(first_model_ids) <= set(pre_failure_model_ids)
        added_tasks = {t.id for t in tasks if t.id not in first_task_ids}
        assert added_tasks and added_tasks == {
            t.id for t in tasks if t.context_manifest_id in unrelated_contexts
        }
        added_runs = {m.id for m in model_runs if m.id not in first_model_ids}
        assert added_runs and added_runs == {
            m.id for m in model_runs if m.extraction_task_id in added_tasks
        }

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
            source_file_path=source_file,
            source_url="https://example.test/local-identity",
            stdout=StringIO(),
            stderr=StringIO(),
            ingestion_run_id_factory=id_factory,
        )
        assert refused.code != 0 and refused.run is None
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            assert len(ledger.list_ingestion_runs()) == run_count
            assert project_working_graph(third.ingestion_run_id, ledger, archive) == new

    # Real SQLite transaction failure after staging AND inserting ordinal 1.
    # A second connection sees only the earlier committed prefix while the
    # failed ordinal's immutable Archive bytes already exist.
    original_save = SQLiteLedgerRepository.save_ingestion_paragraph_checkpoint
    uncommitted: list[tuple[CommittedGraphPrefix, str]] = []

    def fail_second_checkpoint(
        repository: SQLiteLedgerRepository,
        checkpoint: IngestionParagraphCheckpoint,
        *,
        representation_id: str,
    ) -> None:
        original_save(repository, checkpoint, representation_id=representation_id)
        if checkpoint.ordinal != 1:
            return
        digest = checkpoint.graph_delta_sha256
        assert digest is not None
        assert archive.read_committed_graph_delta(digest)
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as cold:
            before = read_committed_graph_prefix(checkpoint.ingestion_run_id, cold, archive)
            assert len(before.deltas) == 1 and digest not in before.delta_sha256s
            assert (
                cold.get_ingestion_paragraph_checkpoint(
                    checkpoint.ingestion_run_id, ordinal=1, paragraph_node_id=None
                )
                is None
            )
            uncommitted.append((before, digest))
        raise ValueError("fixture failure after graph delta checkpoint insert")

    with monkeypatch.context() as fault:
        fault.setattr(
            SQLiteLedgerRepository, "save_ingestion_paragraph_checkpoint", fail_second_checkpoint
        )
        failed = run_user_ingestion(
            config_path=config,
            source_file_path=source_file,
            source_url="https://example.test/local-identity",
            stdout=StringIO(),
            stderr=StringIO(),
        )
    assert failed.code != 0 and failed.run is not None
    assert (
        failed.run.status is IngestionRunStatus.ERROR and failed.run.ingestion_change_set_id is None
    )
    ((prior_prefix, orphan_digest),) = uncommitted
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        assert read_committed_graph_prefix(failed.run.id, ledger, archive) == prior_prefix
        assert len(ledger.list_ingestion_paragraph_checkpoints(failed.run.id)) == 1
        assert archive.read_committed_graph_delta(orphan_digest)
        assert tuple(item.id for item in ledger.list_extraction_tasks()) == pre_failure_task_ids
        assert tuple(item.id for item in ledger.list_model_runs()) == pre_failure_model_ids
        assert not ledger.list_assertions()

    # All three deltas already committed when the existing closure transaction
    # fails. It must not leak a new canonical proposal/terminal Run binding.
    # Use the real SQLite closure write failure rather than a parallel writer.
    with sqlite3.connect(state / "kotekomi.db") as connection:
        connection.execute("""
            CREATE TRIGGER force_delta_closure_failure BEFORE INSERT ON ingestion_change_sets
            BEGIN SELECT RAISE(ABORT, 'fixture closure write failure'); END
        """)
    try:
        closure = run_user_ingestion(
            config_path=config,
            source_file_path=source_file,
            source_url="https://example.test/local-identity",
            stdout=StringIO(),
            stderr=StringIO(),
        )
        assert closure.code != 0 and closure.run is not None
        assert (
            closure.run.status is IngestionRunStatus.ERROR
            and closure.run.ingestion_change_set_id is None
        )
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            complete_prefix = read_committed_graph_prefix(closure.run.id, ledger, archive)
            assert len(complete_prefix.deltas) == 3
            assert all(delta.identity.receipt_id for delta in complete_prefix.deltas)
            assert tuple(item.id for item in ledger.list_extraction_tasks()) == pre_failure_task_ids
            assert tuple(item.id for item in ledger.list_model_runs()) == pre_failure_model_ids
            assert not ledger.list_assertions()
    finally:
        with sqlite3.connect(state / "kotekomi.db") as connection:
            connection.execute("DROP TRIGGER force_delta_closure_failure")
