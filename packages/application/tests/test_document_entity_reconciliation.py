from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast

import pytest
from kotekomi_application.document_entity_reconciliation import (
    DocumentEntityReconciliationArchive,
    DocumentEntityReconciliationPreview,
    DocumentProposalPublicationLedger,
    IdentityDecisionStatus,
    IdentityMatchMethod,
    ReconciledDocumentProposalPlan,
    build_document_entity_reconciliation_preview,
    build_reconciled_document_proposal_plan,
    canonical_document_entity_reconciliation_preview_bytes,
    canonical_reconciled_document_proposal_plan_bytes,
    document_entity_reconciliation_preview_from_bytes,
    normalize_entity_name,
    publish_document_entity_reconciliation_preview,
    publish_reconciled_document_proposal_plan,
    reconciled_document_proposal_plan_from_bytes,
    submit_reconciled_document_proposal_plan,
)
from kotekomi_application.extraction_stage_trace import (
    ExtractionStageStatus,
    build_extraction_stage_trace,
    extraction_stage_trace_from_json,
)
from kotekomi_application.hybrid_proposed_changes import (
    HybridProposalLedger,
    HybridProposalPlan,
    PlannedProposedChange,
    ProposalAdmissionDecision,
    build_hybrid_proposal_plan_record,
    canonical_hybrid_proposal_plan_bytes,
)
from kotekomi_application.ports import ArchiveObject, ArchivePutDisposition, ArchivePutOutcome
from kotekomi_application.proposed_change_review import PendingProposalSupersession
from kotekomi_domain import (
    Actor,
    AssertionType,
    AttributionBasis,
    DocumentNode,
    DocumentRepresentation,
    DocumentRepresentationBundle,
    EpistemicScope,
    Event,
    Organization,
    ParseQualityReport,
    ProposedAssertion,
    ProposedChange,
    ProvenanceActivity,
    RepresentationAnalyzability,
    ReviewStatus,
    SourceAuthority,
    TextView,
    TextViewKind,
    canonical_representation_digest,
)
from kotekomi_domain.models import JsonValue

NOW = datetime(2026, 9, 4, tzinfo=UTC)
TEXT = "Anthropic signed. Later Anthropic objected."
REPRESENTATION_ID = "rep_reconciliation"


class _Ledger:
    def __init__(self, text: str = TEXT) -> None:
        self.bundle = _bundle(text)
        self.proposed_changes: dict[str, ProposedChange] = {}
        self.provenance_activities: dict[str, ProvenanceActivity] = {}

    def get_document_representation_bundle(
        self, record_id: str
    ) -> DocumentRepresentationBundle | None:
        return self.bundle if record_id == REPRESENTATION_ID else None

    def get_actor(self, record_id: str) -> None:
        del record_id
        return None

    def get_organization(self, record_id: str) -> None:
        del record_id
        return None

    def get_event(self, record_id: str) -> None:
        del record_id
        return None

    def get_evidence_target(self, record_id: str) -> object | None:
        return object() if record_id == "etg_support" else None

    def get_proposed_change(self, record_id: str) -> ProposedChange | None:
        return self.proposed_changes.get(record_id)

    def list_proposed_changes_for_stable_labels(
        self, stable_labels: tuple[str, ...]
    ) -> tuple[ProposedChange, ...]:
        return tuple(
            change
            for change in self.proposed_changes.values()
            if change.proposed_json.get("stable_label") in stable_labels
        )

    def list_proposed_changes_for_event_mentions(
        self, event_mention_ids: tuple[str, ...]
    ) -> tuple[ProposedChange, ...]:
        # These fixture cases do not submit new source-only Event routes.
        assert not event_mention_ids
        return ()

    def get_provenance_activity(self, record_id: str) -> ProvenanceActivity | None:
        return self.provenance_activities.get(record_id)

    def commit_hybrid_proposal_batch(
        self,
        *,
        provenance_activity: ProvenanceActivity,
        proposed_changes: tuple[ProposedChange, ...],
        supersessions: tuple[PendingProposalSupersession, ...] = (),
    ) -> None:
        self.provenance_activities[provenance_activity.id] = provenance_activity
        self.proposed_changes.update({item.id: item for item in proposed_changes})
        for item in supersessions:
            self.provenance_activities[item.provenance.id] = item.provenance
            self.proposed_changes[item.transition.id] = item.transition


