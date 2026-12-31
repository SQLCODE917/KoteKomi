"""Current source-local identity projection from ordered committed receipts (no writer)."""

from __future__ import annotations

import hashlib
from collections import ChainMap, defaultdict
from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Protocol, Self, cast

from kotekomi_domain import (
    DocumentRepresentationBundle,
    EvidenceTarget,
    IdentityOccurrenceKind,
    ProposedChange,
)
from kotekomi_domain.models import JsonValue
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.accepted_graph_base import (
    AcceptedGraphBase,
    AcceptedGraphBaseArchive,
    PinnedIdentityReadLedger,
    load_accepted_graph_base,
    read_accepted_graph_head_revision,
)
from kotekomi_application.context_planning import PARAGRAPH_SEGMENT_V2, paragraph_source_segments
from kotekomi_application.document_entity_reconciliation import (
    EntityIdentityDecision,
    EntityMentionEvidence,
    VerifiedGraphIdentityAuthority,
    build_document_entity_reconciliation_preview,
    document_entity_reconciliation_preview_from_bytes,
    document_proposed_change_id,
    entity_mention_evidence,
    require_committed_document_activity,
)
from kotekomi_application.hybrid_document_orchestration import (
    HybridStageId,
    ValidatedHybridParagraphReceipt,
    canonical_hybrid_paragraph_receipt_bytes,
    load_hybrid_pipeline_policy_manifest,
    named_source_policy,
)
from kotekomi_application.hybrid_document_references import (
    HybridReferencePreview,
    NamedSourceContextDecision,
    NamedSourceContextPacket,
    NamedSourceJudgmentEvidence,
    QualifiedNamedRoleWitness,
    ReferenceDecision,
    ReferenceKind,
    ReferenceSpan,
    ReferenceStatus,
)
from kotekomi_application.hybrid_mention_interpretation import hybrid_source_segment_id
from kotekomi_application.hybrid_standing_facts import (
    QualifiedStandingFactMember,
    StandingFactPlan,
    qualified_standing_fact_members,
)
from kotekomi_application.identity_occurrence_acceptance import (
    IDENTITY_OCCURRENCE_NORMALIZATION_POLICY,
    IdentityOccurrenceHold,
    IdentityOccurrenceReader,
    IdentityOccurrenceReadLedger,
    build_identity_occurrence_evidence_target,
)
from kotekomi_application.ingestion_inspection_reader import (
    RunningInspectionLedger,
    load_committed_paragraph_receipt_bindings,
)
from kotekomi_application.ingestion_observability import (
    IngestionObservabilityArchive,
    require_ingestion_analysis,
    require_ingestion_change_set,
)
from kotekomi_application.source_ranges import SourceRange


class LocalIdentityLedger(RunningInspectionLedger, IdentityOccurrenceReadLedger, Protocol):
    """Existing committed receipt and accepted identity lookups in one Ledger snapshot."""


class WorkingGraphLedger(LocalIdentityLedger, Protocol):
    """Existing Ledger in one read transaction, not a new projection store."""

    def read_current_accepted_graph_base(self) -> AcceptedGraphBase: ...


class WorkingGraphArchive(IngestionObservabilityArchive, AcceptedGraphBaseArchive, Protocol):
    """Existing immutable archive capabilities."""


class LocalIdentityAuthority(StrEnum):
    PROVISIONAL = "provisional"
    ACCEPTED_OCCURRENCE = "accepted_occurrence"
    EXPLICIT_SOURCE_ALIAS = "explicit_source_alias"
    CONTEXTUAL_NAMED_REFERENCE = "contextual_named_reference"
    QUALIFIED_ROLE_SOURCE_ALIAS = "qualified_role_source_alias"
    HELD = "held"


