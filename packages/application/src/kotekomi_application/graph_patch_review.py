"""Read-only review board over one ordinary committed document graph."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, Self, cast

from kotekomi_domain import (
    Actor,
    Event,
    IngestionChangeSet,
    IngestionRun,
    IngestionRunStatus,
    Organization,
    ProposedAssertion,
    ProposedChange,
    ProvenanceActivity,
    ReviewStatus,
)
from kotekomi_domain.models import AssertionObjectParticipant, AssertionRelationSource, JsonValue
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.accepted_graph_base import (
    AcceptedGraphHeadReader,
    read_accepted_graph_head_revision,
)
from kotekomi_application.committed_graph_delta import (
    CommittedGraphArchive,
    CommittedGraphLedger,
    CommittedGraphPrefix,
    QualifiedAuthoredQuoteNeighborhood,
    QualifiedEventNeighborhood,
    QualifiedStandingFactNeighborhood,
    _replay_committed_graph_bindings,  # pyright: ignore[reportPrivateUsage]
)
from kotekomi_application.document_entity_reconciliation import (
    ProposalEvidenceSelector,
    RetainedDocumentPlan,
    canonical_document_entity_reconciliation_preview_bytes,
    canonical_reconciled_document_proposal_plan_bytes,
    read_document_plan_from_parents,
    require_committed_document_activity,
)
from kotekomi_application.hybrid_document_orchestration import (
    HybridStageId,
    IngestionParagraphCheckpoint,
    ValidatedHybridParagraphReceipt,
    canonical_hybrid_paragraph_receipt_bytes,
    hybrid_document_coverage_report_from_bytes,
    load_hybrid_pipeline_policy_manifest,
)
from kotekomi_application.hybrid_proposed_changes import HybridProposalLedger, PlannedProposedChange
from kotekomi_application.hybrid_standing_facts import (
    HybridStandingFactLedger,
    StandingFactPlan,
    StandingFactPublicationArchive,
    canonical_standing_fact_plan_bytes,
)
from kotekomi_application.ingestion_inspection_reader import (
    load_committed_paragraph_receipt_bindings,
)
from kotekomi_application.ingestion_observability import (
    read_ingestion_coverage_bytes,
    require_ingestion_analysis,
    require_ingestion_change_set,
)
from kotekomi_application.proposed_change_review import (
    APPROVED_ACTIVITY_TYPE,
    deterministic_review_provenance_activity_id,
)
from kotekomi_application.review_queue_packet import (
    ReviewPacketRecord,
    proposed_record_from_json,
    review_record_references,
)
from kotekomi_application.source_grounded_events import reviewed_event_subject_body
from kotekomi_application.source_ranges import SourceRange


class ReviewPatchLedger(
    CommittedGraphLedger, HybridProposalLedger, AcceptedGraphHeadReader, Protocol
):
    """Read ports from existing committed graph and HP9 replay owners."""

    def list_provenance_activities_for_input(
        self, record_id: str
    ) -> tuple[ProvenanceActivity, ...]: ...


class ReviewPatchMember(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    proposal_id: str
    record_type: str
    record_id: str
    review_status: ReviewStatus
    disposition: Literal["root", "dependency", "held", "history", "context"]
    parent_proposal_ids: tuple[str, ...]
    source_receipt_ids: tuple[str, ...]
    proposed_body_sha256: str
    proposed_body: dict[str, JsonValue]
    current_body_sha256: str
    current_body: dict[str, JsonValue]
    current_updated_at: datetime
    held_reason: str | None = None


type ReviewRootNeighborhood = (
    QualifiedEventNeighborhood
    | QualifiedAuthoredQuoteNeighborhood
    | QualifiedStandingFactNeighborhood
)


class ReviewPatchProof(BaseModel):
    """One exact retained source witness; alternative proofs never become one raw proposal."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    proposal_id: str
    parent_proposal_id: str
    proposed_body_sha256: str
    neighborhood: ReviewRootNeighborhood
    status: Literal["ready", "held", "history"]
    dependency_proposal_ids: tuple[str, ...]
    accepted_context_record_ids: tuple[str, ...]
    blocked_reasons: tuple[str, ...]
    source_relation: AssertionRelationSource | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    subject_source: AssertionRelationSource | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    literal_object_source: AssertionRelationSource | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    object_participants: tuple[AssertionObjectParticipant, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    object_participant_omissions: tuple[str, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    event_attachment_proposal_id: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    event_attachment_omission: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def validate_event_attachment(self) -> Self:
        if self.event_attachment_proposal_id is not None and (
            self.source_relation is None
            or self.event_attachment_proposal_id not in self.dependency_proposal_ids
            or self.event_attachment_omission is not None
        ):
            raise ValueError(
                "Optional Event attachment requires its exact source relation and dependency."
            )
        return self


class ReviewPatch(BaseModel):
    """One coherent decision root; shared prerequisites are references, not duplicate items."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: str
    source_kind: Literal["direct_event", "authored_quote", "standing_fact", "unqualified"]
    status: Literal["ready", "held", "history"]
    root_proposal_ids: tuple[str, ...]
    dependency_proposal_ids: tuple[str, ...]
    accepted_context_record_ids: tuple[str, ...]
    source_contexts: tuple[ProposalEvidenceSelector, ...]
    proofs: tuple[ReviewPatchProof, ...]
    blocked_reasons: tuple[str, ...]


class ReviewPatchBoard(BaseModel):
    """Every final HP9 proposal exactly once, with read-only source-root views."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    revision_sha256: str = ""
    ingestion_run_id: str
    change_set_id: str
    change_set_sha256: str
    hp9_plan_id: str
    hp9_plan_sha256: str
    pinned_base_sha256: str
    current_head_sha256: str | None
    current_head_status: Literal["available", "validation_failed", "storage_unavailable"]
    committed_delta_sha256s: tuple[str, ...]
    members: tuple[ReviewPatchMember, ...]
    accepted_context: tuple[dict[str, JsonValue], ...]
    patches: tuple[ReviewPatch, ...]

    @model_validator(mode="after")
    def validate_membership(self) -> Self:
        revision = _sha(self.model_dump(mode="json", exclude={"revision_sha256"}))
        if self.revision_sha256 and self.revision_sha256 != revision:
            raise ValueError("Review board revision differs from exact board content.")
        object.__setattr__(self, "revision_sha256", revision)
        ids = {member.proposal_id for member in self.members}
        if (self.current_head_sha256 is not None) != (self.current_head_status == "available"):
            raise ValueError("Current head revision and status disagree.")
        if len(ids) != len(self.members):
            raise ValueError("Review board repeats a final proposal.")
        root_ids = [
            proposal_id for patch in self.patches for proposal_id in patch.root_proposal_ids
        ]
        if len(set(root_ids)) != len(root_ids) or not set(root_ids) <= ids:
            raise ValueError("Review board roots do not partition their exact proposals.")
        if any(not set(patch.dependency_proposal_ids) <= ids for patch in self.patches):
            raise ValueError("Review board has a foreign dependency.")
        for patch in self.patches:
            proof_ids = {proof.proposal_id for proof in patch.proofs}
            if len(proof_ids) != len(patch.proofs) or (
                patch.proofs and proof_ids != set(patch.root_proposal_ids)
            ):
                raise ValueError("Review board proof variants differ from exact roots.")
            if any(
                not set(proof.dependency_proposal_ids) <= ids
                or not set(proof.accepted_context_record_ids)
                <= set(patch.accepted_context_record_ids)
                for proof in patch.proofs
            ):
                raise ValueError("Review board proof has a foreign dependency or context.")
            if patch.proofs:
                expected = (
                    "ready"
                    if any(proof.status == "ready" for proof in patch.proofs)
                    else (
                        "held"
                        if any(proof.status == "held" for proof in patch.proofs)
                        else "history"
                    )
                )
                if patch.status != expected:
                    raise ValueError(
                        "Review board patch status differs from proof variant readiness."
                    )
        return self


@dataclass(frozen=True)
class _RootProof:
    kind: Literal["direct_event", "authored_quote", "standing_fact"]
    contexts: tuple[ProposalEvidenceSelector, ...]
    neighborhood: ReviewRootNeighborhood
    parent_dependency_ids: tuple[str, ...] = ()
    held_reason: str | None = None
    source_relation: AssertionRelationSource | None = None
    event_parent_id: str | None = None


def _source_endpoint_selectors(
    proof: _RootProof | None, claim: ReviewPacketRecord
) -> tuple[AssertionRelationSource | None, AssertionRelationSource | None]:
    """Carry exact source subject and literal object independently of identity names."""
    if proof is None or not isinstance(claim, ProposedAssertion):
        return None, None
    neighborhood = proof.neighborhood
    if isinstance(neighborhood, QualifiedAuthoredQuoteNeighborhood):
        subject_span, subject_target = (
            neighborhood.subject_expression,
            neighborhood.carrier.evidence_target_id,
        )
        object_span, object_target = (
            neighborhood.literal_object,
            neighborhood.quote.evidence_target_id,
        )
    elif isinstance(neighborhood, QualifiedEventNeighborhood):
        if proof.source_relation is None or neighborhood.subject_expression is None:
            raise ValueError("Qualified Event lacks its exact source subject or relation.")
        subject_span = neighborhood.subject_expression
        subject_target = object_target = proof.source_relation.evidence_target_id
        object_span = neighborhood.literal_object
    else:
        subject_span, subject_target = neighborhood.subject.span, neighborhood.evidence_target_id
        object_span, object_target = neighborhood.object.span, neighborhood.evidence_target_id

    def locator(span: SourceRange, target_id: str) -> AssertionRelationSource:
        if target_id not in claim.evidence_target_ids:
            raise ValueError("Qualified endpoint locator lacks its exact Assertion evidence.")
        return AssertionRelationSource(
            evidence_target_id=target_id,
            start_char=span.start,
            end_char=span.end,
            exact_text=span.text,
        )

    subject_source = (
        locator(subject_span, subject_target)
        if claim.subject_entity_id is not None or claim.subject_value == subject_span.text
        else None
    )
    literal_source = (
        locator(object_span, object_target)
        if claim.object_entity_id is None
        and claim.object_value == object_span.text
        and (
            not isinstance(neighborhood, QualifiedStandingFactNeighborhood)
            or neighborhood.object.binding_status == "literal"
        )
        else None
    )
    return subject_source, literal_source


def _sha(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _object(value: object, label: str) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        raise ValueError(f"Review board requires exact {label}.")
    return cast(dict[str, JsonValue], value)


def _parent_ids(change: PlannedProposedChange) -> tuple[str, ...]:
    reconciliation = _object(change.proposed_json.get("identity_reconciliation"), "HP9 lineage")
    members = reconciliation.get("member_proposed_change_ids")
    if isinstance(members, list) and all(isinstance(x, str) for x in members):
        return tuple(cast(list[str], members))
    parent = reconciliation.get("parent_proposed_change_id")
    if not isinstance(parent, str):
        raise ValueError("Review board requires exact HP9 parent proposal membership.")
    return (parent,)


def _qualified_roots(prefix: CommittedGraphPrefix) -> dict[str, _RootProof]:
    roots: dict[str, _RootProof] = {}

    def bind(parent_id: str, proof: _RootProof) -> None:
        if parent_id in roots:
            raise ValueError("Committed graph repeats a qualified source root.")
        roots[parent_id] = proof

    edges = {edge.id: edge for delta in prefix.deltas for edge in delta.qualified_subject_edges}
    for neighborhood in prefix.qualified_event_neighborhoods:
        if neighborhood.literal_assertion_proposal_id is not None:
            target_id = neighborhood.literal_support_evidence_target_id
            if neighborhood.subject_edge_id is not None or target_id is None:
                raise ValueError("Qualified literal source lacks its exact Assertion authority.")
            bind(
                neighborhood.literal_assertion_proposal_id,
                _RootProof(
                    "direct_event",
                    (neighborhood.source_context,),
                    neighborhood,
                    source_relation=AssertionRelationSource(
                        evidence_target_id=target_id,
                        start_char=neighborhood.predicate_expression.start,
                        end_char=neighborhood.predicate_expression.end,
                        exact_text=neighborhood.predicate_expression.text,
                    ),
                ),
            )
            continue
        edge = edges.get(neighborhood.subject_edge_id or "")
        if edge is None or edge.complete_proposition_id != neighborhood.complete_proposition_id:
            raise ValueError("Qualified Event neighborhood lacks its committed subject edge.")
        bind(
            edge.assertion_proposal_id,
            _RootProof(
                "direct_event",
                (neighborhood.source_context,),
                neighborhood,
                (edge.subject_proposal_id,),
                source_relation=AssertionRelationSource(
                    evidence_target_id=edge.support_evidence_target_id,
                    start_char=neighborhood.predicate_expression.start,
                    end_char=neighborhood.predicate_expression.end,
                    exact_text=neighborhood.predicate_expression.text,
                ),
                event_parent_id=edge.event_proposal_id,
            ),
        )
    for neighborhood in prefix.qualified_authored_quote_neighborhoods:
        bind(
            neighborhood.assertion_proposal_id,
            _RootProof(
                "authored_quote",
                (neighborhood.carrier.source_context, neighborhood.quote.source_context),
                neighborhood,
                (neighborhood.subject_proposal_id,),
                source_relation=AssertionRelationSource(
                    evidence_target_id=neighborhood.carrier.evidence_target_id,
                    start_char=neighborhood.predicate_expression.start,
                    end_char=neighborhood.predicate_expression.end,
                    exact_text=neighborhood.predicate_expression.text,
                ),
                event_parent_id=neighborhood.event_proposal_id,
            ),
        )
    for neighborhood in prefix.qualified_standing_fact_neighborhoods:
        held = (
            "source_identity_held"
            if "identity_held"
            in (neighborhood.subject.binding_status, neighborhood.object.binding_status)
            else None
        )
        bind(
            neighborhood.assertion_proposal_id,
            _RootProof(
                "standing_fact",
                (neighborhood.source_context,),
                neighborhood,
                held_reason=held,
                source_relation=(
                    AssertionRelationSource(
                        evidence_target_id=neighborhood.evidence_target_id,
                        start_char=neighborhood.relation_expression.start,
                        end_char=neighborhood.relation_expression.end,
                        exact_text=neighborhood.relation_expression.text,
                    )
                    if neighborhood.relation_expression is not None
                    else None
                ),
            ),
        )
    return roots


def _stable_root_id(change: PlannedProposedChange, proof: _RootProof | None) -> str:
    """Same exact source occurrence and semantic body, never a cross-source meaning cluster."""
    body = change.proposed_json
    value = {
        "source_id": change.source_id,
        "document_id": change.document_id,
        "record": body.get("record"),
        "evidence_links": body.get("evidence_links"),
        "source_kind": proof.kind if proof else "unqualified",
        "source_contexts": [context.model_dump(mode="json") for context in proof.contexts]
        if proof
        else [],
    }
    # An unqualified root cannot silently group unrelated unknown proof.
    if proof is None:
        value["unqualified_proposal_id"] = change.id
    return "grp_" + _sha(value)[:24]


@dataclass(frozen=True)
class VerifiedReviewSource:
    """One internal, same-command committed source proof and its exact board."""

    board: ReviewPatchBoard
    retained: RetainedDocumentPlan
    run: IngestionRun
    change_set: IngestionChangeSet
    manifest_id: str
    manifest_sha256: str
    coverage_id: str
    bindings: tuple[tuple[IngestionParagraphCheckpoint, ValidatedHybridParagraphReceipt], ...]
    prefix: CommittedGraphPrefix
    ledger: ReviewPatchLedger
    archive: CommittedGraphArchive

    def verify_retained_pins(self) -> None:
        """Recheck carried byte authority, not the derived parent semantics twice.

        The full board reader already validated all lower source/model artifacts
        in this command. These are the exact persisted boundaries of the
        carried proof; the Archive is not an atomic filesystem snapshot.
        """
        ledger, archive = self.ledger, self.archive
        error = "Verified review source authority differs from its retained proof."
        if (
            ledger.get_ingestion_run(self.run.id) != self.run
            or self.board.ingestion_run_id != self.run.id
            or self.board.change_set_id != self.change_set.id
            or self.board.change_set_sha256 != self.change_set.change_set_digest
            or self.retained.preview.representation_id != self.change_set.representation_id
            or self.run.representation_id != self.change_set.representation_id
            or self.board.hp9_plan_id != self.retained.plan.id
            or self.board.hp9_plan_sha256 != self.retained.plan_sha256
            or self.board.pinned_base_sha256 != self.run.accepted_graph_base_sha256
            or self.prefix.ingestion_run_id != self.run.id
            or self.prefix.base_sha256 != self.board.pinned_base_sha256
            or self.prefix.delta_sha256s != self.board.committed_delta_sha256s
        ):
            raise ValueError(error)
        analysis = require_ingestion_analysis(self.run, ledger)
        if require_ingestion_change_set(self.run, analysis, ledger) != self.change_set:
            raise ValueError(error)
        if (
            hashlib.sha256(
                archive.read_hybrid_document_coverage_report(self.coverage_id)
            ).hexdigest()
            != self.change_set.coverage_report_digest
            or hashlib.sha256(
                archive.read_hybrid_pipeline_policy_manifest(self.manifest_id)
            ).hexdigest()
            != self.manifest_sha256
            or hashlib.sha256(
                archive.read_accepted_graph_base(self.board.pinned_base_sha256)
            ).hexdigest()
            != self.board.pinned_base_sha256
        ):
            raise ValueError(error)
        checkpoints = tuple(checkpoint for checkpoint, _ in self.bindings)
        if (
            ledger.list_ingestion_paragraph_checkpoints(self.run.id) != checkpoints
            or tuple(checkpoint.graph_delta_sha256 for checkpoint in checkpoints)
            != self.board.committed_delta_sha256s
        ):
            raise ValueError(error)
        parents: list[StandingFactPlan] = []
        parent_refs: list[tuple[str, str, str]] = []
        for checkpoint, validated in self.bindings:
            receipt = validated.receipt
            raw = archive.read_hybrid_paragraph_receipt(checkpoint.receipt_id)
            if (
                receipt.id != checkpoint.receipt_id
                or hashlib.sha256(raw).hexdigest() != checkpoint.receipt_sha256
                or raw != canonical_hybrid_paragraph_receipt_bytes(receipt)
                or receipt.policy_manifest_id != self.manifest_id
                or receipt.policy_manifest_sha256 != self.manifest_sha256
                or receipt.representation_id != self.run.representation_id
                or checkpoint.graph_delta_sha256 is None
                or hashlib.sha256(
                    archive.read_committed_graph_delta(checkpoint.graph_delta_sha256)
                ).hexdigest()
                != checkpoint.graph_delta_sha256
            ):
                raise ValueError(error)
            parent = validated.stage_outputs.get(HybridStageId.HP10_STANDING_FACTS)
            stage = next(
                (
                    item
                    for item in receipt.stages
                    if item.stage_id is HybridStageId.HP10_STANDING_FACTS
                ),
                None,
            )
            if (
                stage is not None
                and stage.output_id is not None
                and not isinstance(parent, StandingFactPlan)
            ):
                raise ValueError(error)
            if isinstance(parent, StandingFactPlan):
                raw_parent = archive.read_standing_fact_plan(parent.id)
                parent_digest = hashlib.sha256(raw_parent).hexdigest()
                if (
                    stage is None
                    or stage.output_id != parent.id
                    or parent_digest != stage.output_sha256
                    or raw_parent != canonical_standing_fact_plan_bytes(parent)
                ):
                    raise ValueError(error)
                parents.append(parent)
                parent_refs.append((parent.id, parent_digest, parent.paragraph_node_id))
        preview, plan = self.retained.preview, self.retained.plan
        expected_parent_refs = {
            (ref.plan_id, ref.sha256, ref.paragraph_node_id) for ref in preview.parent_plans
        }
        if (
            tuple(parents) != self.retained.parents
            or len(parent_refs) != len(preview.parent_plans)
            or set(parent_refs) != expected_parent_refs
            or plan.parent_plans != preview.parent_plans
        ):
            raise ValueError(error)
        preview_raw = archive.read_document_entity_reconciliation_preview(preview.id)
        plan_raw = archive.read_reconciled_document_proposal_plan(plan.id)
        if (
            hashlib.sha256(preview_raw).hexdigest() != self.retained.preview_sha256
            or preview_raw != canonical_document_entity_reconciliation_preview_bytes(preview)
            or hashlib.sha256(plan_raw).hexdigest() != self.retained.plan_sha256
            or plan_raw != canonical_reconciled_document_proposal_plan_bytes(plan)
            or tuple(item.id for item in plan.proposed_changes)
            != self.change_set.proposed_change_ids
        ):
            raise ValueError(error)


@dataclass(frozen=True)
class VerifiedAssertionPublication:
    """The exact selected proof within its internal verified review source."""

    source: VerifiedReviewSource
    proof: ReviewPatchProof

    @property
    def archive(self) -> CommittedGraphArchive:
        return self.source.archive

    def retained_for(
        self,
        proposal: ProposedChange,
        ledger: HybridStandingFactLedger,
        archive: StandingFactPublicationArchive,
    ) -> RetainedDocumentPlan:
        error = "Verified review publication differs from its exact selected source proof."
        source, proof = self.source, self.proof
        if ledger is not source.ledger or archive is not source.archive:
            raise ValueError(error)
        if not any(proof in patch.proofs for patch in source.board.patches):
            raise ValueError(error)
        reconciliation = proposal.proposed_json.get("identity_reconciliation")
        if (
            proposal.id != proof.proposal_id
            or proposal.source_id != source.run.source_id
            or proposal.document_id != source.run.document_id
            or proposal.proposed_json.get("record_type") != "Assertion"
            or _sha(proposal.proposed_json) != proof.proposed_body_sha256
            or not isinstance(reconciliation, dict)
            or reconciliation.get("preview_id") != source.retained.preview.id
            or reconciliation.get("parent_proposed_change_id") != proof.parent_proposal_id
        ):
            raise ValueError(error)
        source.verify_retained_pins()
        return source.retained


class ReviewPatchAcceptanceValidator(Protocol):
    def __call__(
        self,
        proposal: ProposedChange,
        *,
        verified_publication: VerifiedAssertionPublication | None = None,
    ) -> None: ...


def build_review_patch_board(
    ingestion_run_id: str,
    ledger: ReviewPatchLedger,
    archive: CommittedGraphArchive,
) -> ReviewPatchBoard:
    """Display the existing verified source board without exposing its internal authority."""
    return read_verified_review_source(ingestion_run_id, ledger, archive).board


def read_verified_review_source(
    ingestion_run_id: str,
    ledger: ReviewPatchLedger,
    archive: CommittedGraphArchive,
) -> VerifiedReviewSource:
    """Reopen one captured run's exact committed prefix and HP9 closure, never write."""
    run = ledger.get_ingestion_run(ingestion_run_id)
    if run is None or run.id != ingestion_run_id or run.status is not IngestionRunStatus.CAPTURED:
        raise ValueError("Review board requires one captured ingestion with a closed change set.")
    analysis = require_ingestion_analysis(run, ledger)
    change_set = require_ingestion_change_set(run, analysis, ledger)
    bindings = load_committed_paragraph_receipt_bindings(run.id, ledger, archive)
    coverage = read_ingestion_coverage_bytes(change_set, archive)
    if coverage is None:
        raise ValueError("Review board requires the retained document coverage.")
    report_id, payload, digest = coverage
    report = hybrid_document_coverage_report_from_bytes(payload)
    if (
        report.id != report_id
        or digest != change_set.coverage_report_digest
        or report.representation_id != change_set.representation_id
        or tuple(
            (
                checkpoint.ordinal,
                checkpoint.paragraph_node_id,
                checkpoint.receipt_id,
                checkpoint.receipt_sha256,
            )
            for checkpoint, _ in bindings
        )
        != tuple(
            (r.ordinal, r.paragraph_node_id, r.receipt_id, r.receipt_sha256) for r in report.records
        )
        or report.required_paragraph_count != len(bindings)
        or any(
            (
                record.input_fingerprint,
                record.status,
                record.proposed_change_ids,
                record.gap_reasons,
            )
            != (
                validated.receipt.input_fingerprint,
                validated.receipt.status,
                validated.receipt.proposed_change_ids,
                validated.receipt.gap_reasons,
            )
            for record, (_, validated) in zip(report.records, bindings, strict=True)
        )
    ):
        raise ValueError("Review board coverage differs from the actual committed prefix.")
    manifest = load_hybrid_pipeline_policy_manifest(report.policy_manifest_id, archive)
    if (
        report.policy_manifest_sha256
        != hashlib.sha256(archive.read_hybrid_pipeline_policy_manifest(manifest.id)).hexdigest()
        or len(manifest.work_items) != len(bindings)
        or any(v.receipt.policy_manifest_id != manifest.id for _, v in bindings)
    ):
        raise ValueError("Review board coverage differs from its retained policy.")
    prefix = _replay_committed_graph_bindings(run.id, ledger, archive, bindings)
    parents = tuple(
        plan
        for _, validated in bindings
        if isinstance(
            plan := validated.stage_outputs.get(HybridStageId.HP10_STANDING_FACTS), StandingFactPlan
        )
    )
    from kotekomi_application.committed_graph_delta import (
        read_graph_identity_reconciliation_authority,
    )

    graph_authority = read_graph_identity_reconciliation_authority(
        run.id, ledger, archive, bindings=bindings, prefix=prefix
    )
    retained = read_document_plan_from_parents(
        parents,
        graph_authority=graph_authority,
        representation_id=change_set.representation_id,
        proposed_change_ids=change_set.proposed_change_ids,
        ledger=ledger,
        archive=archive,
    )
    if retained is None:
        raise ValueError("Review board requires exact ordinary HP9 closure.")
    plan = retained.plan
    require_committed_document_activity(
        ledger.get_provenance_activity(plan.provenance_activity_id),
        change_set.proposed_change_ids,
        expected_preview_id=plan.parent_preview_id,
    )
    actual: dict[str, ProposedChange] = {}
    for change in plan.proposed_changes:
        current = ledger.get_proposed_change(change.id)
        if (
            current is None
            or current.id != change.id
            or current.source_id != run.source_id
            or current.document_id != run.document_id
            or current.provenance_activity_id != plan.provenance_activity_id
            or (current.original_proposed_json or current.proposed_json) != change.proposed_json
        ):
            raise ValueError("Review board proposal differs from exact HP9 publication.")
        actual[change.id] = current
    members, patches = _project_board(plan.proposed_changes, actual, prefix, ledger=ledger)
    context_ids = {
        record_id for patch in patches for record_id in patch.accepted_context_record_ids
    }
    current_head, current_status = read_accepted_graph_head_revision(ledger)
    board = ReviewPatchBoard(
        ingestion_run_id=run.id,
        change_set_id=change_set.id,
        change_set_sha256=change_set.change_set_digest,
        hp9_plan_id=plan.id,
        hp9_plan_sha256=retained.plan_sha256,
        pinned_base_sha256=prefix.base_sha256,
        current_head_sha256=current_head,
        current_head_status=current_status,
        committed_delta_sha256s=prefix.delta_sha256s,
        members=members,
        accepted_context=tuple(
            record.model_dump(mode="json")
            for record in prefix.base.records
            if record.id in context_ids
        ),
        patches=patches,
    )
    return VerifiedReviewSource(
        board,
        retained,
        run,
        change_set,
        manifest.id,
        report.policy_manifest_sha256,
        report_id,
        bindings,
        prefix,
        ledger,
        archive,
    )


def reuse_approved_dependency(
    expected_body: dict[str, JsonValue],
    record_type: str,
    record_id: str,
    current: ProposedChange,
    accepted: object,
    activities: tuple[ProvenanceActivity, ...],
    qualified_subject_id: str | None = None,
) -> ProvenanceActivity:
    original = expected_body.get("record")
    if (
        record_type not in {"Actor", "Organization", "Event"}
        or not isinstance(original, dict)
        or not isinstance(accepted, BaseModel)
        or current.review_status != ReviewStatus.APPROVED
        or current.proposed_json != expected_body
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
    typed = proposed_record_from_json(record_type=record_type, record_json=retained)
    if (
        current.accepted_json != typed.model_dump(mode="json")
        or accepted.model_dump(mode="json") != current.accepted_json
    ):
        raise ValueError("Approved prerequisite does not match its original typed record.")
    # Prior approval reviewer is not recorded directly on ProposedChange.
    # Match the exact existing approval activity; never infer from accepted ID.
    matching = [
        activity
        for activity in activities
        if activity.activity_type == APPROVED_ACTIVITY_TYPE
        and activity.input_ids == (current.id,)
        and activity.output_ids == (record_id,)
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


def _project_board(
    changes: tuple[PlannedProposedChange, ...],
    actual: dict[str, ProposedChange],
    prefix: CommittedGraphPrefix,
    *,
    ledger: ReviewPatchLedger | None = None,
) -> tuple[tuple[ReviewPatchMember, ...], tuple[ReviewPatch, ...]]:
    parent_to_final: dict[str, str] = {}
    records: dict[str, ReviewPacketRecord] = {}
    by_record: dict[str, list[str]] = {}
    parent_ids: dict[str, tuple[str, ...]] = {}
    proofs = _qualified_roots(prefix)
    receipts_by_parent: dict[str, set[str]] = {}
    for delta in prefix.deltas:
        for ref in delta.planned_records:
            receipts_by_parent.setdefault(ref.proposal_id, set()).add(delta.identity.receipt_id)
    retained_ids = set(receipts_by_parent)
    for change in changes:
        record_type = change.proposed_json.get("record_type")
        if not isinstance(record_type, str):
            raise ValueError("Review board requires exact proposed record type.")
        record = proposed_record_from_json(
            record_type=record_type,
            record_json=_object(change.proposed_json.get("record"), "record"),
        )
        records[change.id] = record
        by_record.setdefault(record.id, []).append(change.id)
        parent_ids[change.id] = _parent_ids(change)
        for parent_id in parent_ids[change.id]:
            if parent_id in parent_to_final:
                raise ValueError("HP9 maps one parent proposal to multiple final members.")
            parent_to_final[parent_id] = change.id
    if set(parent_to_final) != retained_ids or not proofs.keys() <= parent_to_final.keys():
        raise ValueError(
            "Review board HP9 membership differs from committed graph plan references."
        )

    base_ids = {record.id for record in prefix.base.records}
    changes_by_id = {change.id: change for change in changes}
    dependency_members: set[str] = set()
    root_groups: dict[str, list[tuple[PlannedProposedChange, _RootProof | None]]] = {}
    for change in changes:
        if change.proposed_json["record_type"] != "Assertion":
            continue
        root_proofs = tuple(proofs[p] for p in parent_ids[change.id] if p in proofs)
        if len(root_proofs) > 1:
            raise ValueError("Review board Assertion has competing qualified source roots.")
        proof = root_proofs[0] if root_proofs else None
        root_groups.setdefault(_stable_root_id(change, proof), []).append((change, proof))

    patches: list[ReviewPatch] = []
    changed_ids = {
        change.id for change in changes if actual[change.id].proposed_json != change.proposed_json
    }
    # One exact current-approval proof per shared prerequisite in this board snapshot.
    # Plan preparation independently verifies it again and records the read set.
    reusable_dependencies: set[str] = set()
    if ledger is not None:
        for proposal_id, member in records.items():
            if (
                proposal_id in changed_ids
                or actual[proposal_id].review_status != ReviewStatus.APPROVED
                or not isinstance(member, (Actor, Organization, Event))
                or member.id in base_ids
            ):
                continue
            accepted = (
                ledger.get_actor(member.id)
                if isinstance(member, Actor)
                else ledger.get_organization(member.id)
                if isinstance(member, Organization)
                else ledger.get_event(member.id)
            )
            try:
                reuse_approved_dependency(
                    changes_by_id[proposal_id].proposed_json,
                    str(changes_by_id[proposal_id].proposed_json["record_type"]),
                    member.id,
                    actual[proposal_id],
                    accepted,
                    ledger.list_provenance_activities_for_input(proposal_id),
                )
            except ValueError:
                continue
            reusable_dependencies.add(proposal_id)
    for root_id, group in root_groups.items():
        root_ids = {change.id for change, _ in group}
        dependency_ids: set[str] = set()
        context_ids: set[str] = set()
        blocked: set[str] = set()
        variants: list[ReviewPatchProof] = []
        active_statuses: list[Literal["ready", "held"]] = []
        for change, proof in group:
            variant_dependencies: set[str] = set()
            variant_context: set[str] = set()
            variant_blocked: set[str] = set()
            pending = actual[change.id].review_status == ReviewStatus.PENDING
            if proof is None:
                variant_blocked.add("no_committed_qualified_source_root")
            elif proof.held_reason:
                variant_blocked.add(proof.held_reason)
            # Follow only this variant's exact retained dependencies. A later
            # mutation is not requalified by the original archived proof.
            queue = [change.id]
            if proof is not None:
                for parent_id in proof.parent_dependency_ids:
                    final_id = parent_to_final.get(parent_id)
                    if final_id is None:
                        variant_blocked.add(f"missing_committed_dependency:{parent_id}")
                    else:
                        queue.append(final_id)
            object_participants: list[AssertionObjectParticipant] = []
            participant_omissions: list[str] = []
            subject_source, literal_object_source = _source_endpoint_selectors(
                proof, records[change.id]
            )
            if (
                proof is not None
                and isinstance(proof.neighborhood, QualifiedEventNeighborhood)
                and literal_object_source is not None
                and proof.neighborhood.literal_participant_roles
            ):
                for participant, role in proof.neighborhood.literal_participant_roles:
                    final_id = parent_to_final.get(participant.proposal_id or "")
                    member = records.get(final_id) if final_id is not None else None
                    if (
                        participant.binding_status != "exact_occurrence"
                        or not isinstance(member, (Actor, Organization))
                        or final_id is None
                        or final_id in changed_ids
                        or (
                            member.id not in base_ids
                            and actual[final_id].review_status != ReviewStatus.PENDING
                            and final_id not in reusable_dependencies
                        )
                        or any(
                            kind not in {"Source", "Document", "EvidenceTarget"}
                            and ref not in base_ids
                            for kind, ref in review_record_references(member)
                        )
                    ):
                        participant_omissions.append(f"participant_unavailable:{participant.id}")
                        continue
                    queue.append(final_id)
                    object_participants.append(
                        AssertionObjectParticipant(
                            evidence_target_id=literal_object_source.evidence_target_id,
                            start_char=participant.span.start,
                            end_char=participant.span.end,
                            exact_text=participant.span.text,
                            entity_id=member.id,
                            role=role,
                        )
                    )
            seen: set[str] = set()
            while queue:
                proposal_id = queue.pop()
                if proposal_id in seen:
                    continue
                seen.add(proposal_id)
                if proposal_id in changed_ids:
                    variant_blocked.add(f"current_proposal_body_changed:{proposal_id}")
                if proposal_id != change.id:
                    record_id = records[proposal_id].id
                    if record_id in base_ids:
                        variant_context.add(record_id)
                        continue
                    variant_dependencies.add(proposal_id)
                    if (
                        actual[proposal_id].review_status != ReviewStatus.PENDING
                        and proposal_id not in reusable_dependencies
                    ):
                        variant_blocked.add(
                            f"dependency_{actual[proposal_id].review_status.value}:{proposal_id}"
                        )
                for kind, record_id in review_record_references(records[proposal_id]):
                    if kind in {"Source", "Document", "EvidenceTarget"}:
                        # Exact evidence/source parents are already verified by HP9.
                        continue
                    if record_id in base_ids:
                        variant_context.add(record_id)
                        continue
                    choices = by_record.get(record_id, [])
                    if len(choices) != 1:
                        variant_blocked.add(
                            f"{'ambiguous' if choices else 'missing'}_dependency:{kind}:{record_id}"
                        )
                    else:
                        queue.append(choices[0])
            attachment_id: str | None = None
            attachment_omission: str | None = None
            if proof is not None and proof.event_parent_id is not None:
                final_id = parent_to_final.get(proof.event_parent_id)
                event = records.get(final_id) if final_id is not None else None
                claim = records[change.id]
                if not isinstance(event, Event) or final_id is None:
                    attachment_omission = "missing_exact_event"
                elif final_id in changed_ids:
                    attachment_omission = "event_proposal_changed"
                elif (
                    not isinstance(claim, ProposedAssertion)
                    or not claim.subject_entity_id
                    or not claim.subject_entity_id.startswith(("act_", "org_"))
                ):
                    attachment_omission = "event_subject_unavailable"
                elif event.id in base_ids:
                    attachment_omission = "pinned_event_requires_separate_review"
                elif any(
                    ref != claim.subject_entity_id and ref not in base_ids
                    for _, ref in review_record_references(event)
                ):
                    attachment_omission = "event_has_other_unreviewed_dependencies"
                else:
                    existing = ledger.get_event(event.id) if ledger is not None else None
                    state = actual[final_id]
                    if state.review_status == ReviewStatus.PENDING and existing is None:
                        attachment_id = final_id
                    elif state.review_status == ReviewStatus.APPROVED and existing is not None:
                        assert ledger is not None
                        try:
                            reuse_approved_dependency(
                                changes_by_id[final_id].proposed_json,
                                "Event",
                                event.id,
                                state,
                                existing,
                                ledger.list_provenance_activities_for_input(final_id),
                                claim.subject_entity_id,
                            )
                        except ValueError:
                            attachment_omission = "event_accepted_body_differs"
                        else:
                            attachment_id = final_id
                    else:
                        attachment_omission = "event_unavailable_for_attachment"
                    if attachment_id is not None:
                        variant_dependencies.add(attachment_id)
                        variant_context.update(
                            ref for _, ref in review_record_references(event) if ref in base_ids
                        )
            variant_status: Literal["ready", "held", "history"] = "history"
            if pending:
                variant_status = "held" if variant_blocked else "ready"
                active_statuses.append(variant_status)
                blocked.update(variant_blocked)
                dependency_members.update(variant_dependencies)
            dependency_ids.update(variant_dependencies)
            context_ids.update(variant_context)
            if proof is not None:
                variants.append(
                    ReviewPatchProof(
                        proposal_id=change.id,
                        parent_proposal_id=next(
                            parent for parent in parent_ids[change.id] if parent in proofs
                        ),
                        proposed_body_sha256=_sha(change.proposed_json),
                        neighborhood=proof.neighborhood,
                        status=variant_status,
                        dependency_proposal_ids=tuple(sorted(variant_dependencies)),
                        accepted_context_record_ids=tuple(sorted(variant_context)),
                        blocked_reasons=tuple(sorted(variant_blocked)),
                        source_relation=proof.source_relation,
                        subject_source=subject_source,
                        literal_object_source=literal_object_source,
                        object_participants=tuple(
                            sorted(object_participants, key=lambda item: item.start_char)
                        ),
                        object_participant_omissions=tuple(participant_omissions),
                        event_attachment_proposal_id=attachment_id,
                        event_attachment_omission=attachment_omission,
                    )
                )
        status: Literal["ready", "held", "history"] = (
            "ready" if "ready" in active_statuses else "held" if active_statuses else "history"
        )
        proof = group[0][1]
        patches.append(
            ReviewPatch(
                id=root_id,
                source_kind=proof.kind if proof else "unqualified",
                status=status,
                root_proposal_ids=tuple(sorted(root_ids)),
                dependency_proposal_ids=tuple(sorted(dependency_ids - root_ids)),
                accepted_context_record_ids=tuple(sorted(context_ids)),
                source_contexts=proof.contexts if proof else (),
                proofs=tuple(variants),
                blocked_reasons=tuple(sorted(blocked)) if status == "held" else (),
            )
        )
    all_root_ids = {pid for patch in patches for pid in patch.root_proposal_ids}
    # A qualified literal statement already owns this same exact source proposition.
    # Retain its sibling Event candidate, but do not offer a second composition.
    literal_event_parents = {
        neighborhood.literal_event_proposal_id
        for neighborhood in prefix.qualified_event_neighborhoods
        if neighborhood.literal_event_proposal_id is not None
    }
    members: list[ReviewPatchMember] = []
    for change in changes:
        review_status = actual[change.id].review_status
        reason = "current_proposal_body_changed" if change.id in changed_ids else None
        if review_status != ReviewStatus.PENDING:
            disposition: Literal["root", "dependency", "held", "history", "context"] = "history"
        elif change.id in all_root_ids:
            disposition = "root"
        elif records[change.id].id in base_ids:
            disposition = "context"
        elif change.id in dependency_members:
            disposition = "dependency"
        else:
            disposition = "held"
            if (
                isinstance(records[change.id], Event)
                and len(parent_ids[change.id]) == 1
                and parent_ids[change.id][0] in literal_event_parents
            ):
                reason = reason or "source_statement_already_qualified"
            else:
                reason = reason or "candidate_without_qualified_source_root"
        members.append(
            ReviewPatchMember(
                proposal_id=change.id,
                record_type=cast(str, change.proposed_json["record_type"]),
                record_id=records[change.id].id,
                review_status=review_status,
                disposition=disposition,
                parent_proposal_ids=parent_ids[change.id],
                source_receipt_ids=tuple(
                    sorted(
                        {
                            receipt_id
                            for parent_id in parent_ids[change.id]
                            for receipt_id in receipts_by_parent[parent_id]
                        }
                    )
                ),
                proposed_body_sha256=_sha(change.proposed_json),
                proposed_body=change.proposed_json,
                current_body_sha256=_sha(actual[change.id].proposed_json),
                current_body=actual[change.id].proposed_json,
                current_updated_at=actual[change.id].updated_at,
                held_reason=reason,
            )
        )
    return tuple(members), tuple(
        sorted(
            patches,
            key=lambda patch: (
                min(
                    (context.location.start_char for context in patch.source_contexts),
                    default=2**63,
                ),
                patch.id,
            ),
        )
    )