def test_reconciliation_publications_report_the_paths_committed_by_the_archive() -> None:
    ledger = cast(HybridProposalLedger, _Ledger())
    preview = build_document_entity_reconciliation_preview(
        (), ledger, representation_id=REPRESENTATION_ID
    )
    plan = build_reconciled_document_proposal_plan(preview, (), ledger)
    stored_payloads: dict[str, bytes] = {}

    def put(
        artifact: DocumentEntityReconciliationPreview | ReconciledDocumentProposalPlan,
        payload: bytes,
        expected_sha256: str,
    ) -> ArchivePutOutcome:
        assert hashlib.sha256(payload).hexdigest() == expected_sha256
        stored_payloads[artifact.id] = payload
        return ArchivePutOutcome(
            ArchivePutDisposition.CREATED,
            ArchiveObject(f"fixture/reconciliation/{artifact.id}.json", len(payload)),
        )

    archive = cast(
        DocumentEntityReconciliationArchive,
        SimpleNamespace(
            put_document_entity_reconciliation_preview=put,
            put_reconciled_document_proposal_plan=put,
        ),
    )
    preview_digest, preview_path = publish_document_entity_reconciliation_preview(preview, archive)
    plan_digest, plan_path = publish_reconciled_document_proposal_plan(plan, archive)

    assert preview_path == f"fixture/reconciliation/{preview.id}.json"
    assert plan_path == f"fixture/reconciliation/{plan.id}.json"
    assert preview_digest == hashlib.sha256(stored_payloads[preview.id]).hexdigest()
    assert plan_digest == hashlib.sha256(stored_payloads[plan.id]).hexdigest()


def test_exact_document_mentions_reconcile_and_rewrite_references() -> None:
    first_id = "org_" + "1" * 24
    second_id = "org_" + "2" * 24
    first = _plan(
        ordinal=1,
        changes=(
            _organization_change(first_id, 0, "Anthropic", "organization"),
            _event_change((second_id, first_id)),
            _assertion_change(first_id),
        ),
    )
    second = _plan(
        ordinal=2,
        changes=(
            _organization_change(second_id, TEXT.rindex("Anthropic"), "Anthropic", "company"),
        ),
    )
    ledger = cast(HybridProposalLedger, _Ledger())

    preview = build_document_entity_reconciliation_preview((first, second), ledger)
    plan = build_reconciled_document_proposal_plan(preview, (first, second), ledger)

    assert len(preview.clusters) == 1
    cluster = preview.clusters[0]
    assert cluster.preferred_name == "Anthropic"
    assert cluster.observed_organization_types == ("company", "organization")
    assert {item.status for item in preview.decisions} == {IdentityDecisionStatus.CLUSTERED}
    assert len(preview.traces) == 2
    entity_changes = [
        item
        for item in plan.proposed_changes
        if item.proposed_json["record_type"] == "Organization"
    ]
    assert len(entity_changes) == 1
    entity = entity_changes[0]
    organization = Organization.model_validate_json(_canonical_json(entity.proposed_json["record"]))
    assert organization.id == cluster.record_id
    assert organization.organization_type is None
    reconciliation = cast(dict[str, JsonValue], entity.proposed_json["identity_reconciliation"])
    assert reconciliation["decision_ids"] == [item.id for item in preview.decisions]
    assert reconciliation["mention_evidence"] == [
        _evidence(0, "Anthropic"),
        _evidence(TEXT.rindex("Anthropic"), "Anthropic"),
    ]
    assert entity.proposed_json["evidence"] == _evidence(0, "Anthropic")
    assert entity.provenance_activity_id == plan.provenance_activity_id
    event_json = next(
        item.proposed_json
        for item in plan.proposed_changes
        if item.proposed_json["record_type"] == "Event"
    )
    event = Event.model_validate_json(_canonical_json(event_json["record"]))
    assert event.participant_organization_ids == (cluster.record_id,)
    event_reconciliation = cast(dict[str, JsonValue], event_json["identity_reconciliation"])
    assert event_reconciliation["rewritten_record_ids"] == {
        first_id: cluster.record_id,
        second_id: cluster.record_id,
    }
    assertion_json = next(
        item.proposed_json
        for item in plan.proposed_changes
        if item.proposed_json["record_type"] == "Assertion"
    )
    assertion = ProposedAssertion.model_validate_json(_canonical_json(assertion_json["record"]))
    assert assertion.subject_entity_id == event.id
    assert assertion.object_entity_id == cluster.record_id
    assert assertion.id != "ast_" + "1" * 24
    assertion_reconciliation = cast(dict[str, JsonValue], assertion_json["identity_reconciliation"])
    assert assertion_reconciliation["rewritten_record_ids"] == {first_id: cluster.record_id}


