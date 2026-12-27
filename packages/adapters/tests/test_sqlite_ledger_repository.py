import sqlite3
from pathlib import Path

import pytest
from kotekomi_adapters import (
    ImmutableRecordConflict,
    SQLiteLedgerInitializer,
    sqlite_ledger_transaction,
)
from kotekomi_application.proposed_change_review import (
    ProposalSupersessionAuthority,
    plan_pending_proposal_supersession,
)
from kotekomi_domain import (
    Event,
    EventMention,
    ProposedChange,
    ReviewStatus,
    deterministic_event_mention_id,
)

from .domain_fixtures import sample_domain_records


def test_repository_round_trips_all_domain_records(tmp_path: Path) -> None:
    ledger_path = tmp_path / "kotekomi.db"
    SQLiteLedgerInitializer(ledger_path).initialize()
    (
        entity,
        actor,
        organization,
        place,
        event,
        source,
        document,
        evidence_target,
        assertion,
        relationship,
        outcome,
        argument_edge,
        provenance_activity,
        proposed_change,
        briefing,
    ) = sample_domain_records()

    with sqlite_ledger_transaction(ledger_path) as repository:
        repository.save_entity(entity)
        repository.save_actor(actor)
        repository.save_organization(organization)
        repository.save_place(place)
        repository.save_event(event)
        repository.save_source(source)
        repository.save_document(document)
        repository.save_evidence_target(evidence_target)
        repository.save_assertion(assertion)
        repository.save_relationship(relationship)
        repository.save_outcome(outcome)
        repository.save_argument_edge(argument_edge)
        repository.save_provenance_activity(provenance_activity)
        repository.save_proposed_change(proposed_change)
        repository.save_briefing(briefing)

    with sqlite_ledger_transaction(ledger_path) as repository:
        assert repository.get_entity(entity.id) == entity
        assert repository.get_actor(actor.id) == actor
        assert repository.get_organization(organization.id) == organization
        assert repository.get_place(place.id) == place
        assert repository.get_event(event.id) == event
        assert repository.get_source(source.id) == source
        assert repository.get_document(document.id) == document
        assert repository.get_evidence_target(evidence_target.id) == evidence_target
        assert repository.get_assertion(assertion.id) == assertion
        assert repository.get_relationship(relationship.id) == relationship
        assert repository.get_outcome(outcome.id) == outcome
        assert repository.get_argument_edge(argument_edge.id) == argument_edge
        assert repository.get_provenance_activity(provenance_activity.id) == provenance_activity
        assert repository.get_proposed_change(proposed_change.id) == proposed_change
        assert repository.get_briefing(briefing.id) == briefing


def test_proposed_change_label_lookup_preserves_review_history_and_id_order(tmp_path: Path) -> None:
    ledger_path = tmp_path / "kotekomi.db"
    SQLiteLedgerInitializer(ledger_path).initialize()
    earlier = ProposedChange(
        id="pcg_a",
        proposed_json={"stable_label": "ast_second"},
        review_status=ReviewStatus.REJECTED,
    )
    later = ProposedChange(id="pcg_b", proposed_json={"stable_label": "ast_first"})
    retry = ProposedChange(id="pcg_c", proposed_json={"stable_label": "ast_second"})
    unrelated = ProposedChange(
        id="pcg_d",
        proposed_json={"stable_label": "ast_other"},
        original_proposed_json={"stable_label": "ast_first"},
    )
    with sqlite_ledger_transaction(ledger_path) as repository:
        for proposal in (unrelated, retry, later, earlier):
            repository.save_proposed_change(proposal)

        assert repository.list_proposed_changes_for_stable_labels(
            ("ast_first", "ast_second", "ast_first")
        ) == (earlier, later, retry)
        assert repository.list_proposed_changes_for_stable_labels(("ast_missing",)) == ()
        assert repository.list_proposed_changes_for_stable_labels(()) == ()


def test_repository_round_trips_an_event_with_embedded_source_mention(
    tmp_path: Path,
) -> None:
    ledger_path = tmp_path / "kotekomi.db"
    SQLiteLedgerInitializer(ledger_path).initialize()
    mention = EventMention(
        id=deterministic_event_mention_id(
            head_evidence_target_id="etg_head",
            expression_evidence_target_id="etg_expression",
            support_evidence_target_id="etg_support",
        ),
        head_evidence_target_id="etg_head",
        expression_evidence_target_id="etg_expression",
        support_evidence_target_id="etg_support",
    )
    event = Event(id="evt_source_grounded", name="publicly rebuked", mentions=(mention,))

    with sqlite_ledger_transaction(ledger_path) as repository:
        repository.save_event(event)

    with sqlite_ledger_transaction(ledger_path) as repository:
        assert repository.get_event(event.id) == event


