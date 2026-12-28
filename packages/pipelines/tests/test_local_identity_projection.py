"""Ordinary source-disjoint local identity authority, not a name-matching registry."""

from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest
from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction
from kotekomi_application import LinguisticAnalysis, LinguisticAnalysisInput
from kotekomi_application.identity_occurrence_acceptance import (
    IdentityOccurrenceProposalInput,
    accept_identity_occurrence,
    ingested_grounding_candidates,
    propose_reviewed_identity_occurrence,
)
from kotekomi_application.ingestion_inspection_reader import load_committed_paragraph_receipts
from kotekomi_application.local_identity_projection import (
    _fold_local_identity_receipts,  # pyright: ignore[reportPrivateUsage]
    project_local_identities,
)
from kotekomi_domain import IdentityOccurrence, IdentityOccurrenceKind, Organization, ProposedChange
from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow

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


def test_ordinary_explicit_alias_and_homonyms_are_not_global_name_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
    _install_apposition_source(monkeypatch, source, names)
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
        shared = Organization(id="org_" + "b" * 24, name="Mira", organization_type="organization")
        homonym = Organization(id="org_" + "c" * 24, name="Mira", organization_type="organization")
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
                    identity_kind=IdentityOccurrenceKind.ORGANIZATION,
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

        with patch.object(ledger, "get_organization", wraps=ledger.get_organization) as read_org:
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
