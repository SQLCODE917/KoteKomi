"""ProposedChange review use cases."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol, cast, runtime_checkable

from kotekomi_domain import (
    Actor,
    ArgumentEdge,
    Assertion,
    AssertionEvidenceLink,
    AssertionEvidenceRole,
    AssertionStatus,
    AssertionType,
    Document,
    Entity,
    Event,
    EventConstructionReview,
    EvidenceNecessity,
    EvidencePolarity,
    EvidenceTarget,
    Organization,
    Outcome,
    Place,
    ProposedAssertion,
    ProposedChange,
    ProvenanceActivity,
    Relationship,
    ReviewStatus,
    Source,
    SourceLineageRelation,
)
from kotekomi_domain.models import AssertionObjectParticipant, AssertionRelationSource, JsonValue
from pydantic import ConfigDict

from kotekomi_application.assertion_participants import require_qualified_event_attachment
from kotekomi_application.evidence_targets import (
    EvidenceTargetLedger,
    deterministic_assertion_evidence_link_id,
    verify_evidence_target,
)
from kotekomi_application.hybrid_event_semantics import source_grounded_event_record_id
from kotekomi_application.quoted_subject_review import load_reviewed_quotation
from kotekomi_application.review_queue_packet import (
    ReviewNextInput,
    ReviewPacket,
    ReviewPacketInput,
    ReviewQueueInput,
    ReviewQueueItem,
    ReviewQueuePacketLedger,
    get_review_next,
    get_review_packet,
    list_review_queue,
    review_packet_to_json,
)
from kotekomi_application.source_grounded_events import (
    load_event_mention_evidence,
    reviewed_event_subject_body,
    validate_source_grounded_event,
)

HASH_ID_LENGTH = 24
APPROVED_ACTIVITY_TYPE = "proposed_change_approved"
REJECTED_ACTIVITY_TYPE = "proposed_change_rejected"
EDITED_ACTIVITY_TYPE = "proposed_change_edited"
type AcceptedReviewRecord = (
    Actor
    | Organization
    | Event
    | EvidenceTarget
    | Assertion
    | Relationship
    | Outcome
    | ArgumentEdge
    | SourceLineageRelation
)


class ProposedChangeReviewLedger(EvidenceTargetLedger, Protocol):
    def get_proposed_change(self, record_id: str) -> ProposedChange | None: ...
    def save_proposed_change(self, record: ProposedChange) -> None: ...
    def get_provenance_activity(self, record_id: str) -> ProvenanceActivity | None: ...
    def save_provenance_activity(self, record: ProvenanceActivity) -> None: ...

    def get_entity(self, record_id: str) -> Entity | None: ...

    def get_actor(self, record_id: str) -> Actor | None: ...
    def save_actor(self, record: Actor) -> None: ...

    def get_organization(self, record_id: str) -> Organization | None: ...
    def save_organization(self, record: Organization) -> None: ...

    def get_event(self, record_id: str) -> Event | None: ...
    def save_event(self, record: Event) -> None: ...

    def get_place(self, record_id: str) -> Place | None: ...

    def get_source(self, record_id: str) -> Source | None: ...

    def get_document(self, record_id: str) -> Document | None: ...
    def save_source_lineage_relation(self, record: SourceLineageRelation) -> None: ...

    def get_evidence_target(self, record_id: str) -> EvidenceTarget | None: ...
    def save_evidence_target(self, record: EvidenceTarget) -> None: ...

    def get_assertion(self, record_id: str) -> Assertion | None: ...
    def list_assertions(self) -> tuple[Assertion, ...]: ...
    def save_assertion(self, record: Assertion) -> None: ...
    def commit_reviewed_assertion_acceptance(
        self,
        *,
        assertion: Assertion,
        evidence_links: tuple[AssertionEvidenceLink, ...],
        review_provenance: ProvenanceActivity,
        proposed_change_transition: ProposedChange,
        superseded_assertion: Assertion | None = None,
    ) -> None: ...

    def get_relationship(self, record_id: str) -> Relationship | None: ...
    def save_relationship(self, record: Relationship) -> None: ...

    def get_outcome(self, record_id: str) -> Outcome | None: ...
    def save_outcome(self, record: Outcome) -> None: ...

    def get_argument_edge(self, record_id: str) -> ArgumentEdge | None: ...
    def save_argument_edge(self, record: ArgumentEdge) -> None: ...


class ReviewNextDecision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"
    EDIT = "edit"


class ReviewDrainStoppedReason(StrEnum):
    QUEUE_EMPTY = "queue_empty"
    LIMIT_REACHED = "limit_reached"
    VALIDATION_FAILED = "validation_failed"
    DRY_RUN_COMPLETE = "dry_run_complete"


class ReviewNextDecisionLedger(ProposedChangeReviewLedger, ReviewQueuePacketLedger, Protocol):
    pass


type ProposalAcceptanceValidator = Callable[[ProposedChange], None]


@dataclass(frozen=True)
class QualifiedSourceConnection:
    """Exact selected graph proof, prepared only by the graph-patch owner."""

    relation: AssertionRelationSource | None
    subject_id: str | None
    event_id: str | None
    literal_object_source: AssertionRelationSource | None = None
    object_participants: tuple[AssertionObjectParticipant, ...] = ()
    subject_source: AssertionRelationSource | None = None

    def __post_init__(self) -> None:
        if self.relation is None and (
            (self.literal_object_source is None and self.subject_source is None)
            or self.event_id is not None
            or self.object_participants
        ):
            raise ValueError(
                "An implicit relation can carry only its exact source endpoint locators."
            )


@dataclass(frozen=True)
class ReviewProposedChangeInput:
    proposed_change_id: str
    reviewer: str
    reviewed_at: datetime
    reason: str | None = None
    canonical_predicate: str | None = None
    accepted_record_json: dict[str, JsonValue] | None = None
    validate_acceptance: ProposalAcceptanceValidator | None = None
    # Internal prepared graph proof, not a CLI edit field.
    qualified_connection: QualifiedSourceConnection | None = None


@dataclass(frozen=True)
class ReviewProposedChangeResult:
    proposed_change_id: str
    review_status: ReviewStatus
    provenance_activity_id: str
    accepted_record_id: str | None = None
    accepted_record_type: str | None = None
    assertion_evidence_link_ids: tuple[str, ...] = ()
    superseded_assertion_id: str | None = None


@dataclass(frozen=True)
class ReviewNextDecisionInput:
    decision: ReviewNextDecision
    reviewer: str
    reviewed_at: datetime
    record_type: str | None = None
    source_id: str | None = None
    document_id: str | None = None
    reason: str | None = None
    canonical_predicate: str | None = None
    accepted_record_json: dict[str, JsonValue] | None = None
    dry_run: bool = False
    validate_acceptance: ProposalAcceptanceValidator | None = None


@dataclass(frozen=True)
class ReviewNextDecisionResult:
    has_next: bool
    item: ReviewQueueItem | None
    packet: ReviewPacket | None
    decision: ReviewNextDecision
    executed: bool
    dry_run: bool
    review_result: ReviewProposedChangeResult | None = None


@dataclass(frozen=True)
class ReviewDrainInput:
    decision: ReviewNextDecision
    reviewer: str
    reviewed_at: datetime
    record_type: str | None = None
    source_id: str | None = None
    document_id: str | None = None
    reason: str | None = None
    canonical_predicate: str | None = None
    accepted_record_json: dict[str, JsonValue] | None = None
    limit: int | None = None
    dry_run: bool = False


@dataclass(frozen=True)
class ReviewDrainResult:
    decision: ReviewNextDecision
    attempted_count: int
    executed_count: int
    dry_run: bool
    stopped_reason: ReviewDrainStoppedReason
    item_results: tuple[ReviewNextDecisionResult, ...]
    error_message: str | None = None


def run_review_next_decision(
    review_input: ReviewNextDecisionInput,
    ledger_repository: ReviewNextDecisionLedger,
) -> ReviewNextDecisionResult:
    next_result = get_review_next(
        ReviewNextInput(
            record_type=review_input.record_type,
            source_id=review_input.source_id,
            document_id=review_input.document_id,
        ),
        ledger_repository,
    )
    if not next_result.has_next:
        return ReviewNextDecisionResult(
            has_next=False,
            item=None,
            packet=None,
            decision=review_input.decision,
            executed=False,
            dry_run=review_input.dry_run,
            review_result=None,
        )
    if next_result.item is None or next_result.packet is None:
        raise ValueError("ReviewNextResult has_next=true without item and packet.")
    _validate_review_next_decision_input(review_input)
    if review_input.dry_run:
        return ReviewNextDecisionResult(
            has_next=True,
            item=next_result.item,
            packet=next_result.packet,
            decision=review_input.decision,
            executed=False,
            dry_run=True,
            review_result=None,
        )
    _require_legacy_blind_reviewable(next_result.item.proposed_change_id, ledger_repository)
    result = _run_review_decision(
        review_input=review_input,
        proposed_change_id=next_result.item.proposed_change_id,
        ledger_repository=ledger_repository,
    )
    return ReviewNextDecisionResult(
        has_next=True,
        item=next_result.item,
        packet=next_result.packet,
        decision=review_input.decision,
        executed=True,
        dry_run=False,
        review_result=result,
    )


def review_next_decision_result_to_json(
    result: ReviewNextDecisionResult,
) -> dict[str, JsonValue]:
    return {
        "has_next": result.has_next,
        "item": _review_queue_item_to_json(result.item),
        "packet": review_packet_to_json(result.packet) if result.packet is not None else None,
        "decision": result.decision.value,
        "executed": result.executed,
        "dry_run": result.dry_run,
        "review_result": _review_proposed_change_result_to_json(result.review_result),
    }


def run_review_drain(
    review_input: ReviewDrainInput,
    ledger_repository: ReviewNextDecisionLedger,
) -> ReviewDrainResult:
    _validate_review_drain_input(review_input)
    try:
        validate_review_drain_selection(review_input, ledger_repository)
    except ValueError as error:
        return ReviewDrainResult(
            decision=review_input.decision,
            attempted_count=0,
            executed_count=0,
            dry_run=review_input.dry_run,
            stopped_reason=ReviewDrainStoppedReason.VALIDATION_FAILED,
            item_results=(),
            error_message=str(error),
        )
    if review_input.dry_run:
        return _run_review_drain_dry_run(review_input, ledger_repository)

    item_results: list[ReviewNextDecisionResult] = []
    while _can_continue_drain(review_input, item_results):
        try:
            item_result = run_review_next_decision(
                _drain_item_input(review_input, dry_run=False),
                ledger_repository,
            )
        except ValueError as error:
            return ReviewDrainResult(
                decision=review_input.decision,
                attempted_count=len(item_results) + 1,
                executed_count=_executed_count(item_results),
                dry_run=False,
                stopped_reason=ReviewDrainStoppedReason.VALIDATION_FAILED,
                item_results=tuple(item_results),
                error_message=str(error),
            )
        if not item_result.has_next:
            return ReviewDrainResult(
                decision=review_input.decision,
                attempted_count=len(item_results),
                executed_count=_executed_count(item_results),
                dry_run=False,
                stopped_reason=ReviewDrainStoppedReason.QUEUE_EMPTY,
                item_results=tuple(item_results),
            )
        item_results.append(item_result)

    return ReviewDrainResult(
        decision=review_input.decision,
        attempted_count=len(item_results),
        executed_count=_executed_count(item_results),
        dry_run=False,
        stopped_reason=ReviewDrainStoppedReason.LIMIT_REACHED,
        item_results=tuple(item_results),
    )


def review_drain_result_to_json(result: ReviewDrainResult) -> dict[str, JsonValue]:
    return {
        "decision": result.decision.value,
        "attempted_count": result.attempted_count,
        "executed_count": result.executed_count,
        "dry_run": result.dry_run,
        "stopped_reason": result.stopped_reason.value,
        "item_results": [
            review_next_decision_result_to_json(item_result) for item_result in result.item_results
        ],
        "error_message": result.error_message,
    }


def _run_review_drain_dry_run(
    review_input: ReviewDrainInput,
    ledger_repository: ReviewNextDecisionLedger,
) -> ReviewDrainResult:
    queue = list_review_queue(
        ReviewQueueInput(
            record_type=review_input.record_type,
            source_id=review_input.source_id,
            document_id=review_input.document_id,
        ),
        ledger_repository,
    )
    selected_items = queue.items
    if review_input.limit is not None:
        selected_items = selected_items[: review_input.limit]
    item_results = tuple(
        ReviewNextDecisionResult(
            has_next=True,
            item=item,
            packet=get_review_packet(
                ReviewPacketInput(proposed_change_id=item.proposed_change_id),
                ledger_repository,
            ),
            decision=review_input.decision,
            executed=False,
            dry_run=True,
            review_result=None,
        )
        for item in selected_items
    )
    if not item_results and review_input.limit == 0 and queue.items:
        stopped_reason = ReviewDrainStoppedReason.LIMIT_REACHED
    elif not item_results:
        stopped_reason = ReviewDrainStoppedReason.QUEUE_EMPTY
    elif review_input.limit is not None and len(queue.items) > review_input.limit:
        stopped_reason = ReviewDrainStoppedReason.LIMIT_REACHED
    else:
        stopped_reason = ReviewDrainStoppedReason.DRY_RUN_COMPLETE
    return ReviewDrainResult(
        decision=review_input.decision,
        attempted_count=len(item_results),
        executed_count=0,
        dry_run=True,
        stopped_reason=stopped_reason,
        item_results=item_results,
    )


def _validate_review_next_decision_input(review_input: ReviewNextDecisionInput) -> None:
    if not review_input.reviewer.strip():
        raise ValueError("Review-Next decision requires reviewer.")
    if review_input.decision is ReviewNextDecision.REJECT and not (
        review_input.reason and review_input.reason.strip()
    ):
        raise ValueError("Review-Next reject decision requires reason.")
    if (
        review_input.decision is ReviewNextDecision.EDIT
        and review_input.accepted_record_json is None
    ):
        raise ValueError("Review-Next edit decision requires accepted_record_json.")


def _validate_review_drain_input(review_input: ReviewDrainInput) -> None:
    _validate_review_next_decision_input(_drain_item_input(review_input, dry_run=False))
    if review_input.limit is not None and review_input.limit < 0:
        raise ValueError("Review Drain limit must be zero or greater.")


def _require_legacy_blind_reviewable(
    proposal_id: str, ledger_repository: ReviewNextDecisionLedger
) -> None:
    # Import the existing HP9 publication owner lazily: that module already
    # uses review acceptance provenance. No second membership or source graph.
    from kotekomi_application.document_entity_reconciliation import DOCUMENT_PROPOSAL_ACTIVITY_TYPE

    change = ledger_repository.get_proposed_change(proposal_id)
    if change is None:
        raise ValueError("Selected legacy proposal is no longer available.")
    activity = (
        ledger_repository.get_provenance_activity(change.provenance_activity_id)
        if change.provenance_activity_id
        else None
    )
    lineage = change.proposed_json.get("identity_reconciliation")
    if (activity is not None and activity.activity_type == DOCUMENT_PROPOSAL_ACTIVITY_TYPE) or (
        isinstance(lineage, dict) and isinstance(lineage.get("preview_id"), str)
    ):
        raise ValueError(
            "An exact displayed graph patch is required; use review board, plan and commit. "
            "Legacy manual held review requires an explicit proposal ID."
        )


def validate_review_drain_selection(
    review_input: ReviewDrainInput,
    ledger_repository: ReviewNextDecisionLedger,
) -> None:
    """Reject blind graph mutations before any selected row can be changed."""

    if review_input.dry_run and review_input.decision is not ReviewNextDecision.APPROVE:
        return
    queue = list_review_queue(
        ReviewQueueInput(
            record_type=review_input.record_type,
            source_id=review_input.source_id,
            document_id=review_input.document_id,
        ),
        ledger_repository,
    )
    selected = queue.items if review_input.limit is None else queue.items[: review_input.limit]
    if not review_input.dry_run:
        for item in selected:
            _require_legacy_blind_reviewable(item.proposed_change_id, ledger_repository)
    if review_input.decision is ReviewNextDecision.APPROVE and any(
        item.record_type == "Assertion" for item in selected
    ):
        raise ValueError(
            "Review Drain approval requires individual canonical predicate decisions for Assertion."
        )


def _drain_item_input(
    review_input: ReviewDrainInput,
    *,
    dry_run: bool,
) -> ReviewNextDecisionInput:
    return ReviewNextDecisionInput(
        decision=review_input.decision,
        reviewer=review_input.reviewer,
        reviewed_at=review_input.reviewed_at,
        record_type=review_input.record_type,
        source_id=review_input.source_id,
        document_id=review_input.document_id,
        reason=review_input.reason,
        canonical_predicate=review_input.canonical_predicate,
        accepted_record_json=review_input.accepted_record_json,
        dry_run=dry_run,
    )


def _can_continue_drain(
    review_input: ReviewDrainInput,
    item_results: list[ReviewNextDecisionResult],
) -> bool:
    return review_input.limit is None or len(item_results) < review_input.limit


def _executed_count(item_results: list[ReviewNextDecisionResult]) -> int:
    return sum(1 for item_result in item_results if item_result.executed)


def _run_review_decision(
    *,
    review_input: ReviewNextDecisionInput,
    proposed_change_id: str,
    ledger_repository: ReviewNextDecisionLedger,
) -> ReviewProposedChangeResult:
    proposed_review_input = ReviewProposedChangeInput(
        proposed_change_id=proposed_change_id,
        reviewer=review_input.reviewer,
        reviewed_at=review_input.reviewed_at,
        reason=review_input.reason,
        canonical_predicate=review_input.canonical_predicate,
        accepted_record_json=review_input.accepted_record_json,
        validate_acceptance=review_input.validate_acceptance,
    )
    if review_input.decision is ReviewNextDecision.APPROVE:
        return approve_proposed_change(proposed_review_input, ledger_repository)
    if review_input.decision is ReviewNextDecision.REJECT:
        return reject_proposed_change(proposed_review_input, ledger_repository)
    if review_input.decision is ReviewNextDecision.EDIT:
        return edit_proposed_change(proposed_review_input, ledger_repository)
    raise ValueError(f"Unsupported Review-Next decision: {review_input.decision}")


def _review_queue_item_to_json(item: ReviewQueueItem | None) -> dict[str, JsonValue] | None:
    if item is None:
        return None
    return {
        "proposed_change_id": item.proposed_change_id,
        "review_status": item.review_status.value,
        "record_type": item.record_type,
        "stable_label": item.stable_label,
        "source_id": item.source_id,
        "document_id": item.document_id,
        "model_name": item.model_name,
        "prompt_id": item.prompt_id,
        "created_at": item.created_at.isoformat(),
    }


def _review_proposed_change_result_to_json(
    result: ReviewProposedChangeResult | None,
) -> dict[str, JsonValue] | None:
    if result is None:
        return None
    return {
        "proposed_change_id": result.proposed_change_id,
        "review_status": result.review_status.value,
        "provenance_activity_id": result.provenance_activity_id,
        "accepted_record_id": result.accepted_record_id,
        "accepted_record_type": result.accepted_record_type,
        "superseded_assertion_id": result.superseded_assertion_id,
    }


@dataclass(frozen=True)
class PreparedProposedChangeAcceptance:
    __pydantic_config__ = ConfigDict(extra="forbid", strict=True)

    accepted_record: AcceptedReviewRecord
    evidence_links: tuple[AssertionEvidenceLink, ...]
    provenance_activity: ProvenanceActivity
    reviewed_change: ProposedChange
    superseded_assertion: Assertion | None


def require_pending_record_absence(before: object) -> None:
    """A pending patch cannot overwrite a separately accepted record."""
    if before is not None:
        raise ValueError("Pending member already has an accepted record; reconciliation required.")


def require_prepared_effect_absence(
    prepared: PreparedProposedChangeAcceptance,
    get_provenance: Callable[[str], object],
    get_evidence_link: Callable[[str], object],
) -> None:
    """A new approval must not overwrite existing provenance or evidence links."""
    if get_provenance(prepared.provenance_activity.id) is not None:
        raise ValueError("Prepared approval provenance already exists.")
    for link in prepared.evidence_links:
        if get_evidence_link(link.id) is not None:
            raise ValueError("Prepared assertion evidence link already exists.")


def prepare_proposed_change_approval(
    review_input: ReviewProposedChangeInput,
    ledger_repository: ProposedChangeReviewLedger,
) -> PreparedProposedChangeAcceptance:
    """Validate and build the exact existing approval without writing."""
    proposed_change = _get_pending_proposed_change(review_input, ledger_repository)
    if review_input.validate_acceptance is not None:
        review_input.validate_acceptance(proposed_change)
    provenance_activity_id = deterministic_review_provenance_activity_id(
        proposed_change_id=proposed_change.id,
        activity_type=APPROVED_ACTIVITY_TYPE,
        reviewer=review_input.reviewer,
    )
    accepted_record = _accepted_record_from_proposed_change(
        proposed_change=proposed_change,
        provenance_activity_id=provenance_activity_id,
        reviewed_at=review_input.reviewed_at,
        canonical_predicate=review_input.canonical_predicate,
    )
    accepted_record = _carry_qualified_source_connection(accepted_record, review_input)
    accepted_record_id = _record_id(accepted_record)
    evidence_links = _prepared_assertion_evidence_links(
        proposed_change,
        accepted_record,
        provenance_activity_id,
        review_input.reviewed_at,
        ledger_repository,
    )
    provenance_activity = ProvenanceActivity(
        id=provenance_activity_id,
        activity_type=APPROVED_ACTIVITY_TYPE,
        agent=review_input.reviewer,
        input_ids=(proposed_change.id,),
        output_ids=(accepted_record_id, *(link.id for link in evidence_links)),
        occurred_at=review_input.reviewed_at,
    )
    reviewed_change = _reviewed_proposed_change(
        proposed_change=proposed_change,
        review_status=ReviewStatus.APPROVED,
        reviewed_at=review_input.reviewed_at,
        accepted_record=accepted_record,
    )
    _validate_accepted_record_references(
        accepted_record=accepted_record,
        pending_provenance_activity=provenance_activity,
        ledger_repository=ledger_repository,
    )
    superseded_assertion = _superseded_assertion(
        accepted_record=accepted_record,
        provenance_activity_id=provenance_activity.id,
        reviewed_at=review_input.reviewed_at,
        ledger_repository=ledger_repository,
    )
    if superseded_assertion is not None:
        provenance_activity = provenance_activity.model_copy(
            update={"output_ids": (*provenance_activity.output_ids, superseded_assertion.id)}
        )

    return PreparedProposedChangeAcceptance(
        accepted_record, evidence_links, provenance_activity, reviewed_change, superseded_assertion
    )


def approve_proposed_change(
    review_input: ReviewProposedChangeInput,
    ledger_repository: ProposedChangeReviewLedger,
) -> ReviewProposedChangeResult:
    prepared = prepare_proposed_change_approval(review_input, ledger_repository)
    return apply_prepared_proposed_change_acceptance(prepared, ledger_repository)


def apply_prepared_proposed_change_acceptance(
    prepared: PreparedProposedChangeAcceptance,
    ledger_repository: ProposedChangeReviewLedger,
) -> ReviewProposedChangeResult:
    """Apply once in the owning transaction after exact approval/edit preparation."""
    if prepared.reviewed_change.review_status not in {ReviewStatus.APPROVED, ReviewStatus.EDITED}:
        raise ValueError("Prepared acceptance has no approved or edited transition.")
    accepted_record = prepared.accepted_record
    evidence_links = prepared.evidence_links
    provenance_activity = prepared.provenance_activity
    reviewed_change = prepared.reviewed_change
    superseded_assertion = prepared.superseded_assertion
    if isinstance(accepted_record, Assertion):
        ledger_repository.commit_reviewed_assertion_acceptance(
            assertion=accepted_record,
            evidence_links=evidence_links,
            review_provenance=provenance_activity,
            proposed_change_transition=reviewed_change,
            superseded_assertion=superseded_assertion,
        )
    else:
        ledger_repository.save_provenance_activity(provenance_activity)
        _save_accepted_record(accepted_record, ledger_repository)
        ledger_repository.save_proposed_change(reviewed_change)

    return prepared_proposed_change_result(prepared)


def prepared_proposed_change_result(
    prepared: PreparedProposedChangeAcceptance,
) -> ReviewProposedChangeResult:
    """The exact result fields of an existing prepared acceptance, without a second write."""
    accepted_record = prepared.accepted_record
    reviewed_change = prepared.reviewed_change
    superseded_assertion = prepared.superseded_assertion
    return ReviewProposedChangeResult(
        proposed_change_id=reviewed_change.id,
        review_status=reviewed_change.review_status,
        provenance_activity_id=prepared.provenance_activity.id,
        accepted_record_id=accepted_record.id,
        accepted_record_type=_proposal_record_type(reviewed_change),
        assertion_evidence_link_ids=tuple(link.id for link in prepared.evidence_links),
        superseded_assertion_id=(
            superseded_assertion.id if superseded_assertion is not None else None
        ),
    )


def reject_proposed_change(
    review_input: ReviewProposedChangeInput,
    ledger_repository: ProposedChangeReviewLedger,
) -> ReviewProposedChangeResult:
    proposed_change = _get_pending_proposed_change(review_input, ledger_repository)
    provenance_activity_id = deterministic_review_provenance_activity_id(
        proposed_change_id=proposed_change.id,
        activity_type=REJECTED_ACTIVITY_TYPE,
        reviewer=review_input.reviewer,
    )
    provenance_activity = ProvenanceActivity(
        id=provenance_activity_id,
        activity_type=REJECTED_ACTIVITY_TYPE,
        agent=review_input.reviewer,
        input_ids=(proposed_change.id,),
        output_ids=(proposed_change.id,),
        occurred_at=review_input.reviewed_at,
    )
    reviewed_change = _reviewed_proposed_change(
        proposed_change=proposed_change,
        review_status=ReviewStatus.REJECTED,
        reviewed_at=review_input.reviewed_at,
        accepted_record=None,
    )

    ledger_repository.save_provenance_activity(provenance_activity)
    ledger_repository.save_proposed_change(reviewed_change)

    return ReviewProposedChangeResult(
        proposed_change_id=proposed_change.id,
        review_status=ReviewStatus.REJECTED,
        provenance_activity_id=provenance_activity.id,
    )


class ProposalSupersessionAuthority(StrEnum):
    EVENT_REVIEW_RECOMPOSITION = "event_review_recomposition"
    DOCUMENT_PROPOSAL_REPLAY = "document_proposal_replay"


@dataclass(frozen=True)
class PendingProposalSupersession:
    """An exact pending-to-superseded transition with its authoritative replacement."""

    pending: ProposedChange
    replacement: ProposedChange
    transition: ProposedChange
    provenance: ProvenanceActivity


def plan_pending_proposal_supersession(
    pending: ProposedChange,
    replacement: ProposedChange,
    *,
    now: datetime,
    authority: ProposalSupersessionAuthority,
) -> PendingProposalSupersession:
    """Prepare a transition after the owning caller verifies equivalent replacement."""
    if pending.review_status is not ReviewStatus.PENDING or pending.id == replacement.id:
        raise ValueError("Supersession requires a pending proposal and a distinct replacement.")
    activity_type = "proposed_change_superseded"
    return PendingProposalSupersession(
        pending=pending,
        replacement=replacement,
        transition=pending.model_copy(
            update={"review_status": ReviewStatus.SUPERSEDED, "updated_at": now}
        ),
        provenance=ProvenanceActivity(
            id=deterministic_review_provenance_activity_id(
                proposed_change_id=pending.id, activity_type=activity_type, reviewer=authority.value
            ),
            activity_type=activity_type,
            agent=authority.value,
            input_ids=(pending.id, replacement.id),
            output_ids=(pending.id,),
            occurred_at=now,
        ),
    )


def supersede_pending_proposed_change(
    pending: ProposedChange,
    replacement: ProposedChange,
    *,
    now: datetime,
    ledger_repository: ProposedChangeReviewLedger,
) -> None:
    """Retire a pending proposal after its caller verifies an equivalent replacement."""
    transition = plan_pending_proposal_supersession(
        pending,
        replacement,
        now=now,
        authority=ProposalSupersessionAuthority.EVENT_REVIEW_RECOMPOSITION,
    )
    ledger_repository.save_provenance_activity(transition.provenance)
    ledger_repository.save_proposed_change(transition.transition)


def edit_proposed_change(
    review_input: ReviewProposedChangeInput,
    ledger_repository: ProposedChangeReviewLedger,
) -> ReviewProposedChangeResult:
    prepared = prepare_proposed_change_edit(review_input, ledger_repository)
    return apply_prepared_proposed_change_acceptance(prepared, ledger_repository)


def prepare_proposed_change_edit(
    review_input: ReviewProposedChangeInput,
    ledger_repository: ProposedChangeReviewLedger,
) -> PreparedProposedChangeAcceptance:
    """Build and validate the existing typed edit without changing the Ledger."""
    proposed_change = _get_pending_proposed_change(review_input, ledger_repository)
    if review_input.validate_acceptance is not None:
        review_input.validate_acceptance(proposed_change)
    record_type = _proposal_record_type(proposed_change)
    if review_input.accepted_record_json is None:
        raise ValueError("Edited ProposedChange requires accepted_record_json.")
    provenance_activity_id = deterministic_review_provenance_activity_id(
        proposed_change_id=proposed_change.id,
        activity_type=EDITED_ACTIVITY_TYPE,
        reviewer=review_input.reviewer,
    )
    record_json = dict(review_input.accepted_record_json)
    if record_type == "Assertion":
        source_relation = ProposedAssertion.model_validate_json(
            json.dumps(_proposal_record_json(proposed_change))
        ).relation_label
        if record_json.get("relation_label", source_relation) != source_relation:
            raise ValueError("Assertion edit cannot replace its original source relation label.")
        record_json["relation_label"] = source_relation
        given_relation = record_json.pop("source_relation", None)
        connection = review_input.qualified_connection
        if given_relation is not None and (
            connection is None
            or connection.relation is None
            or given_relation != connection.relation.model_dump(mode="json")
        ):
            raise ValueError("Source relation requires its exact qualified review proof.")
        given_subject = record_json.pop("subject_source", None)
        if given_subject is not None and (
            connection is None
            or connection.subject_source is None
            or given_subject != connection.subject_source.model_dump(mode="json")
        ):
            raise ValueError("Source subject requires its exact qualified review proof.")
        for field in ("literal_object_source", "object_participants"):
            given = record_json.pop(field, None)
            if given is not None:
                expected = (
                    connection.literal_object_source.model_dump(mode="json")
                    if connection
                    and connection.literal_object_source
                    and field == "literal_object_source"
                    else [p.model_dump(mode="json") for p in connection.object_participants]
                    if connection and field == "object_participants"
                    else None
                )
                if given != expected:
                    raise ValueError(
                        "Source object participants require their exact qualified review proof."
                    )
    accepted_record = _accepted_record_from_json(
        record_type=record_type,
        record_json=record_json,
        provenance_activity_id=provenance_activity_id,
        reviewed_at=review_input.reviewed_at,
        canonical_predicate=review_input.canonical_predicate,
    )
    # Preserve existing manual role review invariants before checking the
    # separate proof required for a newly qualified Event attachment.
    if isinstance(accepted_record, Assertion):
        _validate_reviewed_roles_on_edit(proposed_change, accepted_record)
        proposed_qualifiers = _proposal_record_json(proposed_change).get("qualifiers")
        original_event_id = (
            proposed_qualifiers.get("event_id") if isinstance(proposed_qualifiers, dict) else None
        )
        edited_event_id = accepted_record.qualifiers.get("event_id")
        if edited_event_id != original_event_id:
            connection = review_input.qualified_connection
            if (
                connection is None
                or connection.event_id is None
                or edited_event_id != connection.event_id
            ):
                raise ValueError("Event attachment requires its exact qualified review proof.")
    accepted_record = _carry_qualified_source_connection(accepted_record, review_input)
    if isinstance(accepted_record, Event):
        _validate_reviewed_roles_on_edit(proposed_change, accepted_record)
    accepted_record_id = _record_id(accepted_record)
    evidence_links = _prepared_assertion_evidence_links(
        proposed_change,
        accepted_record,
        provenance_activity_id,
        review_input.reviewed_at,
        ledger_repository,
    )
    provenance_activity = ProvenanceActivity(
        id=provenance_activity_id,
        activity_type=EDITED_ACTIVITY_TYPE,
        agent=review_input.reviewer,
        input_ids=(proposed_change.id,),
        output_ids=(accepted_record_id, *(link.id for link in evidence_links)),
        occurred_at=review_input.reviewed_at,
    )
    reviewed_change = _reviewed_proposed_change(
        proposed_change=proposed_change,
        review_status=ReviewStatus.EDITED,
        reviewed_at=review_input.reviewed_at,
        accepted_record=accepted_record,
        original_proposed_json=(
            proposed_change.original_proposed_json or proposed_change.proposed_json
        ),
    )
    _validate_accepted_record_references(
        accepted_record=accepted_record,
        pending_provenance_activity=provenance_activity,
        ledger_repository=ledger_repository,
    )
    superseded_assertion = _superseded_assertion(
        accepted_record=accepted_record,
        provenance_activity_id=provenance_activity.id,
        reviewed_at=review_input.reviewed_at,
        ledger_repository=ledger_repository,
    )
    if superseded_assertion is not None:
        provenance_activity = provenance_activity.model_copy(
            update={"output_ids": (*provenance_activity.output_ids, superseded_assertion.id)}
        )

    return PreparedProposedChangeAcceptance(
        accepted_record, evidence_links, provenance_activity, reviewed_change, superseded_assertion
    )


def _validate_reviewed_roles_on_edit(
    proposed_change: ProposedChange,
    accepted_record: AcceptedReviewRecord,
) -> None:
    if isinstance(accepted_record, Assertion):
        original = _proposal_record_json(proposed_change).get("qualifiers")
        if isinstance(original, dict):
            for key, label in (
                ("recipient_review_id", "recipient"),
                ("quoted_value_review_id", "quoted value"),
            ):
                if original.get(key) != accepted_record.qualifiers.get(key):
                    raise ValueError(f"An edit cannot replace or remove the {label} review.")
        return
    if not isinstance(accepted_record, Event):
        return
    proposed_event = Event.model_validate_json(json.dumps(_proposal_record_json(proposed_change)))
    if not proposed_event.mentions:
        return
    if proposed_change.original_proposed_json is not None and (
        proposed_event.participant_actor_ids != accepted_record.participant_actor_ids
        or proposed_event.participant_organization_ids
        != accepted_record.participant_organization_ids
    ):
        raise ValueError("An edited Event must preserve its reviewed participants.")
    if accepted_record.mentions != proposed_event.mentions:
        raise ValueError("An edited source-grounded Event must preserve its EventMention evidence.")


def deterministic_review_provenance_activity_id(
    *,
    proposed_change_id: str,
    activity_type: str,
    reviewer: str,
) -> str:
    digest = hashlib.sha256(f"{proposed_change_id}:{activity_type}:{reviewer}".encode()).hexdigest()
    return f"prv_{digest[:HASH_ID_LENGTH]}"


def _get_pending_proposed_change(
    review_input: ReviewProposedChangeInput,
    ledger_repository: ProposedChangeReviewLedger,
) -> ProposedChange:
    proposed_change = ledger_repository.get_proposed_change(review_input.proposed_change_id)
    if proposed_change is None:
        raise ValueError(f"ProposedChange not found: {review_input.proposed_change_id}")
    if proposed_change.review_status is not ReviewStatus.PENDING:
        raise ValueError(f"ProposedChange is not pending: {review_input.proposed_change_id}")
    return proposed_change


def _proposal_record_type(proposed_change: ProposedChange) -> str:
    record_type = proposed_change.proposed_json.get("record_type")
    if not isinstance(record_type, str) or not record_type.strip():
        raise ValueError(f"ProposedChange missing record_type: {proposed_change.id}")
    return record_type


def _proposal_record_json(proposed_change: ProposedChange) -> dict[str, JsonValue]:
    record = proposed_change.proposed_json.get("record")
    if not isinstance(record, dict):
        raise ValueError(f"ProposedChange missing record object: {proposed_change.id}")
    return cast(dict[str, JsonValue], record)


def _carry_qualified_source_connection(
    record: AcceptedReviewRecord, input: ReviewProposedChangeInput
) -> AcceptedReviewRecord:
    connection = input.qualified_connection
    if connection is None:
        return record
    relation = connection.relation
    subject = connection.subject_id
    event_id = connection.event_id
    if isinstance(record, Assertion):
        if subject != record.subject_entity_id:
            raise ValueError("Qualified relation differs from its retained subject.")
        body = record.model_dump(mode="json")
        if relation is not None:
            body["source_relation"] = relation.model_dump(mode="json")
        if connection.subject_source is not None:
            body["subject_source"] = connection.subject_source.model_dump(mode="json")
        if connection.literal_object_source is not None:
            body["literal_object_source"] = connection.literal_object_source.model_dump(mode="json")
            body["object_participants"] = [
                p.model_dump(mode="json") for p in connection.object_participants
            ]
        if event_id is not None:
            existing = record.qualifiers.get("event_id")
            if existing is not None and existing != event_id:
                raise ValueError("Qualified relation differs from its retained Event.")
            body["qualifiers"] = {**record.qualifiers, "event_id": event_id}
        return Assertion.model_validate_json(json.dumps(body))
    if isinstance(record, Event) and record.id == event_id and subject is not None:
        return Event.model_validate_json(
            json.dumps(
                reviewed_event_subject_body(
                    record.model_dump(mode="json"),
                    "Actor" if subject.startswith("act_") else "Organization",
                    subject,
                    present=True,
                )
            )
        )
    raise ValueError("Qualified source connection has a mismatched record.")


def _accepted_record_from_proposed_change(
    *,
    proposed_change: ProposedChange,
    provenance_activity_id: str,
    reviewed_at: datetime,
    canonical_predicate: str | None,
) -> AcceptedReviewRecord:
    record_type = _proposal_record_type(proposed_change)
    record_json = _proposal_record_json(proposed_change)
    if record_type == "Assertion":
        proposed_assertion = ProposedAssertion.model_validate_json(json.dumps(record_json))
        return _accepted_assertion_from_proposal(
            proposed_assertion,
            canonical_predicate=canonical_predicate,
            provenance_activity_id=provenance_activity_id,
            reviewed_at=reviewed_at,
        )
    return _accepted_record_from_json(
        record_type=record_type,
        record_json=record_json,
        provenance_activity_id=provenance_activity_id,
        reviewed_at=reviewed_at,
        canonical_predicate=canonical_predicate,
    )


def _accepted_record_from_json(
    *,
    record_type: str,
    record_json: dict[str, JsonValue],
    provenance_activity_id: str,
    reviewed_at: datetime,
    canonical_predicate: str | None,
) -> AcceptedReviewRecord:
    # Source-bound proposals often omit bookkeeping timestamps. The human
    # decision time owns them, not an incidental wall-clock parse during replay.
    if record_type in {"Actor", "Organization", "Event", "Relationship", "Outcome", "ArgumentEdge"}:
        record_json = dict(record_json)
        record_json.setdefault("created_at", reviewed_at.isoformat())
        if record_type != "ArgumentEdge":
            record_json.setdefault("updated_at", reviewed_at.isoformat())
    if record_type == "Actor":
        return Actor.model_validate_json(json.dumps(record_json))
    if record_type == "Organization":
        return Organization.model_validate_json(json.dumps(record_json))
    if record_type == "Event":
        return Event.model_validate_json(json.dumps(record_json))
    if record_type == "EvidenceTarget":
        return EvidenceTarget.model_validate_json(json.dumps(record_json))
    if record_type == "Assertion":
        record_predicate = record_json.get("predicate")
        if record_predicate != canonical_predicate:
            raise ValueError(
                "Assertion edit canonical_predicate must match accepted record predicate."
            )
        return _accepted_assertion(record_json, provenance_activity_id)
    if record_type == "Relationship":
        return Relationship.model_validate_json(json.dumps(record_json))
    if record_type == "Outcome":
        return Outcome.model_validate_json(json.dumps(record_json))
    if record_type == "ArgumentEdge":
        return ArgumentEdge.model_validate_json(json.dumps(record_json))
    if record_type == "SourceLineageRelation":
        return _accepted_source_lineage_relation(record_json, provenance_activity_id, reviewed_at)
    raise ValueError(f"Unsupported ProposedChange record_type: {record_type}")


def _accepted_assertion_from_proposal(
    proposed_assertion: ProposedAssertion,
    *,
    canonical_predicate: str | None,
    provenance_activity_id: str,
    reviewed_at: datetime,
) -> Assertion:
    assertion_json = proposed_assertion.model_dump(mode="json")
    assertion_json["predicate"] = canonical_predicate
    assertion_json["status"] = (
        AssertionStatus.CORROBORATED.value
        if proposed_assertion.assertion_type is AssertionType.ANALYTIC_INFERENCE
        else AssertionStatus.REPORTED.value
    )
    assertion_json["provenance_activity_ids"] = [provenance_activity_id]
    assertion_json["created_at"] = reviewed_at.isoformat()
    assertion_json["updated_at"] = reviewed_at.isoformat()
    return Assertion.model_validate_json(json.dumps(assertion_json))


def _accepted_assertion(
    record_json: dict[str, JsonValue],
    provenance_activity_id: str,
) -> Assertion:
    assertion_json = dict(record_json)
    if assertion_json.get("status") == AssertionStatus.PROPOSED.value:
        if assertion_json.get("assertion_type") == AssertionType.ANALYTIC_INFERENCE.value:
            assertion_json["status"] = AssertionStatus.CORROBORATED.value
        else:
            assertion_json["status"] = AssertionStatus.REPORTED.value
    existing_provenance_ids = assertion_json.get("provenance_activity_ids")
    if existing_provenance_ids is None:
        provenance_ids: list[JsonValue] = []
    elif isinstance(existing_provenance_ids, list):
        provenance_ids = list(existing_provenance_ids)
    else:
        raise ValueError("Assertion proposal provenance_activity_ids must be an array.")
    if provenance_activity_id not in provenance_ids:
        provenance_ids.append(provenance_activity_id)
    assertion_json["provenance_activity_ids"] = provenance_ids
    return Assertion.model_validate_json(json.dumps(assertion_json))


def _accepted_source_lineage_relation(
    record_json: dict[str, JsonValue],
    provenance_activity_id: str,
    reviewed_at: datetime,
) -> SourceLineageRelation:
    relation_json = dict(record_json)
    relation_json["review_provenance_activity_id"] = provenance_activity_id
    relation_json["reviewed_at"] = reviewed_at.isoformat()
    return SourceLineageRelation.model_validate_json(json.dumps(relation_json))


def require_assertion_evidence_target(assertion: Assertion, target: EvidenceTarget) -> None:
    """One source/evidence membership rule for reviewing and preserving accepted links."""
    if (
        target.source_id not in assertion.source_ids
        or target.id not in assertion.evidence_target_ids
    ):
        raise ValueError("Assertion evidence link must belong to the accepted Assertion.")
    for role, span in assertion.source_locator_items:
        if span.evidence_target_id == target.id and not span.matches(target):
            raise ValueError(f"Assertion source {role} differs from its exact EvidenceTarget.")


class AssertionSourceEvidenceMissing(ValueError):
    """The exact EvidenceTarget for a qualified locator is unavailable."""


def require_assertion_source_locators(
    assertion: Assertion, get_target: Callable[[str], EvidenceTarget | None]
) -> None:
    """Validate every distinct exact locator target through the accepted-evidence owner."""
    for target_id in dict.fromkeys(span.evidence_target_id for span in assertion.source_locators):
        target = get_target(target_id)
        if target is None:
            raise AssertionSourceEvidenceMissing(
                "Qualified source locator EvidenceTarget is missing."
            )
        require_assertion_evidence_target(assertion, target)


def require_reviewed_assertion_link_activity(
    assertion: Assertion, link: AssertionEvidenceLink, activity: ProvenanceActivity
) -> None:
    """Retain exact original review authority, including superseded historical links."""
    if (
        activity.id != link.provenance_id
        or activity.activity_type not in {APPROVED_ACTIVITY_TYPE, EDITED_ACTIVITY_TYPE}
        or len(activity.input_ids) != 1
        or not activity.input_ids[0].startswith("pcg_")
        or activity.id
        != deterministic_review_provenance_activity_id(
            proposed_change_id=activity.input_ids[0],
            activity_type=activity.activity_type,
            reviewer=activity.agent,
        )
        or activity.id not in assertion.provenance_activity_ids
        or assertion.id not in activity.output_ids
        or link.id not in activity.output_ids
    ):
        raise ValueError("Accepted Assertion evidence link has foreign review provenance.")


def _prepared_assertion_evidence_links(
    proposed_change: ProposedChange,
    accepted_record: AcceptedReviewRecord,
    provenance_id: str,
    reviewed_at: datetime,
    ledger_repository: ProposedChangeReviewLedger,
) -> tuple[AssertionEvidenceLink, ...]:
    if not isinstance(accepted_record, Assertion):
        return ()
    specifications = proposed_change.proposed_json.get("evidence_links")
    if specifications is None:
        if not accepted_record.source_ids:
            return ()
        raise ValueError("Assertion proposal requires explicit evidence_links.")
    if not isinstance(specifications, list):
        raise ValueError("Assertion evidence_links must be an array.")
    links: list[AssertionEvidenceLink] = []
    for specification in specifications:
        if not isinstance(specification, dict):
            raise ValueError("Assertion evidence link must be an object.")
        evidence_id = specification.get("evidence_target_id")
        if not isinstance(evidence_id, str):
            raise ValueError("Assertion evidence link requires evidence_target_id.")
        validation_attempt_id = specification.get("validation_attempt_id")
        if not isinstance(validation_attempt_id, str):
            raise ValueError("Assertion evidence link requires validation_attempt_id.")
        evidence = ledger_repository.get_evidence_target(evidence_id)
        evidence_ledger = cast("EvidenceTargetLedger", ledger_repository)
        if evidence is None:
            raise ValueError(
                f"Assertion {accepted_record.id} references missing EvidenceTarget: {evidence_id}"
            )
        validation_attempt = ledger_repository.get_evidence_validation_attempt(
            validation_attempt_id
        )
        if validation_attempt is None:
            raise ValueError(
                "Assertion evidence link references missing EvidenceValidationAttempt: "
                f"{validation_attempt_id}"
            )
        if not verify_evidence_target(evidence, validation_attempt, evidence_ledger).valid:
            raise ValueError(
                "Assertion evidence link requires a replayable successful "
                "EvidenceValidationAttempt."
            )
        require_assertion_evidence_target(accepted_record, evidence)
        role = AssertionEvidenceRole(specification.get("role"))
        polarity = EvidencePolarity(specification.get("polarity"))
        necessity = EvidenceNecessity(specification.get("necessity"))
        links.append(
            AssertionEvidenceLink(
                id=deterministic_assertion_evidence_link_id(
                    assertion_id=accepted_record.id,
                    evidence_target_id=evidence.id,
                    validation_attempt_id=validation_attempt.id,
                    role=role,
                    polarity=polarity,
                    necessity=necessity,
                ),
                assertion_id=accepted_record.id,
                evidence_target_id=evidence.id,
                validation_attempt_id=validation_attempt.id,
                role=role,
                polarity=polarity,
                necessity=necessity,
                provenance_id=provenance_id,
                created_at=reviewed_at,
            )
        )
    if accepted_record.source_ids and not any(
        link.role is AssertionEvidenceRole.DIRECT_SUPPORT
        and link.polarity is EvidencePolarity.SUPPORTS
        for link in links
    ):
        raise ValueError("Source-backed Assertion requires validated direct_support evidence.")
    return tuple(links)


@runtime_checkable
class PredicateReviews(Protocol):
    def get_event_construction_review(self, record_id: str) -> EventConstructionReview | None: ...


def _validate_recipient_review(assertion: Assertion, ledger: ProposedChangeReviewLedger) -> None:
    q = assertion.qualifiers
    review_id = q.get("recipient_review_id")
    if review_id is None:
        return
    if not isinstance(review_id, str) or not isinstance(ledger, PredicateReviews):
        raise ValueError("A recipient needs a stored review.")
    review = ledger.get_event_construction_review(review_id)
    if (
        review is None
        or review.id != review_id
        or review.recipient is None
        or assertion.predicate != review.predicate
        or assertion.subject_entity_id != review.subject_identity_id
        or assertion.object_value != review.recipient.object_value
        or assertion.source_ids != (review.source_id,)
        or assertion.evidence_target_ids != (review.statement_evidence_target_id,)
        or assertion.source_authority != review.source_authority
        or assertion.attribution_basis != review.attribution_basis
        or q.get("recipient_id") != review.recipient.identity_id
        or q.get("recipient_start") != review.recipient.start
        or q.get("recipient_text") != review.recipient.exact_text
        or q.get("event_id") != source_grounded_event_record_id(review.event_id)
    ):
        raise ValueError("The recipient Assertion differs from its review.")
    event = ledger.get_event(source_grounded_event_record_id(review.event_id))
    if (
        event is None
        or event.participant_actor_ids != review.participant_actor_ids
        or event.participant_organization_ids != review.participant_organization_ids
    ):
        raise ValueError("Approve the matching Event with its reviewed participants first.")
    _require_entity_reference(ledger, review.recipient.identity_id, assertion.id)


def _validate_predicate_review(assertion: Assertion, ledger: ProposedChangeReviewLedger) -> None:
    review_id = assertion.qualifiers.get("predicate_review_id")
    if review_id is None:
        return
    if not isinstance(review_id, str) or not isinstance(ledger, PredicateReviews):
        raise ValueError("A complete action requires a stored predicate review.")
    review = ledger.get_event_construction_review(review_id)
    if (
        review is None
        or review.id != review_id
        or review.predicate != assertion.predicate
        or review.predicate_phrase != assertion.qualifiers.get("predicate_phrase")
        or assertion.evidence_target_ids != (review.statement_evidence_target_id,)
        or assertion.source_ids != (review.source_id,)
    ):
        raise ValueError("The complete action differs from its predicate review.")
    if review.additional_subjects:
        statement = ledger.get_evidence_target(review.statement_evidence_target_id)
        if (
            assertion.qualifiers.get("subject_ids") != [s.identity_id for s in review.subjects]
            or assertion.qualifiers.get("event_id")
            != source_grounded_event_record_id(review.event_id)
            or not isinstance(assertion.subject_value, str)
            or statement is None
            or not review.predicate_phrase
            or not statement.exact_text.endswith(review.predicate_phrase)
            or statement.exact_text[: -len(review.predicate_phrase)].rstrip()
            != assertion.subject_value
        ):
            raise ValueError("The complete action has different participants.")
    elif assertion.subject_entity_id != review.subject_identity_id:
        raise ValueError("The complete action has a different subject.")


def _validate_quoted_value_review(assertion: Assertion, ledger: ProposedChangeReviewLedger) -> None:
    quotation = load_reviewed_quotation(assertion, ledger)
    if quotation is not None:
        _require_entity_reference(ledger, quotation.speaker_id, assertion.id)


def _validate_accepted_record_references(
    *,
    accepted_record: AcceptedReviewRecord,
    pending_provenance_activity: ProvenanceActivity,
    ledger_repository: ProposedChangeReviewLedger,
) -> None:
    if isinstance(accepted_record, Actor):
        for organization_id in accepted_record.organization_ids:
            _require_organization(ledger_repository, organization_id, accepted_record.id)
    elif isinstance(accepted_record, Organization):
        return
    elif isinstance(accepted_record, Event):
        if accepted_record.mentions:
            mention_evidence = load_event_mention_evidence(
                accepted_record,
                ledger_repository.get_evidence_target,
            )
            validate_source_grounded_event(accepted_record, mention_evidence)
        if accepted_record.place_id is not None:
            _require_place(ledger_repository, accepted_record.place_id, accepted_record.id)
        for actor_id in accepted_record.participant_actor_ids:
            _require_actor(ledger_repository, actor_id, accepted_record.id)
        for organization_id in accepted_record.participant_organization_ids:
            _require_organization(ledger_repository, organization_id, accepted_record.id)
    elif isinstance(accepted_record, EvidenceTarget):
        _require_source(ledger_repository, accepted_record.source_id, accepted_record.id)
        _require_document(ledger_repository, accepted_record.document_id, accepted_record.id)
    elif isinstance(accepted_record, Assertion):
        event_id = accepted_record.qualified_event_id
        if event_id is not None:
            require_qualified_event_attachment(
                accepted_record, ledger_repository.get_event(event_id)
            )
        _validate_predicate_review(accepted_record, ledger_repository)
        _validate_recipient_review(accepted_record, ledger_repository)
        _validate_quoted_value_review(accepted_record, ledger_repository)
        if accepted_record.subject_entity_id is not None:
            _require_entity_reference(
                ledger_repository,
                accepted_record.subject_entity_id,
                accepted_record.id,
            )
        if accepted_record.object_entity_id is not None:
            _require_entity_reference(
                ledger_repository,
                accepted_record.object_entity_id,
                accepted_record.id,
            )
        for participant in accepted_record.object_participants:
            _require_entity_reference(ledger_repository, participant.entity_id, accepted_record.id)
        for source_id in accepted_record.source_ids:
            _require_source(ledger_repository, source_id, accepted_record.id)
        for evidence_target_id in accepted_record.evidence_target_ids:
            _require_evidence_target(ledger_repository, evidence_target_id, accepted_record.id)
        _validate_assertion_support_graph(accepted_record, ledger_repository)
        _validate_supersession_predecessor(accepted_record, ledger_repository)
        for provenance_activity_id in accepted_record.provenance_activity_ids:
            _require_provenance_activity(
                ledger_repository,
                provenance_activity_id,
                accepted_record.id,
                pending_provenance_activity.id,
            )
    elif isinstance(accepted_record, Relationship):
        _require_entity_reference(ledger_repository, accepted_record.subject_id, accepted_record.id)
        _require_entity_reference(ledger_repository, accepted_record.object_id, accepted_record.id)
        for assertion_id in accepted_record.assertion_ids:
            _require_assertion(ledger_repository, assertion_id, accepted_record.id)
    elif isinstance(accepted_record, Outcome):
        for actor_id in accepted_record.actor_ids:
            _require_actor(ledger_repository, actor_id, accepted_record.id)
        for organization_id in accepted_record.organization_ids:
            _require_organization(ledger_repository, organization_id, accepted_record.id)
        for event_id in accepted_record.event_ids:
            _require_event(ledger_repository, event_id, accepted_record.id)
        for assertion_id in accepted_record.assertion_ids:
            _require_assertion(ledger_repository, assertion_id, accepted_record.id)
    elif type(accepted_record) is ArgumentEdge:
        argument_edge = accepted_record
        _require_assertion(ledger_repository, argument_edge.from_assertion_id, argument_edge.id)
        _require_assertion(ledger_repository, argument_edge.to_assertion_id, argument_edge.id)
        for evidence_target_id in argument_edge.evidence_target_ids:
            _require_evidence_target(ledger_repository, evidence_target_id, argument_edge.id)
    elif isinstance(accepted_record, SourceLineageRelation):
        first, second = (
            _require_document(ledger_repository, document_id, accepted_record.id)
            for document_id in accepted_record.document_ids
        )
        if first.source_id == second.source_id:
            raise ValueError("Source lineage relation requires two distinct Sources.")
        if (
            first.content_sha256 != second.content_sha256
            or first.content_sha256 != accepted_record.shared_content_sha256
        ):
            raise ValueError("Source lineage relation requires identical Document bytes.")
        _require_provenance_activity(
            ledger_repository,
            accepted_record.review_provenance_activity_id,
            accepted_record.id,
            pending_provenance_activity.id,
        )
    else:
        raise TypeError(f"Unsupported accepted record type: {type(accepted_record).__name__}")


def _require_entity_reference(
    ledger_repository: ProposedChangeReviewLedger,
    record_id: str,
    referring_record_id: str,
) -> None:
    if record_id.startswith("ent_"):
        if ledger_repository.get_entity(record_id) is not None:
            return
    elif record_id.startswith("act_"):
        if ledger_repository.get_actor(record_id) is not None:
            return
    elif record_id.startswith("org_"):
        if ledger_repository.get_organization(record_id) is not None:
            return
    elif record_id.startswith("evt_"):
        if ledger_repository.get_event(record_id) is not None:
            return
    elif record_id.startswith("plc_") and ledger_repository.get_place(record_id) is not None:
        return
    raise ValueError(
        f"Accepted record {referring_record_id} references missing entity record: {record_id}"
    )


def _require_actor(
    ledger_repository: ProposedChangeReviewLedger,
    record_id: str,
    referring_record_id: str,
) -> None:
    if ledger_repository.get_actor(record_id) is None:
        raise ValueError(
            f"Accepted record {referring_record_id} references missing Actor: {record_id}"
        )


def _require_organization(
    ledger_repository: ProposedChangeReviewLedger,
    record_id: str,
    referring_record_id: str,
) -> None:
    if ledger_repository.get_organization(record_id) is None:
        raise ValueError(
            f"Accepted record {referring_record_id} references missing Organization: {record_id}"
        )


def _require_event(
    ledger_repository: ProposedChangeReviewLedger,
    record_id: str,
    referring_record_id: str,
) -> None:
    if ledger_repository.get_event(record_id) is None:
        raise ValueError(
            f"Accepted record {referring_record_id} references missing Event: {record_id}"
        )


def _require_place(
    ledger_repository: ProposedChangeReviewLedger,
    record_id: str,
    referring_record_id: str,
) -> None:
    if ledger_repository.get_place(record_id) is None:
        raise ValueError(
            f"Accepted record {referring_record_id} references missing Place: {record_id}"
        )


def _require_source(
    ledger_repository: ProposedChangeReviewLedger,
    record_id: str,
    referring_record_id: str,
) -> None:
    if ledger_repository.get_source(record_id) is None:
        raise ValueError(
            f"Accepted record {referring_record_id} references missing Source: {record_id}"
        )


def _require_document(
    ledger_repository: ProposedChangeReviewLedger,
    record_id: str,
    referring_record_id: str,
) -> Document:
    document = ledger_repository.get_document(record_id)
    if document is None:
        raise ValueError(
            f"Accepted record {referring_record_id} references missing Document: {record_id}"
        )
    return document


def _require_evidence_target(
    ledger_repository: ProposedChangeReviewLedger,
    record_id: str,
    referring_record_id: str,
) -> None:
    if ledger_repository.get_evidence_target(record_id) is None:
        raise ValueError(
            f"Accepted record {referring_record_id} references missing EvidenceTarget: {record_id}"
        )


def _require_assertion(
    ledger_repository: ProposedChangeReviewLedger,
    record_id: str,
    referring_record_id: str,
) -> None:
    assertion = ledger_repository.get_assertion(record_id)
    if assertion is None:
        raise ValueError(
            f"Accepted record {referring_record_id} references missing Assertion: {record_id}"
        )
    if assertion.status is AssertionStatus.PROPOSED:
        raise ValueError(
            f"Accepted record {referring_record_id} references proposed Assertion: {record_id}"
        )


def _validate_assertion_support_graph(
    assertion: Assertion,
    ledger_repository: ProposedChangeReviewLedger,
) -> None:
    if assertion.assertion_type is not AssertionType.ANALYTIC_INFERENCE:
        return
    complete: set[str] = set()

    def terminal_direct_count(support_id: str, visiting: set[str]) -> int:
        if support_id in visiting:
            raise ValueError(f"Assertion {assertion.id} support graph contains a cycle.")
        if support_id in complete:
            return 0
        support = ledger_repository.get_assertion(support_id)
        if support is None:
            raise ValueError(
                f"Assertion {assertion.id} references missing supporting Assertion: {support_id}"
            )
        if support.status is AssertionStatus.PROPOSED:
            raise ValueError(
                f"Assertion {assertion.id} references proposed supporting Assertion: {support_id}"
            )
        visiting.add(support_id)
        if support.assertion_type is AssertionType.ANALYTIC_INFERENCE:
            count = sum(
                terminal_direct_count(child_id, visiting)
                for child_id in support.supporting_assertion_ids
            )
        else:
            count = 1
        visiting.remove(support_id)
        complete.add(support_id)
        return count

    terminal_count = sum(
        terminal_direct_count(support_id, {assertion.id})
        for support_id in assertion.supporting_assertion_ids
    )
    if terminal_count == 0:
        raise ValueError(f"Assertion {assertion.id} has no terminal Direct Assertion.")


def _validate_supersession_predecessor(
    successor: Assertion,
    ledger_repository: ProposedChangeReviewLedger,
) -> None:
    predecessor_id = successor.supersedes_assertion_id
    if predecessor_id is None:
        return
    predecessor = ledger_repository.get_assertion(predecessor_id)
    if predecessor is None:
        raise ValueError(f"Assertion {successor.id} supersedes missing Assertion: {predecessor_id}")
    if predecessor.status in {
        AssertionStatus.PROPOSED,
        AssertionStatus.SUPERSEDED,
        AssertionStatus.RETRACTED,
    }:
        raise ValueError(
            f"Assertion {successor.id} supersedes non-current Assertion: {predecessor_id}"
        )
    if (
        predecessor.subject_entity_id != successor.subject_entity_id
        or predecessor.predicate != successor.predicate
        or predecessor.epistemic_scope is not successor.epistemic_scope
    ):
        raise ValueError("Supersession requires the same subject, predicate, and EpistemicScope.")
    if any(
        item.supersedes_assertion_id == predecessor_id
        for item in ledger_repository.list_assertions()
    ):
        raise ValueError(f"Assertion {predecessor_id} already has a successor.")


def _superseded_assertion(
    *,
    accepted_record: AcceptedReviewRecord,
    provenance_activity_id: str,
    reviewed_at: datetime,
    ledger_repository: ProposedChangeReviewLedger,
) -> Assertion | None:
    if not isinstance(accepted_record, Assertion):
        return None
    predecessor_id = accepted_record.supersedes_assertion_id
    if predecessor_id is None:
        return None
    predecessor = ledger_repository.get_assertion(predecessor_id)
    if predecessor is None:
        raise ValueError(
            f"Assertion {accepted_record.id} supersedes missing Assertion: {predecessor_id}"
        )
    return predecessor.model_copy(
        update={
            "status": AssertionStatus.SUPERSEDED,
            "provenance_activity_ids": (
                *predecessor.provenance_activity_ids,
                provenance_activity_id,
            ),
            "updated_at": reviewed_at,
        }
    )


def _require_provenance_activity(
    ledger_repository: ProposedChangeReviewLedger,
    record_id: str,
    referring_record_id: str,
    pending_provenance_activity_id: str,
) -> None:
    if record_id == pending_provenance_activity_id:
        return
    if ledger_repository.get_provenance_activity(record_id) is None:
        raise ValueError(
            f"Accepted record {referring_record_id} references missing ProvenanceActivity: "
            f"{record_id}"
        )


def _save_accepted_record(
    accepted_record: AcceptedReviewRecord,
    ledger_repository: ProposedChangeReviewLedger,
) -> None:
    if isinstance(accepted_record, Actor):
        ledger_repository.save_actor(accepted_record)
    elif isinstance(accepted_record, Organization):
        ledger_repository.save_organization(accepted_record)
    elif isinstance(accepted_record, Event):
        ledger_repository.save_event(accepted_record)
    elif isinstance(accepted_record, EvidenceTarget):
        ledger_repository.save_evidence_target(accepted_record)
    elif isinstance(accepted_record, Assertion):
        ledger_repository.save_assertion(accepted_record)
    elif isinstance(accepted_record, Relationship):
        ledger_repository.save_relationship(accepted_record)
    elif isinstance(accepted_record, Outcome):
        ledger_repository.save_outcome(accepted_record)
    elif type(accepted_record) is ArgumentEdge:
        argument_edge = accepted_record
        ledger_repository.save_argument_edge(argument_edge)
    elif isinstance(accepted_record, SourceLineageRelation):
        ledger_repository.save_source_lineage_relation(accepted_record)
    else:
        raise TypeError(f"Unsupported accepted record type: {type(accepted_record).__name__}")


def _reviewed_proposed_change(
    *,
    proposed_change: ProposedChange,
    review_status: ReviewStatus,
    reviewed_at: datetime,
    accepted_record: AcceptedReviewRecord | None,
    original_proposed_json: dict[str, JsonValue] | None = None,
) -> ProposedChange:
    accepted_json: dict[str, JsonValue] | None = None
    if accepted_record is not None:
        accepted_json = cast(dict[str, JsonValue], accepted_record.model_dump(mode="json"))
    return ProposedChange(
        id=proposed_change.id,
        review_status=review_status,
        proposed_json=proposed_change.proposed_json,
        original_proposed_json=original_proposed_json
        if original_proposed_json is not None
        else proposed_change.original_proposed_json,
        accepted_json=accepted_json,
        source_id=proposed_change.source_id,
        document_id=proposed_change.document_id,
        model_name=proposed_change.model_name,
        prompt_id=proposed_change.prompt_id,
        provenance_activity_id=proposed_change.provenance_activity_id,
        created_at=proposed_change.created_at,
        updated_at=reviewed_at,
    )


def _record_id(record: AcceptedReviewRecord) -> str:
    return record.id