class LocalIdentityMention(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    mention_id: str
    provisional_entity_id: str
    current_entity_id: str
    display_name: str
    occurrence: EntityMentionEvidence
    receipt_id: str
    paragraph_ordinal: int
    authority: LocalIdentityAuthority
    hold_reason: str | None = None


def source_local_named_ranges(
    mentions: tuple[LocalIdentityMention, ...], support: EvidenceTarget
) -> tuple[SourceRange, ...]:
    """Exact support-relative occurrence ranges, shared by native role consumers."""
    return tuple(
        SourceRange(
            start=selector.location.start_char - support.start_char,
            end=selector.location.end_char - support.start_char,
            text=selector.exact_text,
        )
        for row in mentions
        if (selector := row.occurrence.evidence).source_id == support.source_id
        and selector.document_id == support.document_id
        and selector.location.representation_id == support.representation_id
        and selector.location.text_view_id == support.text_view_id
        and support.start_char
        <= selector.location.start_char
        < selector.location.end_char
        <= support.end_char
    )


def exact_source_local_mention(
    mentions: tuple[LocalIdentityMention, ...],
    *,
    source_id: str,
    document_id: str,
    representation_id: str,
    text_view_id: str,
    span: SourceRange,
) -> LocalIdentityMention | None:
    """A unique exact named occurrence, never a name-text or proximity guess."""
    matches = tuple(
        row
        for row in mentions
        if (selector := row.occurrence.evidence).source_id == source_id
        and selector.document_id == document_id
        and selector.location.representation_id == representation_id
        and selector.location.text_view_id == text_view_id
        and (selector.location.start_char, selector.location.end_char, selector.exact_text)
        == (span.start, span.end, span.text)
    )
    return matches[0] if len(matches) == 1 else None


class LocalQualifiedRoleAliasWitness(BaseModel):
    """Exact two source-local Actor mentions of one already qualified titled role."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    witness: QualifiedNamedRoleWitness
    role_mention_id: str
    subject_mention_id: str
    source_role: SourceRange
    subject: SourceRange


class LocalIdentityRedirect(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    from_entity_id: str
    to_entity_id: str
    basis: Literal[
        "accepted_occurrence",
        "explicit_source_alias",
        "contextual_named_reference",
        "qualified_role_source_alias",
    ]
    evidence_target_id: str | None = None
    accepted_occurrence_id: str | None = None
    authority_activity_id: str | None = None
    authority_occurred_at: datetime | None = None
    reference_decision_id: str | None = None
    alias_declaration_id: str | None = None
    available_by_paragraph_ordinal: int | None = None
    contextual_named_trace_id: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    qualified_role_alias: LocalQualifiedRoleAliasWitness | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def validate_qualified_role_alias(self) -> Self:
        if (self.basis == "qualified_role_source_alias") != (self.qualified_role_alias is not None):
            raise ValueError("Qualified role identity redirect requires its exact role witness.")
        if self.qualified_role_alias is not None and (
            self.from_entity_id == self.to_entity_id
            or self.available_by_paragraph_ordinal is None
            or self.qualified_role_alias.role_mention_id
            == self.qualified_role_alias.subject_mention_id
            or any(
                value is not None
                for value in (
                    self.evidence_target_id,
                    self.accepted_occurrence_id,
                    self.authority_activity_id,
                    self.authority_occurred_at,
                    self.reference_decision_id,
                    self.alias_declaration_id,
                    self.contextual_named_trace_id,
                )
            )
        ):
            raise ValueError(
                "Qualified role identity redirect conflicts with another identity authority."
            )
        return self


class LocalRoleReferenceWitness(BaseModel):
    """Existing role context retained without asserting its antecedent as identity authority."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    reference_decision: ReferenceDecision
    antecedent: ReferenceSpan
    subject_provisional_entity_id: str
    complete_proposition_id: str
    scope: Literal["literal_source_context_only"] = "literal_source_context_only"


class LegacyLocalCandidateMapping(BaseModel):
    """One already committed HP9 batch candidate, never a stable binding or redirect."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    mention_id: str
    provisional_entity_id: str
    decision: EntityIdentityDecision
    status: Literal["legacy_batch_candidate"] = "legacy_batch_candidate"


class LocalIdentityProjection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    ingestion_run_id: str
    authority_view: Literal["current_ledger_state", "pinned_accepted_base"] = "current_ledger_state"
    receipt_ids: tuple[str, ...]
    mentions: tuple[LocalIdentityMention, ...]
    redirects: tuple[LocalIdentityRedirect, ...]
    role_reference_witnesses: tuple[LocalRoleReferenceWitness, ...]
    legacy_candidate_preview_id: str | None = None
    legacy_candidate_mappings: tuple[LegacyLocalCandidateMapping, ...] = ()


class WorkingGraphProjection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    base_sha256: str
    base: AcceptedGraphBase
    identities: LocalIdentityProjection
    current_head_sha256: str | None
    current_head_status: Literal["available", "validation_failed", "storage_unavailable"] = (
        "available"
    )

    @model_validator(mode="after")
    def validate_head_status(self) -> Self:
        if (self.current_head_sha256 is not None) != (self.current_head_status == "available"):
            raise ValueError("Current graph head revision and availability must agree.")
        return self


def local_provisional_entity_id(representation_id: str, record_type: str, mention_id: str) -> str:
    """Source occurrence and kind, never a name or a batch reconciliation key."""
    if record_type not in {"Actor", "Organization"}:
        raise ValueError("Local identity handle requires one admitted named entity kind.")
    return (
        "lid_"
        + hashlib.sha256(
            "\x1f".join((representation_id, record_type, mention_id)).encode()
        ).hexdigest()[:24]
    )


def project_local_identities(
    ingestion_run_id: str,
    ledger: LocalIdentityLedger,
    archive: IngestionObservabilityArchive,
) -> LocalIdentityProjection:
    """Read a committed prefix with today's explicit accepted authority, without changing it."""
    return _project_local_identity_authority(
        ingestion_run_id, ledger, archive, ledger, "current_ledger_state"
    )


def project_working_graph(
    ingestion_run_id: str,
    ledger: WorkingGraphLedger,
    archive: WorkingGraphArchive,
) -> WorkingGraphProjection:
    """Run-pinned accepted base plus exact committed provisional prefix; no rebase."""
    run = ledger.get_ingestion_run(ingestion_run_id)
    if run is None or run.id != ingestion_run_id or run.accepted_graph_base_sha256 is None:
        raise ValueError(
            "IngestionRun has no pinned accepted graph base; historical view unavailable."
        )
    base = load_accepted_graph_base(run.accepted_graph_base_sha256, archive)
    identities = _project_local_identity_authority(
        ingestion_run_id, ledger, archive, PinnedIdentityReadLedger(base), "pinned_accepted_base"
    )
    head, status = read_accepted_graph_head_revision(ledger)
    return WorkingGraphProjection(
        base_sha256=run.accepted_graph_base_sha256,
        base=base,
        identities=identities,
        current_head_sha256=head,
        current_head_status=status,
    )


def _project_local_identity_authority(
    ingestion_run_id: str,
    ledger: LocalIdentityLedger,
    archive: IngestionObservabilityArchive,
    identity_ledger: IdentityOccurrenceReadLedger,
    authority_view: Literal["current_ledger_state", "pinned_accepted_base"],
) -> LocalIdentityProjection:
    bindings = load_committed_paragraph_receipt_bindings(ingestion_run_id, ledger, archive)
    receipts = tuple(validated for _, validated in bindings)
    named = (
        bool(receipts)
        and named_source_policy(
            load_hybrid_pipeline_policy_manifest(receipts[0].receipt.policy_manifest_id, archive)
        )
        is not None
    )
    if named and authority_view != "pinned_accepted_base":
        raise ValueError("The latest-state named source identity view is not yet supported.")
    run = ledger.get_ingestion_run(ingestion_run_id)
    if run is None:
        raise ValueError("Local identity projection lacks its exact IngestionRun.")
    graph_authority = None
    prefix = None
    if named or run.document_reconciliation_policy_id is not None:
        # Same already validated receipts, pinned graph and existing HP9 authority.
        from kotekomi_application.committed_graph_delta import (
            CommittedGraphArchive,
            CommittedGraphLedger,
            _replay_committed_graph_bindings,  # pyright: ignore[reportPrivateUsage]
            read_graph_identity_reconciliation_authority,
        )

        graph_ledger = cast(CommittedGraphLedger, ledger)
        graph_archive = cast(CommittedGraphArchive, archive)
        prefix = _replay_committed_graph_bindings(
            ingestion_run_id, graph_ledger, graph_archive, bindings
        )
        graph_authority = read_graph_identity_reconciliation_authority(
            ingestion_run_id, graph_ledger, graph_archive, bindings=bindings, prefix=prefix
        )
    projection = (
        prefix.identities
        if prefix is not None and authority_view == "pinned_accepted_base"
        else _fold_local_identity_receipts(ingestion_run_id, receipts, identity_ledger)
    )
    preview_id, legacy = _read_legacy_candidate_mappings(
        ingestion_run_id,
        receipts,
        projection,
        ledger,
        archive,
        graph_authority=graph_authority,
    )
    return projection.model_copy(
        update={
            "authority_view": authority_view,
            "legacy_candidate_preview_id": preview_id,
            "legacy_candidate_mappings": legacy,
        }
    )


def _read_legacy_candidate_mappings(
    ingestion_run_id: str,
    receipts: tuple[ValidatedHybridParagraphReceipt, ...],
    projection: LocalIdentityProjection,
    ledger: LocalIdentityLedger,
    archive: IngestionObservabilityArchive,
    *,
    graph_authority: VerifiedGraphIdentityAuthority | None = None,
) -> tuple[str | None, tuple[LegacyLocalCandidateMapping, ...]]:
    """Read completed batch compatibility evidence, without recomputing a prefix cluster."""
    run = ledger.get_ingestion_run(ingestion_run_id)
    if run is None or run.id != ingestion_run_id:
        raise ValueError("Local identity projection lacks its exact IngestionRun.")
    if run.ingestion_change_set_id is None:
        return None, ()
    analysis = require_ingestion_analysis(run, ledger)
    change_set = require_ingestion_change_set(run, analysis, ledger)
    if not change_set.proposed_change_ids:
        if projection.mentions:
            raise ValueError("Committed HP9 change set omits its admitted identity occurrences.")
        return None, ()
    seed = ledger.get_proposed_change(change_set.proposed_change_ids[0])
    activity = require_committed_document_activity(
        ledger.get_provenance_activity(seed.provenance_activity_id)
        if seed and seed.provenance_activity_id
        else None,
        change_set.proposed_change_ids,
    )
    preview_id = activity.input_ids[0]
    preview = document_entity_reconciliation_preview_from_bytes(
        archive.read_document_entity_reconciliation_preview(preview_id)
    )
    parent_refs = {
        (stage.output_id, stage.output_sha256, item.receipt.paragraph_node_id)
        for item in receipts
        for stage in item.receipt.stages
        if stage.stage_id is HybridStageId.HP10_STANDING_FACTS
        and stage.output_id is not None
        and stage.output_sha256 is not None
    }
    if (
        preview.id != preview_id
        or preview.representation_id != change_set.representation_id
        or {(p.plan_id, p.sha256, p.paragraph_node_id) for p in preview.parent_plans} != parent_refs
    ):
        raise ValueError("Legacy identity candidates do not match the committed receipt parents.")
    if run.document_reconciliation_policy_id is not None:
        if graph_authority is None or preview != build_document_entity_reconciliation_preview(
            tuple(
                plan
                for r in receipts
                if isinstance(
                    plan := r.stage_outputs.get(HybridStageId.HP10_STANDING_FACTS), StandingFactPlan
                )
            ),
            ledger,
            representation_id=change_set.representation_id,
            graph_authority=graph_authority,
        ):
            raise ValueError(
                "HP9 identity mapping differs from its exact committed graph authority."
            )
    elif preview.graph_identity_proof is not None:
        raise ValueError("Historical Run cannot carry current HP9 graph identity proof.")
    mentions_by_proposal = {row.occurrence.proposed_change_id: row for row in projection.mentions}
    members = {item.proposed_change_id: item for j in preview.justifications for item in j.evidence}
    if members != {key: row.occurrence for key, row in mentions_by_proposal.items()}:
        raise ValueError("Legacy identity candidates differ from exact source member occurrences.")
    decisions_by_cluster: dict[str, list[str]] = {}
    for decision in preview.decisions:
        decisions_by_cluster.setdefault(decision.cluster_id, []).append(decision.id)
    committed = tuple(
        row
        for row in ledger.list_proposed_changes_for_stable_labels(
            tuple(c.record_id for c in preview.clusters)
        )
        if row.provenance_activity_id == activity.id and row.id in change_set.proposed_change_ids
    )
    by_cluster: dict[str, tuple[ProposedChange, dict[str, JsonValue], dict[str, JsonValue]]] = {}
    for row in committed:
        body = row.original_proposed_json or row.proposed_json
        proof = body.get("identity_reconciliation")
        cluster_id = proof.get("cluster_id") if isinstance(proof, dict) else None
        if (
            not isinstance(proof, dict)
            or not isinstance(cluster_id, str)
            or cluster_id in by_cluster
        ):
            raise ValueError(
                "Legacy identity candidate record has missing or repeated cluster proof."
            )
        by_cluster[cluster_id] = (row, body, proof)
    if len(by_cluster) != len(preview.clusters):
        raise ValueError("Legacy identity candidate records differ from the committed batch.")
    for cluster in preview.clusters:
        pair = by_cluster.get(cluster.id)
        if pair is None:
            raise ValueError(
                "Legacy identity candidate cluster is missing from the committed batch."
            )
        row, body, proof = pair
        member_scopes = {
            (members[member_id].evidence.source_id, members[member_id].evidence.document_id)
            for member_id in cluster.member_proposed_change_ids
        }
        record = body.get("record")
        if (
            member_scopes != {(row.source_id, row.document_id)}
            or row.id != document_proposed_change_id(activity.id, body)
            or body.get("record_type") != cluster.record_type
            or not isinstance(record, dict)
            or record.get("id") != cluster.record_id
            or body.get("stable_label") != cluster.record_id
            or proof.get("preview_id") != preview.id
            or proof.get("justification_id") != cluster.justification_id
            or proof.get("decision_ids") != decisions_by_cluster[cluster.id]
            or proof.get("member_proposed_change_ids") != list(cluster.member_proposed_change_ids)
        ):
            raise ValueError("Legacy identity candidate records differ from the committed batch.")
    return preview_id, tuple(
        LegacyLocalCandidateMapping(
            mention_id=mentions_by_proposal[d.proposed_change_id].mention_id,
            provisional_entity_id=mentions_by_proposal[d.proposed_change_id].provisional_entity_id,
            decision=d,
        )
        for d in preview.decisions
    )


class LocalIdentityAppend(BaseModel):
    """One source-ordered prepared identity addition, not a whole-prefix copy."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    ordinal: Annotated[int, Field(ge=0)]
    receipt_id: str
    receipt_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    representation_id: str
    policy_manifest_id: str
    policy_manifest_sha256: str
    paragraph_node_id: str
    mentions: tuple[LocalIdentityMention, ...] = ()
    redirects: tuple[LocalIdentityRedirect, ...] = ()
    role_reference_witnesses: tuple[LocalRoleReferenceWitness, ...] = ()


type _SpanKey = tuple[str, str, str, int, int, str]


class LocalIdentityFold:
    """One indexed source-prefix fold; prepare current changes, then commit/apply."""

    def __init__(self, ingestion_run_id: str, ledger: IdentityOccurrenceReadLedger) -> None:
        self._run_id = ingestion_run_id
        self._accepted = IdentityOccurrenceReader(ledger)
        self._mentions: dict[str, LocalIdentityMention] = {}
        self._by_span: dict[_SpanKey, list[LocalIdentityMention]] = {}
        self._by_handle: dict[str, LocalIdentityMention] = {}
        self._redirects: dict[str, LocalIdentityRedirect] = {}
        self._node_ordinals: dict[str, int] = {}
        self._witnesses: list[LocalRoleReferenceWitness] = []
        self._applied: list[LocalIdentityAppend] = []
        self._seen: dict[str, LocalIdentityAppend] = {}
        self._scope: tuple[str, str, str] | None = None

    def has_exact_actor_authority(
        self,
        source_id: str,
        bundle: DocumentRepresentationBundle,
        span: ReferenceSpan,
    ) -> bool:
        view = next(item for item in bundle.text_views if item.id == span.text_view_id)
        target = _source_occurrence_target(
            source_id=source_id,
            document_id=bundle.representation.document_id,
            representation_id=span.representation_id,
            text_view_id=span.text_view_id,
            text_view_digest=view.content_digest,
            start=span.start_char,
            end=span.end_char,
            text=span.text,
            node_id=span.node_id,
        )
        try:
            return self._accepted.read(target, IdentityOccurrenceKind.ACTOR) is not None
        except IdentityOccurrenceHold:
            # Conflict or wrong kind is already a deterministic hold, not a model task.
            return True

    def prepare(
        self,
        validated: ValidatedHybridParagraphReceipt,
        receipt_digest: str,
        *,
        ordinal: int | None = None,
        named_context_verified: bool = False,
        qualified_facts: tuple[QualifiedStandingFactMember, ...] | None = None,
    ) -> LocalIdentityAppend:
        receipt = validated.receipt
        prior = self._seen.get(receipt.id)
        if prior is not None:
            if prior.receipt_sha256 != receipt_digest or (
                ordinal is not None and ordinal != prior.ordinal
            ):
                raise ValueError("Repeated local identity receipt differs from its exact evidence.")
            return prior
        ordinal = len(self._applied) if ordinal is None else ordinal
        if ordinal != len(self._applied):
            raise ValueError("Local identity fold requires the next contiguous paragraph.")
        current_scope = (
            receipt.representation_id,
            receipt.policy_manifest_id,
            receipt.policy_manifest_sha256,
        )
        if self._scope is not None and current_scope != self._scope:
            raise ValueError("Local identity fold cannot mix foreign receipt scopes.")
        if validated.node.id in self._node_ordinals:
            raise ValueError(
                "Local identity fold repeats a paragraph with different receipt evidence."
            )
        header = LocalIdentityAppend(
            ordinal=ordinal,
            receipt_id=receipt.id,
            receipt_sha256=receipt_digest,
            representation_id=receipt.representation_id,
            policy_manifest_id=receipt.policy_manifest_id,
            policy_manifest_sha256=receipt.policy_manifest_sha256,
            paragraph_node_id=validated.node.id,
        )
        plan = validated.stage_outputs.get(HybridStageId.HP10_STANDING_FACTS)
        if not isinstance(plan, StandingFactPlan):
            return header
        references = validated.stage_outputs.get(HybridStageId.HP2_REFERENCES)
        mentions: dict[str, LocalIdentityMention] = {}
        redirects: dict[str, LocalIdentityRedirect] = {}
        views = {view.id: view for view in validated.bundle.text_views}
        members = sorted(
            entity_mention_evidence(plan.proposed_changes, validated.bundle),
            key=lambda item: (
                item.evidence.location.start_char,
                item.evidence.location.end_char,
                item.proposed_change_id,
            ),
        )
        for member in members:
            mention_id = cast(str, member.hybrid_lineage["mention_candidate_id"])
            if mention_id in self._mentions or mention_id in mentions:
                raise ValueError("Local identity fold repeats one admitted MentionID.")
            selector = member.evidence
            location = selector.location
            if location.node_ids != (validated.node.id,):
                raise ValueError("Local identity occurrence belongs to a different paragraph.")
            handle = local_provisional_entity_id(
                receipt.representation_id, member.record_type, mention_id
            )
            view = views[location.text_view_id]
            target = _source_occurrence_target(
                source_id=selector.source_id,
                document_id=selector.document_id,
                representation_id=location.representation_id,
                text_view_id=location.text_view_id,
                text_view_digest=view.content_digest,
                start=location.start_char,
                end=location.end_char,
                text=selector.exact_text,
                node_id=validated.node.id,
            )
            kind = (
                IdentityOccurrenceKind.ACTOR
                if member.record_type == "Actor"
                else IdentityOccurrenceKind.ORGANIZATION
            )
            authority = LocalIdentityAuthority.PROVISIONAL
            hold = None
            identity_id = handle
            display_name = member.observed_name
            try:
                proof = self._accepted.read(target, kind)
            except IdentityOccurrenceHold as error:
                proof = None
                authority = LocalIdentityAuthority.HELD
                hold = error.reason.value
            if proof is not None:
                identity_id = proof.identity.id
                display_name = proof.identity.name
                authority = LocalIdentityAuthority.ACCEPTED_OCCURRENCE
                redirects[handle] = LocalIdentityRedirect(
                    from_entity_id=handle,
                    to_entity_id=identity_id,
                    basis="accepted_occurrence",
                    evidence_target_id=target.id,
                    accepted_occurrence_id=proof.occurrence.id,
                    authority_activity_id=proof.activity.id,
                    authority_occurred_at=proof.activity.occurred_at,
                )
            mentions[mention_id] = LocalIdentityMention(
                mention_id=mention_id,
                provisional_entity_id=handle,
                current_entity_id=identity_id,
                display_name=display_name,
                occurrence=member,
                receipt_id=receipt.id,
                paragraph_ordinal=ordinal,
                authority=authority,
                hold_reason=hold,
            )

        # The same exact source-position identity rule, restricted to this
        # committed prefix and current paragraph, never future observations.
        new_spans: dict[_SpanKey, list[LocalIdentityMention]] = {}
        for row in mentions.values():
            new_spans.setdefault(_mention_span_key(row), []).append(row)
        by_span = ChainMap(new_spans, self._by_span)
        node_ordinals = ChainMap({validated.node.id: ordinal}, self._node_ordinals)
        all_mentions = ChainMap(mentions, self._mentions)
        all_redirects = ChainMap(redirects, self._redirects)
        by_handle = ChainMap(
            {row.provisional_entity_id: row for row in mentions.values()}, self._by_handle
        )
        witnesses: list[LocalRoleReferenceWitness] = []
        if isinstance(references, HybridReferencePreview):
            decisions_by_candidate: dict[str, list[ReferenceDecision]] = {}
            for decision in references.reference_decisions:
                decisions_by_candidate.setdefault(decision.candidate_id, []).append(decision)
            for mention_id, row in tuple(mentions.items()):
                if row.authority is not LocalIdentityAuthority.PROVISIONAL:
                    continue
                decisions = tuple(decisions_by_candidate.get(mention_id, ()))
                if not decisions:
                    continue
                alias = _explicit_alias_redirect(
                    row, decisions, references, by_span, node_ordinals, all_mentions, all_redirects
                )
                if alias is None:
                    mentions[mention_id] = row.model_copy(
                        update={
                            "authority": LocalIdentityAuthority.HELD,
                            "hold_reason": "reference_not_independently_bound",
                        }
                    )
                else:
                    redirects[row.provisional_entity_id] = alias
                    target = all_mentions[by_handle[alias.to_entity_id].mention_id]
                    mentions[mention_id] = row.model_copy(
                        update={
                            "authority": LocalIdentityAuthority.EXPLICIT_SOURCE_ALIAS,
                            "current_entity_id": target.current_entity_id,
                            "display_name": target.display_name,
                        }
                    )
            if named_context_verified and references.named_source_context is not None:
                _apply_contextual_named_references(
                    mentions,
                    self._mentions,
                    redirects,
                    references.named_source_context,
                    references.named_source_decisions,
                )
            # Existing exact qualified outer proposition context, never a new
            # named participant, coreference guess or inner action.
            decision_by_id = {d.id: d for d in references.reference_decisions}
            antecedents = references.antecedent_spans_by_id()
            for change in plan.proposed_changes:
                lineage = change.proposed_json.get("hybrid_lineage")
                if (
                    not isinstance(lineage, dict)
                    or change.proposed_json.get("record_type") != "Assertion"
                ):
                    continue
                proposition_id = lineage.get("direct_event_complete_proposition_id")
                subject_id = lineage.get("subject_candidate_id")
                ref_ids = lineage.get("role_reference_decision_ids")
                if (
                    not isinstance(proposition_id, str)
                    or not isinstance(subject_id, str)
                    or not isinstance(ref_ids, list)
                ):
                    continue
                subject = all_mentions.get(subject_id)
                if subject is None:
                    continue
                for decision_id in ref_ids:
                    decision = decision_by_id.get(cast(str, decision_id))
                    if (
                        decision is None
                        or decision.status is not ReferenceStatus.RESOLVED
                        or len(decision.antecedent_span_ids) != 1
                    ):
                        continue
                    target = antecedents[decision.antecedent_span_ids[0]]
                    if not any(
                        match.mention_id == subject_id
                        for match in by_span.get(_span_key(target), ())
                    ):
                        continue
                    witnesses.append(
                        LocalRoleReferenceWitness(
                            reference_decision=decision,
                            antecedent=target,
                            subject_provisional_entity_id=subject.provisional_entity_id,
                            complete_proposition_id=proposition_id,
                        )
                    )

        if validated.qualified_role_identity_enabled:
            members = (
                qualified_facts
                if qualified_facts is not None
                else qualified_standing_fact_members(plan)
            )
            for row, target, witness in qualified_role_source_aliases(
                validated, mentions, members, redirects
            ):
                redirects[row.provisional_entity_id] = LocalIdentityRedirect(
                    from_entity_id=row.provisional_entity_id,
                    to_entity_id=target.provisional_entity_id,
                    basis="qualified_role_source_alias",
                    available_by_paragraph_ordinal=ordinal,
                    qualified_role_alias=witness,
                )
                mentions[row.mention_id] = row.model_copy(
                    update={
                        "authority": LocalIdentityAuthority.QUALIFIED_ROLE_SOURCE_ALIAS,
                        "current_entity_id": target.current_entity_id,
                        "display_name": target.display_name,
                    }
                )
        return header.model_copy(
            update={
                "mentions": tuple(mentions.values()),
                "redirects": tuple(redirects.values()),
                "role_reference_witnesses": tuple(witnesses),
            }
        )

    def apply(self, append: LocalIdentityAppend) -> None:
        prior = self._seen.get(append.receipt_id)
        if prior is not None:
            if prior != append:
                raise ValueError("Repeated local identity receipt differs from its exact evidence.")
            return
        if append.ordinal != len(self._applied) or append.paragraph_node_id in self._node_ordinals:
            raise ValueError("Local identity fold requires the next contiguous paragraph.")
        scope = (append.representation_id, append.policy_manifest_id, append.policy_manifest_sha256)
        if self._scope is not None and scope != self._scope:
            raise ValueError("Local identity fold cannot mix foreign receipt scopes.")
        if any(row.mention_id in self._mentions for row in append.mentions) or any(
            redirect.from_entity_id in self._redirects for redirect in append.redirects
        ):
            raise ValueError("Local identity append cannot replace an earlier occurrence.")
        for row in append.mentions:
            self._mentions[row.mention_id] = row
            self._by_handle[row.provisional_entity_id] = row
            self._by_span.setdefault(_mention_span_key(row), []).append(row)
        self._redirects.update((redirect.from_entity_id, redirect) for redirect in append.redirects)
        self._witnesses.extend(append.role_reference_witnesses)
        self._scope = scope
        self._node_ordinals[append.paragraph_node_id] = append.ordinal
        self._seen[append.receipt_id] = append
        self._applied.append(append)

    def snapshot(self) -> LocalIdentityProjection:
        # Preserve the historical read contract's accepted-then-alias order.
        redirects = tuple(self._redirects.values())
        return LocalIdentityProjection(
            ingestion_run_id=self._run_id,
            receipt_ids=tuple(item.receipt_id for item in self._applied),
            mentions=tuple(self._mentions.values()),
            redirects=tuple(r for r in redirects if r.basis == "accepted_occurrence")
            + tuple(r for r in redirects if r.basis == "explicit_source_alias")
            + tuple(r for r in redirects if r.basis == "contextual_named_reference")
            + tuple(r for r in redirects if r.basis == "qualified_role_source_alias"),
            role_reference_witnesses=tuple(self._witnesses),
        )


def _apply_contextual_named_references(
    mentions: dict[str, LocalIdentityMention],
    earlier_mentions: Mapping[str, LocalIdentityMention],
    redirects: dict[str, LocalIdentityRedirect],
    packet: NamedSourceContextPacket,
    decisions: tuple[NamedSourceContextDecision, ...],
) -> None:
    """Carry an actual supported named-source judgment into the same identity owner."""
    targets = {entry.mention_id: entry for entry in packet.targets}
    for decision in decisions:
        if decision.verdict is None or decision.verdict.value != "supported":
            continue
        row = mentions.get(decision.target_mention_id)
        if row is None or row.authority is not LocalIdentityAuthority.PROVISIONAL:
            continue
        target = targets[decision.target_mention_id]
        prior = next(
            entry for entry in target.candidates if entry.mention_id == decision.prior_mention_id
        )
        earlier = earlier_mentions.get(prior.mention_id)
        if earlier is None:
            raise ValueError("Named context does not bind exact prior/current source occurrences.")
        earlier_ordered = (
            earlier.paragraph_ordinal < row.paragraph_ordinal
            if packet.late_scope is None
            else earlier.paragraph_ordinal == row.paragraph_ordinal
            and prior.span.node_id == target.span.node_id
            and prior.span.end_char < target.span.start_char
        )
        if (
            row.occurrence.record_type != "Actor"
            or earlier.occurrence.record_type != "Actor"
            or earlier.provisional_entity_id != prior.provisional_entity_id
            or earlier.current_entity_id != prior.current_entity_id
            or not earlier_ordered
            or _mention_span_key(row) != _span_key(target.span)
            or _mention_span_key(earlier) != _span_key(prior.span)
        ):
            raise ValueError("Named context does not bind exact prior/current source occurrences.")
        redirects[row.provisional_entity_id] = LocalIdentityRedirect(
            from_entity_id=row.provisional_entity_id,
            to_entity_id=earlier.provisional_entity_id,
            basis="contextual_named_reference",
            contextual_named_trace_id=decision.trace_id,
            available_by_paragraph_ordinal=row.paragraph_ordinal,
        )
        mentions[row.mention_id] = row.model_copy(
            update={
                "authority": LocalIdentityAuthority.CONTEXTUAL_NAMED_REFERENCE,
                "current_entity_id": earlier.current_entity_id,
                "display_name": earlier.display_name,
            }
        )


def apply_late_named_identity(
    append: LocalIdentityAppend,
    evidence: NamedSourceJudgmentEvidence,
) -> LocalIdentityAppend:
    """Use the same redirect preparation for the retained, verified late judgment."""
    if evidence.packet.late_scope is None:
        raise ValueError("Late named identity lacks its exact current receipt scope.")
    original = {row.mention_id: row for row in append.mentions}
    mentions = dict(original)
    redirects = {r.from_entity_id: r for r in append.redirects}
    _apply_contextual_named_references(
        mentions, original, redirects, evidence.packet, evidence.decisions
    )
    return append.model_copy(
        update={"mentions": tuple(mentions.values()), "redirects": tuple(redirects.values())}
    )


def _role_actor_occurrence_matches(
    row: LocalIdentityMention,
    validated: ValidatedHybridParagraphReceipt,
    offset: int,
    span: SourceRange,
) -> bool:
    node = validated.node
    loc = row.occurrence.evidence.location
    return (
        row.occurrence.record_type == "Actor"
        and loc.representation_id == validated.bundle.representation.id
        and loc.node_ids == (node.id,)
        and loc.text_view_id == node.text_view_id
        and (loc.start_char, loc.end_char, row.occurrence.evidence.exact_text)
        == (offset + span.start, offset + span.end, span.text)
    )


def qualified_role_source_aliases(
    validated: ValidatedHybridParagraphReceipt,
    mentions: Mapping[str, LocalIdentityMention],
    members: tuple[QualifiedStandingFactMember, ...],
    existing_redirects: Mapping[str, LocalIdentityRedirect],
) -> tuple[tuple[LocalIdentityMention, LocalIdentityMention, LocalQualifiedRoleAliasWitness], ...]:
    """Use exact native qualified role geometry, not a terminal-name matching rule."""
    plan = validated.stage_outputs.get(HybridStageId.HP10_STANDING_FACTS)
    if not isinstance(plan, StandingFactPlan) or not members:
        return ()
    node = validated.node
    segments = {
        hybrid_source_segment_id(validated.bundle.representation.id, node.id, segment): segment
        for segment in paragraph_source_segments(validated.source_text, PARAGRAPH_SEGMENT_V2)
    }
    proposed: dict[
        str, list[tuple[LocalIdentityMention, LocalIdentityMention, LocalQualifiedRoleAliasWitness]]
    ] = defaultdict(list)
    for member in members:
        draft = member.draft
        role = draft.role_assignment
        witness = member.named_role_witness()
        if role is None or witness is None or draft.subject_candidate_id is None:
            continue
        if (
            member.plan_id != plan.id
            or draft not in plan.drafts
            or member.assertion not in plan.proposed_changes
            or member.qualification not in plan.qualifications
            or member.proposition not in plan.propositions
            or member.proposition_decision not in plan.proposition_decisions
        ):
            raise ValueError("Qualified role identity member differs from its exact HP10 plan.")
        segment = segments.get(draft.source_segment_id)
        if draft.subject_start is None or draft.subject_end is None or draft.subject_text is None:
            raise ValueError("Qualified role identity member lacks its exact named subject.")
        subject = SourceRange(
            start=draft.subject_start, end=draft.subject_end, text=draft.subject_text
        )
        if (
            segment is None
            or hashlib.sha256(segment.exact_text.encode()).hexdigest() != role.source_text_sha256
        ):
            raise ValueError("Qualified role identity member differs from its exact source.")
        if any(
            segment.exact_text[span.start : span.end] != span.text
            for span in (role.source_role, role.description, subject)
        ):
            raise ValueError("Qualified role identity span differs from its exact source.")
        # Only the exact native role span consisting of a preposed title description
        # and its independently qualified named subject is considered.
        if (
            role.source_role.start != role.description.start
            or role.source_role.end != subject.end
            or role.description.end >= subject.start
            or not segment.exact_text[role.description.end : subject.start].isspace()
        ):
            continue
        offset = node.start_char + segment.start_char

        plain = mentions.get(draft.subject_candidate_id)
        full_rows = tuple(
            row
            for row in mentions.values()
            if _role_actor_occurrence_matches(row, validated, offset, role.source_role)
        )
        if (
            plain is None
            or not _role_actor_occurrence_matches(plain, validated, offset, subject)
            or len(full_rows) != 1
        ):
            continue
        (full,) = full_rows
        if (
            full.mention_id == plain.mention_id
            or full.authority is not LocalIdentityAuthority.PROVISIONAL
            or plain.authority is not LocalIdentityAuthority.PROVISIONAL
            or full.current_entity_id != full.provisional_entity_id
            or plain.current_entity_id != plain.provisional_entity_id
            or any(
                redir.to_entity_id == full.provisional_entity_id
                for redir in existing_redirects.values()
            )
        ):
            continue
        proposed[full.mention_id].append(
            (
                full,
                plain,
                LocalQualifiedRoleAliasWitness(
                    witness=witness,
                    role_mention_id=full.mention_id,
                    subject_mention_id=plain.mention_id,
                    source_role=role.source_role,
                    subject=subject,
                ),
            )
        )
    return tuple(
        rows[0]
        for rows in proposed.values()
        if len(rows) == 1 and rows[0][1].mention_id not in proposed
    )


def _source_occurrence_target(
    *,
    source_id: str,
    document_id: str,
    representation_id: str,
    text_view_id: str,
    text_view_digest: str,
    start: int,
    end: int,
    text: str,
    node_id: str,
) -> EvidenceTarget:
    return build_identity_occurrence_evidence_target(
        {
            "source_id": source_id,
            "document_id": document_id,
            "representation_id": representation_id,
            "text_view_id": text_view_id,
            "text_view_digest": text_view_digest,
            "start_char": start,
            "end_char": end,
            "exact_text": text,
            "node_id": node_id,
            "normalization_policy": IDENTITY_OCCURRENCE_NORMALIZATION_POLICY,
        }
    )


def _fold_local_identity_receipts(
    ingestion_run_id: str,
    receipts: tuple[ValidatedHybridParagraphReceipt, ...],
    ledger: IdentityOccurrenceReadLedger,
) -> LocalIdentityProjection:
    fold = LocalIdentityFold(ingestion_run_id, ledger)
    for validated in receipts:
        digest = hashlib.sha256(
            canonical_hybrid_paragraph_receipt_bytes(validated.receipt)
        ).hexdigest()
        fold.apply(fold.prepare(validated, digest))
    return fold.snapshot()


def _mention_span_key(row: LocalIdentityMention) -> _SpanKey:
    selector = row.occurrence.evidence
    loc = selector.location
    return (
        loc.representation_id,
        loc.node_ids[0],
        loc.text_view_id,
        loc.start_char,
        loc.end_char,
        selector.exact_text,
    )


def _span_key(span: ReferenceSpan) -> tuple[str, str, str, int, int, str]:
    return (
        span.representation_id,
        span.node_id,
        span.text_view_id,
        span.start_char,
        span.end_char,
        span.text,
    )


def _explicit_alias_redirect(
    row: LocalIdentityMention,
    decisions: tuple[ReferenceDecision, ...],
    refs: HybridReferencePreview,
    by_span: Mapping[_SpanKey, list[LocalIdentityMention]],
    node_ordinals: Mapping[str, int],
    current_mentions: Mapping[str, LocalIdentityMention],
    redirects: Mapping[str, LocalIdentityRedirect],
) -> LocalIdentityRedirect | None:
    if len(decisions) != 1:
        return None
    decision = decisions[0]
    if (
        decision.status is not ReferenceStatus.RESOLVED
        or decision.reference_kind is not ReferenceKind.EXPLICIT_ALIAS
        or len(decision.antecedent_span_ids) != 1
        or len(decision.declaration_ids) != 1
        or not any(
            member.mention_id == row.mention_id
            for member in by_span.get(_span_key(decision.reference_span), ())
        )
    ):
        return None
    declaration = next(
        (d for d in refs.alias_declarations if d.id == decision.declaration_ids[0]), None
    )
    if (
        declaration is None
        or declaration.expanded_span.id != decision.antecedent_span_ids[0]
        or declaration.alias_span.text != decision.reference_span.text
        or declaration.alias_span.node_id not in node_ordinals
        or (
            declaration.alias_span.end_char > decision.reference_span.start_char
            and declaration.alias_span != decision.reference_span
        )
        or declaration.expanded_span.end_char > decision.reference_span.start_char
    ):
        return None
    candidates = [
        member
        for member in by_span.get(_span_key(declaration.expanded_span), ())
        if member.occurrence.record_type == row.occurrence.record_type
        and member.paragraph_ordinal <= row.paragraph_ordinal
        and member.mention_id != row.mention_id
    ]
    if len(candidates) != 1:
        return None
    target = current_mentions[candidates[0].mention_id]
    if target.authority is LocalIdentityAuthority.HELD:
        return None
    # Only backwards source authority permits a local redirect. A cycle is
    # never repaired by a display label or by choosing a different candidate.
    terminal = target.provisional_entity_id
    visited = {row.provisional_entity_id}
    while terminal in redirects:
        if terminal in visited:
            raise ValueError("Local identity redirect would create a cycle.")
        visited.add(terminal)
        terminal = redirects[terminal].to_entity_id
    if terminal in visited:
        raise ValueError("Local identity redirect would create a cycle.")
    return LocalIdentityRedirect(
        from_entity_id=row.provisional_entity_id,
        to_entity_id=target.provisional_entity_id,
        basis="explicit_source_alias",
        reference_decision_id=decision.id,
        alias_declaration_id=declaration.id,
        available_by_paragraph_ordinal=max(
            row.paragraph_ordinal,
            target.paragraph_ordinal,
            node_ordinals[declaration.alias_span.node_id],
        ),
    )