def test_rewrite_audit_records_changed_references_and_keeps_noop_assertion_id() -> None:
    original_id = "org_" + "1" * 24
    fake = _Ledger()
    ledger = cast(HybridProposalLedger, fake)
    original = _plan(1, (_organization_change(original_id, 0, "Anthropic", "company"),))
    (cluster,) = build_document_entity_reconciliation_preview((original,), ledger).clusters
    canonical_id = cluster.record_id

    event_change = _event_change((original_id, canonical_id))
    assertion_change = _assertion_change(canonical_id)
    parents = (
        _plan(
            1,
            (
                _organization_change(canonical_id, 0, "Anthropic", "company", ordinal=1),
                event_change,
                assertion_change,
            ),
        ),
        _plan(
            2,
            (
                _organization_change(
                    original_id, TEXT.rindex("Anthropic"), "Anthropic", "company", ordinal=2
                ),
            ),
        ),
    )
    preview = build_document_entity_reconciliation_preview(parents, ledger)
    plan = build_reconciled_document_proposal_plan(preview, parents, ledger)
    proposals = {
        item.proposed_json["record_type"]: item.proposed_json for item in plan.proposed_changes
    }

    event = Event.model_validate_json(_canonical_json(proposals["Event"]["record"]))
    assert event.id == event_change.proposed_json["stable_label"]
    assert event.participant_organization_ids == (canonical_id,)
    event_audit = cast(dict[str, JsonValue], proposals["Event"]["identity_reconciliation"])
    assert event_audit["rewritten_record_ids"] == {original_id: canonical_id}

    assertion = proposals["Assertion"]
    assert assertion["record"] == assertion_change.proposed_json["record"]
    assert assertion["stable_label"] == assertion_change.proposed_json["stable_label"]
    assert assertion["evidence_links"] == assertion_change.proposed_json["evidence_links"]
    assertion_audit = cast(dict[str, JsonValue], assertion["identity_reconciliation"])
    assert assertion_audit["rewritten_record_ids"] == {}
    assert not fake.proposed_changes and not fake.provenance_activities


def test_reconciliation_is_order_independent_and_conservative() -> None:
    first = _plan(
        ordinal=1,
        changes=(_organization_change("org_" + "1" * 24, 0, "Anthropic", "company"),),
    )
    second = _plan(
        ordinal=2,
        changes=(
            _organization_change(
                "org_" + "2" * 24,
                TEXT.rindex("Anthropic"),
                "Anthropic",
                "company",
            ),
        ),
    )
    ledger = cast(HybridProposalLedger, _Ledger())

    forward = build_document_entity_reconciliation_preview((first, second), ledger)
    reversed_result = build_document_entity_reconciliation_preview((second, first), ledger)

    assert canonical_document_entity_reconciliation_preview_bytes(
        forward
    ) == canonical_document_entity_reconciliation_preview_bytes(reversed_result)
    assert len(forward.clusters) == 1
    assert normalize_entity_name("  ANTHROPIC\t") == "anthropic"
    assert normalize_entity_name("OpenAI") != normalize_entity_name("Open AI")


def test_actor_affiliations_reconcile_local_ids_and_preserve_unmapped_ids() -> None:
    text = "Mira Chen spoke.  Anthropic replied. Anthropic and Beta Labs joined Mira Chen."
    first_org = "org_" + "1" * 24
    second_org = "org_" + "2" * 24
    unmapped_org = "org_" + "3" * 24
    original_actor = _actor_change(
        "act_" + "1" * 24,
        0,
        "Mira Chen",
        evidence_text="Mira Chen",
        source_text=text,
        organization_ids=(second_org, unmapped_org, first_org),
    )
    aliases = tuple(
        _organization_change(record_id, start, "Anthropic", "company", source_text=text, ordinal=2)
        for record_id, start in (
            (first_org, text.index("Anthropic")),
            (second_org, text.rindex("Anthropic")),
        )
    )
    parents = (_plan(1, (original_actor,)), _plan(2, aliases))
    ledger = cast(HybridProposalLedger, _Ledger(text))
    preview = build_document_entity_reconciliation_preview(parents, ledger)
    plan = build_reconciled_document_proposal_plan(preview, parents, ledger)

    assert build_reconciled_document_proposal_plan(preview, parents[::-1], ledger) == plan
    (organization,) = (
        cluster for cluster in preview.clusters if cluster.record_type == "Organization"
    )
    (actor,) = (
        item for item in plan.proposed_changes if item.proposed_json["record_type"] == "Actor"
    )
    record = Actor.model_validate_json(_canonical_json(actor.proposed_json["record"]))
    assert record.organization_ids == tuple(sorted((organization.record_id, unmapped_org)))
    assert actor.provenance_activity_id == plan.provenance_activity_id
    reconciliation = cast(dict[str, JsonValue], actor.proposed_json["identity_reconciliation"])
    assert reconciliation["mention_evidence"] == [original_actor.proposed_json["evidence"]]


