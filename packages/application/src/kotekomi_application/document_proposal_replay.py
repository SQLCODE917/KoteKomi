"""HP9 active replay disposition; immutable plan/provenance IDs stay intact."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime
from typing import Protocol

from kotekomi_domain import ProposedChange, ProvenanceActivity, ReviewStatus
from kotekomi_domain.models import JsonValue

from kotekomi_application.proposed_change_review import (
    PendingProposalSupersession,
    ProposalSupersessionAuthority,
    plan_pending_proposal_supersession,
)

# Execution/plan wrapper IDs are not source-evidence content. Unknown metadata and
# reference decisions are retained conservatively, including nested typed proofs.
_LINEAGE_WRAPPERS = frozenset(
    {
        "hp1_preview_id",
        "hp2_preview_id",
        "hp3_preview_id",
        "hp4_preview_id",
        "hp6_preview_id",
        "hp7_plan_id",
        "hp10_standing_fact_draft_id",
        "direct_event_complete_proposition_id",
        "standing_fact_complete_proposition_id",
        "source_grounded_event_id",
        "linguistic_trace_id",
        "source_trace_ids",
        "mention_interpretation_ids",
        "model_run_ids",
        "extraction_task_ids",
    }
)
_IDENTITY_WRAPPERS = frozenset(
    {
        "preview_id",
        "cluster_id",
        "justification_id",
        "decision_ids",
        "member_proposed_change_ids",
        "parent_proposed_change_id",
        "member_hybrid_lineage",
    }
)


class DocumentReplayLedger(Protocol):
    def list_proposed_changes_for_stable_labels(
        self, stable_labels: tuple[str, ...]
    ) -> tuple[ProposedChange, ...]: ...
    def get_provenance_activity(self, record_id: str) -> ProvenanceActivity | None: ...


def _canonical(value: JsonValue) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _source_lineage(value: JsonValue) -> JsonValue:
    if not isinstance(value, dict):
        return value
    wrappers = _LINEAGE_WRAPPERS
    # Only the two known specialist execution wrappers become non-semantic
    # when HP7 retained its cold-verified proof digest. All other lineage and
    # reference decisions, including previously unrecognized evidence, stay.
    proof = value.get("specialist_semantic_proof_sha256")
    role_trace = value.get("predicate_argument_trace_id")
    presentation_trace = value.get("presentation_trace_id")
    references = value.get("role_reference_decision_ids")
    if (
        isinstance(proof, str)
        and re.fullmatch(r"[a-f0-9]{64}", proof)
        and isinstance(role_trace, str)
        and re.fullmatch(r"xst_[a-f0-9]{24}", role_trace)
        and isinstance(presentation_trace, str)
        and re.fullmatch(r"xst_[a-f0-9]{24}", presentation_trace)
        and isinstance(references, list)
        and all(isinstance(reference, str) for reference in references)
    ):
        wrappers = wrappers | {"predicate_argument_trace_id", "presentation_trace_id"}
        selection_trace = value.get("literal_object_selection_trace_id")
        if isinstance(selection_trace, str) and re.fullmatch(r"xst_[a-f0-9]{24}", selection_trace):
            wrappers = wrappers | {"literal_object_selection_trace_id"}
    return {k: v for k, v in value.items() if k not in wrappers}


def exact_document_proposal_key(change: ProposedChange) -> str | None:
    """Compare stable full record and source evidence, not a new submission wrapper."""
    body = change.proposed_json
    identity = body.get("identity_reconciliation")
    if (
        not isinstance(identity, dict)
        or not isinstance(body.get("stable_label"), str)
        or change.source_id is None
        or change.document_id is None
    ):
        return None
    # Preserve every field except explicitly understood immutable provenance wrappers.
    content = {
        k: v for k, v in body.items() if k not in {"identity_reconciliation", "hybrid_lineage"}
    }
    lineage = _source_lineage(body.get("hybrid_lineage"))
    semantic_identity = {k: v for k, v in identity.items() if k not in _IDENTITY_WRAPPERS}
    members = identity.get("member_hybrid_lineage")
    if isinstance(members, list):
        # Wrapper-generated member order can change. Preserve source lineage multiplicity.
        semantic_members = [
            {
                k: (_source_lineage(v) if k == "hybrid_lineage" else v)
                for k, v in item.items()
                if k != "proposed_change_id"
            }
            if isinstance(item, dict)
            else item
            for item in members
        ]
        semantic_identity["member_source_lineage"] = sorted(semantic_members, key=_canonical)
    elif members is not None:
        semantic_identity["member_source_lineage"] = members
    return _canonical([change.source_id, change.document_id, content, lineage, semantic_identity])


def plan_document_replay_supersessions(
    changes: tuple[ProposedChange, ...],
    ledger: DocumentReplayLedger,
    *,
    now: datetime,
    activity_type: str,
    activity_agent: str,
) -> tuple[PendingProposalSupersession, ...]:
    """Keep one active exact HP9 proposal without reopening an existing review decision."""
    labels = tuple(
        sorted(
            {
                label
                for c in changes
                if isinstance(label := c.proposed_json.get("stable_label"), str)
            }
        )
    )
    existing = ledger.list_proposed_changes_for_stable_labels(labels)
    activities: dict[str, ProvenanceActivity | None] = {}
    equivalent: dict[str, list[ProposedChange]] = defaultdict(list)
    for prior in existing:
        activity_id = prior.provenance_activity_id
        if activity_id is None:
            continue
        if activity_id not in activities:
            activities[activity_id] = ledger.get_provenance_activity(activity_id)
        activity = activities[activity_id]
        key = exact_document_proposal_key(prior)
        identity = prior.proposed_json.get("identity_reconciliation")
        preview_id = identity.get("preview_id") if isinstance(identity, dict) else None
        if (
            activity is not None
            and activity.activity_type == activity_type
            and activity.agent == activity_agent
            and isinstance(preview_id, str)
            and activity.input_ids == (preview_id,)
            and prior.id in activity.output_ids
            and key is not None
        ):
            equivalent[key].append(prior)
    supersessions: list[PendingProposalSupersession] = []
    for current in changes:
        key = exact_document_proposal_key(current)
        priors = equivalent.get(key, []) if key is not None else []
        pending = [p for p in priors if p.review_status is ReviewStatus.PENDING]
        reviewed = [
            p
            for p in priors
            if p.review_status
            in {ReviewStatus.APPROVED, ReviewStatus.EDITED, ReviewStatus.REJECTED}
        ]
        retired = [p for p in priors if p.review_status is ReviewStatus.SUPERSEDED]
        # A human decision is never reopened simply because a new plan was submitted.
        authority = reviewed or (retired if not pending else [])
        replacement = max(authority, key=lambda p: (p.updated_at, p.id)) if authority else current
        for prior in (*pending, *((current,) if replacement != current else ())):
            supersessions.append(
                plan_pending_proposal_supersession(
                    prior,
                    replacement,
                    now=now,
                    authority=ProposalSupersessionAuthority.DOCUMENT_PROPOSAL_REPLAY,
                )
            )
    return tuple(supersessions)
