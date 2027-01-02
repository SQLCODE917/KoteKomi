"""Commit an explicitly reviewed graph patch in its caller-owned Ledger transaction."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.committed_graph_delta import CommittedGraphArchive
from kotekomi_application.graph_patch_review import (
    ReviewPatchAcceptanceValidator,
    _sha,  # pyright: ignore[reportPrivateUsage]
)
from kotekomi_application.graph_patch_review_held import (
    HeldConstructionStage,
    HeldReviewPatchPlan,
    prepare_held_review_patch,
)
from kotekomi_application.graph_patch_review_plan import (
    ReviewPatchPlan,
    ReviewPatchPlanInput,
    ReviewPatchPlanLedger,
    ReviewPatchRebaseVerification,
    prepare_review_patch_for_commit,
    review_request_intent,
)
from kotekomi_application.proposed_change_review import (
    ReviewProposedChangeInput,
    ReviewProposedChangeResult,
    apply_prepared_proposed_change_acceptance,
    prepared_proposed_change_result,
    reject_proposed_change,
)


class ReviewPatchCommitInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    patch_id: str
    proof_proposal_id: str
    expected_board_revision_sha256: str
    expected_plan_revision_sha256: str
    decision: Literal["approve", "reject"]
    reason: str | None = None

    @model_validator(mode="after")
    def validate_reason(self) -> Self:
        if self.decision == "reject" and (self.reason is None or not self.reason.strip()):
            raise ValueError("Rejecting the selected proof requires a reason.")
        return self


class ReviewPatchDecisionResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    proposal_id: str
    disposition: Literal["approved", "edited", "reused_accepted", "rejected"]
    record_id: str | None
    record_type: str | None
    review_provenance_id: str
    evidence_link_ids: tuple[str, ...] = ()
    superseded_assertion_id: str | None = None


def review_patch_decision_receipt_id(
    ingestion_run_id: str, patch_id: str, proof_proposal_id: str
) -> str:
    return "rpd_" + _sha((ingestion_run_id, patch_id, proof_proposal_id))


def _decision_receipt_id(request: ReviewPatchPlanInput) -> str:
    return review_patch_decision_receipt_id(
        request.ingestion_run_id, request.patch_id, request.proof_proposal_id
    )


class ReviewPatchDecisionReceipt(BaseModel):
    """Immutable human decision receipt, not a parallel accepted graph or proof."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    id: str
    receipt_sha256: str = ""
    created_at: datetime
    commit_input: ReviewPatchCommitInput
    review_request: ReviewPatchPlanInput
    pinned_base_sha256: str
    current_head_before_sha256: str
    hp9_plan_sha256: str
    selected_parent_proposal_id: str
    results: tuple[ReviewPatchDecisionResult, ...]
    rebase: ReviewPatchRebaseVerification | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def validate_receipt(self) -> Self:
        if (
            self.id != _decision_receipt_id(self.review_request)
            or self.created_at != self.review_request.reviewed_at
            or self.commit_input.patch_id != self.review_request.patch_id
            or self.commit_input.proof_proposal_id != self.review_request.proof_proposal_id
            or self.commit_input.expected_board_revision_sha256
            != self.review_request.expected_revision_sha256
        ):
            raise ValueError("Review decision receipt differs from exact request.")
        held_choice = self.review_request.held_choice
        source_only = (
            held_choice is not None
            and held_choice.decision.source_only
            and self.commit_input.decision == "approve"
        )
        ids = tuple(result.proposal_id for result in self.results)
        if (
            not ids
            or len(set(ids)) != len(ids)
            or (not source_only and ids[-1] != self.review_request.proof_proposal_id)
            or (source_only and self.review_request.proof_proposal_id in ids)
        ):
            raise ValueError("Review decision receipt differs from selected proof.")
        if self.commit_input.decision == "reject":
            if len(self.results) != 1 or self.results[0].disposition != "rejected":
                raise ValueError("Rejected proof must not change dependencies or alternatives.")
        elif self.results[-1].disposition not in {"approved", "edited"} or any(
            result.disposition == "rejected" for result in self.results
        ):
            raise ValueError("Approved patch requires the selected proof approval.")
        if self.commit_input.decision == "approve" and (
            (self.review_request.edit is not None or (held_choice is not None and not source_only))
            != any(result.disposition == "edited" for result in self.results)
        ):
            raise ValueError("Review decision receipt differs from explicit human edit intent.")
        if held_choice is not None and self.commit_input.decision == "approve":
            literal_subject = held_choice.decision.identity_decision == "literal_source"
            expected: tuple[tuple[str, str], ...] = (
                (("Assertion", "approved"),)
                if literal_subject
                else (("IdentityOccurrence", "approved"), ("Assertion", "approved"))
            )
            if literal_subject and (
                not source_only
                or held_choice.pending_subject_proposal_id is not None
                or held_choice.decision.native_literal_participants
            ):
                raise ValueError(
                    "Literal source approval cannot contain identity or Event effects."
                )
            if not source_only:
                expected = (*expected, ("Event", "edited"))
            if held_choice.pending_subject_proposal_id is not None:
                if held_choice.decision.identity_kind is None:
                    raise ValueError("Pending identity receipt requires a named subject.")
                first = self.results[0]
                expected = (
                    (
                        "Actor"
                        if held_choice.decision.identity_kind.value == "actor"
                        else "Organization",
                        "approved",
                    ),
                    *expected,
                )
                if (
                    first.proposal_id != held_choice.pending_subject_proposal_id
                    or first.record_id != held_choice.decision.existing_identity_id
                ):
                    raise ValueError(
                        "Held approval receipt differs from exact pending identity choice."
                    )
            reporting = held_choice.decision.reporting_origin_identity
            source_identities = (
                *((reporting,) if reporting else ()),
                *held_choice.decision.native_literal_participants,
            )
            if reporting is not None and not literal_subject:
                raise ValueError("Reporting origin requires a literal source approval.")
            start = int(held_choice.pending_subject_proposal_id is not None)
            identity_results = self.results[start : start + len(source_identities)]
            if len(identity_results) != len(source_identities) or any(
                result.proposal_id != item.proposal_id
                or result.record_id != item.record_id
                or result.record_type
                != ("Actor" if item.identity_kind.value == "actor" else "Organization")
                or result.disposition not in {"approved", "reused_accepted"}
                for item, result in zip(source_identities, identity_results, strict=True)
            ):
                raise ValueError(
                    "Held approval receipt differs from exact source participant choices."
                )
            expected = (
                *expected[:start],
                *(
                    (
                        "Actor" if item.identity_kind.value == "actor" else "Organization",
                        r.disposition,
                    )
                    for item, r in zip(source_identities, identity_results, strict=True)
                ),
                *expected[start:],
            )
            if tuple((r.record_type, r.disposition) for r in self.results) != expected:
                raise ValueError("Held approval receipt differs from exact construction effects.")
        if self.rebase is not None and (
            self.review_request.held_choice is not None
            or self.rebase.reviewed_board_revision_sha256
            != self.commit_input.expected_board_revision_sha256
            or self.rebase.reviewed_plan_revision_sha256
            != self.commit_input.expected_plan_revision_sha256
            or self.rebase.verified_head_sha256 != self.current_head_before_sha256
            or review_request_intent(self.rebase.verified_request)
            != review_request_intent(self.review_request)
        ):
            raise ValueError("Review decision receipt differs from exact verified rebase.")
        digest = _sha(self.model_dump(mode="json", exclude={"receipt_sha256"}))
        if self.receipt_sha256 and self.receipt_sha256 != digest:
            raise ValueError("Review decision receipt digest differs from exact content.")
        object.__setattr__(self, "receipt_sha256", digest)
        return self