def test_preview_deduplicates_exact_proposals_and_rejects_a_conflicting_source() -> None:
    change = _organization_change("org_" + "1" * 24, 0, "Anthropic", "company")
    first = _plan(ordinal=1, changes=(change,))
    repeated = _plan(ordinal=2, changes=(change,))
    ledger = cast(HybridProposalLedger, _Ledger())

    preview = build_document_entity_reconciliation_preview((first, repeated), ledger)
    assert tuple(item.proposed_change_id for item in preview.decisions) == (change.id,)
    assert len(preview.justifications[0].evidence) == 1

    conflicting = PlannedProposedChange.model_validate(
        {**change.model_dump(), "source_id": "src_other"}
    )
    other_source = _plan(ordinal=2, changes=(conflicting,))
    with pytest.raises(ValueError, match="parent Plans conflict for one ProposedChange ID"):
        build_document_entity_reconciliation_preview((other_source, first), ledger)


def test_conflicting_alias_lineage_remains_a_reviewable_singleton() -> None:
    plan = _plan(
        ordinal=1,
        changes=(
            _organization_change(
                "org_" + "1" * 24,
                0,
                "Anthropic",
                "company",
                reference_status="ambiguous",
            ),
        ),
    )

    preview = build_document_entity_reconciliation_preview(
        (plan,), cast(HybridProposalLedger, _Ledger())
    )

    assert len(preview.clusters) == 1
    assert preview.decisions[0].status is IdentityDecisionStatus.SINGLETON
    assert preview.decisions[0].cluster_id == preview.clusters[0].id
    assert preview.justifications[0].evidence[0].hybrid_lineage["reference_decision_ids"] == [
        "rfd_" + "1" * 24
    ]


def test_actor_and_organization_with_same_label_remain_separate() -> None:
    originals = {
        "Actor": _actor_change("act_" + "2" * 24, TEXT.rindex("Anthropic"), "Anthropic", ordinal=2),
        "Organization": _organization_change("org_" + "1" * 24, 0, "Anthropic", "company"),
    }
    parents = (
        _plan(ordinal=1, changes=(originals["Organization"],)),
        _plan(ordinal=2, changes=(originals["Actor"],)),
    )
    ledger = cast(HybridProposalLedger, _Ledger())

    preview = build_document_entity_reconciliation_preview(parents, ledger)
    plan = build_reconciled_document_proposal_plan(preview, parents, ledger)

    assert {(item.record_type, item.preferred_name) for item in preview.clusters} == {
        ("Actor", "Anthropic"),
        ("Organization", "Anthropic"),
    }
    assert preview.diagnostics == ("entity_type_conflict:anthropic:Actor,Organization",)
    assert len(plan.proposed_changes) == 2
    for change in plan.proposed_changes:
        original = originals[cast(str, change.proposed_json["record_type"])]
        reconciliation = cast(dict[str, JsonValue], change.proposed_json["identity_reconciliation"])
        assert reconciliation["decision_ids"] == [
            item.id for item in preview.decisions if item.proposed_change_id == original.id
        ]
        assert reconciliation["mention_evidence"] == [original.proposed_json["evidence"]]
        assert reconciliation["member_hybrid_lineage"] == [
            {
                "proposed_change_id": original.id,
                "hybrid_lineage": original.proposed_json["hybrid_lineage"],
            }
        ]


def test_unique_document_local_actor_suffix_reconciles_with_a_full_name() -> None:
    source_text = "David Sacks spoke. Sacks replied."
    first = _plan(
        ordinal=1,
        changes=(
            _actor_change(
                "act_" + "1" * 24,
                0,
                "David Sacks",
                evidence_text="David Sacks",
                source_text=source_text,
            ),
        ),
    )
    second_start = source_text.rindex("Sacks")
    second = _plan(
        ordinal=2,
        changes=(
            _actor_change(
                "act_" + "2" * 24,
                second_start,
                "Sacks",
                evidence_text="Sacks",
                source_text=source_text,
                ordinal=2,
            ),
        ),
    )

    preview = build_document_entity_reconciliation_preview(
        (first, second), cast(HybridProposalLedger, _Ledger(source_text))
    )

    assert len(preview.clusters) == 1
    assert preview.clusters[0].preferred_name == "David Sacks"
    assert preview.justifications[0].method is IdentityMatchMethod.UNIQUE_DOCUMENT_SUFFIX_ALIAS
    assert {item.name_key for item in preview.justifications[0].evidence} == {
        "david sacks",
        "sacks",
    }


