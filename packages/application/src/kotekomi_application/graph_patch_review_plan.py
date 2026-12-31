"""Prepare one explicit source-root review decision without changing the Ledger."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, Self, cast

from kotekomi_domain import (
    AssertionEvidenceLink,
    EventConstructionReview,
    EvidenceTarget,
    IdentityOccurrence,
    ProposedAssertion,
    ProposedChange,
    ProvenanceActivity,
    ReviewStatus,
)
from kotekomi_domain.models import JsonValue
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.committed_graph_delta import CommittedGraphArchive
from kotekomi_application.graph_patch_review import (
    ReviewPatchAcceptanceValidator,
    ReviewPatchBoard,
    ReviewPatchLedger,
    ReviewPatchMember,
    ReviewPatchProof,
    VerifiedAssertionPublication,
    VerifiedReviewSource,
    _sha,  # pyright: ignore[reportPrivateUsage]
    read_verified_review_source,
)
from kotekomi_application.graph_patch_review_edits import (
    ResolvedReviewPatchEdits,
    ReviewPatchEditInput,
    resolve_review_patch_edits,
)
from kotekomi_application.held_event_construction import HeldEventChoice
from kotekomi_application.proposed_change_review import (
    APPROVED_ACTIVITY_TYPE,
    PreparedProposedChangeAcceptance,
    ProposalAcceptanceValidator,
    ProposedChangeReviewLedger,
    QualifiedSourceConnection,
    ReviewProposedChangeInput,
    deterministic_review_provenance_activity_id,
    prepare_proposed_change_approval,
    prepare_proposed_change_edit,
    require_pending_record_absence,
    require_prepared_effect_absence,
)
from kotekomi_application.review_queue_packet import (
    proposed_record_from_json,
    review_record_references,
)
from kotekomi_application.source_grounded_events import reviewed_event_subject_body


class ReviewPatchPlanLedger(ReviewPatchLedger, ProposedChangeReviewLedger, Protocol):
    def list_provenance_activities_for_input(
        self, record_id: str
    ) -> tuple[ProvenanceActivity, ...]: ...
    def get_assertion_evidence_link(self, record_id: str) -> AssertionEvidenceLink | None: ...


class ReviewPatchPlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    ingestion_run_id: str
    patch_id: str
    proof_proposal_id: str
    expected_revision_sha256: str
    reviewer: str
    reviewed_at: datetime
    canonical_predicate: str | None = Field(default=None, exclude_if=lambda value: value is None)
    edit: ReviewPatchEditInput | None = Field(default=None, exclude_if=lambda value: value is None)
    held_choice: HeldEventChoice | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def validate_held_choice(self) -> Self:
        if self.held_choice is not None and (
            self.edit is not None
            or self.held_choice.decision.reviewer != self.reviewer
            or self.held_choice.decision.predicate != self.canonical_predicate
        ):
            raise ValueError("Held choice differs from the exact human review request.")
        return self


def require_review_plan_timestamp(request: ReviewPatchPlanInput) -> None:
    if request.reviewed_at.utcoffset() is None:
        raise ValueError("Review plan requires a timezone-aware review timestamp.")


class ReviewReadPrecondition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    method: str
    arguments: tuple[str, ...]
    # None means a required absent record, never unknown data.
    value_sha256: str | None


class ReviewPlanOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    proposal_id: str
    action: Literal["approve", "edit", "reuse_accepted"]
    record_type: str
    record_id: str
    exact_proposed_body_sha256: str
    current_proposed_body_sha256: str
    current_review_status: ReviewStatus
    current_updated_at: datetime
    record_before_sha256: str | None
    accepted_record: dict[str, JsonValue]
    approval_provenance: ProvenanceActivity
    proposed_transition: ProposedChange | None
    evidence_links: tuple[AssertionEvidenceLink, ...] = ()
    superseded_assertion: dict[str, JsonValue] | None = None


class ReviewPatchPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    revision_sha256: str = ""
    request: ReviewPatchPlanInput
    pinned_base_sha256: str
    current_head_sha256: str
    hp9_plan_sha256: str
    committed_delta_sha256s: tuple[str, ...]
    selected_proof: ReviewPatchProof
    operations: tuple[ReviewPlanOperation, ...]
    # Acceptance preparation reads only; source publication validation is
    # separately bound to the exact immutable HP9/delta/board proof. The write
    # owner must repeat both validators in the committing transaction.
    read_preconditions: tuple[ReviewReadPrecondition, ...]
    requires_source_publication_revalidation: Literal[True] = True

    @model_validator(mode="after")
    def validate_revision(self) -> Self:
        ids = tuple(operation.proposal_id for operation in self.operations)
        expected = {self.selected_proof.proposal_id, *self.selected_proof.dependency_proposal_ids}
        if (
            self.request.held_choice is not None
            or not ids
            or len(set(ids)) != len(ids)
            or set(ids) != expected
            or ids[-1] != self.request.proof_proposal_id
            or self.selected_proof.proposal_id != self.request.proof_proposal_id
            or self.operations[-1].action not in {"approve", "edit"}
        ):
            raise ValueError("Review plan operations differ from the selected proof closure.")
        if any(
            (operation.action in {"approve", "edit"}) != (operation.proposed_transition is not None)
            for operation in self.operations
        ):
            raise ValueError("Review plan has an invalid approval/reuse transition.")
        if (self.request.edit is not None) != any(
            operation.action == "edit" for operation in self.operations
        ):
            raise ValueError(
                "Review plan edited operations differ from explicit human edit intent."
            )
        if any(
            operation.proposed_transition is not None
            and operation.proposed_transition.review_status
            != (ReviewStatus.EDITED if operation.action == "edit" else ReviewStatus.APPROVED)
            for operation in self.operations
        ):
            raise ValueError("Review plan acceptance status differs from explicit action.")
        read_keys = {(read.method, read.arguments) for read in self.read_preconditions}
        if len(read_keys) != len(self.read_preconditions):
            raise ValueError("Review plan repeats a read precondition.")
        revision = _sha(self.model_dump(mode="json", exclude={"revision_sha256"}))
        if self.revision_sha256 and self.revision_sha256 != revision:
            raise ValueError("Review plan revision differs from exact plan content.")
        object.__setattr__(self, "revision_sha256", revision)
        return self


_RECORD_GETTERS: dict[str, str] = {
    "Actor": "get_actor",
    "Organization": "get_organization",
    "Event": "get_event",
    "Assertion": "get_assertion",
    "Entity": "get_entity",
    "Place": "get_place",
    "EvidenceTarget": "get_evidence_target",
    "Relationship": "get_relationship",
    "Outcome": "get_outcome",
    "ArgumentEdge": "get_argument_edge",
}
_CONTEXT_GETTERS = {
    "act": "get_actor",
    "org": "get_organization",
    "evt": "get_event",
    "ast": "get_assertion",
    "ent": "get_entity",
    "plc": "get_place",
    "etg": "get_evidence_target",
    "rel": "get_relationship",
    "out": "get_outcome",
    "arg": "get_argument_edge",
}


def _record_body(value: BaseModel) -> dict[str, JsonValue]:
    return cast(dict[str, JsonValue], value.model_dump(mode="json"))


def _read_value(value: object) -> object:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, tuple):
        return [_read_value(item) for item in cast(tuple[object, ...], value)]
    if value is None:
        return None
    raise TypeError("Review preparation requires a typed record read.")


class _ApprovalReadOverlay:
    """Only existing reads, plus typed, in-memory accepted previews in DAG order."""

    def __init__(self, ledger: ReviewPatchPlanLedger) -> None:
        self._ledger = ledger
        self.reads: dict[tuple[str, tuple[str, ...]], ReviewReadPrecondition] = {}
        self.staged: dict[tuple[str, str], BaseModel] = {}

    def read(self, method: str, *args: str) -> object:
        if not (method.startswith("get_") or method.startswith("list_")):
            raise ValueError("Review plan cannot invoke a write.")
        if len(args) == 1 and (staged := self.staged.get((method, args[0]))) is not None:
            return staged
        call = cast(Callable[..., object], getattr(self._ledger, method))
        result = call(*args)
        value = _read_value(result)
        key = (method, args)
        precondition = ReviewReadPrecondition(
            method=method, arguments=args, value_sha256=None if value is None else _sha(value)
        )
        if key in self.reads and precondition != self.reads[key]:
            raise ValueError("Review read changed during planning.")
        self.reads[key] = precondition
        return result

    # Structural runtime review protocols require real methods, not dynamic
    # fallback, for the exact quotation and recipient proof reads.
    def get_event_construction_review(self, record_id: str) -> EventConstructionReview | None:
        return cast(
            EventConstructionReview | None, self.read("get_event_construction_review", record_id)
        )

    def get_evidence_target(self, record_id: str) -> EvidenceTarget | None:
        return cast(EvidenceTarget | None, self.read("get_evidence_target", record_id))

    def get_identity_occurrence(self, record_id: str) -> IdentityOccurrence | None:
        return cast(IdentityOccurrence | None, self.read("get_identity_occurrence", record_id))

    def __getattr__(self, name: str) -> Callable[..., object]:
        if not (name.startswith("get_") or name.startswith("list_")):
            raise AttributeError(name)
        return lambda *args: self.read(name, *args)

    def stage(self, prepared: PreparedProposedChangeAcceptance, record_type: str) -> None:
        record = prepared.accepted_record
        self.staged[(_RECORD_GETTERS[record_type], record.id)] = record
        self.staged[("get_provenance_activity", prepared.provenance_activity.id)] = (
            prepared.provenance_activity
        )


def _ordered_members(
    root: ReviewPatchMember,
    dependencies: tuple[ReviewPatchMember, ...],
    additional_order_dependencies: dict[str, str] | None = None,
) -> tuple[ReviewPatchMember, ...]:
    by_record = {member.record_id: member for member in dependencies}
    by_proposal = {member.proposal_id: member for member in dependencies}
    if len(by_record) != len(dependencies):
        raise ValueError("Selected proof has competing prerequisite records.")
    ordered: list[ReviewPatchMember] = []
    visited: set[str] = set()
    visiting: set[str] = set()

    def visit(member: ReviewPatchMember) -> None:
        if member.proposal_id in visited:
            return
        if member.proposal_id in visiting:
            raise ValueError("Review patch dependency cycle.")
        visiting.add(member.proposal_id)
        prerequisite = (additional_order_dependencies or {}).get(member.proposal_id)
        if prerequisite is not None:
            visit(by_proposal[prerequisite])
        raw = member.proposed_body.get("record")
        if not isinstance(raw, dict):
            raise ValueError("Review patch is missing a typed record.")
        record = proposed_record_from_json(record_type=member.record_type, record_json=raw)
        for _, record_id in review_record_references(record):
            if dependency := by_record.get(record_id):
                visit(dependency)
        visiting.remove(member.proposal_id)
        visited.add(member.proposal_id)
        ordered.append(member)

    # Source-qualified Event may be an explicit prerequisite even when not a
    # typed Assertion reference; use only the selected proof's exact closure.
    for member in sorted(dependencies, key=lambda item: item.proposal_id):
        visit(member)
    visit(root)
    return tuple(ordered)


def reuse_approved_dependency(
    member: ReviewPatchMember,
    current: ProposedChange,
    accepted: object,
    activities: tuple[ProvenanceActivity, ...],
    qualified_subject_id: str | None = None,
) -> ProvenanceActivity:
    original = member.proposed_body.get("record")
    if (
        member.record_type not in {"Actor", "Organization", "Event"}
        or not isinstance(original, dict)
        or not isinstance(accepted, BaseModel)
        or current.review_status != ReviewStatus.APPROVED
        or current.proposed_json != member.proposed_body
    ):
        raise ValueError("Selected prerequisite does not have exact approved reuse authority.")
    # Legacy approval could generate absent bookkeeping timestamps during
    # typed parse. Compare every supplied source field and the exact accepted
    # metadata, never substitute a timestamp that the original actually supplied.
    if current.accepted_json is None:
        raise ValueError("Approved prerequisite lacks an accepted transition.")
    retained = dict(original)
    for field in ("created_at", "updated_at"):
        if field not in retained and field in current.accepted_json:
            retained[field] = current.accepted_json[field]
    if qualified_subject_id is not None:
        retained = reviewed_event_subject_body(
            retained,
            "Actor" if qualified_subject_id.startswith("act_") else "Organization",
            qualified_subject_id,
            present=True,
        )
    typed = proposed_record_from_json(record_type=member.record_type, record_json=retained)
    if (
        current.accepted_json != _record_body(typed)
        or _record_body(accepted) != current.accepted_json
    ):
        raise ValueError("Approved prerequisite does not match its original typed record.")
    # Prior approval reviewer is not recorded directly on ProposedChange.
    # Match the exact existing approval activity; never infer from accepted ID.
    matching = [
        activity
        for activity in activities
        if activity.activity_type == APPROVED_ACTIVITY_TYPE
        and activity.input_ids == (current.id,)
        and activity.output_ids == (member.record_id,)
        and activity.occurred_at == current.updated_at
        and activity.id
        == deterministic_review_provenance_activity_id(
            proposed_change_id=current.id,
            activity_type=APPROVED_ACTIVITY_TYPE,
            reviewer=activity.agent or "",
        )
    ]
    if len(matching) != 1:
        raise ValueError("Approved prerequisite lacks its exact approval provenance.")
    return matching[0]


def review_request_intent(request: ReviewPatchPlanInput) -> dict[str, JsonValue]:
    """Only display and re-derived edit-origin revisions may change on rebase."""
    return cast(
        dict[str, JsonValue],
        request.model_dump(
            mode="json",
            exclude={
                "expected_revision_sha256": True,
                "edit": {"base_plan_revision_sha256": True},
            },
        ),
    )


def _relevant_review_plan_content(plan: ReviewPatchPlan) -> dict[str, JsonValue]:
    """Exact selected authority; do not normalize operations, evidence or reads."""
    return cast(
        dict[str, JsonValue],
        plan.model_dump(
            mode="json",
            exclude={
                "revision_sha256": True,
                "current_head_sha256": True,
                "request": {
                    "expected_revision_sha256": True,
                    "edit": {"base_plan_revision_sha256": True},
                },
            },
        ),
    )


class ReviewPatchRebaseVerification(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    reviewed_head_sha256: str
    reviewed_board_revision_sha256: str
    reviewed_plan_revision_sha256: str
    verified_head_sha256: str
    verified_board_revision_sha256: str
    verified_plan_revision_sha256: str
    verified_request: ReviewPatchPlanInput
    identical_relevant_content_sha256: str

    @model_validator(mode="after")
    def validate_rebase(self) -> Self:
        if (
            self.reviewed_head_sha256 == self.verified_head_sha256
            or self.reviewed_board_revision_sha256 == self.verified_board_revision_sha256
            or self.reviewed_plan_revision_sha256 == self.verified_plan_revision_sha256
            or self.verified_request.expected_revision_sha256 != self.verified_board_revision_sha256
        ):
            raise ValueError("Review rebase must bind a genuinely advanced accepted head.")
        return self


@dataclass(frozen=True)
class PreparedReviewPatch:
    plan: ReviewPatchPlan
    acceptances: tuple[PreparedProposedChangeAcceptance, ...]
    rebase: ReviewPatchRebaseVerification | None = None


def plan_review_patch(
    request: ReviewPatchPlanInput,
    ledger: ReviewPatchPlanLedger,
    archive: CommittedGraphArchive,
    validate_acceptance: ReviewPatchAcceptanceValidator,
) -> ReviewPatchPlan:
    return prepare_review_patch(request, ledger, archive, validate_acceptance).plan


def prepare_review_patch(
    request: ReviewPatchPlanInput,
    ledger: ReviewPatchPlanLedger,
    archive: CommittedGraphArchive,
    validate_acceptance: ReviewPatchAcceptanceValidator,
) -> PreparedReviewPatch:
    """Reopen the current board, select one exact proof, and prepare a dry run."""
    source = read_verified_review_source(request.ingestion_run_id, ledger, archive)
    return _prepare_review_patch_for_board(request, source, ledger, validate_acceptance)


def prepare_review_patch_for_commit(
    displayed_plan: ReviewPatchPlan,
    ledger: ReviewPatchPlanLedger,
    archive: CommittedGraphArchive,
    validate_acceptance: ReviewPatchAcceptanceValidator,
) -> PreparedReviewPatch:
    """Regenerate in the owning write transaction; allow only proven unrelated advance."""
    request = displayed_plan.request
    source = read_verified_review_source(request.ingestion_run_id, ledger, archive)
    board = source.board
    if board.revision_sha256 == request.expected_revision_sha256:
        prepared = _prepare_review_patch_for_board(request, source, ledger, validate_acceptance)
        if prepared.plan != displayed_plan:
            raise ValueError("Review patch plan changed; preview the exact new revision.")
        return prepared
    if (
        board.current_head_sha256 is None
        or board.current_head_sha256 == displayed_plan.current_head_sha256
    ):
        raise ValueError("Review patch board revision is stale; preview the exact new revision.")
    current_request = request.model_copy(update={"expected_revision_sha256": board.revision_sha256})
    try:
        prepared = _prepare_review_patch_for_board(
            current_request, source, ledger, validate_acceptance, rederive_edit_base=True
        )
    except ValueError as error:
        raise ValueError(f"Review patch board revision is stale: {error}") from error
    original_content = _relevant_review_plan_content(displayed_plan)
    if _relevant_review_plan_content(prepared.plan) != original_content:
        raise ValueError(
            "Review patch board revision is stale; selected proof, operations or reads changed."
        )
    return PreparedReviewPatch(
        prepared.plan,
        prepared.acceptances,
        ReviewPatchRebaseVerification(
            reviewed_head_sha256=displayed_plan.current_head_sha256,
            reviewed_board_revision_sha256=request.expected_revision_sha256,
            reviewed_plan_revision_sha256=displayed_plan.revision_sha256,
            verified_head_sha256=prepared.plan.current_head_sha256,
            verified_board_revision_sha256=prepared.plan.request.expected_revision_sha256,
            verified_plan_revision_sha256=prepared.plan.revision_sha256,
            verified_request=prepared.plan.request,
            identical_relevant_content_sha256=_sha(original_content),
        ),
    )


def review_proof_preflight_blockers(
    proof: ReviewPatchProof, root: ReviewPatchMember, dependencies: tuple[ReviewPatchMember, ...]
) -> tuple[str, ...]:
    """Only exact approved-dependency reuse may proceed to explicit preflight."""
    if root.review_status != ReviewStatus.PENDING or proof.status == "history":
        return ("selected_proof_not_pending",)
    approved = {
        f"dependency_approved:{member.proposal_id}"
        for member in dependencies
        if member.review_status == ReviewStatus.APPROVED
    }
    return tuple(sorted(set(proof.blocked_reasons) - approved))


def _prepare_review_patch_for_board(
    request: ReviewPatchPlanInput,
    source: VerifiedReviewSource,
    ledger: ReviewPatchPlanLedger,
    validate_acceptance: ReviewPatchAcceptanceValidator,
    *,
    rederive_edit_base: bool = False,
) -> PreparedReviewPatch:
    board = source.board
    if not request.reviewer.strip():
        raise ValueError("Review plan requires reviewer.")
    if request.canonical_predicate is not None and not request.canonical_predicate.strip():
        raise ValueError("Canonical predicate cannot be blank.")
    require_review_plan_timestamp(request)
    if board.revision_sha256 != request.expected_revision_sha256:
        raise ValueError("Review patch board revision is stale.")
    if board.current_head_sha256 is None:
        raise ValueError("Review patch needs an available current accepted graph head.")
    patch = next((item for item in board.patches if item.id == request.patch_id), None)
    if patch is None:
        raise ValueError("Review patch not found.")
    proof = next(
        (item for item in patch.proofs if item.proposal_id == request.proof_proposal_id), None
    )
    if proof is None or proof.status == "history":
        raise ValueError("Select an exact active source proof.")
    members = {member.proposal_id: member for member in board.members}
    root = members[proof.proposal_id]
    if root.review_status != ReviewStatus.PENDING:
        raise ValueError("Selected proof is no longer pending.")
    dependencies = tuple(members[proposal_id] for proposal_id in proof.dependency_proposal_ids)
    if review_proof_preflight_blockers(proof, root, dependencies):
        raise ValueError("Selected proof is held: " + ", ".join(proof.blocked_reasons))

    publication = VerifiedAssertionPublication(source, proof)

    def validate_selected(current: ProposedChange) -> None:
        validate_acceptance(
            current, verified_publication=publication if current.id == root.proposal_id else None
        )

    base_request = request.model_copy(update={"edit": None})
    original = _prepare_selected_review_patch(
        base_request, board, proof, root, dependencies, ledger, validate_selected
    )
    if request.edit is None:
        return original
    if rederive_edit_base:
        request = request.model_copy(
            update={
                "edit": request.edit.model_copy(
                    update={"base_plan_revision_sha256": original.plan.revision_sha256}
                )
            }
        )
    elif original.plan.revision_sha256 != request.edit.base_plan_revision_sha256:
        raise ValueError("Original review edit plan revision is stale.")
    assert request.edit is not None
    edits = resolve_review_patch_edits(
        request.edit,
        proof,
        root,
        dependencies,
        request.canonical_predicate,
        {
            operation.proposal_id: operation.accepted_record
            for operation in original.plan.operations
        },
    )
    return _prepare_selected_review_patch(
        request,
        board,
        proof,
        root,
        dependencies,
        ledger,
        validate_selected,
        edits=edits,
    )


def preview_review_patch_edit(
    displayed_plan: ReviewPatchPlan,
    edit: ReviewPatchEditInput,
    ledger: ReviewPatchPlanLedger,
    archive: CommittedGraphArchive,
    validate_acceptance: ReviewPatchAcceptanceValidator,
) -> ReviewPatchPlan:
    """Produce a new exact human revision; no proposal or accepted write."""
    displayed_plan = ReviewPatchPlan.model_validate_json(displayed_plan.model_dump_json())
    edit = ReviewPatchEditInput.model_validate_json(edit.model_dump_json())
    if displayed_plan.request.edit is not None:
        raise ValueError("Revise against the original displayed plan, not a prior edit draft.")
    if displayed_plan.revision_sha256 != edit.base_plan_revision_sha256:
        raise ValueError("Review edit requires the exact displayed original plan revision.")
    request = displayed_plan.request.model_copy(update={"edit": edit})
    return prepare_review_patch(request, ledger, archive, validate_acceptance).plan


def _prepare_selected_review_patch(
    request: ReviewPatchPlanInput,
    board: ReviewPatchBoard,
    proof: ReviewPatchProof,
    root: ReviewPatchMember,
    dependencies: tuple[ReviewPatchMember, ...],
    ledger: ReviewPatchPlanLedger,
    validate_acceptance: ProposalAcceptanceValidator,
    *,
    edits: ResolvedReviewPatchEdits | None = None,
) -> PreparedReviewPatch:
    if board.current_head_sha256 is None:
        raise ValueError("Review patch needs an available current accepted graph head.")
    overlay = _ApprovalReadOverlay(ledger)
    for record in board.accepted_context:
        record_id = record.get("id")
        if not isinstance(record_id, str) or record_id not in proof.accepted_context_record_ids:
            continue
        method = _CONTEXT_GETTERS.get(record_id.partition("_")[0])
        if method is None or _read_value(overlay.read(method, record_id)) != record:
            raise ValueError("Selected accepted context changed from its pinned version.")

    operations: list[ReviewPlanOperation] = []
    acceptances: list[PreparedProposedChangeAcceptance] = []
    source_relation = proof.source_relation
    event_attachment = next(
        (m for m in dependencies if m.proposal_id == proof.event_attachment_proposal_id), None
    )
    if proof.event_attachment_proposal_id is not None and event_attachment is None:
        raise ValueError("Optional Event attachment differs from the exact selected proof.")
    subject_id: str | None = None
    ordering = dict(edits.additional_order_dependencies) if edits else {}
    if source_relation is not None:
        body = root.proposed_body.get("record")
        if not isinstance(body, dict):
            raise ValueError("Qualified source relation lacks its exact proposed Assertion.")
        claim = proposed_record_from_json(record_type=root.record_type, record_json=body)
        if not isinstance(claim, ProposedAssertion):
            raise ValueError("Qualified source relation lacks its exact proposed Assertion.")
        subject_id = claim.subject_entity_id
        if event_attachment is not None:
            subject = next((m for m in dependencies if m.record_id == subject_id), None)
            if subject is not None:
                ordering[event_attachment.proposal_id] = subject.proposal_id
    connection = (
        QualifiedSourceConnection(
            source_relation,
            subject_id,
            event_attachment.record_id if event_attachment else None,
            proof.literal_object_source,
            proof.object_participants,
        )
        if source_relation is not None
        else None
    )
    for member in _ordered_members(root, dependencies, ordering):
        current = cast(
            ProposedChange | None, overlay.read("get_proposed_change", member.proposal_id)
        )
        if (
            current is None
            or current.review_status != member.review_status
            or current.updated_at != member.current_updated_at
            or current.proposed_json != member.proposed_body
            or _sha(current.proposed_json) != member.current_body_sha256
        ):
            raise ValueError("Selected member changed since source-qualified preview.")
        getter = _RECORD_GETTERS.get(member.record_type)
        if getter is None:
            raise ValueError("Selected record type has no acceptance preparation owner.")
        before = overlay.read(getter, member.record_id)
        before_sha = None if before is None else _sha(_read_value(before))
        # The exact original source publication has already been replayed
        # in this same snapshot for an edited plan. Reuse that result; the
        # human revision is separately checked against its retained proof and
        # the existing typed edit acceptance, never requalified by the model.
        if edits is None:
            validate_acceptance(current)
        if current.review_status == ReviewStatus.APPROVED and member != root:
            provenance = reuse_approved_dependency(
                member,
                current,
                before,
                cast(
                    tuple[ProvenanceActivity, ...],
                    overlay.read("list_provenance_activities_for_input", current.id),
                ),
                subject_id if member == event_attachment else None,
            )
            assert current.accepted_json is not None
            operation = ReviewPlanOperation(
                proposal_id=member.proposal_id,
                action="reuse_accepted",
                record_type=member.record_type,
                record_id=member.record_id,
                exact_proposed_body_sha256=member.proposed_body_sha256,
                current_proposed_body_sha256=member.current_body_sha256,
                current_review_status=current.review_status,
                current_updated_at=current.updated_at,
                record_before_sha256=before_sha,
                accepted_record=current.accepted_json,
                approval_provenance=provenance,
                proposed_transition=None,
            )
        elif current.review_status == ReviewStatus.PENDING:
            require_pending_record_absence(before)
            revised_body = edits.revised_bodies.get(member.proposal_id) if edits else None
            predicate = edits.canonical_predicate if edits else request.canonical_predicate
            carry_source = member == root or member == event_attachment
            review_input = ReviewProposedChangeInput(
                current.id,
                request.reviewer,
                request.reviewed_at,
                canonical_predicate=predicate if member == root else None,
                accepted_record_json=revised_body,
                qualified_connection=connection if carry_source else None,
            )
            prepared = (
                prepare_proposed_change_edit(
                    review_input, cast(ProposedChangeReviewLedger, overlay)
                )
                if revised_body is not None
                else prepare_proposed_change_approval(
                    review_input, cast(ProposedChangeReviewLedger, overlay)
                )
            )
            require_prepared_effect_absence(
                prepared,
                lambda id: overlay.read("get_provenance_activity", id),
                lambda id: overlay.read("get_assertion_evidence_link", id),
            )
            overlay.stage(prepared, member.record_type)
            acceptances.append(prepared)
            operation = ReviewPlanOperation(
                proposal_id=member.proposal_id,
                action="edit" if revised_body is not None else "approve",
                record_type=member.record_type,
                record_id=member.record_id,
                exact_proposed_body_sha256=member.proposed_body_sha256,
                current_proposed_body_sha256=member.current_body_sha256,
                current_review_status=current.review_status,
                current_updated_at=current.updated_at,
                record_before_sha256=before_sha,
                accepted_record=_record_body(prepared.accepted_record),
                approval_provenance=prepared.provenance_activity,
                proposed_transition=prepared.reviewed_change,
                evidence_links=prepared.evidence_links,
                superseded_assertion=_record_body(prepared.superseded_assertion)
                if prepared.superseded_assertion
                else None,
            )
        else:
            raise ValueError("Selected prerequisite is not safely actionable.")
        operations.append(operation)
    plan = ReviewPatchPlan(
        request=request,
        pinned_base_sha256=board.pinned_base_sha256,
        current_head_sha256=board.current_head_sha256,
        hp9_plan_sha256=board.hp9_plan_sha256,
        committed_delta_sha256s=board.committed_delta_sha256s,
        selected_proof=proof,
        operations=tuple(operations),
        read_preconditions=tuple(overlay.reads[key] for key in sorted(overlay.reads)),
    )
    return PreparedReviewPatch(plan, tuple(acceptances))