class ReviewPatchCommitLedger(ReviewPatchPlanLedger, Protocol):
    def get_review_patch_decision_receipt(
        self, record_id: str
    ) -> ReviewPatchDecisionReceipt | None: ...
    def save_review_patch_decision_receipt(self, receipt: ReviewPatchDecisionReceipt) -> None: ...


def _result(
    result: ReviewProposedChangeResult, disposition: Literal["approved", "edited", "rejected"]
) -> ReviewPatchDecisionResult:
    return ReviewPatchDecisionResult(
        proposal_id=result.proposed_change_id,
        disposition=disposition,
        record_id=result.accepted_record_id,
        record_type=result.accepted_record_type,
        review_provenance_id=result.provenance_activity_id,
        evidence_link_ids=result.assertion_evidence_link_ids,
        superseded_assertion_id=result.superseded_assertion_id,
    )


def _prior_exact_receipt(
    decision: ReviewPatchCommitInput,
    request: ReviewPatchPlanInput,
    revision_sha256: str,
    ledger: ReviewPatchCommitLedger,
) -> ReviewPatchDecisionReceipt | None:
    if (
        decision.patch_id != request.patch_id
        or decision.proof_proposal_id != request.proof_proposal_id
        or decision.expected_board_revision_sha256 != request.expected_revision_sha256
        or decision.expected_plan_revision_sha256 != revision_sha256
    ):
        raise ValueError("Review patch decision differs from displayed revision or proof.")
    receipt_id = _decision_receipt_id(request)
    prior = ledger.get_review_patch_decision_receipt(receipt_id)
    if prior is not None:
        if (
            prior.commit_input != decision
            or prior.review_request != request
            or prior.receipt_sha256 == ""
        ):
            raise ValueError(
                "Review patch decision conflict: proof already has a different decision."
            )
        # Exact retry is a receipt read, not a second decision on current graph.
        return prior
    return None


