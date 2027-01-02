"""Transport-independent source-root review commands and exact display DTOs."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Literal

from kotekomi_domain import ReviewStatus
from kotekomi_domain.models import CanonicalPredicate, JsonValue
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from kotekomi_application.committed_graph_delta import CommittedGraphArchive
from kotekomi_application.document_entity_reconciliation import ProposalEvidenceSelector
from kotekomi_application.graph_patch_review import (
    ReviewPatch,
    ReviewPatchAcceptanceValidator,
    ReviewPatchBoard,
    ReviewPatchMember,
    ReviewPatchProof,
    VerifiedReviewSource,
    build_review_patch_board,
    read_verified_review_source,
)
from kotekomi_application.graph_patch_review_commit import (
    ReviewPatchCommitInput,
    ReviewPatchCommitLedger,
    ReviewPatchDecisionReceipt,
    commit_held_review_patch,
    commit_review_patch,
)
from kotekomi_application.graph_patch_review_edits import (
    ReviewPatchEditChoices,
    ReviewPatchEditInput,
    review_patch_edit_choices,
)
from kotekomi_application.graph_patch_review_held import (
    HeldConstructionStage,
    HeldReviewPatchPlan,
    VerifiedHeldEventSource,
    has_exact_held_event_source,
    prepare_held_review_patch,
)
from kotekomi_application.graph_patch_review_plan import (
    ReviewPatchPlan,
    ReviewPatchPlanInput,
    plan_review_patch,
    preview_review_patch_edit,
    review_proof_preflight_blockers,
)
from kotekomi_application.held_event_construction import HeldEventChoices


class ReviewPatchRunInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    ingestion_run_id: str


class ReviewPatchShowInput(ReviewPatchRunInput):
    patch_id: str


class ReviewPatchWorkspaceInput(ReviewPatchRunInput):
    patch_id: str | None = None
    inspect_held_choices: bool = False


class ReviewPatchEditCommandInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    original_plan: ReviewPatchPlan
    edit: ReviewPatchEditInput


class ReviewPatchCommitCommandInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    displayed_plan: ReviewPatchPlan | HeldReviewPatchPlan
    decision: ReviewPatchCommitInput


class ReviewPatchProofChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    proof_proposal_id: str
    status: Literal["ready", "held", "history"]
    preflight_eligible: bool
    blocked_reasons: tuple[str, ...]
    edit_choices: ReviewPatchEditChoices | None
    canonical_predicate_suggestion: str | None


class ReviewPatchQueueItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    patch_id: str
    source_kind: str
    status: Literal["ready", "held", "history"]
    source_preview: str
    relation_label: str
    proof_count: int
    preflight_proof_ids: tuple[str, ...]


class ReviewPatchHeldChoiceStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    patch_id: str
    status: Literal["source_choices_available", "still_held", "not_checked"]
    hold_reason: str | None


class ReviewPatchHeldChoiceSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    revision_sha256: str
    checked: int
    available: int
    not_checked: int
    items: tuple[ReviewPatchHeldChoiceStatus, ...]


class ReviewPatchQueue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    ingestion_run_id: str
    revision_sha256: str
    current_head_sha256: str | None
    current_head_status: str
    member_counts: dict[str, int]
    patch_counts: dict[str, int]
    items: tuple[ReviewPatchQueueItem, ...]
    held_choice_summary: ReviewPatchHeldChoiceSummary | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class ReviewPatchView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    ingestion_run_id: str
    revision_sha256: str
    pinned_base_sha256: str
    current_head_sha256: str | None
    current_head_status: str
    patch: ReviewPatch
    members: tuple[ReviewPatchMember, ...]
    accepted_context: tuple[dict[str, JsonValue], ...]
    proof_choices: tuple[ReviewPatchProofChoice, ...]
    held_choices: HeldEventChoices | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class ReviewPatchNext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    ingestion_run_id: str
    revision_sha256: str
    selection: ReviewPatchView | None


class ReviewPatchWorkspace(BaseModel):
    """Slim queue and exact selection from a single verified board."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    queue: ReviewPatchQueue
    selection: ReviewPatchView | None


