"""Immutable accepted graph body/proof pin for one ingestion admission."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import Literal, Protocol, Self

from kotekomi_domain import (
    Actor,
    ArgumentEdge,
    Assertion,
    AssertionEvidenceLink,
    AssertionStatus,
    Entity,
    Event,
    EvidenceTarget,
    EvidenceValidationAttempt,
    EvidenceValidationAttemptStatus,
    IdentityOccurrence,
    IdentityOccurrenceKind,
    Organization,
    Outcome,
    Place,
    ProvenanceActivity,
    Relationship,
    Source,
    canonical_evidence_target_digest,
)
from pydantic import BaseModel, ConfigDict, model_validator

from kotekomi_application.assertion_participants import require_qualified_event_attachment
from kotekomi_application.evidence_targets import (
    EvidenceTargetReferenceLedger,
    deterministic_assertion_evidence_link_id,
    validate_evidence_target_record,
)
from kotekomi_application.identity_occurrence_acceptance import (
    IdentityOccurrenceReadLedger,
    require_accepted_identity_target,
    require_accepted_occurrence_proof,
)
from kotekomi_application.ports import AcceptedGraphRecord, ArchivePutOutcome
from kotekomi_application.proposed_change_review import (
    require_assertion_evidence_target,
    require_reviewed_assertion_link_activity,
)
from kotekomi_application.record_serialization import canonical_record_json


class AcceptedGraphBaseLedger(
    EvidenceTargetReferenceLedger, IdentityOccurrenceReadLedger, Protocol
):
    def list_accepted_graph_records(self) -> tuple[AcceptedGraphRecord, ...]: ...
    def list_identity_occurrences(self) -> tuple[IdentityOccurrence, ...]: ...
    def list_assertion_evidence_links(self) -> tuple[AssertionEvidenceLink, ...]: ...
    def get_evidence_validation_attempt(
        self, record_id: str
    ) -> EvidenceValidationAttempt | None: ...
    def get_source(self, record_id: str) -> Source | None: ...


class AcceptedGraphBaseArchive(Protocol):
    def put_accepted_graph_base(
        self, base: AcceptedGraphBase, payload: bytes, expected_sha256: str
    ) -> ArchivePutOutcome: ...
    def read_accepted_graph_base(self, sha256: str) -> bytes: ...


class AcceptedGraphHeadReader(Protocol):
    def read_current_accepted_graph_base(self) -> AcceptedGraphBase: ...


def read_accepted_graph_head_revision(
    ledger: AcceptedGraphHeadReader,
) -> tuple[str | None, Literal["available", "validation_failed", "storage_unavailable"]]:
    """Current revision is a separate hint, never a fallback for a pinned base."""
    try:
        return accepted_graph_base_sha256(ledger.read_current_accepted_graph_base()), "available"
    except ValueError:
        return None, "validation_failed"
    except OSError:
        return None, "storage_unavailable"


class AcceptedGraphBase(BaseModel):
    """Exact accepted bodies and direct immutable evidence membership, not retrieval index."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["accepted_graph_base_v1"] = "accepted_graph_base_v1"
    records: tuple[AcceptedGraphRecord, ...]
    identity_occurrences: tuple[IdentityOccurrence, ...]
    evidence_targets: tuple[EvidenceTarget, ...]
    assertion_evidence_links: tuple[AssertionEvidenceLink, ...]
    validation_attempts: tuple[EvidenceValidationAttempt, ...]
    provenance_activities: tuple[ProvenanceActivity, ...]
    source_ids: tuple[str, ...]

    @model_validator(mode="after")
    def validate_membership(self) -> Self:
        records = _ordered_records(self.records)
        if any(
            isinstance(record, Assertion) and record.status is AssertionStatus.PROPOSED
            for record in self.records
        ):
            raise ValueError("Accepted graph base cannot contain a proposed Assertion.")
        for items in (
            self.identity_occurrences,
            self.evidence_targets,
            self.assertion_evidence_links,
            self.validation_attempts,
            self.provenance_activities,
        ):
            _ordered_records(items)
        edges, target_ids, activity_ids, source_ids = _graph_references(
            self.records, self.identity_occurrences, self.assertion_evidence_links
        )
        for edge_id in edges:
            if edge_id not in records:
                raise ValueError("Accepted graph base has a dangling graph reference.")
        for record in self.records:
            if isinstance(record, Assertion) and record.qualified_event_id is not None:
                event = records[record.qualified_event_id]
                require_qualified_event_attachment(
                    record, event if isinstance(event, Event) else None
                )
        targets = _ordered_records(self.evidence_targets)
        activities = _ordered_records(self.provenance_activities)
        validations = _ordered_records(self.validation_attempts)
        if set(targets) != target_ids or set(activities) != activity_ids:
            raise ValueError("Accepted graph base does not match exact proof membership.")
        if tuple(sorted(source_ids | {t.source_id for t in targets.values()})) != self.source_ids:
            raise ValueError("Accepted graph base does not match exact Source membership.")
        if set(validations) != {
            link.validation_attempt_id for link in self.assertion_evidence_links
        }:
            raise ValueError("Accepted graph base does not match exact validation attempts.")
        for occurrence in self.identity_occurrences:
            require_accepted_identity_target(targets[occurrence.evidence_target_id])
            identity = records[occurrence.identity_id]
            expected_type = (
                Actor if occurrence.identity_kind is IdentityOccurrenceKind.ACTOR else Organization
            )
            if not isinstance(identity, expected_type):
                raise ValueError("Accepted graph base has a wrong-kind identity occurrence.")
            require_accepted_occurrence_proof(
                occurrence,
                occurrence.evidence_target_id,
                occurrence.identity_id,
                occurrence.identity_kind,
                activities[occurrence.provenance_activity_id],
            )
        for link in self.assertion_evidence_links:
            attempt = validations[link.validation_attempt_id]
            target = targets[link.evidence_target_id]
            assertion = records[link.assertion_id]
            if (
                not isinstance(assertion, Assertion)
                or link.id
                != deterministic_assertion_evidence_link_id(
                    assertion_id=link.assertion_id,
                    evidence_target_id=target.id,
                    validation_attempt_id=attempt.id,
                    role=link.role,
                    polarity=link.polarity,
                    necessity=link.necessity,
                )
                or attempt.evidence_target_id != target.id
                or attempt.target_digest != canonical_evidence_target_digest(target)
                or attempt.status is not EvidenceValidationAttemptStatus.SUCCEEDED
            ):
                raise ValueError(
                    "Accepted graph base has foreign or unverified Assertion evidence."
                )
            require_assertion_evidence_target(assertion, target)
            require_reviewed_assertion_link_activity(
                assertion, link, activities[link.provenance_id]
            )
        return self