def test_document_local_organization_suffix_does_not_guess_an_alias() -> None:
    source_text = "Filler text here. National Security Council acted. Council replied."
    first_start = source_text.index("National Security Council")
    first = _plan(
        ordinal=1,
        changes=(
            _organization_change(
                "org_" + "1" * 24,
                first_start,
                "National Security Council",
                "government",
                evidence_text="National Security Council",
                source_text=source_text,
            ),
        ),
    )
    second_start = source_text.rindex("Council")
    second = _plan(
        ordinal=2,
        changes=(
            _organization_change(
                "org_" + "2" * 24,
                second_start,
                "Council",
                "government",
                evidence_text="Council",
                source_text=source_text,
                ordinal=2,
            ),
        ),
    )

    preview = build_document_entity_reconciliation_preview(
        (first, second), cast(HybridProposalLedger, _Ledger(source_text))
    )

    assert {item.preferred_name for item in preview.clusters} == {
        "Council",
        "National Security Council",
    }
    assert all(item.method is IdentityMatchMethod.SINGLETON for item in preview.justifications)


def test_repeated_actor_mentions_create_one_candidate_identity() -> None:
    plan = _plan(
        ordinal=1,
        changes=(
            _actor_change("act_" + "1" * 24, 0, "Dario Amodei"),
            _actor_change("act_" + "2" * 24, TEXT.rindex("Anthropic"), "Dario Amodei"),
        ),
    )

    preview = build_document_entity_reconciliation_preview(
        (plan,), cast(HybridProposalLedger, _Ledger())
    )

    assert len(preview.clusters) == 1
    assert preview.clusters[0].record_type == "Actor"
    assert preview.clusters[0].preferred_name == "Dario Amodei"
    assert len(preview.decisions) == 2


def test_upstream_resolved_names_use_the_exact_document_match_method() -> None:
    first = _plan(
        ordinal=1,
        changes=(_organization_change("org_" + "1" * 24, 0, "Anthropic", "company"),),
    )
    alias = _plan(
        ordinal=2,
        changes=(
            _organization_change(
                "org_" + "2" * 24,
                TEXT.rindex("Anthropic"),
                "Anthropic",
                "company",
                reference_status="resolved",
            ),
        ),
    )

    preview = build_document_entity_reconciliation_preview(
        (first, alias), cast(HybridProposalLedger, _Ledger())
    )

    assert preview.justifications[0].method is IdentityMatchMethod.EXACT_NORMALIZED_NAME


def test_preview_rejects_tampered_canonical_bytes() -> None:
    plan = _plan(
        ordinal=1,
        changes=(_organization_change("org_" + "1" * 24, 0, "Anthropic", "company"),),
    )
    preview = build_document_entity_reconciliation_preview(
        (plan,), cast(HybridProposalLedger, _Ledger())
    )
    payload = canonical_document_entity_reconciliation_preview_bytes(preview)

    assert document_entity_reconciliation_preview_from_bytes(payload) == preview
    with pytest.raises(ValueError, match="canonical encoding"):
        document_entity_reconciliation_preview_from_bytes(b" " + payload)


def test_preview_rejects_cluster_members_that_disagree_with_justification() -> None:
    plan = _plan(
        ordinal=1,
        changes=(_organization_change("org_" + "1" * 24, 0, "Anthropic", "company"),),
    )
    preview = build_document_entity_reconciliation_preview(
        (plan,), cast(HybridProposalLedger, _Ledger())
    )
    payload = preview.model_dump(mode="json")
    payload["clusters"][0]["member_record_ids"] = ["org_" + "f" * 24]
    payload_without_id = {key: value for key, value in payload.items() if key != "id"}
    payload["id"] = _id("erp", _canonical_json(cast(JsonValue, payload_without_id)))

    with pytest.raises(ValueError, match="does not match its justification evidence"):
        type(preview).model_validate_json(_canonical_json(cast(JsonValue, payload)))


@pytest.mark.parametrize(
    ("fault", "error"),
    [
        ("lineage", "stage trace does not replay its decision evidence"),
        ("parent chain", "parents must be earlier records in the same chain"),
    ],
    ids=("lineage", "parent-chain"),
)
def test_preview_rejects_a_rehashed_trace_with_wrong_lineage_or_chain(
    fault: str, error: str
) -> None:
    plan = _plan(
        ordinal=1,
        changes=(_organization_change("org_" + "1" * 24, 0, "Anthropic", "company"),),
    )
    preview = build_document_entity_reconciliation_preview(
        (plan,), cast(HybridProposalLedger, _Ledger())
    )
    payload = preview.model_dump(mode="json", exclude={"id"})
    trace = payload["traces"][0]
    if fault == "lineage":
        evidence = trace["output"]["justification"]["evidence"][0]
        evidence["hybrid_lineage"]["mention_candidate_id"] = "mnc_" + "2" * 24
        trace["output_sha256"] = hashlib.sha256(
            _canonical_json(trace["output"]).encode()
        ).hexdigest()
    else:
        trace["parent_trace_ids"] = [plan.traces[0].id]
    del trace["id"]
    trace["id"] = _id("xst", _canonical_json(trace))
    extraction_stage_trace_from_json(trace)
    payload["id"] = _id("erp", _canonical_json(cast(JsonValue, payload)))

    with pytest.raises(ValueError, match="HP-9 Preview is not valid JSON") as refusal:
        document_entity_reconciliation_preview_from_bytes(
            (_canonical_json(cast(JsonValue, payload)) + "\n").encode()
        )
    assert error in str(refusal.value.__cause__)