class ReviewPatchCommandFailure(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    code: Literal["not_found", "review_conflict", "storage_unavailable"]
    message: str


class ReviewPatchCommandError(ValueError):
    """Expected command failure; transports can render it without parsing messages."""

    def __init__(
        self, code: Literal["not_found", "review_conflict", "storage_unavailable"], message: str
    ) -> None:
        super().__init__(message)
        self.failure = ReviewPatchCommandFailure(code=code, message=message)


def _preflight_eligible(
    board: ReviewPatchBoard, proof: ReviewPatchProof, members: dict[str, ReviewPatchMember]
) -> bool:
    return board.current_head_sha256 is not None and not review_proof_preflight_blockers(
        proof,
        members[proof.proposal_id],
        tuple(members[pid] for pid in proof.dependency_proposal_ids),
    )


_CANONICAL_PREDICATE: TypeAdapter[str] = TypeAdapter(CanonicalPredicate)


def _source_label_spelling(root: ReviewPatchMember) -> str | None:
    """Offer only a valid spelling of the source relation, never an ontology mapping."""
    record = root.proposed_body.get("record")
    relation = record.get("relation_label") if isinstance(record, dict) else None
    if not isinstance(relation, str):
        return None
    try:
        return _CANONICAL_PREDICATE.validate_python("_".join(relation.lower().split()))
    except ValidationError:
        return None


def _proof_choices(
    board: ReviewPatchBoard, patch: ReviewPatch, members: dict[str, ReviewPatchMember]
) -> tuple[ReviewPatchProofChoice, ...]:
    choices: list[ReviewPatchProofChoice] = []
    for proof in patch.proofs:
        root = members[proof.proposal_id]
        dependencies = tuple(members[pid] for pid in proof.dependency_proposal_ids)
        eligible = _preflight_eligible(board, proof, members)
        choices.append(
            ReviewPatchProofChoice(
                proof_proposal_id=proof.proposal_id,
                status=proof.status,
                preflight_eligible=eligible,
                blocked_reasons=proof.blocked_reasons,
                canonical_predicate_suggestion=_source_label_spelling(root) if eligible else None,
                edit_choices=review_patch_edit_choices(proof, root, dependencies)
                if eligible
                else None,
            )
        )
    return tuple(choices)


def _show(
    board: ReviewPatchBoard, patch: ReviewPatch, members: dict[str, ReviewPatchMember]
) -> ReviewPatchView:
    wanted = {*patch.root_proposal_ids, *patch.dependency_proposal_ids}
    return ReviewPatchView(
        ingestion_run_id=board.ingestion_run_id,
        revision_sha256=board.revision_sha256,
        pinned_base_sha256=board.pinned_base_sha256,
        current_head_sha256=board.current_head_sha256,
        current_head_status=board.current_head_status,
        patch=patch,
        members=tuple(member for member in board.members if member.proposal_id in wanted),
        accepted_context=tuple(
            record
            for record in board.accepted_context
            if record.get("id") in patch.accepted_context_record_ids
        ),
        proof_choices=_proof_choices(board, patch, members),
    )


def _held_event_members(board: ReviewPatchBoard) -> tuple[ReviewPatchMember, ...]:
    return tuple(
        member
        for member in board.members
        if member.record_type == "Event"
        and member.disposition == "held"
        and member.review_status is ReviewStatus.PENDING
    )


def _held_event_view(
    board: ReviewPatchBoard,
    member: ReviewPatchMember,
    choices: Callable[[VerifiedHeldEventSource], HeldEventChoices] | None,
    source: VerifiedReviewSource | None,
) -> ReviewPatchView:
    selector = TypeAdapter(ProposalEvidenceSelector).validate_json(
        json.dumps(member.proposed_body.get("evidence"))
    )
    # The exact existing proposal id is the held item id. No qualified proof is manufactured.
    patch = ReviewPatch(
        id=member.proposal_id,
        source_kind="unqualified",
        status="held",
        root_proposal_ids=(member.proposal_id,),
        dependency_proposal_ids=(),
        accepted_context_record_ids=(),
        source_contexts=(selector,),
        proofs=(),
        blocked_reasons=(member.held_reason or "candidate_without_qualified_source_root",),
    )
    held = None
    if (
        choices is not None
        and source is not None
        and board.current_head_sha256 is not None
        and has_exact_held_event_source(member)
    ):
        if source.board is not board:
            raise ValueError("Held selection differs from its exact verified board.")
        held = choices(VerifiedHeldEventSource(source, member))
    return ReviewPatchView(
        ingestion_run_id=board.ingestion_run_id,
        revision_sha256=board.revision_sha256,
        pinned_base_sha256=board.pinned_base_sha256,
        current_head_sha256=board.current_head_sha256,
        current_head_status=board.current_head_status,
        patch=patch,
        members=(member,),
        accepted_context=(),
        proof_choices=(),
        held_choices=held,
    )


def _queue(board: ReviewPatchBoard) -> ReviewPatchQueue:
    members = {member.proposal_id: member for member in board.members}
    items: list[ReviewPatchQueueItem] = []
    for patch in board.patches:
        root = members[patch.root_proposal_ids[0]].proposed_body.get("record")
        relation = root.get("relation_label") if isinstance(root, dict) else None
        items.append(
            ReviewPatchQueueItem(
                patch_id=patch.id,
                source_kind=patch.source_kind,
                status=patch.status,
                source_preview=patch.source_contexts[0].exact_text[:120]
                if patch.source_contexts
                else "",
                relation_label=relation if isinstance(relation, str) else "",
                proof_count=len(patch.proofs),
                preflight_proof_ids=tuple(
                    proof.proposal_id
                    for proof in patch.proofs
                    if _preflight_eligible(board, proof, members)
                ),
            )
        )
    for member in _held_event_members(board):
        body = member.proposed_body
        record = body.get("record")
        evidence = body.get("evidence")
        name = record.get("name") if isinstance(record, dict) else None
        text = evidence.get("exact_text") if isinstance(evidence, dict) else None
        items.append(
            ReviewPatchQueueItem(
                patch_id=member.proposal_id,
                source_kind="unqualified",
                status="held",
                source_preview=text[:120] if isinstance(text, str) else "",
                relation_label=name if isinstance(name, str) else "",
                proof_count=0,
                preflight_proof_ids=(),
            )
        )
    return ReviewPatchQueue(
        ingestion_run_id=board.ingestion_run_id,
        revision_sha256=board.revision_sha256,
        current_head_sha256=board.current_head_sha256,
        current_head_status=board.current_head_status,
        member_counts=dict(Counter(member.disposition for member in board.members)),
        patch_counts=dict(Counter(patch.status for patch in board.patches)),
        items=tuple(items),
    )


def _selection(
    board: ReviewPatchBoard,
    patch_id: str | None,
    held_choices: Callable[[VerifiedHeldEventSource], HeldEventChoices] | None = None,
    source: VerifiedReviewSource | None = None,
) -> ReviewPatchView | None:
    members = {member.proposal_id: member for member in board.members}
    if patch_id is not None:
        selected = next((patch for patch in board.patches if patch.id == patch_id), None)
        if selected is None:
            held = next((m for m in _held_event_members(board) if m.proposal_id == patch_id), None)
            if held is not None:
                return _held_event_view(board, held, held_choices, source)
            raise ReviewPatchCommandError("not_found", "Review patch not found in this ingestion.")
    else:
        # A held variant with an approved dependency needs explicit preflight.
        selected = next(
            (
                patch
                for patch in board.patches
                if any(_preflight_eligible(board, proof, members) for proof in patch.proofs)
            ),
            None,
        )
    return _show(board, selected, members) if selected is not None else None


type HeldChoicesBatch = Callable[
    [tuple[VerifiedHeldEventSource, ...]], Iterable[tuple[str, HeldEventChoices]]
]


def _held_choice_summary(
    source: VerifiedReviewSource,
    selected_patch_id: str | None,
    batch: HeldChoicesBatch | None,
) -> tuple[ReviewPatchHeldChoiceSummary, HeldEventChoices | None]:
    members = _held_event_members(source.board)
    exact = {
        member.proposal_id: VerifiedHeldEventSource(source, member)
        for member in members
        if source.board.current_head_sha256 is not None and has_exact_held_event_source(member)
    }
    remaining = dict(exact)
    results: dict[str, ReviewPatchHeldChoiceStatus] = {}
    selected = None
    if exact:
        if batch is None:
            raise ValueError("Held source choice scan is unavailable.")
        for root, choices in batch(tuple(exact.values())):
            bound = remaining.pop(root, None)
            if bound is None or choices.event_id != bound.event_id:
                raise ValueError("Held choice scan differs from its exact source roots.")
            results[root] = ReviewPatchHeldChoiceStatus(
                patch_id=root,
                status="source_choices_available" if choices.supported else "still_held",
                hold_reason=choices.hold_reason,
            )
            if root == selected_patch_id:
                selected = choices
        if remaining:
            raise ValueError("Held choice scan did not cover every exact source root.")
    summary = ReviewPatchHeldChoiceSummary(
        revision_sha256=source.board.revision_sha256,
        checked=len(results),
        available=sum(item.status == "source_choices_available" for item in results.values()),
        not_checked=len(members) - len(results),
        items=tuple(
            results.get(member.proposal_id)
            or ReviewPatchHeldChoiceStatus(
                patch_id=member.proposal_id,
                status="not_checked",
                hold_reason=member.held_reason or "Exact current source is unavailable.",
            )
            for member in members
        ),
    )
    return summary, selected


@dataclass(frozen=True)
class ReviewPatchCommandSession:
    ledger: ReviewPatchCommitLedger
    validate_acceptance: ReviewPatchAcceptanceValidator
    held_stage: HeldConstructionStage | None = None
    held_preview: Callable[[], AbstractContextManager[None]] | None = None
    held_choices: Callable[[VerifiedHeldEventSource], HeldEventChoices] | None = None
    held_choices_batch: HeldChoicesBatch | None = None


type ReviewPatchSessionFactory = Callable[[bool], AbstractContextManager[ReviewPatchCommandSession]]


class ReviewPatchCommandService:
    """One typed command surface; the injected session owns the actual transaction."""

    def __init__(self, session: ReviewPatchSessionFactory, archive: CommittedGraphArchive) -> None:
        self._session = session
        self._archive = archive

    def _run[T](self, write: bool, operation: Callable[[ReviewPatchCommandSession], T]) -> T:
        try:
            with self._session(write) as session:
                return operation(session)
        except ReviewPatchCommandError:
            raise
        except ValueError as error:
            raise ReviewPatchCommandError("review_conflict", str(error)) from error
        except OSError as error:
            raise ReviewPatchCommandError("storage_unavailable", str(error)) from error

    def board(self, request: ReviewPatchRunInput) -> ReviewPatchBoard:
        return self._run(
            False,
            lambda session: build_review_patch_board(
                request.ingestion_run_id, session.ledger, self._archive
            ),
        )

    def list(self, request: ReviewPatchRunInput) -> ReviewPatchQueue:
        return _queue(self.board(request))

    def show(self, request: ReviewPatchShowInput) -> ReviewPatchView:
        def select(session: ReviewPatchCommandSession) -> ReviewPatchView:
            source = read_verified_review_source(
                request.ingestion_run_id, session.ledger, self._archive
            )
            selected = _selection(source.board, request.patch_id, session.held_choices, source)
            assert selected is not None
            return selected

        return self._run(False, select)

    def next(self, request: ReviewPatchRunInput) -> ReviewPatchNext:
        board = self.board(request)
        return ReviewPatchNext(
            ingestion_run_id=board.ingestion_run_id,
            revision_sha256=board.revision_sha256,
            selection=_selection(board, None),
        )

    def workspace(self, request: ReviewPatchWorkspaceInput) -> ReviewPatchWorkspace:
        def workspace(session: ReviewPatchCommandSession) -> ReviewPatchWorkspace:
            source = read_verified_review_source(
                request.ingestion_run_id, session.ledger, self._archive
            )
            queue = _queue(source.board)
            choices = session.held_choices
            if request.inspect_held_choices:
                summary, selected = _held_choice_summary(
                    source, request.patch_id, session.held_choices_batch
                )
                queue = queue.model_copy(update={"held_choice_summary": summary})

                def scanned_choice(held: VerifiedHeldEventSource) -> HeldEventChoices:
                    if selected is None or held.member.proposal_id != request.patch_id:
                        raise ValueError("Selected held choice differs from its exact scan.")
                    return selected

                choices = scanned_choice
            return ReviewPatchWorkspace(
                queue=queue,
                selection=_selection(source.board, request.patch_id, choices, source),
            )

        return self._run(False, workspace)

    def plan(self, request: ReviewPatchPlanInput) -> ReviewPatchPlan:
        if request.held_choice is not None:
            raise ReviewPatchCommandError("review_conflict", "Use explicit held construction.")
        return self._run(
            False,
            lambda session: plan_review_patch(
                request, session.ledger, self._archive, session.validate_acceptance
            ),
        )

    def plan_held(self, request: ReviewPatchPlanInput) -> HeldReviewPatchPlan:
        def plan(session: ReviewPatchCommandSession) -> HeldReviewPatchPlan:
            if (
                request.held_choice is None
                or session.held_stage is None
                or session.held_preview is None
            ):
                raise ValueError("Held manual construction is unavailable.")
            with session.held_preview():
                return prepare_held_review_patch(
                    request,
                    session.ledger,
                    self._archive,
                    session.validate_acceptance,
                    session.held_stage,
                )

        return self._run(False, plan)

    def edit(self, request: ReviewPatchEditCommandInput) -> ReviewPatchPlan:
        return self._run(
            False,
            lambda session: preview_review_patch_edit(
                request.original_plan,
                request.edit,
                session.ledger,
                self._archive,
                session.validate_acceptance,
            ),
        )

    def commit(self, request: ReviewPatchCommitCommandInput) -> ReviewPatchDecisionReceipt:
        def commit(session: ReviewPatchCommandSession) -> ReviewPatchDecisionReceipt:
            if isinstance(request.displayed_plan, HeldReviewPatchPlan):
                if session.held_stage is None or session.held_preview is None:
                    raise ValueError("Held manual construction is unavailable.")
                return commit_held_review_patch(
                    request.decision,
                    request.displayed_plan,
                    session.ledger,
                    self._archive,
                    session.validate_acceptance,
                    session.held_stage,
                    session.held_preview,
                )
            return commit_review_patch(
                request.decision,
                request.displayed_plan,
                session.ledger,
                self._archive,
                session.validate_acceptance,
            )

        return self._run(True, commit)