class _IdentifiedRecord(Protocol):
    @property
    def id(self) -> str: ...


def _ordered_records[T: _IdentifiedRecord](items: tuple[T, ...]) -> dict[str, T]:
    # All typed graph and direct proof records have an immutable, string-valued ID.
    result = {item.id: item for item in items}
    if tuple(result) != tuple(sorted(result)) or len(result) != len(items):
        raise ValueError("Accepted graph base members must be ordered and unique.")
    return result


def _graph_references(
    records: tuple[AcceptedGraphRecord, ...],
    occurrences: tuple[IdentityOccurrence, ...],
    links: tuple[AssertionEvidenceLink, ...],
) -> tuple[set[str], set[str], set[str], set[str]]:
    edges: set[str] = set()
    targets: set[str] = set()
    activities: set[str] = set()
    sources: set[str] = set()

    def add(ids: Iterable[str | None]) -> None:
        edges.update(value for value in ids if value is not None)

    for row in records:
        match row:
            case Actor():
                add(row.organization_ids)
            case Event():
                add((*row.participant_actor_ids, *row.participant_organization_ids, row.place_id))
                for mention in row.mentions:
                    targets.update(
                        (
                            mention.head_evidence_target_id,
                            mention.expression_evidence_target_id,
                            mention.support_evidence_target_id,
                        )
                    )
            case Assertion():
                add(
                    (
                        row.subject_entity_id,
                        row.object_entity_id,
                        *(participant.entity_id for participant in row.object_participants),
                        row.attributed_to_id,
                        row.qualified_event_id,
                        row.supersedes_assertion_id,
                        *row.supporting_assertion_ids,
                    )
                )
                targets.update((*row.evidence_target_ids, *row.authority_evidence_target_ids))
                sources.update((*row.source_ids, *row.authority_source_ids))
                activities.update(row.provenance_activity_ids)
            case Relationship():
                add((row.subject_id, row.object_id, *row.assertion_ids))
            case Outcome():
                add((*row.actor_ids, *row.organization_ids, *row.event_ids, *row.assertion_ids))
            case ArgumentEdge():
                add((row.from_assertion_id, row.to_assertion_id))
                targets.update(row.evidence_target_ids)
            case Entity() | Organization() | Place():
                pass
    for occurrence in occurrences:
        add((occurrence.identity_id,))
        targets.add(occurrence.evidence_target_id)
        activities.add(occurrence.provenance_activity_id)
    for link in links:
        add((link.assertion_id,))
        targets.add(link.evidence_target_id)
        activities.add(link.provenance_id)
    return edges, targets, activities, sources


