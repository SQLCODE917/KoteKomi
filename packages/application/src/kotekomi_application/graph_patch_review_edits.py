"""Typed human revisions supported by an unchanged, exact source-root proof."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Self

from kotekomi_domain import ReviewStatus
from kotekomi_domain.models import JsonValue
from pydantic import BaseModel, ConfigDict, Field, model_validator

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
    clear_canonical_predicate: bool = Field(default=False, exclude_if=lambda value: not value)
    labels: tuple[ReviewLabelEdit, ...] = ()
    subject_connection: ReviewSubjectConnectionEdit | None = None
    remove_proposal_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_edit(self) -> Self:
        if not self.reason.strip():
            raise ValueError("Human patch edit requires a reason.")
        if len({label.proposal_id for label in self.labels}) != len(self.labels):
            raise ValueError("One exact label edit per selected member.")
        if self.clear_canonical_predicate and self.canonical_predicate is not None:
            raise ValueError("Cannot set and clear a canonical predicate together.")
        if self.canonical_predicate is not None and not self.canonical_predicate.strip():
            raise ValueError("Human canonical predicate cannot be blank.")
        return self


@dataclass(frozen=True)
class ResolvedReviewPatchEdits:
    revised_bodies: dict[str, dict[str, JsonValue]]
    additional_order_dependencies: dict[str, str]
    canonical_predicate: str | None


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


def _label_edit_names(member: ReviewPatchMember) -> set[str]:
    if (
        member.record_type not in {"Actor", "Organization"}
        or member.review_status != ReviewStatus.PENDING
    ):
        return set()
    return _exact_source_labels(member)


def _bound_subject_connection(
    proof: ReviewPatchProof, root: ReviewPatchMember, dependencies: tuple[ReviewPatchMember, ...]
) -> tuple[ReviewPatchMember, ReviewPatchMember] | None:
    neighborhood = proof.neighborhood
    if not isinstance(
        neighborhood, (QualifiedEventNeighborhood, QualifiedAuthoredQuoteNeighborhood)
    ):
        return None
    events = [member for member in dependencies if member.record_type == "Event"]
    subjects = [
        member
        for member in dependencies
        if member.record_type in {"Actor", "Organization"}
        and _record(root).get("subject_entity_id") == member.record_id
    ]
    if len(events) != 1 or len(subjects) != 1:
        return None
    event, subject = events[0], subjects[0]
    if (
        event.review_status != ReviewStatus.PENDING
        or event.proposal_id not in proof.dependency_proposal_ids
        or subject.proposal_id not in proof.dependency_proposal_ids
    ):
        return None
    if isinstance(neighborhood, QualifiedAuthoredQuoteNeighborhood) and (
        neighborhood.event_proposal_id not in event.parent_proposal_ids
        or neighborhood.subject_proposal_id not in subject.parent_proposal_ids
    ):
        return None
    return event, subject


def _participant_field(subject: ReviewPatchMember) -> str:
    return _participant_field_for_type(subject.record_type)


def _participant_field_for_type(record_type: str) -> str:
    if record_type not in {"Actor", "Organization"}:
        raise ValueError("Event participant must be a typed Actor or Organization.")
    return "participant_actor_ids" if record_type == "Actor" else "participant_organization_ids"


def reviewed_event_subject_body(
    original: dict[str, JsonValue], subject_record_type: str, subject_id: str, *, present: bool
) -> dict[str, JsonValue]:
    """Change only the explicit typed subject participant after its source owner validates it."""
    field = _participant_field_for_type(subject_record_type)
    participants = original.get(field)
    if not isinstance(participants, list):
        raise ValueError("Selected Event has no typed participant field.")
    if not present and subject_id in participants:
        raise ValueError("Cannot remove a retained source subject connection; recompose it.")
    revised = list(participants)
    if present and subject_id not in participants:
        revised.append(subject_id)
    return {**original, field: revised}


class ReviewPatchEditChoices(BaseModel):
    """Exactly the currently supported source-backed edit options, not decisions."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    canonical_predicate_mapping: bool
    labels: tuple[ReviewLabelEdit, ...]
    subject_connection: ReviewSubjectConnectionEdit | None


def review_patch_edit_choices(
    proof: ReviewPatchProof, root: ReviewPatchMember, dependencies: tuple[ReviewPatchMember, ...]
) -> ReviewPatchEditChoices:
    labels = tuple(
        ReviewLabelEdit(proposal_id=member.proposal_id, name=name)
        for member in dependencies
        for name in sorted(_label_edit_names(member))
        if name != _record(member).get("name")
    )
    connection = None
    bound = _bound_subject_connection(proof, root, dependencies)
    if bound is not None:
        event, subject = bound
        participants = _record(event).get(_participant_field(subject))
        if isinstance(participants, list) and subject.record_id not in participants:
            connection = ReviewSubjectConnectionEdit(
                event_proposal_id=event.proposal_id,
                subject_proposal_id=subject.proposal_id,
                present=True,
            )
    return ReviewPatchEditChoices(
        canonical_predicate_mapping=True, labels=labels, subject_connection=connection
    )


def resolve_review_patch_edits(
    edit: ReviewPatchEditInput,
    proof: ReviewPatchProof,
    root: ReviewPatchMember,
    dependencies: tuple[ReviewPatchMember, ...],
    original_predicate: str | None,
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
        if member is None or label.name not in _label_edit_names(member):
            raise ValueError("Label correction needs a pending member's exact source name.")
        original = original_accepted_bodies[member.proposal_id]
        if label.name != original.get("name"):
            bodies[member.proposal_id] = {**original, "name": label.name}
    predicate = (
        None if edit.clear_canonical_predicate else edit.canonical_predicate or original_predicate
    )
    if predicate != original_predicate:
        # Original prepared approval is preview-only, never accepted provenance.
        # Keep its exact proposition and evidence, but let edit acceptance record
        # the human mapping under its own actual review provenance.
        body = original_accepted_bodies[root.proposal_id]
        revised = {**body, "provenance_activity_ids": []}
        if predicate is None:
            revised.pop("predicate", None)
        else:
            revised["predicate"] = predicate
        bodies[root.proposal_id] = revised
    if edit.subject_connection is not None:
        connection = edit.subject_connection
        bound = _bound_subject_connection(proof, root, dependencies)
        if bound is None:
            raise ValueError(
                "Connection requires the exact source-qualified Event and its bound subject."
            )
        event, subject = bound
        if (event.proposal_id, subject.proposal_id) != (
            connection.event_proposal_id,
            connection.subject_proposal_id,
        ):
            raise ValueError(
                "Connection requires the exact source-qualified Event and its bound subject."
            )
        original = original_accepted_bodies[event.proposal_id]
        revised = reviewed_event_subject_body(
            original, subject.record_type, subject.record_id, present=connection.present
        )
        if connection.present:
            ordering[event.proposal_id] = subject.proposal_id
        if revised != original:
            bodies[event.proposal_id] = revised
    if not bodies:
        raise ValueError("No material supported edit; retain or reject the original plan.")
    return ResolvedReviewPatchEdits(bodies, ordering, predicate)
