"""Identity-occurrence proposal and acceptance (R20 first increment).

The proposal use case emits a pending ``ProposedChange`` that names one identity
decision and one exact source occurrence. The acceptance use case validates the
identity, the replayable ``EvidenceTarget``, the occurrence association, and a
``ProvenanceActivity`` together, then commits all of them or nothing.

A grounding candidate never becomes an accepted reference directly. A ``nil``,
ineligible, or ambiguous candidate produces a typed hold and no proposal.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal, Protocol, Self

from kotekomi_domain import (
    Actor,
    EvidenceTarget,
    IdentityOccurrence,
    IdentityOccurrenceKind,
    Organization,
    ProposedChange,
    ProvenanceActivity,
    ReviewStatus,
    canonical_evidence_target_digest,
)
from kotekomi_domain.models import JsonValue
from pydantic import BaseModel, ConfigDict, model_validator

from kotekomi_application.context_planning import PARAGRAPH_SEGMENT_V2, paragraph_source_segments
from kotekomi_application.evidence_targets import EvidenceTargetStore, ensure_evidence_target
from kotekomi_application.hybrid_entity_grounding import (
    EntityGroundingEligibilityStatus,
    EntityLinkCandidate,
    HybridEntityGroundingPreview,
    LinkedEntityClassEvidence,
    MentionTypeEvidence,
    TypeConsistency,
    type_consistency,
)
from kotekomi_application.source_ranges import SourceRange

_RECORD_TYPE = "IdentityOccurrence"
_SOURCE_LOCAL_ACTOR = "operator_source_local_actor"
IDENTITY_OCCURRENCE_NORMALIZATION_POLICY = "utf8_identity_v1"


class IdentityOccurrenceHoldReason(StrEnum):
    """Typed reason an identity occurrence cannot be proposed."""

    CANDIDATE_NOT_ACCEPTABLE = "candidate_not_acceptable"
    INVALID_EXISTING_IDENTITY = "invalid_existing_identity"
    OCCURRENCE_CONFLICT = "occurrence_conflict"
    IDENTITY_KIND_MISMATCH = "identity_kind_mismatch"
    EVIDENCE_UNREPLAYABLE = "evidence_unreplayable"


class IdentityOccurrenceHold(ValueError):
    """One typed hold that blocks an identity-occurrence proposal or acceptance."""

    def __init__(self, reason: IdentityOccurrenceHoldReason, detail: str) -> None:
        super().__init__(f"Identity occurrence hold: {reason.value}: {detail}")
        self.reason = reason


class IdentityOccurrenceReadLedger(Protocol):
    """The current accepted identity and exact source authority, without writes."""

    def get_evidence_target(self, record_id: str) -> EvidenceTarget | None: ...
    def get_actor(self, record_id: str) -> Actor | None: ...
    def get_organization(self, record_id: str) -> Organization | None: ...
    def list_identity_occurrences_for_evidence(
        self, evidence_target_id: str
    ) -> tuple[IdentityOccurrence, ...]: ...
    def get_provenance_activity(self, record_id: str) -> ProvenanceActivity | None: ...


class IdentityOccurrenceAcceptanceLedger(
    EvidenceTargetStore, IdentityOccurrenceReadLedger, Protocol
):
    """The Ledger capabilities the acceptance path reads and writes."""

    def save_actor(self, record: Actor) -> None: ...
    def save_organization(self, record: Organization) -> None: ...
    def save_identity_occurrence(self, record: IdentityOccurrence) -> None: ...
    def save_provenance_activity(self, record: ProvenanceActivity) -> None: ...
    def save_proposed_change(self, record: ProposedChange) -> None: ...


class GroundingCandidate(BaseModel):
    """One grounding candidate supplied by ingestion for one exact mention span."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    candidate_kind: Literal["knowledge_base_entity", "nil"]
    eligible: bool
    ambiguous: bool
    identity_name: str | None = None