def test_repository_lists_records(tmp_path: Path) -> None:
    ledger_path = tmp_path / "kotekomi.db"
    SQLiteLedgerInitializer(ledger_path).initialize()
    actor = sample_domain_records()[1]

    with sqlite_ledger_transaction(ledger_path) as repository:
        repository.save_actor(actor)
        assert repository.list_actors() == (actor,)


def test_immutable_document_reuses_identical_payload_and_rejects_conflict(tmp_path: Path) -> None:
    ledger_path = tmp_path / "kotekomi.db"
    SQLiteLedgerInitializer(ledger_path).initialize()
    source, document = sample_domain_records()[5:7]
    with sqlite_ledger_transaction(ledger_path) as repository:
        repository.save_source(source)
        repository.save_document(document)
        repository.save_document(document)
    conflicting_document = document.model_copy(update={"content_sha256": "b" * 64})
    with pytest.raises(ImmutableRecordConflict):
        with sqlite_ledger_transaction(ledger_path) as repository:
            repository.save_document(conflicting_document)
    with sqlite_ledger_transaction(ledger_path) as repository:
        assert repository.get_document(document.id) == document


def test_provenance_activity_is_immutable(tmp_path: Path) -> None:
    ledger_path = tmp_path / "kotekomi.db"
    SQLiteLedgerInitializer(ledger_path).initialize()
    provenance_activity = sample_domain_records()[12]
    with sqlite_ledger_transaction(ledger_path) as repository:
        repository.save_provenance_activity(provenance_activity)
        repository.save_provenance_activity(provenance_activity)

    with pytest.raises(ImmutableRecordConflict):
        with sqlite_ledger_transaction(ledger_path) as repository:
            repository.save_provenance_activity(
                provenance_activity.model_copy(update={"agent": "different-agent"})
            )


def test_hybrid_proposal_batch_round_trips_as_one_publication(tmp_path: Path) -> None:
    ledger_path = tmp_path / "kotekomi.db"
    SQLiteLedgerInitializer(ledger_path).initialize()
    provenance_activity = sample_domain_records()[12]
    proposed_change = sample_domain_records()[13]

    with sqlite_ledger_transaction(ledger_path) as repository:
        repository.commit_hybrid_proposal_batch(
            provenance_activity=provenance_activity,
            proposed_changes=(proposed_change,),
        )

    with sqlite_ledger_transaction(ledger_path) as repository:
        assert repository.get_provenance_activity(provenance_activity.id) == provenance_activity
        assert repository.get_proposed_change(proposed_change.id) == proposed_change


def test_hybrid_proposal_batch_rolls_back_provenance_when_a_proposal_fails(
    tmp_path: Path,
) -> None:
    ledger_path = tmp_path / "kotekomi.db"
    SQLiteLedgerInitializer(ledger_path).initialize()
    provenance_activity = sample_domain_records()[12]
    proposed_change = sample_domain_records()[13]
    source = sample_domain_records()[5]
    with sqlite3.connect(ledger_path) as connection:
        connection.execute(
            """
            CREATE TRIGGER fail_hp7_proposal_insert
            BEFORE INSERT ON proposed_changes
            BEGIN
                SELECT RAISE(ABORT, 'injected HP-7 proposal failure');
            END
            """
        )

    with sqlite_ledger_transaction(ledger_path) as repository:
        repository.save_source(source)
        with pytest.raises(sqlite3.DatabaseError, match="injected HP-7 proposal failure"):
            repository.commit_hybrid_proposal_batch(
                provenance_activity=provenance_activity,
                proposed_changes=(proposed_change,),
            )
        assert repository.get_source(source.id) == source
        assert repository.get_provenance_activity(provenance_activity.id) is None
        assert repository.get_proposed_change(proposed_change.id) is None

    with sqlite_ledger_transaction(ledger_path) as repository:
        assert repository.get_source(source.id) == source
        assert repository.get_provenance_activity(provenance_activity.id) is None
        assert repository.get_proposed_change(proposed_change.id) is None