def commit_review_patch(
    decision: ReviewPatchCommitInput,
    displayed_plan: ReviewPatchPlan,
    ledger: ReviewPatchCommitLedger,
    archive: CommittedGraphArchive,
    validate_acceptance: ReviewPatchAcceptanceValidator,
) -> ReviewPatchDecisionReceipt:
    """Re-prepare all exact inputs in one write transaction, then apply or roll back."""
    # A model_copy or external JSON cannot bypass exact plan/reason validation.
    decision = ReviewPatchCommitInput.model_validate_json(decision.model_dump_json())
    displayed_plan = ReviewPatchPlan.model_validate_json(displayed_plan.model_dump_json())
    request = displayed_plan.request
    prior = _prior_exact_receipt(decision, request, displayed_plan.revision_sha256, ledger)
    if prior is not None:
        return prior
    receipt_id = _decision_receipt_id(request)

    prepared = prepare_review_patch_for_commit(displayed_plan, ledger, archive, validate_acceptance)
    results: list[ReviewPatchDecisionResult] = []
    if decision.decision == "reject":
        # Explicitly reject only the selected proof. Other proof alternatives
        # and shared prerequisites remain pending or previously accepted.
        rejected = reject_proposed_change(
            ReviewProposedChangeInput(
                request.proof_proposal_id,
                request.reviewer,
                request.reviewed_at,
                reason=decision.reason,
            ),
            ledger,
        )
        results.append(_result(rejected, "rejected"))
    else:
        acceptances = {item.reviewed_change.id: item for item in prepared.acceptances}
        if set(acceptances) != {
            op.proposal_id for op in prepared.plan.operations if op.action in {"approve", "edit"}
        }:
            raise ValueError("Prepared acceptances differ from selected proof operations.")
        for operation in prepared.plan.operations:
            if operation.action == "reuse_accepted":
                results.append(
                    ReviewPatchDecisionResult(
                        proposal_id=operation.proposal_id,
                        disposition="reused_accepted",
                        record_id=operation.record_id,
                        record_type=operation.record_type,
                        review_provenance_id=operation.approval_provenance.id,
                    )
                )
                continue
            result = apply_prepared_proposed_change_acceptance(
                acceptances[operation.proposal_id], ledger
            )
            if (
                result.accepted_record_id != operation.record_id
                or result.accepted_record_type != operation.record_type
                or result.provenance_activity_id != operation.approval_provenance.id
                or result.assertion_evidence_link_ids
                != tuple(link.id for link in operation.evidence_links)
                or result.superseded_assertion_id
                != (
                    operation.superseded_assertion.get("id")
                    if operation.superseded_assertion
                    else None
                )
            ):
                raise ValueError("Applied approval differs from exact prepared operation.")
            if result.review_status.value != (
                "edited" if operation.action == "edit" else "approved"
            ):
                raise ValueError("Applied acceptance differs from exact prepared transition.")
            results.append(_result(result, "edited" if operation.action == "edit" else "approved"))

    receipt = ReviewPatchDecisionReceipt(
        id=receipt_id,
        created_at=request.reviewed_at,
        commit_input=decision,
        review_request=request,
        pinned_base_sha256=displayed_plan.pinned_base_sha256,
        current_head_before_sha256=prepared.plan.current_head_sha256,
        hp9_plan_sha256=displayed_plan.hp9_plan_sha256,
        selected_parent_proposal_id=displayed_plan.selected_proof.parent_proposal_id,
        results=tuple(results),
        rebase=prepared.rebase,
    )
    ledger.save_review_patch_decision_receipt(receipt)
    return receipt


