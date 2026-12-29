"""Typed human revisions supported by an unchanged, exact source-root proof."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Self

from kotekomi_domain import ReviewStatus
from kotekomi_domain.models import JsonValue
from pydantic import BaseModel, ConfigDict, model_validator

from kotekomi_application.committed_graph_delta import (
    QualifiedAuthoredQuoteNeighborhood,
    QualifiedEventNeighborhood,
)
from kotekomi_application.graph_patch_review import ReviewPatchMember, ReviewPatchProof


class ReviewLabelEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    proposal_id: str
    name: str


class ReviewSubjectConnectionEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    event_proposal_id: str
    subject_proposal_id: str
    present: bool


class ReviewPatchEditInput(BaseModel):
    """Complete desired edit relative to the exact original displayed plan."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    base_plan_revision_sha256: str
    reason: str
    canonical_predicate: str | None = None
    labels: tuple[ReviewLabelEdit, ...] = ()
    subject_connection: ReviewSubjectConnectionEdit | None = None
    remove_proposal_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_edit(self) -> Self:
        if not self.reason.strip():
            raise ValueError("Human patch edit requires a reason.")
        if len({label.proposal_id for label in self.labels}) != len(self.labels):
            raise ValueError("One exact label edit per selected member.")
        if self.canonical_predicate is not None and not self.canonical_predicate.strip():
            raise ValueError("Human canonical predicate cannot be blank.")
        return self


@dataclass(frozen=True)
class ResolvedReviewPatchEdits:
    revised_bodies: dict[str, dict[str, JsonValue]]
    additional_order_dependencies: dict[str, str]
    canonical_predicate: str


def _record(member: ReviewPatchMember) -> dict[str, JsonValue]:
    record = member.proposed_body.get("record")
    if not isinstance(record, dict):
        raise ValueError("Selected edit member lacks an exact typed source record.")
    return record


def _exact_source_labels(member: ReviewPatchMember) -> set[str]:
    source_labels: set[str] = set()
    evidence = member.proposed_body.get("evidence")
    if isinstance(evidence, dict) and isinstance(text := evidence.get("exact_text"), str):
        source_labels.add(text)
    reconciliation = member.proposed_body.get("identity_reconciliation")
    if isinstance(reconciliation, dict):
        mentions = reconciliation.get("mention_evidence")
        if isinstance(mentions, list):
            for selector in mentions:
                if isinstance(selector, dict) and isinstance(
                    text := selector.get("exact_text"), str
                ):
                    source_labels.add(text)
    return source_labels


def resolve_review_patch_edits(
    edit: ReviewPatchEditInput,
    proof: ReviewPatchProof,
    root: ReviewPatchMember,
    dependencies: tuple[ReviewPatchMember, ...],
    original_predicate: str,
    original_accepted_bodies: dict[str, dict[str, JsonValue]],
) -> ResolvedReviewPatchEdits:
    """Permit only typed changes supported by the exact retained source and closure.

    The old qualification remains an original source witness, not a model
    judgment of any edited proposition or a new identity assignment.
    """
    selected = {member.proposal_id: member for member in (root, *dependencies)}
    if edit.remove_proposal_ids:
        if not set(edit.remove_proposal_ids) <= selected.keys():
            raise ValueError("Cannot remove a foreign candidate operation.")
        raise ValueError(
            "Cannot remove selected proof or required prerequisite; reject the proof instead."
        )
    bodies: dict[str, dict[str, JsonValue]] = {}
    ordering: dict[str, str] = {}
    for label in edit.labels:
        member = selected.get(label.proposal_id)
        if (
            member is None
            or member.record_type not in {"Actor", "Organization"}
            or member.review_status != ReviewStatus.PENDING
            or label.name not in _exact_source_labels(member)
        ):
            raise ValueError("Label correction needs a pending member's exact source name.")
        original = original_accepted_bodies[member.proposal_id]
        if label.name != original.get("name"):
            bodies[member.proposal_id] = {**original, "name": label.name}
    predicate = edit.canonical_predicate or original_predicate
    if predicate != original_predicate:
        # Original prepared approval is preview-only, never accepted provenance.
        # Keep its exact proposition and evidence, but let edit acceptance record
        # the human mapping under its own actual review provenance.
        body = original_accepted_bodies[root.proposal_id]
        bodies[root.proposal_id] = {**body, "predicate": predicate, "provenance_activity_ids": []}
    if edit.subject_connection is not None:
        connection = edit.subject_connection
        event = selected.get(connection.event_proposal_id)
        subject = selected.get(connection.subject_proposal_id)
        neighborhood = proof.neighborhood
        if (
            event is None
            or event.record_type != "Event"
            or event.review_status != ReviewStatus.PENDING
            or subject is None
            or subject.record_type not in {"Actor", "Organization"}
            or event.proposal_id not in proof.dependency_proposal_ids
            or subject.proposal_id not in proof.dependency_proposal_ids
            or _record(root).get("subject_entity_id") != subject.record_id
            or not isinstance(
                neighborhood, (QualifiedEventNeighborhood, QualifiedAuthoredQuoteNeighborhood)
            )
            or sum(member.record_type == "Event" for member in dependencies) != 1
        ):
            raise ValueError(
                "Connection requires the exact source-qualified Event and its bound subject."
            )
        if isinstance(neighborhood, QualifiedAuthoredQuoteNeighborhood) and (
            neighborhood.event_proposal_id not in event.parent_proposal_ids
            or neighborhood.subject_proposal_id not in subject.parent_proposal_ids
        ):
            raise ValueError("Connection does not match exact authored quote source parents.")
        field = (
            "participant_actor_ids"
            if subject.record_type == "Actor"
            else "participant_organization_ids"
        )
        original = original_accepted_bodies[event.proposal_id]
        participants = original.get(field)
        if not isinstance(participants, list):
            raise ValueError("Selected Event has no typed participant field.")
        if not connection.present and subject.record_id in participants:
            raise ValueError("Cannot remove a retained source subject connection; recompose it.")
        revised = [value for value in participants if value != subject.record_id]
        if connection.present:
            revised = (
                [*participants]
                if subject.record_id in participants
                else [*participants, subject.record_id]
            )
            ordering[event.proposal_id] = subject.proposal_id
        # This is an optional Event participant connection; the root Assertion
        # and all its required source proof dependencies remain intact.
        if revised != participants:
            bodies[event.proposal_id] = {**original, field: revised}
    if not bodies:
        raise ValueError("No material supported edit; retain or reject the original plan.")
    return ResolvedReviewPatchEdits(bodies, ordering, predicate)
