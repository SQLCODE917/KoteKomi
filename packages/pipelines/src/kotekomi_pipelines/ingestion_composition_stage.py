"""Ingestion composition stage (R20 increments 3-4).

The stage wires the live Adapter to the Application Layer composition use case.
It routes typed reference diagnostics into the use case, so an unresolved or
awaiting-acceptance reference becomes an Event-specific hold. An explicit
recomposition runs the same path again after approval.
"""

from __future__ import annotations

import hashlib

from kotekomi_application import (
    AssertionConstructionInputs,
    EventCompositionRecord,
    EventCompositionStore,
    ObjectContentCompletion,
    ReferenceDiagnostic,
    ReferenceDiagnosticReason,
    ReferenceResolution,
    compose_event_from_resolution,
)
from kotekomi_application.decontextualization_composition import (
    DecontextualizationExclusion,
    ReviewedQuotedSubject,
    ReviewedReportingOrigin,
)
from kotekomi_application.event_construction_review import NativeLiteralReviewOption
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.hybrid_event_semantics import EVENT_SCOPE_UNRESOLVED
from kotekomi_application.parser_constituent_candidate_generation import (
    ConstituentCandidateInventory,
    validate_constituent_inventory_inputs,
)

from kotekomi_pipelines.live_identity_reference_provider import (
    LiveIdentityReferenceLedger,
    LiveIdentityReferenceProvider,
)


def compose_ingested_event(
    *,
    repository: LiveIdentityReferenceLedger,
    event_id: str,
    source_text: str,
    source_text_sha256: str,
    inventory: ConstituentCandidateInventory,
    trigger_head_start: int,
    trigger_head_end: int,
    tokens: tuple[EventEntityLinguisticToken, ...],
    assertion_inputs: AssertionConstructionInputs,
    representation_id: str,
    text_view_id: str,
    node_start_char: int = 0,
    pending_identity_ids: tuple[str, ...] = (),
    object_completion: ObjectContentCompletion | None = None,
    covered_by_nominal: bool = False,
    reviewed_quotation: ReviewedQuotedSubject | None = None,
    reviewed_reporting_origin: ReviewedReportingOrigin | None = None,
    reviewed_literal_subject: DecontextualizationExclusion | None = None,
    reviewed_native_literal: NativeLiteralReviewOption | None = None,
    capture_source_relation: bool = False,
) -> EventCompositionRecord:
    """Compose one ingested Event, turning reference diagnostics into holds.

    The live Adapter supplies accepted references and mention diagnostics. When
    the Adapter has no accepted reference but one identity occurrence awaits
    review, the stage adds an ``awaiting_acceptance`` diagnostic so the held
    record names the reference that review will provide.
    """
    if covered_by_nominal:
        return EventCompositionRecord.held(event_id, source_text_sha256, "covered_by_nominal_event")
    # Review supplies the speaker for attribution, while references can still
    # reveal a subject identity that conflicts with the reviewed literal value.
    provider = LiveIdentityReferenceProvider(
        repository,
        representation_id=representation_id,
        text_view_id=text_view_id,
        node_start_char=node_start_char,
    )
    resolution = provider.resolve_references_with_diagnostics(
        event_id, source_text, source_text_sha256
    )
    if not resolution.diagnostics and not resolution.references.entities and pending_identity_ids:
        resolution = ReferenceResolution(
            references=resolution.references,
            diagnostics=tuple(
                ReferenceDiagnostic(
                    occurrence_id=f"pending:{identity_id}",
                    identity_id=identity_id,
                    reason=ReferenceDiagnosticReason.AWAITING_ACCEPTANCE,
                    detail="Identity occurrence awaits review.",
                )
                for identity_id in pending_identity_ids
            ),
        )
    if reviewed_literal_subject is not None:
        resolution = resolution.model_copy(
            update={
                "references": resolution.references.model_copy(
                    update={
                        "subject_value_authorizations": (reviewed_literal_subject,),
                    }
                )
            }
        )
    return compose_event_from_resolution(
        event_id=event_id,
        source_text=source_text,
        source_text_sha256=source_text_sha256,
        inventory=inventory,
        trigger_head_start=trigger_head_start,
        trigger_head_end=trigger_head_end,
        tokens=tokens,
        resolution=resolution,
        assertion_inputs=assertion_inputs,
        object_completion=object_completion,
        reviewed_quotation=reviewed_quotation,
        reviewed_reporting_origin=reviewed_reporting_origin,
        reviewed_native_literal=reviewed_native_literal,
        capture_source_relation=capture_source_relation,
    )


def record_initial_paragraph_holds(
    *,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    events: tuple[tuple[str, int, int], ...],
    store: EventCompositionStore,
    unresolved_scope_events: frozenset[str] = frozenset(),
) -> tuple[EventCompositionRecord, ...]:
    """Persist the initial held inventory, before any human construction decision.

    Source-qualified open assertions already belong to the ingestion plan.
    Manual Event composition is a separate, explicit single-Event command.
    """
    source_text_sha256 = hashlib.sha256(source_text.encode()).hexdigest()
    records: list[EventCompositionRecord] = []
    for event_id, trigger_start, trigger_end in events:
        if event_id in unresolved_scope_events:
            reason = EVENT_SCOPE_UNRESOLVED
        else:
            try:
                validate_constituent_inventory_inputs(
                    source_text=source_text,
                    tokens=tokens,
                    event_expression_start=trigger_start,
                    event_expression_end=trigger_end,
                )
            except ValueError:
                reason = "inventory_unavailable"
            else:
                reason = "assertion_inputs_unavailable"
        record = EventCompositionRecord.held(event_id, source_text_sha256, reason)
        store.save(record)
        records.append(record)
    return tuple(records)