def test_hybrid_batch_rolls_back_new_provenance_and_all_supersessions_on_stale_review(
    tmp_path: Path,
) -> None:
    path = tmp_path / "kotekomi.db"
    SQLiteLedgerInitializer(path).initialize()
    provenance, proposal = sample_domain_records()[12:14]
    first = proposal.model_copy(
        update={"id": "pcg_" + "1" * 24, "review_status": ReviewStatus.PENDING}
    )
    second = proposal.model_copy(
        update={"id": "pcg_" + "2" * 24, "review_status": ReviewStatus.PENDING}
    )
    replacement_first = first.model_copy(update={"id": "pcg_" + "3" * 24})
    replacement_second = second.model_copy(update={"id": "pcg_" + "4" * 24})
    transitions = tuple(
        plan_pending_proposal_supersession(
            old,
            new,
            now=proposal.updated_at,
            authority=ProposalSupersessionAuthority.DOCUMENT_PROPOSAL_REPLAY,
        )
        for old, new in ((first, replacement_first), (second, replacement_second))
    )
    rejected = second.model_copy(update={"review_status": ReviewStatus.REJECTED})
    with sqlite_ledger_transaction(path) as repository:
        repository.save_proposed_change(first)
        repository.save_proposed_change(rejected)  # a human decision arrived after stale planning
        with pytest.raises(ValueError, match="no longer matches pending/history authority"):
            repository.commit_hybrid_proposal_batch(
                provenance_activity=provenance,
                proposed_changes=(replacement_first, replacement_second),
                supersessions=transitions,
            )
        assert repository.get_proposed_change(first.id) == first
        assert repository.get_proposed_change(second.id) == rejected
        assert repository.get_proposed_change(replacement_first.id) is None
        assert repository.get_proposed_change(replacement_second.id) is None
        assert repository.get_provenance_activity(provenance.id) is None
        assert all(repository.get_provenance_activity(t.provenance.id) is None for t in transitions)


def test_immutable_document_conflict_rolls_back_preceding_transaction_writes(
    tmp_path: Path,
) -> None:
    ledger_path = tmp_path / "kotekomi.db"
    SQLiteLedgerInitializer(ledger_path).initialize()
    source, document = sample_domain_records()[5:7]
    other_source = source.model_copy(update={"id": "src_transaction_rollback"})
    with sqlite_ledger_transaction(ledger_path) as repository:
        repository.save_source(source)
        repository.save_document(document)
    with pytest.raises(ImmutableRecordConflict):
        with sqlite_ledger_transaction(ledger_path) as repository:
            repository.save_source(other_source)
            repository.save_document(document.model_copy(update={"content_sha256": "b" * 64}))
    with sqlite_ledger_transaction(ledger_path) as repository:
        assert repository.get_source(other_source.id) is None


def test_sqlite_rejects_direct_immutable_update_and_delete(tmp_path: Path) -> None:
    ledger_path = tmp_path / "kotekomi.db"
    SQLiteLedgerInitializer(ledger_path).initialize()
    source, document = sample_domain_records()[5:7]
    with sqlite_ledger_transaction(ledger_path) as repository:
        repository.save_source(source)
        repository.save_document(document)
    with sqlite3.connect(ledger_path) as connection:
        with pytest.raises(sqlite3.DatabaseError, match="documents are immutable"):
            connection.execute(
                "UPDATE documents SET payload_json = '{}' WHERE id = ?", (document.id,)
            )
        with pytest.raises(sqlite3.DatabaseError, match="documents are immutable"):
            connection.execute("DELETE FROM documents WHERE id = ?", (document.id,))


def test_repository_lists_all_accepted_canonical_records(tmp_path: Path) -> None:
    ledger_path = tmp_path / "kotekomi.db"
    SQLiteLedgerInitializer(ledger_path).initialize()
    (
        entity,
        actor,
        organization,
        place,
        event,
        source,
        document,
        evidence_target,
        assertion,
        relationship,
        outcome,
        argument_edge,
        provenance_activity,
        proposed_change,
        briefing,
    ) = sample_domain_records()

    with sqlite_ledger_transaction(ledger_path) as repository:
        repository.save_entity(entity)
        repository.save_actor(actor)
        repository.save_organization(organization)
        repository.save_place(place)
        repository.save_event(event)
        repository.save_source(source)
        repository.save_document(document)
        repository.save_evidence_target(evidence_target)
        repository.save_assertion(assertion)
        repository.save_relationship(relationship)
        repository.save_outcome(outcome)
        repository.save_argument_edge(argument_edge)
        repository.save_provenance_activity(provenance_activity)
        repository.save_proposed_change(proposed_change)
        repository.save_briefing(briefing)

    with sqlite_ledger_transaction(ledger_path) as repository:
        record_ids = tuple(record.id for record in repository.list_accepted_canonical_records())

    assert record_ids == (
        "act_person_a",
        "arg_release_support",
        "ast_release_review",
        "doc_article_a",
        "ent_actor_a",
        "etg_article_a_release",
        "evt_model_forum",
        "org_lab_a",
        "out_release_review",
        "plc_event_hall",
        "rel_person_a_lab_a",
        "src_article_a",
    )
    assert provenance_activity.id not in record_ids
    assert proposed_change.id not in record_ids
    assert briefing.id not in record_ids