def commit_held_review_patch(
    decision: ReviewPatchCommitInput,
    displayed_plan: HeldReviewPatchPlan,
    ledger: ReviewPatchCommitLedger,
    archive: CommittedGraphArchive,
    validate_acceptance: ReviewPatchAcceptanceValidator,
    stage: HeldConstructionStage,
    preview: Callable[[], AbstractContextManager[None]],
) -> ReviewPatchDecisionReceipt:
    """Repeat exactly the explicit human construction in the owning write transaction."""
    decision = ReviewPatchCommitInput.model_validate_json(decision.model_dump_json())
    displayed_plan = HeldReviewPatchPlan.model_validate_json(displayed_plan.model_dump_json())
    request = displayed_plan.request
    prior = _prior_exact_receipt(decision, request, displayed_plan.revision_sha256, ledger)
    if prior is not None:
        return prior

    def reprepare() -> HeldReviewPatchPlan:
        prepared = prepare_held_review_patch(request, ledger, archive, validate_acceptance, stage)
        if prepared.model_dump(mode="json") != displayed_plan.model_dump(mode="json"):
            raise ValueError("Held review construction differs from the displayed exact revision.")
        return prepared

    if decision.decision == "reject":
        # Revalidate the displayed source/choices but roll back every construction effect.
        with preview():
            prepared = reprepare()
        rejected = reject_proposed_change(
            ReviewProposedChangeInput(
                request.proof_proposal_id,
                request.reviewer,
                request.reviewed_at,
                reason=decision.reason,
            ),
            ledger,
        )
        results = (_result(rejected, "rejected"),)
    else:
        prepared = reprepare()
        staged = prepared.construction
        assertion = apply_prepared_proposed_change_acceptance(staged.prepared_assertion, ledger)
        event_results = (
            (
                _result(
                    apply_prepared_proposed_change_acceptance(prepared.prepared_event, ledger),
                    "edited",
                ),
            )
            if prepared.prepared_event is not None
            else ()
        )
        pending = staged.pending_subject_acceptance
        source_identity_operations = (
            *((staged.reporting_origin_operation,) if staged.reporting_origin_operation else ()),
            *staged.native_participant_operations,
        )
        source_identity_results = tuple(
            _result(prepared_proposed_change_result(op.prepared_acceptance), "approved")
            if op.prepared_acceptance is not None
            else ReviewPatchDecisionResult(
                proposal_id=op.identity.proposal_id,
                disposition="reused_accepted",
                record_id=op.accepted_record.id,
                record_type="Actor"
                if op.identity.identity_kind.value == "actor"
                else "Organization",
                review_provenance_id=op.approval_provenance.id,
            )
            for op in source_identity_operations
        )
        results = (
            *(
                (_result(prepared_proposed_change_result(pending), "approved"),)
                if pending is not None
                else ()
            ),
            *source_identity_results,
            *(
                (
                    ReviewPatchDecisionResult(
                        proposal_id=staged.identity_proposal.id,
                        disposition="approved",
                        record_id=staged.occurrence.id,
                        record_type="IdentityOccurrence",
                        review_provenance_id=staged.occurrence_provenance.id,
                    ),
                )
                if staged.identity_proposal is not None
                and staged.occurrence is not None
                and staged.occurrence_provenance is not None
                else ()
            ),
            _result(assertion, "approved"),
            *event_results,
        )
    receipt = ReviewPatchDecisionReceipt(
        id=_decision_receipt_id(request),
        created_at=request.reviewed_at,
        commit_input=decision,
        review_request=request,
        pinned_base_sha256=prepared.pinned_base_sha256,
        current_head_before_sha256=prepared.current_head_sha256,
        hp9_plan_sha256=prepared.hp9_plan_sha256,
        selected_parent_proposal_id=prepared.selected_member.parent_proposal_ids[0],
        results=results,
    )
    ledger.save_review_patch_decision_receipt(receipt)
    return receipt