def test_proposal_plan_rejects_a_rehashed_preview_with_a_mismatched_parent_digest() -> None:
    change = _organization_change("org_" + "1" * 24, 0, "Anthropic", "company")
    parent = _plan(ordinal=1, changes=(change,))
    other_parent = _plan(ordinal=2, changes=(change,))
    fake = _Ledger()
    ledger = cast(HybridProposalLedger, fake)
    preview = build_document_entity_reconciliation_preview((parent,), ledger)
    payload = preview.model_dump(mode="json", exclude={"id"})
    payload["parent_plans"][0]["sha256"] = hashlib.sha256(
        canonical_hybrid_proposal_plan_bytes(other_parent)
    ).hexdigest()
    payload["id"] = _id("erp", _canonical_json(cast(JsonValue, payload)))
    forged = document_entity_reconciliation_preview_from_bytes(
        (_canonical_json(cast(JsonValue, payload)) + "\n").encode()
    )

    with pytest.raises(ValueError, match="HP-9 Preview does not match its parent Plans"):
        build_reconciled_document_proposal_plan(forged, (parent,), ledger)

    assert not fake.proposed_changes
    assert not fake.provenance_activities


def test_submission_reuses_exact_batch_without_resetting_review_status() -> None:
    parent = _plan(
        ordinal=1,
        changes=(_organization_change("org_" + "1" * 24, 0, "Anthropic", "company"),),
    )
    fake = _Ledger()
    ledger = cast(DocumentProposalPublicationLedger, fake)
    preview = build_document_entity_reconciliation_preview((parent,), ledger)
    plan = build_reconciled_document_proposal_plan(preview, (parent,), ledger)

    created = submit_reconciled_document_proposal_plan(plan, submitted_at=NOW, ledger=ledger)
    proposal_id = plan.proposed_changes[0].id
    fake.proposed_changes[proposal_id] = fake.proposed_changes[proposal_id].model_copy(
        update={"review_status": ReviewStatus.APPROVED}
    )
    reused = submit_reconciled_document_proposal_plan(plan, submitted_at=NOW, ledger=ledger)

    assert created == "created"
    assert reused == "reused"
    assert fake.proposed_changes[proposal_id].review_status is ReviewStatus.APPROVED
    assert len(fake.provenance_activities) == 1


def test_replay_keeps_distinct_nested_entity_mention_evidence_reviewable() -> None:
    first = _plan(1, (_organization_change("org_" + "1" * 24, 0, "Anthropic", "company"),))
    second = _plan(
        2,
        (
            _organization_change(
                "org_" + "2" * 24, TEXT.rindex("Anthropic"), "Anthropic", "company"
            ),
        ),
    )
    fake = _Ledger()
    ledger = cast(DocumentProposalPublicationLedger, fake)
    before = build_reconciled_document_proposal_plan(
        build_document_entity_reconciliation_preview((first,), ledger), (first,), ledger
    )
    after = build_reconciled_document_proposal_plan(
        build_document_entity_reconciliation_preview((first, second), ledger),
        (first, second),
        ledger,
    )
    (old,), (new,) = before.proposed_changes, after.proposed_changes
    assert old.proposed_json["record"] == new.proposed_json["record"]
    assert old.proposed_json["evidence"] == new.proposed_json["evidence"]
    assert old.proposed_json["stable_label"] == new.proposed_json["stable_label"]
    assert (
        old.proposed_json["identity_reconciliation"] != new.proposed_json["identity_reconciliation"]
    )
    submit_reconciled_document_proposal_plan(before, submitted_at=NOW, ledger=ledger)
    submit_reconciled_document_proposal_plan(after, submitted_at=NOW, ledger=ledger)
    assert set(fake.proposed_changes) == {old.id, new.id}
    assert all(row.review_status is ReviewStatus.PENDING for row in fake.proposed_changes.values())
    assert set(fake.provenance_activities) == {
        before.provenance_activity_id,
        after.provenance_activity_id,
    }