class IngestedGroundingCandidate(BaseModel):
    """One review-selectable candidate with its exact paragraph occurrence."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    start: int
    end: int
    exact_text: str
    eligibility: EntityGroundingEligibilityStatus
    alternatives: tuple[EntityLinkCandidate, ...]
    linked_entity_classes: LinkedEntityClassEvidence | None = None
    coarse_mention_type: str | None = None
    type_evidence: MentionTypeEvidence | None = None

    @property
    def type_consistency(self) -> TypeConsistency:
        return type_consistency(self.type_evidence, self.linked_entity_classes)

    @model_validator(mode="after")
    def validate_occurrence(self) -> Self:
        if self.start < 0 or not self.exact_text or self.end - self.start != len(self.exact_text):
            raise ValueError("A review candidate requires a valid occurrence.")
        if self.eligibility is not EntityGroundingEligibilityStatus.ELIGIBLE:
            raise ValueError("Only eligible mentions can enter identity review.")
        if any(item.rank != rank for rank, item in enumerate(self.alternatives, 1)):
            raise ValueError("External ranks must be contiguous from one.")
        if self.linked_entity_classes is not None and (
            not self.alternatives
            or self.linked_entity_classes.wikidata_id != self.alternatives[0].wikidata_id
        ):
            raise ValueError("Class evidence must describe the first external identity.")
        return self

    @property
    def candidate(self) -> GroundingCandidate:
        """Only a single external identity can support a grounding proposal."""
        first = self.alternatives[0] if self.alternatives else None
        ambiguous = len({item.wikidata_id for item in self.alternatives}) != 1
        return GroundingCandidate(
            candidate_kind="knowledge_base_entity" if first and first.wikidata_id else "nil",
            eligible=self.eligibility is EntityGroundingEligibilityStatus.ELIGIBLE,
            ambiguous=ambiguous,
            identity_name=first.label if first and not ambiguous else None,
        )


def ingested_grounding_candidates(
    *,
    text: str,
    representation_id: str,
    paragraph_node_id: str,
    stage_outputs: Mapping[str, object],
) -> tuple[IngestedGroundingCandidate, ...]:
    """Derive review-selectable candidates from persisted HP-3 output.

    Only candidates HP-3 marked eligible are returned, each bound to its exact
    paragraph occurrence. A candidate is never accepted here; review decides.
    """
    from kotekomi_application.hybrid_mention_interpretation import hybrid_source_segment_id

    preview = stage_outputs.get("hp3_grounding")
    if preview is None:
        return ()
    if not isinstance(preview, HybridEntityGroundingPreview):
        raise ValueError("Persisted HP-3 output has an unexpected record type.")
    eligible = {
        item.candidate_id: item
        for item in preview.eligibility
        if item.status is EntityGroundingEligibilityStatus.ELIGIBLE
    }
    segments = {
        hybrid_source_segment_id(representation_id, paragraph_node_id, segment): segment
        for segment in paragraph_source_segments(text, PARAGRAPH_SEGMENT_V2)
    }
    candidates: list[IngestedGroundingCandidate] = []
    for link in preview.link_evidence:
        if link.candidate_id not in eligible:
            continue
        segment = segments.get(link.source_segment_id)
        if segment is None:
            raise ValueError("HP-3 link evidence names an unknown SourceSegment.")
        eligibility = eligible[link.candidate_id]
        if (
            eligibility.source_segment_id != link.source_segment_id
            or link.end > len(segment.exact_text)
            or hashlib.sha256(segment.exact_text.encode()).hexdigest() != link.source_text_sha256
            or segment.exact_text[link.start : link.end] != link.text
        ):
            raise ValueError("HP-3 link evidence is not source-exact.")
        candidates.append(
            IngestedGroundingCandidate(
                start=segment.start_char + link.start,
                end=segment.start_char + link.end,
                exact_text=link.text,
                eligibility=eligibility.status,
                alternatives=link.candidates,
                linked_entity_classes=link.linked_entity_classes,
                coarse_mention_type=link.coarse_mention_type,
                type_evidence=link.type_evidence,
            )
        )
    return tuple(candidates)


@dataclass(frozen=True)
class IdentityOccurrenceProposalInput:
    """The reviewed decision that names the identity and its exact occurrence."""

    identity_kind: IdentityOccurrenceKind
    decision: Literal["new_identity", "existing_identity"]
    existing_identity_id: str | None
    identity_name: str | None
    source_id: str
    document_id: str
    representation_id: str
    text_view_id: str
    text_view_digest: str
    start_char: int
    end_char: int
    exact_text: str
    node_id: str
    normalization_policy: str = IDENTITY_OCCURRENCE_NORMALIZATION_POLICY


@dataclass(frozen=True)
class SourceSubjectReviewOption:
    """Exact subject proof supplied by a verified Event review packet."""

    id: str
    occurrence: SourceRange
    predicate_token_id: str


def _digest(*parts: str) -> str:
    return hashlib.sha256(":".join(parts).encode()).hexdigest()


def propose_identity_occurrence(
    candidate: GroundingCandidate,
    proposal: IdentityOccurrenceProposalInput,
    *,
    proposal_id: str,
    now: datetime,
) -> ProposedChange:
    """Propose one identity occurrence as a pending ProposedChange.

    A nil, ineligible, or ambiguous candidate produces a typed hold and no
    proposal. A valid candidate produces a pending proposal only; it writes no
    accepted state.
    """
    if candidate.candidate_kind == "nil" or not candidate.eligible or candidate.ambiguous:
        raise IdentityOccurrenceHold(
            IdentityOccurrenceHoldReason.CANDIDATE_NOT_ACCEPTABLE,
            "The grounding candidate is not a specific, unambiguous identity.",
        )
    return _identity_proposal(proposal, proposal_id, now, "grounding")


def propose_reviewed_identity_occurrence(
    occurrence: IngestedGroundingCandidate | SourceSubjectReviewOption,
    proposal: IdentityOccurrenceProposalInput,
    *,
    node_start_char: int,
    proposal_id: str,
    now: datetime,
) -> ProposedChange:
    """Propose the occurrence explicitly chosen at the operator review boundary."""
    match occurrence:
        case SourceSubjectReviewOption(occurrence=span):
            if (
                proposal.identity_kind is not IdentityOccurrenceKind.ACTOR
                or proposal.decision != "new_identity"
                or proposal.identity_name != span.text
            ):
                raise IdentityOccurrenceHold(
                    IdentityOccurrenceHoldReason.CANDIDATE_NOT_ACCEPTABLE,
                    "A source-local Actor requires its exact source name and a new identity.",
                )
            start, end, exact_text = span.start, span.end, span.text
            basis = _SOURCE_LOCAL_ACTOR
        case IngestedGroundingCandidate(eligibility=EntityGroundingEligibilityStatus.ELIGIBLE):
            start, end, exact_text = occurrence.start, occurrence.end, occurrence.exact_text
            basis = "operator"
        case _:
            raise IdentityOccurrenceHold(
                IdentityOccurrenceHoldReason.CANDIDATE_NOT_ACCEPTABLE,
                "The operator must select one eligible source occurrence or bound review option.",
            )
    if (
        proposal.exact_text != exact_text
        or proposal.start_char != node_start_char + start
        or proposal.end_char != node_start_char + end
    ):
        raise IdentityOccurrenceHold(
            IdentityOccurrenceHoldReason.CANDIDATE_NOT_ACCEPTABLE,
            "The operator must select one eligible source occurrence.",
        )
    return _identity_proposal(proposal, proposal_id, now, basis)


def _identity_proposal(
    proposal: IdentityOccurrenceProposalInput,
    proposal_id: str,
    now: datetime,
    basis: Literal["grounding", "operator", "operator_source_local_actor"],
) -> ProposedChange:
    if proposal.decision == "existing_identity":
        if not (proposal.existing_identity_id or "").strip():
            raise IdentityOccurrenceHold(
                IdentityOccurrenceHoldReason.INVALID_EXISTING_IDENTITY,
                "An existing identity proposal requires one identity ID.",
            )
    elif (
        proposal.decision != "new_identity"
        or not (proposal.identity_name or "").strip()
        or proposal.existing_identity_id is not None
    ):
        raise IdentityOccurrenceHold(
            IdentityOccurrenceHoldReason.CANDIDATE_NOT_ACCEPTABLE,
            "A new identity proposal requires one identity name.",
        )
    proposed_json: dict[str, JsonValue] = {
        "record_type": _RECORD_TYPE,
        "basis": basis,
        "identity_kind": proposal.identity_kind.value,
        "decision": proposal.decision,
        "identity_name": proposal.identity_name,
        "existing_identity_id": proposal.existing_identity_id,
        "occurrence": {
            "source_id": proposal.source_id,
            "document_id": proposal.document_id,
            "representation_id": proposal.representation_id,
            "text_view_id": proposal.text_view_id,
            "text_view_digest": proposal.text_view_digest,
            "start_char": proposal.start_char,
            "end_char": proposal.end_char,
            "exact_text": proposal.exact_text,
            "node_id": proposal.node_id,
            "normalization_policy": proposal.normalization_policy,
        },
    }
    return ProposedChange(
        id=proposal_id,
        review_status=ReviewStatus.PENDING,
        proposed_json=proposed_json,
        source_id=proposal.source_id,
        document_id=proposal.document_id,
        created_at=now,
        updated_at=now,
    )


def accept_identity_occurrence(
    proposed_change: ProposedChange,
    repository: IdentityOccurrenceAcceptanceLedger,
    *,
    agent: str,
    now: datetime,
) -> IdentityOccurrence:
    """Accept one pending proposal atomically, or raise a typed hold.

    The acceptance validates the identity, the replayable EvidenceTarget, the
    occurrence association, and the ProvenanceActivity together. A failure raises
    and the caller's Ledger transaction rolls back every write.
    """
    if proposed_change.review_status is not ReviewStatus.PENDING:
        raise IdentityOccurrenceHold(
            IdentityOccurrenceHoldReason.CANDIDATE_NOT_ACCEPTABLE,
            "The proposal is not pending review.",
        )
    proposed = proposed_change.proposed_json
    if proposed.get("record_type") != _RECORD_TYPE:
        raise IdentityOccurrenceHold(
            IdentityOccurrenceHoldReason.CANDIDATE_NOT_ACCEPTABLE,
            "The proposal does not propose an identity occurrence.",
        )
    occurrence_json = proposed["occurrence"]
    if not isinstance(occurrence_json, dict):
        raise IdentityOccurrenceHold(
            IdentityOccurrenceHoldReason.EVIDENCE_UNREPLAYABLE,
            "The proposal occurrence payload is malformed.",
        )
    evidence_target = build_identity_occurrence_evidence_target(occurrence_json).model_copy(
        update={"created_at": now}
    )
    bindings = repository.list_identity_occurrences_for_evidence(evidence_target.id)
    if len(bindings) > 1:
        raise IdentityOccurrenceHold(
            IdentityOccurrenceHoldReason.OCCURRENCE_CONFLICT,
            "Multiple accepted occurrences reference this evidence.",
        )
    existing = bindings[0] if bindings else None
    try:
        ensure_evidence_target(evidence_target, repository, require_existing=existing is not None)
    except ValueError as error:
        raise IdentityOccurrenceHold(
            IdentityOccurrenceHoldReason.EVIDENCE_UNREPLAYABLE, str(error)
        ) from error

    kind = IdentityOccurrenceKind(str(proposed["identity_kind"]))
    identity_id = _resolve_identity(proposed, kind, repository, now, evidence_target, existing)
    occurrence_id, provenance_id = _occurrence_proof_ids(identity_id, evidence_target.id)
    outputs = (identity_id, evidence_target.id, occurrence_id)
    activity = repository.get_provenance_activity(provenance_id)
    if existing is not None:
        require_accepted_occurrence_proof(existing, evidence_target.id, identity_id, kind, activity)
        occurrence = existing
    else:
        if activity is not None:
            raise IdentityOccurrenceHold(
                IdentityOccurrenceHoldReason.OCCURRENCE_CONFLICT,
                "Acceptance provenance already exists without its occurrence.",
            )
        occurrence = IdentityOccurrence(
            id=occurrence_id,
            identity_id=identity_id,
            identity_kind=kind,
            evidence_target_id=evidence_target.id,
            provenance_activity_id=provenance_id,
            created_at=now,
            updated_at=now,
        )
        repository.save_provenance_activity(
            ProvenanceActivity(
                id=provenance_id,
                activity_type="accept_identity_occurrence",
                agent=agent,
                output_ids=outputs,
                occurred_at=now,
            )
        )
        repository.save_identity_occurrence(occurrence)

    repository.save_proposed_change(
        proposed_change.model_copy(
            update={
                "review_status": ReviewStatus.APPROVED,
                "accepted_json": occurrence.model_dump(mode="json"),
                "provenance_activity_id": provenance_id,
                "updated_at": now,
            }
        )
    )
    return occurrence


def build_identity_occurrence_evidence_target(
    occurrence: Mapping[str, JsonValue],
) -> EvidenceTarget:
    """Derive the exact review target without saving or accepting it."""
    start_char = int(occurrence["start_char"])  # type: ignore[arg-type]
    end_char = int(occurrence["end_char"])  # type: ignore[arg-type]
    exact_text = str(occurrence["exact_text"])
    payload = json.dumps(
        {
            "source_id": occurrence["source_id"],
            "document_id": occurrence["document_id"],
            "representation_id": occurrence["representation_id"],
            "text_view_id": occurrence["text_view_id"],
            "start_char": start_char,
            "end_char": end_char,
            "exact_text": exact_text,
        },
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return EvidenceTarget(
        id="etg_" + hashlib.sha256(payload.encode()).hexdigest()[:24],
        source_id=str(occurrence["source_id"]),
        document_id=str(occurrence["document_id"]),
        representation_id=str(occurrence["representation_id"]),
        text_view_id=str(occurrence["text_view_id"]),
        text_view_digest=str(occurrence["text_view_digest"]),
        start_char=start_char,
        end_char=end_char,
        exact_text=exact_text,
        normalization_policy=str(occurrence["normalization_policy"]),
        node_ids=(str(occurrence["node_id"]),),
    )


def require_accepted_identity_target(target: EvidenceTarget) -> None:
    """The accepted occurrence target must retain its exact deterministic source binding."""
    if len(target.node_ids) != 1:
        raise IdentityOccurrenceHold(
            IdentityOccurrenceHoldReason.EVIDENCE_UNREPLAYABLE,
            "Accepted identity occurrence requires one exact source node.",
        )
    expected = build_identity_occurrence_evidence_target(
        {
            "source_id": target.source_id,
            "document_id": target.document_id,
            "representation_id": target.representation_id,
            "text_view_id": target.text_view_id,
            "text_view_digest": target.text_view_digest,
            "start_char": target.start_char,
            "end_char": target.end_char,
            "exact_text": target.exact_text,
            "node_id": target.node_ids[0],
            "normalization_policy": target.normalization_policy,
        }
    )
    if canonical_evidence_target_digest(expected) != canonical_evidence_target_digest(target):
        raise IdentityOccurrenceHold(
            IdentityOccurrenceHoldReason.EVIDENCE_UNREPLAYABLE,
            "Accepted identity occurrence target differs from its deterministic binding.",
        )


def _occurrence_proof_ids(identity_id: str, evidence_target_id: str) -> tuple[str, str]:
    occurrence_id = "ioc_" + _digest(identity_id, evidence_target_id)[:24]
    return occurrence_id, "prv_" + _digest("accept_identity_occurrence", occurrence_id)[:24]


def require_accepted_occurrence_proof(
    occurrence: IdentityOccurrence,
    target_id: str,
    identity_id: str,
    kind: IdentityOccurrenceKind,
    activity: ProvenanceActivity | None,
) -> ProvenanceActivity:
    occurrence_id, provenance_id = _occurrence_proof_ids(identity_id, target_id)
    if (
        occurrence.id != occurrence_id
        or occurrence.identity_id != identity_id
        or occurrence.identity_kind is not kind
        or occurrence.evidence_target_id != target_id
        or occurrence.provenance_activity_id != provenance_id
        or activity is None
        or activity.id != provenance_id
        or activity.activity_type != "accept_identity_occurrence"
        or activity.output_ids != (identity_id, target_id, occurrence_id)
        or activity.input_ids
    ):
        raise IdentityOccurrenceHold(
            IdentityOccurrenceHoldReason.OCCURRENCE_CONFLICT,
            "Stored occurrence or acceptance provenance does not match this evidence.",
        )
    return activity


@dataclass(frozen=True)
class AcceptedIdentityOccurrenceProof:
    occurrence: IdentityOccurrence
    identity: Actor | Organization
    activity: ProvenanceActivity


class IdentityOccurrenceReader:
    """Read one explicit accepted authority once per exact target/kind."""

    def __init__(self, ledger: IdentityOccurrenceReadLedger) -> None:
        self._ledger = ledger
        self._identities: dict[tuple[IdentityOccurrenceKind, str], Actor | Organization | None] = {}
        self._bindings: dict[
            tuple[str, str, IdentityOccurrenceKind],
            AcceptedIdentityOccurrenceProof | None | IdentityOccurrenceHold,
        ] = {}

    def read(
        self, target: EvidenceTarget, kind: IdentityOccurrenceKind
    ) -> AcceptedIdentityOccurrenceProof | None:
        key = (target.id, canonical_evidence_target_digest(target), kind)
        if key not in self._bindings:
            try:
                self._bindings[key] = self._read(target, kind)
            except IdentityOccurrenceHold as error:
                self._bindings[key] = error
        outcome = self._bindings[key]
        if isinstance(outcome, IdentityOccurrenceHold):
            raise outcome
        return outcome

    def _read(
        self, target: EvidenceTarget, kind: IdentityOccurrenceKind
    ) -> AcceptedIdentityOccurrenceProof | None:
        bindings = self._ledger.list_identity_occurrences_for_evidence(target.id)
        if not bindings:
            return None
        if len(bindings) != 1:
            raise IdentityOccurrenceHold(
                IdentityOccurrenceHoldReason.OCCURRENCE_CONFLICT,
                "Multiple accepted occurrences reference this evidence.",
            )
        occurrence = bindings[0]
        if occurrence.identity_kind is not kind:
            raise IdentityOccurrenceHold(
                IdentityOccurrenceHoldReason.IDENTITY_KIND_MISMATCH,
                "The accepted occurrence has a different identity kind.",
            )
        stored = self._ledger.get_evidence_target(target.id)
        if stored is None or canonical_evidence_target_digest(
            stored
        ) != canonical_evidence_target_digest(target):
            raise IdentityOccurrenceHold(
                IdentityOccurrenceHoldReason.EVIDENCE_UNREPLAYABLE,
                "Stored EvidenceTarget selectors differ from the reviewed evidence.",
            )
        activity = require_accepted_occurrence_proof(
            occurrence,
            target.id,
            occurrence.identity_id,
            kind,
            self._ledger.get_provenance_activity(occurrence.provenance_activity_id),
        )
        key = (kind, occurrence.identity_id)
        if key not in self._identities:
            self._identities[key] = (
                self._ledger.get_actor(occurrence.identity_id)
                if kind is IdentityOccurrenceKind.ACTOR
                else self._ledger.get_organization(occurrence.identity_id)
            )
        identity = self._identities[key]
        if (
            identity is None
            or identity.id != occurrence.identity_id
            or ((kind is IdentityOccurrenceKind.ACTOR) != isinstance(identity, Actor))
        ):
            raise IdentityOccurrenceHold(
                IdentityOccurrenceHoldReason.INVALID_EXISTING_IDENTITY,
                "The accepted occurrence has no matching accepted identity.",
            )
        return AcceptedIdentityOccurrenceProof(occurrence, identity, activity)


def source_local_actor_id(evidence_target_id: str) -> str:
    """An explicit local Actor belongs to one verified occurrence, not a global name."""
    return "act_" + _digest(_SOURCE_LOCAL_ACTOR, evidence_target_id)[:24]


def new_reviewed_identity_id(kind: IdentityOccurrenceKind, name: str) -> str:
    """The existing deterministic ordinary named-identity creation key."""
    return ("act_" if kind is IdentityOccurrenceKind.ACTOR else "org_") + _digest(kind.value, name)[
        :24
    ]


def _resolve_identity(
    proposed: Mapping[str, JsonValue],
    kind: IdentityOccurrenceKind,
    repository: IdentityOccurrenceAcceptanceLedger,
    now: datetime,
    evidence_target: EvidenceTarget,
    existing: IdentityOccurrence | None,
) -> str:
    actor = kind is IdentityOccurrenceKind.ACTOR
    new_identity = proposed["decision"] == "new_identity"
    name = str(proposed["identity_name"])
    if proposed.get("basis") == _SOURCE_LOCAL_ACTOR:
        if not actor or not new_identity or name != evidence_target.exact_text:
            raise IdentityOccurrenceHold(
                IdentityOccurrenceHoldReason.CANDIDATE_NOT_ACCEPTABLE,
                "A source-local Actor requires an explicit new identity "
                "with the exact source name.",
            )
        identity_id = source_local_actor_id(evidence_target.id)
    elif new_identity:
        identity_id = new_reviewed_identity_id(kind, name)
    else:
        identity_id = str(proposed["existing_identity_id"])

    if existing is not None and (
        existing.identity_id != identity_id or existing.identity_kind != kind
    ):
        raise IdentityOccurrenceHold(
            IdentityOccurrenceHoldReason.OCCURRENCE_CONFLICT,
            "This occurrence is already assigned to a different identity or kind.",
        )
    identity = (
        repository.get_actor(identity_id) if actor else repository.get_organization(identity_id)
    )
    if identity is not None:
        if identity.id != identity_id or (new_identity and identity.name != name):
            raise IdentityOccurrenceHold(
                IdentityOccurrenceHoldReason.INVALID_EXISTING_IDENTITY,
                "The stored identity does not match the requested identity.",
            )
        return identity_id
    if existing is not None or not new_identity:
        raise IdentityOccurrenceHold(
            IdentityOccurrenceHoldReason.INVALID_EXISTING_IDENTITY,
            f"Missing {kind.value} record {identity_id}.",
        )
    if actor:
        repository.save_actor(Actor(id=identity_id, name=name, created_at=now, updated_at=now))
    else:
        repository.save_organization(
            Organization(id=identity_id, name=name, created_at=now, updated_at=now)
        )
    return identity_id
