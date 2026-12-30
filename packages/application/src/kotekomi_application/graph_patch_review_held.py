"""An explicit human construction over one exact held final HP9 Event."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Self

from kotekomi_domain import Actor, Assertion, Event, ReviewStatus
from pydantic import BaseModel, ConfigDict, model_validator

from kotekomi_application.committed_graph_delta import CommittedGraphArchive
from kotekomi_application.graph_patch_review import (
    ReviewPatchAcceptanceValidator,
    ReviewPatchBoard,
    ReviewPatchLedger,
    ReviewPatchMember,
    VerifiedReviewSource,
    _sha,  # pyright: ignore[reportPrivateUsage]
    read_verified_review_source,
)
from kotekomi_application.graph_patch_review_edits import reviewed_event_subject_body
from kotekomi_application.graph_patch_review_plan import (
    ReviewPatchPlanInput,
    ReviewPatchPlanLedger,
    require_review_plan_timestamp,
)
from kotekomi_application.held_event_construction import HeldEventConstruction
from kotekomi_application.hybrid_event_semantics import source_grounded_event_record_id
from kotekomi_application.ingestion_inspection import ParagraphInput
from kotekomi_application.ingestion_inspection_reader import (
    InspectParagraphInput,
    load_inspection_paragraph,
)
from kotekomi_application.proposed_change_review import (
    PreparedProposedChangeAcceptance,
    ReviewProposedChangeInput,
    prepare_proposed_change_approval,
    prepare_proposed_change_edit,
    require_pending_record_absence,
    require_prepared_effect_absence,
)


def held_event_id(member: ReviewPatchMember) -> str:
    lineage = member.proposed_body.get("hybrid_lineage")
    event_id = lineage.get("source_grounded_event_id") if isinstance(lineage, dict) else None
    if (
        not isinstance(event_id, str)
        or source_grounded_event_record_id(event_id) != member.record_id
    ):
        raise ValueError("Held Event lacks an exact retained source Event identity.")
    return event_id


def has_exact_held_event_source(member: ReviewPatchMember) -> bool:
    """The ordinary held route is one unchanged Event and one exact receipt."""
    return (
        member.record_type == "Event"
        and member.disposition == "held"
        and member.review_status is ReviewStatus.PENDING
        and member.current_body_sha256 == member.proposed_body_sha256
        and len(member.parent_proposal_ids) == 1
        and len(member.source_receipt_ids) == 1
    )


@dataclass(frozen=True)
class VerifiedHeldEventSource:
    """One exact held source in the board's already verified, owned command."""

    source: VerifiedReviewSource
    member: ReviewPatchMember

    @property
    def event_id(self) -> str:
        return held_event_id(self.member)

    def load_paragraph(
        self, ledger: ReviewPatchLedger, *, state_root: str, archive_root: str | None
    ) -> ParagraphInput:
        error = "Verified held Event source differs from its exact selected receipt."
        if (
            ledger is not self.source.ledger
            or self.member not in self.source.board.members
            or not has_exact_held_event_source(self.member)
        ):
            raise ValueError(error)
        self.source.verify_retained_pins()
        bindings = tuple(
            (checkpoint, validated)
            for checkpoint, validated in self.source.bindings
            if checkpoint.receipt_id == self.member.source_receipt_ids[0]
        )
        if len(bindings) != 1:
            raise ValueError(error)
        ((checkpoint, validated),) = bindings
        # Recheck the selected paragraph through the same cold source owner,
        # including its lower source/model evidence. The preceding board read
        # established the other paragraphs in this command, not across requests.
        paragraph = load_inspection_paragraph(
            InspectParagraphInput(
                ingestion_run_id=self.source.run.id,
                paragraph_node_id=checkpoint.paragraph_node_id,
                state_root=state_root,
                archive_root=archive_root,
            ),
            ledger,
            self.source.archive,
        )
        if (
            paragraph.context is None
            or paragraph.context.ingestion_run_id != self.source.run.id
            or paragraph.context.receipt_id != checkpoint.receipt_id
            or paragraph.context.policy_manifest_id != self.source.manifest_id
            or paragraph.context.coverage_report_id != self.source.coverage_id
            or paragraph.ordinal != checkpoint.ordinal
            or paragraph.paragraph_node_id != checkpoint.paragraph_node_id
            or paragraph.node_start_char != validated.node.start_char
            or paragraph.representation_id != validated.receipt.representation_id
            or paragraph.text != validated.source_text
        ):
            raise ValueError(error)
        return paragraph


type HeldConstructionStage = Callable[
    [ReviewPatchPlanInput, VerifiedHeldEventSource], HeldEventConstruction
]


def selected_held_event(
    board: ReviewPatchBoard, request: ReviewPatchPlanInput
) -> ReviewPatchMember:
    member = next((m for m in board.members if m.proposal_id == request.proof_proposal_id), None)
    if (
        board.ingestion_run_id != request.ingestion_run_id
        or board.revision_sha256 != request.expected_revision_sha256
        or board.current_head_sha256 is None
        or request.patch_id != request.proof_proposal_id
        or request.held_choice is None
        or member is None
        or not has_exact_held_event_source(member)
    ):
        raise ValueError("Held Event no longer matches the selected exact HP9 board revision.")
    held_event_id(member)
    return member


class HeldReviewPatchPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    revision_sha256: str = ""
    request: ReviewPatchPlanInput
    pinned_base_sha256: str
    current_head_sha256: str
    hp9_plan_sha256: str
    committed_delta_sha256s: tuple[str, ...]
    selected_member: ReviewPatchMember
    construction: HeldEventConstruction
    prepared_event: PreparedProposedChangeAcceptance

    @model_validator(mode="after")
    def validate_revision(self) -> Self:
        choice = self.request.held_choice
        if (
            choice is None
            or self.request.patch_id != self.selected_member.proposal_id
            or self.request.proof_proposal_id != self.selected_member.proposal_id
            or self.construction.packet_sha256 != choice.packet_sha256
            or self.construction.decision != choice.decision
            or self.construction.review.reviewed_subject_reference_id
            != choice.decision.subject_reference_choice_id
            or self.construction.review.reviewed_object_title_id
            != choice.decision.object_title_choice_id
            or self.construction.review.event_id != held_event_id(self.selected_member)
            or self.prepared_event.reviewed_change.id != self.selected_member.proposal_id
            or not isinstance(self.prepared_event.accepted_record, Event)
            or self.prepared_event.accepted_record.id != self.selected_member.record_id
            or not isinstance(self.construction.prepared_assertion.accepted_record, Assertion)
        ):
            raise ValueError("Held plan differs from the exact displayed human construction.")
        digest = _sha(self.model_dump(mode="json", exclude={"revision_sha256"}))
        if self.revision_sha256 and self.revision_sha256 != digest:
            raise ValueError("Held plan revision differs from exact content.")
        object.__setattr__(self, "revision_sha256", digest)
        return self


def prepare_held_review_patch(
    request: ReviewPatchPlanInput,
    ledger: ReviewPatchPlanLedger,
    archive: CommittedGraphArchive,
    validate_acceptance: ReviewPatchAcceptanceValidator,
    stage: HeldConstructionStage,
) -> HeldReviewPatchPlan:
    """Revalidate exact retained HP9 and stage only the explicitly selected human meaning.

    Caller owns the transaction; preview must roll this work back, while commit
    repeats the exact same preparation and verifies displayed bytes.
    """
    require_review_plan_timestamp(request)
    source = read_verified_review_source(request.ingestion_run_id, ledger, archive)
    board = source.board
    member = selected_held_event(board, request)
    assert board.current_head_sha256 is not None
    require_pending_record_absence(ledger.get_event(member.record_id))
    construction = stage(request, VerifiedHeldEventSource(source, member))
    if (
        construction.review.source_id != construction.assertion_proposal.source_id
        or construction.review.document_id != construction.assertion_proposal.document_id
        or construction.review.event_id != held_event_id(member)
        or construction.composition.assertion is None
        or construction.composition.assertion.subject_entity_id != construction.identity.id
    ):
        raise ValueError("Held Event and explicit composed subject do not match.")
    current = ledger.get_proposed_change(member.proposal_id)
    if (
        current is None
        or current.proposed_json != member.current_body
        or current.updated_at != member.current_updated_at
        or current.review_status is not ReviewStatus.PENDING
        or (current.source_id, current.document_id)
        != (construction.review.source_id, construction.review.document_id)
    ):
        raise ValueError("Held Event changed while preparing the reviewed construction.")
    original = prepare_proposed_change_approval(
        ReviewProposedChangeInput(
            member.proposal_id,
            request.reviewer,
            request.reviewed_at,
            validate_acceptance=validate_acceptance,
        ),
        ledger,
    ).accepted_record
    if (
        not isinstance(original, Event)
        or original.participant_actor_ids
        or original.participant_organization_ids
    ):
        raise ValueError("Held Event is not an unchanged source Event without participants.")
    revised = reviewed_event_subject_body(
        original.model_dump(mode="json"),
        "Actor" if isinstance(construction.identity, Actor) else "Organization",
        construction.identity.id,
        present=True,
    )
    prepared_event = prepare_proposed_change_edit(
        ReviewProposedChangeInput(
            member.proposal_id,
            request.reviewer,
            request.reviewed_at,
            accepted_record_json=revised,
            validate_acceptance=validate_acceptance,
        ),
        ledger,
    )
    require_prepared_effect_absence(
        prepared_event, ledger.get_provenance_activity, ledger.get_assertion_evidence_link
    )
    return HeldReviewPatchPlan(
        request=request,
        pinned_base_sha256=board.pinned_base_sha256,
        current_head_sha256=board.current_head_sha256,
        hp9_plan_sha256=board.hp9_plan_sha256,
        committed_delta_sha256s=board.committed_delta_sha256s,
        selected_member=member,
        construction=construction,
        prepared_event=prepared_event,
    )