def _organization_change(
    record_id: str,
    start: int,
    name: str,
    organization_type: str,
    *,
    reference_status: str = "unresolved",
    evidence_text: str = "Anthropic",
    source_text: str = TEXT,
    ordinal: int | None = None,
) -> PlannedProposedChange:
    record = Organization(
        id=record_id,
        name=name,
        organization_type=organization_type,
    ).model_dump(mode="json", exclude={"created_at", "updated_at"})
    return _change(
        ordinal if ordinal is not None else (1 if record_id.endswith("1" * 24) else 2),
        {
            "record_type": "Organization",
            "stable_label": record_id,
            "record": cast(JsonValue, record),
            "evidence": _evidence(start, evidence_text, source_text=source_text),
            "hybrid_lineage": {
                "mention_candidate_id": "mnc_" + record_id[-24:],
                "reference_decision_ids": (
                    [] if reference_status == "unresolved" else ["rfd_" + record_id[-24:]]
                ),
            },
        },
    )


def _actor_change(
    record_id: str,
    start: int,
    name: str,
    *,
    evidence_text: str = "Anthropic",
    source_text: str = TEXT,
    ordinal: int = 1,
    organization_ids: tuple[str, ...] = (),
) -> PlannedProposedChange:
    record = Actor(id=record_id, name=name, organization_ids=organization_ids).model_dump(
        mode="json", exclude={"created_at", "updated_at"}
    )
    return _change(
        ordinal,
        {
            "record_type": "Actor",
            "stable_label": record_id,
            "record": cast(JsonValue, record),
            "evidence": _evidence(start, evidence_text, source_text=source_text),
            "hybrid_lineage": {
                "mention_candidate_id": "mnc_" + record_id[-24:],
                "reference_decision_ids": [],
            },
        },
    )


def _event_change(organization_ids: tuple[str, ...]) -> PlannedProposedChange:
    event = Event(
        id="evt_" + "1" * 24,
        name="signed [agreement]",
        participant_organization_ids=organization_ids,
    ).model_dump(mode="json", exclude={"created_at", "updated_at"})
    return _change(
        1,
        {
            "record_type": "Event",
            "stable_label": "evt_" + "1" * 24,
            "record": cast(JsonValue, event),
            "evidence": _evidence(0, "Anthropic signed."),
            "hybrid_lineage": {"hp6_preview_id": "hsp_" + "1" * 24},
        },
    )


def _assertion_change(organization_id: str) -> PlannedProposedChange:
    assertion = ProposedAssertion(
        id="ast_" + "1" * 24,
        assertion_type=AssertionType.SOURCE_CLAIM,
        epistemic_scope=EpistemicScope.SOURCE_REPORT,
        subject_entity_id="evt_" + "1" * 24,
        relation_label="has_argument",
        object_entity_id=organization_id,
        source_authority=SourceAuthority.UNKNOWN,
        attribution_basis=AttributionBasis.REPORTED_BY_SOURCE,
        source_ids=("src_fixture",),
        evidence_target_ids=("etg_support",),
    ).model_dump(mode="json", exclude_none=True)
    return _change(
        1,
        {
            "record_type": "Assertion",
            "stable_label": "ast_" + "1" * 24,
            "record": cast(JsonValue, assertion),
            "evidence_links": [],
            "hybrid_lineage": {"hp6_preview_id": "hsp_" + "1" * 24},
        },
    )


def _change(ordinal: int, proposed_json: dict[str, JsonValue]) -> PlannedProposedChange:
    provenance_id = "prv_" + str(ordinal) * 24
    return PlannedProposedChange(
        id=_id("pcg", provenance_id, _canonical_json(proposed_json)),
        proposed_json=proposed_json,
        source_id="src_fixture",
        document_id="doc_fixture",
        provenance_activity_id=provenance_id,
    )


def _plan(ordinal: int, changes: tuple[PlannedProposedChange, ...]) -> HybridProposalPlan:
    proposed_ids = tuple(sorted(item.id for item in changes))
    source_grounded_event_id = "sge_" + str(ordinal) * 24
    decision = ProposalAdmissionDecision(
        id=_id(
            "pad",
            source_grounded_event_id,
            "proposed",
            *proposed_ids,
        ),
        source_grounded_event_id=source_grounded_event_id,
        proposed_change_ids=proposed_ids,
    )
    trace = build_extraction_stage_trace(
        trace_run_id=f"fixture:{ordinal}",
        ordinal=0,
        stage_id="hybrid_proposal_admission",
        stage_version="hybrid_proposed_change_v2",
        producer_id="test",
        source_segment_id=f"nod_{ordinal}",
        source_text_sha256=hashlib.sha256(TEXT.encode()).hexdigest(),
        configuration={},
        input_payload={},
        output_payload={},
        status=ExtractionStageStatus.COMPLETED,
    )
    return build_hybrid_proposal_plan_record(
        parent_preview_id="hsp_" + str(ordinal) * 24,
        parent_preview_sha256=str(ordinal) * 64,
        representation_id=REPRESENTATION_ID,
        paragraph_node_id=f"nod_{ordinal}",
        provenance_activity_id=changes[0].provenance_activity_id,
        decisions=(decision,),
        proposed_changes=tuple(sorted(changes, key=lambda item: item.id)),
        traces=(trace,),
    )