def build_accepted_graph_base(ledger: AcceptedGraphBaseLedger) -> AcceptedGraphBase:
    """Read one coherent Ledger snapshot; no writes or unrelated capture scans."""
    records = ledger.list_accepted_graph_records()
    occurrences = ledger.list_identity_occurrences()
    links = ledger.list_assertion_evidence_links()
    _, targets, activities, sources = _graph_references(records, occurrences, links)
    target_records = _required_records(targets, ledger.get_evidence_target)
    sources.update(target.source_id for target in target_records)
    for source_id in sources:
        source = ledger.get_source(source_id)
        if source is None or source.id != source_id:
            raise ValueError("Accepted graph base names a missing Source.")
    base = AcceptedGraphBase(
        records=tuple(sorted(records, key=lambda row: row.id)),
        identity_occurrences=tuple(sorted(occurrences, key=lambda row: row.id)),
        evidence_targets=target_records,
        assertion_evidence_links=tuple(sorted(links, key=lambda row: row.id)),
        validation_attempts=_required_records(
            {link.validation_attempt_id for link in links}, ledger.get_evidence_validation_attempt
        ),
        provenance_activities=_required_records(activities, ledger.get_provenance_activity),
        source_ids=tuple(sorted(sources)),
    )
    return base


def _required_records[T: _IdentifiedRecord](
    ids: set[str], get_record: Callable[[str], T | None]
) -> tuple[T, ...]:
    records: list[T] = []
    for record_id in sorted(ids):
        record = get_record(record_id)
        if record is None or record.id != record_id:
            raise ValueError("Accepted graph base names missing or foreign proof.")
        records.append(record)
    return tuple(records)


def canonical_accepted_graph_base_bytes(base: AcceptedGraphBase) -> bytes:
    """Serialize per record through the existing canonical owner, never aggregate native dump."""
    payload = {
        "schema_version": base.schema_version,
        "source_ids": base.source_ids,
        **{
            name: [json.loads(canonical_record_json(row)) for row in records]
            for name, records in (
                ("records", base.records),
                ("identity_occurrences", base.identity_occurrences),
                ("evidence_targets", base.evidence_targets),
                ("assertion_evidence_links", base.assertion_evidence_links),
                ("validation_attempts", base.validation_attempts),
                ("provenance_activities", base.provenance_activities),
            )
        },
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def accepted_graph_base_sha256(base: AcceptedGraphBase) -> str:
    return hashlib.sha256(canonical_accepted_graph_base_bytes(base)).hexdigest()


def accepted_graph_base_from_bytes(payload: bytes) -> AcceptedGraphBase:
    base = AcceptedGraphBase.model_validate_json(payload)
    if canonical_accepted_graph_base_bytes(base) != payload:
        raise ValueError("Accepted graph base bytes are not canonical.")
    return base


def pin_accepted_graph_base(
    ledger: AcceptedGraphBaseLedger, archive: AcceptedGraphBaseArchive
) -> str:
    base = build_accepted_graph_base(ledger)
    # The typed base already verifies every retained validated-link digest.
    # Only targets without that proof need the existing pure source replay.
    prior_validated = {link.evidence_target_id for link in base.assertion_evidence_links}
    for target in base.evidence_targets:
        if target.id not in prior_validated:
            try:
                validate_evidence_target_record(target, ledger)
            except ValueError as error:
                raise ValueError(
                    f"Accepted graph base cannot replay EvidenceTarget {target.id}: {error}"
                ) from error
    payload = canonical_accepted_graph_base_bytes(base)
    digest = hashlib.sha256(payload).hexdigest()
    archive.put_accepted_graph_base(base, payload, digest)
    if archive.read_accepted_graph_base(digest) != payload:
        raise ValueError("Accepted graph base could not be verified after archive publication.")
    return digest


def load_accepted_graph_base(sha256: str, archive: AcceptedGraphBaseArchive) -> AcceptedGraphBase:
    try:
        payload = archive.read_accepted_graph_base(sha256)
    except OSError as error:
        raise ValueError("Pinned accepted graph base is unavailable in the Archive.") from error
    if hashlib.sha256(payload).hexdigest() != sha256:
        raise ValueError("Accepted graph base content digest does not match the run pin.")
    return accepted_graph_base_from_bytes(payload)


class PinnedIdentityReadLedger:
    """Existing occurrence proof reader uses only this pin's prior bodies and membership."""

    def __init__(self, base: AcceptedGraphBase) -> None:
        self._actors = {row.id: row for row in base.records if isinstance(row, Actor)}
        self._organizations = {row.id: row for row in base.records if isinstance(row, Organization)}
        self._targets = {row.id: row for row in base.evidence_targets}
        self._activities = {row.id: row for row in base.provenance_activities}
        self._occurrences: dict[str, list[IdentityOccurrence]] = defaultdict(list)
        for occurrence in base.identity_occurrences:
            self._occurrences[occurrence.evidence_target_id].append(occurrence)

    def get_actor(self, record_id: str) -> Actor | None:
        return self._actors.get(record_id)

    def get_organization(self, record_id: str) -> Organization | None:
        return self._organizations.get(record_id)

    def get_evidence_target(self, record_id: str) -> EvidenceTarget | None:
        return self._targets.get(record_id)

    def get_provenance_activity(self, record_id: str) -> ProvenanceActivity | None:
        return self._activities.get(record_id)

    def list_identity_occurrences_for_evidence(
        self, evidence_target_id: str
    ) -> tuple[IdentityOccurrence, ...]:
        return tuple(self._occurrences.get(evidence_target_id, ()))
