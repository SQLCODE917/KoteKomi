"""HP9 active replay disposition; immutable plan/provenance IDs stay intact."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from datetime import datetime
from typing import Protocol

from kotekomi_domain import Event, EvidenceTarget, ProposedChange, ProvenanceActivity, ReviewStatus
from kotekomi_domain.models import JsonValue

from kotekomi_application.hybrid_event_trigger_preview import (
    HybridEventTriggerArchive,
    load_hybrid_event_trigger_preview,
)
from kotekomi_application.hybrid_event_triggers import (
    HybridEventTriggerPreview,
    verified_deterministic_event_trigger_review_proofs,
)
from kotekomi_application.hybrid_proposed_changes import pinned_text_evidence_selector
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
    def list_proposed_changes_for_event_mentions(
        self, event_mention_ids: tuple[str, ...]
    ) -> tuple[ProposedChange, ...]: ...
    def get_evidence_target(self, record_id: str) -> EvidenceTarget | None: ...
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
    # Quote support retains two exact source roles and a verified source-bound
    # proof. Prior receipt/execution wrappers can vary without reopening review.
    quote_proof = value.get("authored_quote_semantic_proof_sha256")
    quote_context = value.get("authored_quote_context_sha256")
    quote_proposition = value.get("authored_quote_complete_proposition_id")
    if (
        isinstance(quote_proof, str)
        and re.fullmatch(r"[a-f0-9]{64}", quote_proof)
        and isinstance(quote_context, str)
        and re.fullmatch(r"[a-f0-9]{64}", quote_context)
        and isinstance(quote_proposition, str)
        and re.fullmatch(r"cpr_[a-f0-9]{24}", quote_proposition)
    ):
        quote_prior = value.get("authored_quote_prior_plan_id")
        quote_speaker = value.get("authored_quote_prior_subject_proposal_id")
        quote_event = value.get("authored_quote_prior_event_proposal_id")
        if (
            isinstance(quote_prior, str)
            and re.fullmatch(r"sfp_[a-f0-9]{24}", quote_prior)
            and isinstance(quote_speaker, str)
            and re.fullmatch(r"pcg_[a-f0-9]{24}", quote_speaker)
            and isinstance(quote_event, str)
            and re.fullmatch(r"pcg_[a-f0-9]{24}", quote_event)
        ):
            wrappers = wrappers | {
                "authored_quote_context_sha256",
                "authored_quote_complete_proposition_id",
                "authored_quote_prior_plan_id",
                "authored_quote_prior_subject_proposal_id",
                "authored_quote_prior_event_proposal_id",
            }
    return {k: v for k, v in value.items() if k not in wrappers}


def exact_document_proposal_key(change: ProposedChange) -> str | None:
    """Compare stable full record and source evidence, not a new submission wrapper."""
    return _document_proposal_key(change)


def _document_proposal_key(
    change: ProposedChange, *, source_route_proof: str | None = None
) -> str | None:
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
    if source_route_proof is not None:
        # Only after matching actual source-route authority. Event record ID,
        # stable label and trigger ID are generated execution identities here.
        record = content.get("record")
        if not isinstance(record, dict) or not isinstance(lineage, dict):
            raise ValueError("Verified Event replay lacks its exact record or lineage.")
        content["record"] = {k: v for k, v in record.items() if k != "id"}
        content.pop("stable_label")
        lineage = {k: v for k, v in lineage.items() if k != "event_trigger_id"}
        return _canonical(
            [
                change.source_id,
                change.document_id,
                content,
                lineage,
                semantic_identity,
                source_route_proof,
            ]
        )
    return _canonical([change.source_id, change.document_id, content, lineage, semantic_identity])


def _source_event(change: ProposedChange) -> Event | None:
    body = change.proposed_json
    if body.get("record_type") != "Event" or not isinstance(body.get("record"), dict):
        return None
    event = Event.model_validate_json(_canonical(body["record"]))
    if len(event.mentions) != 1 or body.get("stable_label") != event.id:
        return None
    return event


class _DeterministicEventReviewProofs:
    """One source-bound lookup per actual archived HP4 route in this publication."""

    def __init__(self, ledger: DocumentReplayLedger, archive: HybridEventTriggerArchive) -> None:
        self.ledger = ledger
        self.archive = archive
        self.previews: dict[str, HybridEventTriggerPreview] = {}
        self.proofs: dict[str, dict[str, str]] = {}

    def key(self, change: ProposedChange, event: Event, *, current: bool) -> str | None:
        body = change.proposed_json
        lineage = body.get("hybrid_lineage")
        if not isinstance(lineage, dict):
            return None
        preview_id, trigger_id = lineage.get("hp4_preview_id"), lineage.get("event_trigger_id")
        if not isinstance(preview_id, str) or not isinstance(trigger_id, str):
            return None
        if current and lineage.get("model_run_ids") != []:
            return None
        if preview_id not in self.previews:
            self.previews[preview_id] = load_hybrid_event_trigger_preview(preview_id, self.archive)
        preview = self.previews[preview_id]
        matching = tuple(t for t in preview.triggers if t.id == trigger_id)
        if len(matching) != 1:
            raise ValueError("Event review lineage does not identify its retained trigger.")
        (trigger,) = matching
        if current and trigger.deterministic_evidence is None:
            raise ValueError("Current source-only Event lacks its deterministic route proof.")
        if lineage.get("model_run_ids") != list(trigger.model_run_ids) or lineage.get(
            "source_trace_ids"
        ) != [trigger.trace_id]:
            raise ValueError("Event review lineage differs from its actual source route.")
        if preview_id not in self.proofs:
            self.proofs[preview_id] = verified_deterministic_event_trigger_review_proofs(preview)
        proof = self.proofs[preview_id].get(trigger_id)
        if proof is None:
            return None
        if event.name != trigger.text:
            raise ValueError("Event review meaning differs from its actual source route.")
        (mention,) = event.mentions
        head = self.ledger.get_evidence_target(mention.head_evidence_target_id)
        expression = self.ledger.get_evidence_target(mention.expression_evidence_target_id)
        support = self.ledger.get_evidence_target(mention.support_evidence_target_id)
        if head is None or expression is None or support is None:
            raise ValueError("Event review route lacks its exact EvidenceTargets.")
        if (
            any(
                t.source_id != change.source_id
                or t.document_id != change.document_id
                or t.representation_id != preview.representation_id
                or t.text_view_id != support.text_view_id
                for t in (head, expression, support)
            )
            or hashlib.sha256(support.exact_text.encode()).hexdigest() != trigger.source_text_sha256
            or head.exact_text != trigger.head_text
            or expression.exact_text != trigger.text
            or (head.start_char, head.end_char)
            != (support.start_char + trigger.head_start, support.start_char + trigger.head_end)
            or (expression.start_char, expression.end_char)
            != (support.start_char + trigger.start, support.start_char + trigger.end)
            or body.get("evidence") != pinned_text_evidence_selector(support)
            or body.get("event_mention_evidence")
            != {
                "head": pinned_text_evidence_selector(head),
                "expression": pinned_text_evidence_selector(expression),
                "support": pinned_text_evidence_selector(support),
            }
        ):
            raise ValueError("Verified Event review differs from its exact source occurrence.")
        return _document_proposal_key(change, source_route_proof=proof)


def plan_document_replay_supersessions(
    changes: tuple[ProposedChange, ...],
    ledger: DocumentReplayLedger,
    *,
    now: datetime,
    activity_type: str,
    activity_agent: str,
    event_route_archive: HybridEventTriggerArchive | None = None,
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
    current_source_keys: dict[str, str] = {}
    source_event_mentions: set[str] = set()
    proofs = (
        _DeterministicEventReviewProofs(ledger, event_route_archive)
        if event_route_archive is not None
        else None
    )
    for change in changes:
        lineage = change.proposed_json.get("hybrid_lineage")
        if (
            change.proposed_json.get("record_type") != "Event"
            or not isinstance(lineage, dict)
            or lineage.get("model_run_ids") != []
            or not isinstance(lineage.get("hp4_preview_id"), str)
            or not isinstance(lineage.get("event_trigger_id"), str)
        ):
            continue
        event = _source_event(change)
        if event is None or proofs is None:
            raise ValueError("Publishing a source-only Event requires its retained route archive.")
        key = proofs.key(change, event, current=True)
        if key is None:
            raise ValueError("Publishing a source-only Event requires verified source authority.")
        if key in current_source_keys.values():
            raise ValueError(
                "Current document repeats an exact deterministic Event source occurrence."
            )
        current_source_keys[change.id] = key
        source_event_mentions.add(event.mentions[0].id)
    if source_event_mentions:
        by_id = {change.id: change for change in existing}
        by_id.update(
            (change.id, change)
            for change in ledger.list_proposed_changes_for_event_mentions(
                tuple(sorted(source_event_mentions))
            )
        )
        existing = tuple(by_id.values())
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
            event = _source_event(prior) if source_event_mentions else None
            if event is not None and event.mentions[0].id in source_event_mentions:
                assert proofs is not None
                source_key = proofs.key(prior, event, current=False)
                if source_key is not None:
                    equivalent[source_key].append(prior)
    supersessions: list[PendingProposalSupersession] = []
    for current in changes:
        key = exact_document_proposal_key(current)
        priors_by_id = {p.id: p for p in equivalent.get(key, [])} if key is not None else {}
        source_key = current_source_keys.get(current.id)
        if source_key is not None:
            priors_by_id.update((p.id, p) for p in equivalent.get(source_key, []))
        priors = list(priors_by_id.values())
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
        if (
            source_key is not None
            and replacement.id != current.id
            and replacement.proposed_json.get("stable_label")
            != current.proposed_json.get("stable_label")
        ):
            # This narrow review transition is not an identity rewrite.
            # Refuse if any current assertion would depend on a retired Event ID.
            stable_label = current.proposed_json.get("stable_label")
            for other in changes:
                record = other.proposed_json.get("record")
                if (
                    other.proposed_json.get("record_type") == "Assertion"
                    and isinstance(record, dict)
                    and stable_label
                    in (record.get("subject_entity_id"), record.get("object_entity_id"))
                ):
                    raise ValueError(
                        "Equivalent source Event requires its dependent reference reconciled."
                    )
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