def _evidence(start: int, exact: str, *, source_text: str = TEXT) -> dict[str, JsonValue]:
    return {
        "selector_type": "pinned_text",
        "source_id": "src_fixture",
        "document_id": "doc_fixture",
        "exact_text": exact,
        "prefix_text": source_text[max(0, start - 8) : start],
        "suffix_text": source_text[start + len(exact) : start + len(exact) + 8],
        "location": {
            "representation_id": REPRESENTATION_ID,
            "text_view_id": "tvw_fixture",
            "start_char": start,
            "end_char": start + len(exact),
            "node_ids": ["nod_1" if start < 18 else "nod_2"],
        },
    }


def _bundle(text: str = TEXT) -> DocumentRepresentationBundle:
    digest = hashlib.sha256(text.encode()).hexdigest()
    view = TextView(
        id="tvw_fixture",
        representation_id=REPRESENTATION_ID,
        kind=TextViewKind.LOGICAL,
        content_digest=digest,
        text=text,
        normalization_policy="utf8_identity_v1",
    )
    root = DocumentNode(
        id="nod_root",
        representation_id=REPRESENTATION_ID,
        node_type="document",
        order_index=0,
        text_view_id=view.id,
        start_char=0,
        end_char=len(text),
    )
    first = DocumentNode(
        id="nod_1",
        representation_id=REPRESENTATION_ID,
        parent_node_id=root.id,
        node_type="paragraph",
        order_index=1,
        text_view_id=view.id,
        start_char=0,
        end_char=18,
    )
    second = DocumentNode(
        id="nod_2",
        representation_id=REPRESENTATION_ID,
        parent_node_id=root.id,
        node_type="paragraph",
        order_index=2,
        text_view_id=view.id,
        start_char=18,
        end_char=len(text),
    )
    quality = ParseQualityReport(
        id="pqr_fixture",
        representation_id=REPRESENTATION_ID,
        metric_values={},
        analyzability=RepresentationAnalyzability.ACCEPTABLE,
    )
    template = DocumentRepresentation(
        id=REPRESENTATION_ID,
        document_id="doc_fixture",
        parser_name="fixture",
        parser_version="1",
        parser_config_digest="a" * 64,
        processing_task_fingerprint_id="ptf_fixture",
        input_blob_digest=digest,
        canonical_output_digest="0" * 64,
        created_at=NOW,
    )
    representation = template.model_copy(
        update={
            "canonical_output_digest": canonical_representation_digest(
                template,
                text_views=(view,),
                nodes=(root, first, second),
                edges=(),
                source_regions=(),
                quality_report=quality,
            )
        }
    )
    return DocumentRepresentationBundle(
        representation=representation,
        text_views=(view,),
        nodes=(root, first, second),
        quality_report=quality,
    )


def _id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256("\x1f".join(parts).encode()).hexdigest()
    return f"{prefix}_{digest[:24]}"


def _canonical_json(value: JsonValue) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def test_document_canonical_read_does_not_recursively_dump_entire_aggregate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent = _plan(
        ordinal=1, changes=(_organization_change("org_" + "1" * 24, 0, "Anthropic", "company"),)
    )
    ledger = cast(HybridProposalLedger, _Ledger())
    preview = build_document_entity_reconciliation_preview((parent,), ledger)
    document_plan = build_reconciled_document_proposal_plan(preview, (parent,), ledger)
    preview_bytes = (
        json.dumps(
            preview.model_dump(mode="json"),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode()
    plan_bytes = (
        json.dumps(
            document_plan.model_dump(mode="json"),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode()

    def reject_recursive_dump(*args: object, **kwargs: object) -> None:
        raise AssertionError("recursive whole-document dump is not permitted")

    monkeypatch.setattr(DocumentEntityReconciliationPreview, "model_dump", reject_recursive_dump)
    monkeypatch.setattr(ReconciledDocumentProposalPlan, "model_dump", reject_recursive_dump)
    assert document_entity_reconciliation_preview_from_bytes(preview_bytes) == preview
    assert reconciled_document_proposal_plan_from_bytes(plan_bytes) == document_plan
    assert canonical_document_entity_reconciliation_preview_bytes(preview) == preview_bytes
    assert canonical_reconciled_document_proposal_plan_bytes(document_plan) == plan_bytes
