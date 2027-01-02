"""Operator workflow for one ingested Event: packet, decision, recomposition.

The workflow loads stored ingestion records, builds the review packet, records
one reviewed decision, and recomposes the Event through the retained production
path. It never infers identity, predicate, or classification.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, nullcontext
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from kotekomi_adapters import LocalArchiveStore, SQLiteLedgerRepository, sqlite_ledger_transaction
from kotekomi_adapters.composition_outcome_store import CompositionOutcomeStore
from kotekomi_application import (
    ConstituentCandidateInventory,
    DecontextualizationRoleKind,
    EventCompositionRecord,
    EventConstructionDecisionInput,
    EventConstructionReviewError,
    EventReviewPacket,
    ObjectComplementUnsupported,
    ReviewCandidateIdentity,
    SourceRange,
    TriggerTimeUnsupported,
    assertion_inputs_from_review,
    build_constituent_candidate_inventory,
    derive_object_content_completion,
    ingested_grounding_candidates,
    record_event_construction_decision,
    select_source_grounded_constituents,
    validate_packet_bindings,
)
from kotekomi_application.attributed_statement_construction import AttributedStatementFailureReason
from kotekomi_application.clause_content import derive_clause_content, governed_action_source_ranges
from kotekomi_application.composition_inspection import (
    CompositionEventMismatchError,
    CompositionSourceDigestMismatchError,
    EventCompositionBinding,
    composition_assertion_proposal,
)
from kotekomi_application.coordinated_subjects import SubjectMember, explicit_subject_group
from kotekomi_application.decontextualization_composition import (
    DecontextualizationExclusion,
    DecontextualizationHoldReason,
    ReviewedReportingOrigin,
    derive_object_title_option,
    derive_unrepresented_governed_actions,
    signing_title_trigger,
)
from kotekomi_application.event_construction_review import (
    RECORD_EVENT_CONSTRUCTION_REVIEW,
    RENEW_EVENT_CONSTRUCTION_REVIEW,
    RENEW_EVENT_OBJECT_TITLE,
    ControllerReferenceEvidence,
    GovernedActionEvidence,
    RenewalValidator,
    ReportingOriginEvidence,
    apply_reviewed_native_literal,
    apply_reviewed_object_title,
    controller_reference_evidence,
    decision_sha256,
    exact_native_literal_participants,
    native_literal_choice_id,
    object_title_choice_id,
    offer_source_subject_review,
    review_decision_binding_sha256,
    reviewed_native_choice_has_endpoints,
    reviewed_reporting_origin_choice,
    source_bound_reporting_origin,
    subject_reference_choice_id,
    verify_direct_statement_decision_binding,
)
from kotekomi_application.event_entity_connections import (
    event_entity_linguistic_evidence_from_trace,
    select_event_entity_mentions,
)
from kotekomi_application.event_participants import (
    bind_event_participants,
    validate_reviewed_subject_occurrence,
)
from kotekomi_application.event_review_readiness import EventReviewReadiness, event_review_readiness
from kotekomi_application.evidence_targets import (
    EvidenceTargetLedger,
    EvidenceValidationInput,
    validate_evidence_target,
    verify_evidence_target,
)
from kotekomi_application.graph_patch_review import (
    ReviewPatchAcceptanceValidator,
    VerifiedAssertionPublication,
    read_verified_review_source,
)
from kotekomi_application.graph_patch_review_commit import review_patch_decision_receipt_id
from kotekomi_application.graph_patch_review_held import (
    VerifiedHeldEventSource,
    held_native_literal_participant_choices,
    held_pending_subject_identities,
    held_source_identity_disposition,
    native_held_literal_packet,
    native_review_subject_choice_available,
    native_review_subject_identity,
    offered_held_subject_candidates,
    require_approved_reporting_origin,
    require_native_review_subject_choice,
    stage_held_pending_subject_identity,
    stage_native_literal_participant_operations,
    stage_reporting_origin_operation,
)
from kotekomi_application.held_event_construction import (
    HeldAcceptedIdentity,
    HeldEventChoices,
    HeldEventConstruction,
    HeldNativeLiteralChoice,
    HeldObjectTitleChoice,
    HeldSubjectChoice,
    HeldSubjectReferenceChoice,
    held_event_packet_sha256,
    held_event_scope_blocker,
)
from kotekomi_application.hybrid_document_references import HybridReferencePreview
from kotekomi_application.hybrid_entity_grounding import (
    EntityGroundingEligibilityStatus,
    HybridEntityGroundingPreview,
)
from kotekomi_application.hybrid_event_semantics import (
    EVENT_SCOPE_UNRESOLVED,
    HybridEventSemanticsPreview,
    SourceGroundedEventDraft,
)
from kotekomi_application.hybrid_event_semantics_preview import load_hybrid_event_semantics_preview
from kotekomi_application.hybrid_event_trigger_preview import load_hybrid_event_trigger_preview
from kotekomi_application.hybrid_event_triggers import HybridEventTriggerPreview
from kotekomi_application.hybrid_mention_interpretation import HybridExtractionPreview
from kotekomi_application.hybrid_standing_facts import validate_assertion_publications
from kotekomi_application.identity_occurrence_acceptance import (
    new_reviewed_identity_id,
    source_local_actor_id,
)
from kotekomi_application.ingestion_event_inputs import (
    IngestionEventInput,
    ingestion_event_inputs,
)
from kotekomi_application.ingestion_inspection import ParagraphInput
from kotekomi_application.multiword_predicates import (
    NominalAction,
    complete_action_candidate,
    nominal_action_candidate,
)
from kotekomi_application.nominal_predicate import supporting_verb_spans
from kotekomi_application.proposed_change_review import (
    ProposalAcceptanceValidator,
    QualifiedSourceConnection,
    ReviewProposedChangeInput,
    prepare_proposed_change_approval,
    require_pending_record_absence,
    require_prepared_effect_absence,
    supersede_pending_proposed_change,
)
from kotekomi_application.quoted_subject_review import (
    QuotedSubjectDecision,
    quoted_reporter_options,
    record_quoted_subject_decision,
    replay_quoted_subject,
)
from kotekomi_application.recipient_roles import RecipientArguments
from kotekomi_application.source_grounded_events import derive_event_scope_prerequisite
from kotekomi_application.source_grounded_selection import role_boundary_ranges
from kotekomi_application.subject_names import name_after_subject_title
from kotekomi_application.trigger_dependencies import direct_dependents, trigger_head_token
from kotekomi_application.trigger_time_qualifier import TriggerArguments, derive_trigger_arguments
from kotekomi_domain import (
    Actor,
    Assertion,
    AssertionType,
    AttributionBasis,
    EventConstructionReview,
    EvidenceTarget,
    IdentityOccurrenceKind,
    ProposedChange,
    ProvenanceActivity,
    ReviewStatus,
    SourceAuthority,
    TextView,
)
from kotekomi_domain.models import AssertionObjectParticipant, AssertionRelationSource
from pydantic import ValidationError

from kotekomi_pipelines.ingestion_composition_stage import compose_ingested_event
from kotekomi_pipelines.ingestion_run_inputs import (
    inspection_archive_root,
    load_ingestion_run_inputs,
)
from kotekomi_pipelines.ingestion_token_artifact import (
    IngestionTokenArtifact,
    ingestion_token_artifact_digest,
    load_ingestion_token_artifact,
)

_REQUIRED_DECISIONS = (
    "identity",
    "predicate",
    "assertion_type",
    "source_authority",
    "attribution_basis",
)
type ReviewDecision = EventConstructionDecisionInput | QuotedSubjectDecision


@dataclass(frozen=True)
class _EventReviewEvidence:
    paragraph: ParagraphInput
    events: tuple[IngestionEventInput, ...]
    event: IngestionEventInput
    artifact: IngestionTokenArtifact
    view: TextView


@dataclass(frozen=True)
class _EventReviewContext:
    """Validated ingress and its derived review recommendations."""

    paragraph: ParagraphInput
    event: IngestionEventInput
    artifact: IngestionTokenArtifact
    inventory: ConstituentCandidateInventory
    view: TextView
    covered_by_nominal: bool
    nominal_action: NominalAction | None

    @property
    def argument_span(self) -> tuple[int, int]:
        head = self.nominal_action.verb if self.nominal_action else self.event.trigger_span
        return head.start, head.end


def _paragraph_event(
    paragraphs: Sequence[ParagraphInput], event_id: str
) -> tuple[ParagraphInput | None, tuple[IngestionEventInput, ...], IngestionEventInput | None]:
    for paragraph in paragraphs:
        events = _paragraph_events(paragraph)
        event = next((item for item in events if item.event_id == event_id), None)
        if event is not None:
            return paragraph, events, event
    return None, (), None


def _paragraph_events(paragraph: ParagraphInput) -> tuple[IngestionEventInput, ...]:
    return ingestion_event_inputs(
        source_text=paragraph.text,
        representation_id=paragraph.representation_id,
        paragraph_node_id=paragraph.paragraph_node_id,
        node_start_char=paragraph.node_start_char,
        stage_outputs=paragraph.stage_outputs,
        bundle=paragraph.bundle,
    )


def paragraph_event_review_readiness(
    ledger_path: Path, paragraph: ParagraphInput, ledger: SQLiteLedgerRepository | None = None
) -> dict[str, EventReviewReadiness]:
    """Project the saved Event packets with one retained analysis per paragraph."""
    events = _paragraph_events(paragraph)
    if not events or paragraph.context is None:
        return {}
    run_id = paragraph.context.ingestion_run_id
    try:
        artifact = _read_review_artifact(ledger_path, paragraph)
    except FileNotFoundError:
        return {
            event.event_id: EventReviewReadiness(
                run_id,
                event.event_id,
                "blocked",
                EVENT_SCOPE_UNRESOLVED
                if event.scope_prerequisite is not None
                else "inventory_unavailable",
            )
            for event in events
        }
    with (
        nullcontext(ledger)
        if ledger is not None
        else sqlite_ledger_transaction(ledger_path, create=False)
    ) as repository:
        return {
            event.event_id: event_review_readiness(
                _packet_from_evidence(
                    ledger_path,
                    run_id,
                    _bind_review_evidence(paragraph, events, event, artifact),
                    include_saved_hold=True,
                    ledger=repository,
                )
            )
            for event in events
        }


def build_event_review_packet(
    *,
    ledger_path: Path,
    archive_path: Path,
    ingestion_run_id: str,
    event_id: str,
    include_saved_hold: bool = True,
) -> EventReviewPacket:
    """Assemble one Event's review packet from stored ingestion records."""
    evidence = _load_event_review_evidence(
        ledger_path=ledger_path,
        archive_path=archive_path,
        ingestion_run_id=ingestion_run_id,
        event_id=event_id,
    )
    return _packet_from_evidence(
        ledger_path,
        ingestion_run_id,
        evidence,
        include_saved_hold=include_saved_hold,
        include_source_review_evidence=True,
    )


def _packet_from_evidence(
    ledger_path: Path,
    ingestion_run_id: str,
    evidence: _EventReviewEvidence,
    *,
    include_saved_hold: bool,
    include_source_review_evidence: bool = False,
    ledger: SQLiteLedgerRepository | None = None,
    context: _EventReviewContext | None = None,
) -> EventReviewPacket:
    context = context or _build_event_review_context(evidence)
    saved_hold = (
        _read_saved_hold(
            ledger_path,
            EventCompositionBinding(context.event.event_id, context.artifact.source_text_sha256),
        )
        if include_saved_hold
        else None
    )
    return _build_event_review_packet(
        ledger_path=ledger_path,
        ingestion_run_id=ingestion_run_id,
        context=context,
        saved_hold=saved_hold,
        ledger=ledger,
        include_source_review_evidence=include_source_review_evidence,
    )


def _require_verified_held_scope(
    source: VerifiedHeldEventSource,
    ledger: SQLiteLedgerRepository | None,
    ingestion_run_id: str,
    event_id: str,
    archive_path: Path,
) -> None:
    archive = source.source.archive
    if (
        ledger is None
        or ledger is not source.source.ledger
        or ingestion_run_id != source.source.run.id
        or event_id != source.event_id
        or not isinstance(archive, LocalArchiveStore)
        or archive.archive_root.resolve() != archive_path.resolve()
    ):
        raise ValueError("Verified held Event source belongs to another review command.")


def _load_event_review_evidence(
    *,
    ledger_path: Path,
    archive_path: Path,
    ingestion_run_id: str,
    event_id: str,
    ledger: SQLiteLedgerRepository | None = None,
    verified_source: VerifiedHeldEventSource | None = None,
    initial_verified_binding: bool = False,
) -> _EventReviewEvidence:
    """Resolve the Event and Source without deriving any review recommendations."""
    try:
        if verified_source is None:
            paragraphs = load_ingestion_run_inputs(
                ledger_path, archive_path, ingestion_run_id=ingestion_run_id, ledger=ledger
            )
        else:
            _require_verified_held_scope(
                verified_source, ledger, ingestion_run_id, event_id, archive_path
            )
            assert ledger is not None
            state_root = str(ledger_path.parent)
            archive_root = inspection_archive_root(ledger_path, archive_path)
            paragraph = (
                verified_source.project_verified_paragraph(
                    ledger, state_root=state_root, archive_root=archive_root
                )
                if initial_verified_binding
                else verified_source.load_paragraph(
                    ledger, state_root=state_root, archive_root=archive_root
                )
            )
            paragraphs = (paragraph,)
    except (OSError, ValueError, sqlite3.Error) as error:
        raise EventConstructionReviewError(
            f"Ingestion run {ingestion_run_id} is not replayable: {error}"
        ) from error
    paragraph, events, event = _paragraph_event(paragraphs, event_id)
    if paragraph is None or event is None:
        raise EventConstructionReviewError(
            f"Event {event_id} does not belong to ingestion run {ingestion_run_id}."
        )
    return _bind_review_evidence(
        paragraph, events, event, _read_review_artifact(ledger_path, paragraph)
    )


def _read_review_artifact(ledger_path: Path, paragraph: ParagraphInput) -> IngestionTokenArtifact:
    return load_ingestion_token_artifact(
        ledger_path.parent / "token-artifacts" / f"{paragraph.paragraph_node_id}.json",
        paragraph_text=paragraph.text,
    )


def _bind_review_evidence(
    paragraph: ParagraphInput,
    events: tuple[IngestionEventInput, ...],
    event: IngestionEventInput,
    artifact: IngestionTokenArtifact,
) -> _EventReviewEvidence:
    bundle = paragraph.bundle
    if bundle is None:
        raise EventConstructionReviewError("The selected Event has no source bundle.")
    if event.text_view_id is None:
        raise EventConstructionReviewError("The selected Event has no bound TextView.")
    if (
        artifact.representation_id != paragraph.representation_id
        or artifact.text_view_id != event.text_view_id
        or artifact.paragraph_node_id != paragraph.paragraph_node_id
        or artifact.node_start_char != paragraph.node_start_char
        or artifact.node_end_char != paragraph.node_start_char + len(paragraph.text)
    ):
        raise EventConstructionReviewError(
            "The token artifact does not match the selected paragraph's source binding."
        )
    view = next(view for view in bundle.text_views if view.id == event.text_view_id)
    return _EventReviewEvidence(paragraph, events, event, artifact, view)


def _build_event_review_context(evidence: _EventReviewEvidence) -> _EventReviewContext:
    paragraph, event, artifact = evidence.paragraph, evidence.event, evidence.artifact
    events = evidence.events
    event_spans = frozenset((item.trigger_span.start, item.trigger_span.end) for item in events)
    trigger = (event.trigger_span.start, event.trigger_span.end)
    nominal_action = nominal_action_candidate(paragraph.text, trigger, artifact.tokens, event_spans)
    head = nominal_action.verb if nominal_action else event.trigger_span
    inventory = build_constituent_candidate_inventory(
        source_text=paragraph.text,
        event_id=event.event_id,
        tokens=artifact.tokens,
        event_expression_start=head.start,
        event_expression_end=head.end,
    )
    covered = supporting_verb_spans(
        artifact.tokens,
        paragraph.text,
        event_spans,
    )
    return _EventReviewContext(
        paragraph,
        event,
        artifact,
        inventory,
        evidence.view,
        trigger in covered,
        nominal_action,
    )


def _event_review_support(
    context: _EventReviewContext,
    source_id: str,
    repository: SQLiteLedgerRepository,
) -> tuple[SourceGroundedEventDraft, EvidenceTarget, SourceRange] | None:
    paragraph = context.paragraph
    bundle = paragraph.bundle
    semantics = paragraph.stage_outputs.get("hp6_event_semantics")
    if bundle is None or not isinstance(semantics, HybridEventSemanticsPreview):
        return None
    draft = next(
        (item for item in semantics.source_grounded_events if item.id == context.event.event_id),
        None,
    )
    if draft is None:
        return None
    target = repository.get_evidence_target(draft.mention.support_evidence_target_id)
    if target is None:
        return None
    start = target.start_char - paragraph.node_start_char
    end = target.end_char - paragraph.node_start_char
    text = target.exact_text
    if (
        target.source_id != source_id
        or target.document_id != bundle.representation.document_id
        or target.representation_id != paragraph.representation_id
        or target.text_view_id != context.view.id
        or target.text_view_digest != context.view.content_digest
        or target.node_ids != (paragraph.paragraph_node_id,)
        or not 0 <= start < end <= len(paragraph.text)
        or paragraph.text[start:end] != text
    ):
        return None
    return draft, target, SourceRange(start=start, end=end, text=text)


def _reporting_origin_evidence(
    context: _EventReviewContext,
    source_id: str,
    repository: SQLiteLedgerRepository,
    carrier: SourceRange,
) -> ReportingOriginEvidence | None:
    stages = context.paragraph.stage_outputs
    mentions = stages.get("hp1_mentions")
    triggers = stages.get("hp4_event_triggers")
    if not isinstance(mentions, HybridExtractionPreview) or not isinstance(
        triggers, HybridEventTriggerPreview
    ):
        return None
    event_support = _event_review_support(context, source_id, repository)
    if event_support is None:
        return None
    draft, target, support = event_support
    return source_bound_reporting_origin(
        draft=draft,
        support_evidence_target_id=target.id,
        support=support,
        carrier=carrier,
        triggers=triggers,
        mentions=mentions,
    )


def _governed_action_evidence(
    context: _EventReviewContext,
    object_range: SourceRange | None,
    source_id: str,
    repository: SQLiteLedgerRepository,
    candidates: tuple[ReviewCandidateIdentity, ...],
) -> GovernedActionEvidence | None:
    scope = context.event.scope_prerequisite
    if scope is None or object_range is None:
        return None
    triggers = context.paragraph.stage_outputs.get("hp4_event_triggers")
    if not isinstance(triggers, HybridEventTriggerPreview):
        return None
    event_support = _event_review_support(context, source_id, repository)
    if event_support is None:
        return None
    draft, target, support = event_support
    start, end, text = support.start, support.end, support.text
    trace = next((item for item in triggers.traces if item.id == scope.trace_id), None)
    if (
        trace is None
        or trace.stage_id != "linguistic_analysis"
        or trace.source_segment_id != draft.source_segment_id
        or not start <= object_range.start < object_range.end <= end
        or hashlib.sha256(text.encode()).hexdigest() != scope.source_text_sha256
    ):
        return None
    parsed = event_entity_linguistic_evidence_from_trace(trace, source_text=text)
    ranges = governed_action_source_ranges(
        source_text=text,
        tokens=parsed.tokens,
        governor=scope.governor,
        action=scope.action,
        object_range=SourceRange(
            start=object_range.start - start, end=object_range.end - start, text=object_range.text
        ),
    )
    if ranges is None:
        return None
    controller, clause = (
        SourceRange(start=start + span.start, end=start + span.end, text=span.text)
        for span in ranges
    )
    if (
        not clause.start
        <= context.event.trigger_span.start
        < context.event.trigger_span.end
        <= clause.end
    ):
        return None
    return GovernedActionEvidence(
        scope_prerequisite_id=scope.id,
        support_evidence_target_id=target.id,
        controller=controller,
        governing_clause=clause,
        support=support,
        controller_reference=_controller_reference(context, draft, support, controller, candidates),
    )


def _controller_reference(
    context: _EventReviewContext,
    draft: SourceGroundedEventDraft,
    support: SourceRange,
    controller: SourceRange,
    candidates: tuple[ReviewCandidateIdentity, ...],
) -> ControllerReferenceEvidence | None:
    """Replay the exact upstream denotation independently of identity authority."""
    paragraph = context.paragraph
    stages = paragraph.stage_outputs
    mentions = stages.get("hp1_mentions")
    references = stages.get("hp2_references")
    grounding = stages.get("hp3_grounding")
    if (
        not isinstance(mentions, HybridExtractionPreview)
        or not isinstance(references, HybridReferencePreview)
        or not isinstance(grounding, HybridEntityGroundingPreview)
    ):
        return None
    selection = select_event_entity_mentions(
        source_text=support.text,
        event=draft,
        mention_preview=mentions,
        reference_preview=references,
        grounding_preview=grounding,
        source_bundle=paragraph.bundle,
    )
    return controller_reference_evidence(
        selection, paragraph, context.view.id, support, controller, candidates
    )


def _build_event_review_packet(
    *,
    ledger_path: Path,
    ingestion_run_id: str,
    context: _EventReviewContext,
    saved_hold: str | None = None,
    ledger: SQLiteLedgerRepository | None = None,
    include_source_review_evidence: bool = False,
) -> EventReviewPacket:
    """Build a packet without reloading the command's validated ingestion inputs."""
    paragraph = context.paragraph
    event = context.event
    artifact = context.artifact
    inventory = context.inventory
    view = context.view
    event_id = event.event_id
    bundle = paragraph.bundle
    assert bundle is not None
    start_head, end_head = context.argument_span
    selection = select_source_grounded_constituents(
        review_recipient=not context.covered_by_nominal,
        event_id=event_id,
        source_text=paragraph.text,
        inventory=inventory,
        trigger_head_start=start_head,
        trigger_head_end=end_head,
        tokens=artifact.tokens,
    )
    role_ranges = role_boundary_ranges(selection, paragraph.text)
    subject_range = role_ranges.get(DecontextualizationRoleKind.SUBJECT)
    object_range = role_ranges.get(DecontextualizationRoleKind.OBJECT)
    recipient: RecipientArguments | None = None
    time_hold: str | None = None
    relative_time_clause_head_id: str | None = None
    time_qualifier = None
    partners = None
    reporting_arguments: TriggerArguments | None = None
    try:
        arguments = derive_trigger_arguments(
            review_recipient=not context.covered_by_nominal,
            exact_arguments=inventory.exact_arguments,
            inspect_reporting_carrier=context.argument_span
            == (event.trigger_span.start, event.trigger_span.end),
            event_id=event_id,
            source_text=paragraph.text,
            tokens=artifact.tokens,
            trigger_head_start=start_head,
            trigger_head_end=end_head,
        )
        if arguments.reporting_carrier is not None:
            # Reporting evidence can explain the hold, but cannot supply reviewed arguments.
            reporting_arguments = arguments
            time_hold = "unsupported_time_place"
        else:
            if isinstance(arguments.bound, RecipientArguments):
                recipient = arguments.bound
            time_qualifier = arguments.time
            relative_time_clause_head_id = arguments.relative_time_clause_head_id
            partners = arguments.partners
    except TriggerTimeUnsupported:
        time_hold = "unsupported_time_place"
    time_range = time_qualifier.exact_range if time_qualifier is not None else None
    object_completion = None
    clause = None
    complement_hold: str | None = None
    try:
        clause = derive_clause_content(
            source_text=paragraph.text,
            tokens=artifact.tokens,
            trigger_span=(start_head, end_head),
            relative_time_clause_head_id=relative_time_clause_head_id,
        )
        phrase = partners.phrase if partners is not None else clause.phrase if clause else None
        if phrase is not None:
            object_range = phrase
        elif object_range is not None and recipient is None and inventory.exact_arguments is None:
            # Recognized prepositional content already includes its complete subtree.
            object_completion = derive_object_content_completion(
                event_id=event_id,
                source_text=paragraph.text,
                tokens=artifact.tokens,
                trigger_span=(start_head, end_head),
                selected_object_range=object_range,
            )
    except ObjectComplementUnsupported:
        complement_hold = "unsupported_object_complement"
    if object_completion is not None:
        object_range = object_completion.completed_range
    represented_roles = tuple(
        fragment for fragment in (subject_range, object_range) if fragment is not None
    )
    object_argument_head_id = next(
        (
            role.argument_head_token_id
            for role in selection.realized_roles
            if role.role is DecontextualizationRoleKind.OBJECT
        ),
        None,
    )
    selected_object_is_direct = any(
        token.token_id == object_argument_head_id and token.dependency_relation == "obj"
        for token in artifact.tokens
    )
    governed_actions: tuple[SourceRange, ...] = ()
    if object_range is not None and selected_object_is_direct:
        governed_actions = derive_unrepresented_governed_actions(
            source_text=paragraph.text,
            tokens=artifact.tokens,
            trigger_head_start=start_head,
            trigger_head_end=end_head,
            represented_ranges=represented_roles,
        )
    quotation_hold = (
        DecontextualizationHoldReason.UNREPRESENTED_GOVERNED_QUOTATION.value
        if inventory.unrepresented_governed_quotation
        else None
    )
    preview_hold = quotation_hold or (
        time_hold
        if time_hold is not None
        else (
            complement_hold
            if complement_hold is not None
            else ("unsupported_predicate_complement" if governed_actions else None)
        )
    )
    if context.covered_by_nominal:
        preview_hold = "covered_by_nominal_event"
    head = trigger_head_token(start_head, end_head, artifact.tokens)
    group = explicit_subject_group(paragraph.text, head, artifact.tokens) if head else None
    coordinated = head is not None and any(
        child.dependency_relation == "conj"
        for subject in direct_dependents(head, artifact.tokens)
        if subject.dependency_relation == "nsubj"
        for child in direct_dependents(subject, artifact.tokens)
    )
    members = group.members if group and subject_range == group.phrase else ()
    if coordinated and not members:
        preview_hold = "unsupported_coordination"
    review_subjects = members
    name = None
    if not members and subject_range is not None:
        name = name_after_subject_title(subject_range, artifact.tokens)
        review_subjects = (
            SubjectMember(subject_range, name.start if name is not None else subject_range.start),
        )
    candidates = tuple(
        sorted(
            (
                ReviewCandidateIdentity(
                    **candidate.model_dump(),
                    subject_role=any(
                        member.matches(candidate.start, candidate.end) for member in review_subjects
                    ),
                )
                for candidate in ingested_grounding_candidates(
                    text=paragraph.text,
                    representation_id=paragraph.representation_id,
                    paragraph_node_id=paragraph.paragraph_node_id,
                    stage_outputs=paragraph.stage_outputs,
                )
            ),
            key=lambda item: (not item.subject_role, item.start),
        )
    )
    continued_quote = (
        inventory.exact_arguments.continued_attribution
        if inventory.exact_arguments is not None and preview_hold is None
        else None
    )
    with (
        nullcontext(ledger)
        if ledger is not None
        else sqlite_ledger_transaction(ledger_path, create=False)
    ) as repository:
        review = repository.get_event_construction_review_for_event(event_id)
        occurrences = repository.list_identity_occurrences()
        accepted = tuple(occurrence.identity_id for occurrence in occurrences)
        reporter_evidence = (
            {
                occurrence.id: repository.get_evidence_target(occurrence.evidence_target_id)
                for occurrence in occurrences
            }
            if continued_quote is not None
            else {}
        )
        document = repository.get_document(bundle.representation.document_id)
        if document is None:
            raise EventConstructionReviewError("The selected Event has no archived Document.")
        source_id = document.source_id
        subject_reference = None
        if (
            event.scope_prerequisite is None
            and relative_time_clause_head_id is not None
            and preview_hold is None
            and clause is not None
            and clause.action_verb is not None
            and subject_range is not None
            and name is None
            and not members
            and recipient is None
            and continued_quote is None
            and not any(candidate.subject_role for candidate in candidates)
            and (review is None or review.reviewed_subject_reference_id is not None)
        ):
            event_support = _event_review_support(context, source_id, repository)
            if event_support is not None:
                draft, _, support = event_support
                subject_reference = _controller_reference(
                    context, draft, support, subject_range, candidates
                )
                if subject_reference is not None:
                    candidates = (
                        ReviewCandidateIdentity(
                            start=subject_range.start,
                            end=subject_range.end,
                            exact_text=subject_range.text,
                            eligibility=EntityGroundingEligibilityStatus.ELIGIBLE,
                            alternatives=(),
                            subject_role=True,
                        ),
                        *candidates,
                    )
        governed_action = (
            _governed_action_evidence(context, object_range, source_id, repository, candidates)
            if include_source_review_evidence
            else None
        )
        origin = (
            _reporting_origin_evidence(
                context, source_id, repository, reporting_arguments.reporting_carrier
            )
            if (
                (include_source_review_evidence and review is None)
                or (review is not None and review.reviewed_reporting_origin is not None)
            )
            and reporting_arguments is not None
            and reporting_arguments.reporting_carrier is not None
            else None
        )
    # Before review, the packet shows its actionable structural preview. After
    # review, the persisted recomposition result is the authoritative readback.
    hold_reason = quotation_hold or (
        preview_hold
        if review is None and preview_hold is not None
        else (saved_hold if saved_hold is not None else preview_hold)
    )
    if event.scope_prerequisite is not None:
        hold_reason = EVENT_SCOPE_UNRESOLVED
    candidate_phrase = None
    if head and object_range and subject_range and preview_hold is None:
        object_bounds = (object_range.start, object_range.end)
        action = context.nominal_action
        if action is None:
            candidate_phrase = complete_action_candidate(
                paragraph.text, head, artifact.tokens, object_bounds
            )
        elif object_bounds == action.object_range:
            candidate_phrase = action.phrase
    required = _REQUIRED_DECISIONS
    if recipient:
        required = (*required, "recipient")
    statement_ranges = (*represented_roles, time_range) if time_range else represented_roles
    packet = EventReviewPacket(
        continued_quote=continued_quote,
        recipient_candidate=recipient,
        predicate_candidate=candidate_phrase,
        reviewed_predicate_phrase=review.predicate_phrase if review else None,
        subject_reference=subject_reference,
        reviewed_subject_reference_id=review.reviewed_subject_reference_id if review else None,
        reviewed_object_title_id=review.reviewed_object_title_id if review else None,
        ingestion_run_id=ingestion_run_id,
        event_id=event_id,
        paragraph_node_id=paragraph.paragraph_node_id,
        representation_id=paragraph.representation_id,
        text_view_id=view.id,
        text_view_digest=view.content_digest,
        source_text_sha256=artifact.source_text_sha256,
        token_artifact_sha256=ingestion_token_artifact_digest(artifact),
        source_id=source_id,
        document_id=bundle.representation.document_id,
        node_start_char=paragraph.node_start_char,
        source_text=paragraph.text,
        trigger_start=event.trigger_span.start,
        trigger_end=event.trigger_span.end,
        relation_label=(
            inventory.exact_arguments.relation_label
            if inventory.exact_arguments is not None
            else event.trigger_label
        ),
        subject_start=subject_range.start if subject_range else None,
        subject_end=subject_range.end if subject_range else None,
        subject_text=subject_range.text if subject_range else None,
        subject_name_start=None if name is None else name.start,
        subject_members=members,
        unsupported_coordination=coordinated and not members,
        object_start=object_range.start if object_range else None,
        object_end=object_range.end if object_range else None,
        object_text=object_range.text if object_range else None,
        statement_start=min((event.trigger_span.start, *(span.start for span in statement_ranges))),
        statement_end=max(
            (
                event.trigger_span.end,
                *(span.end for span in statement_ranges),
                recipient.name.end if recipient else 0,
                *(action.end for action in governed_actions),
            )
        ),
        object_completion=object_completion,
        object_title_option=(
            derive_object_title_option(
                event_id=event_id,
                source_text=paragraph.text,
                tokens=artifact.tokens,
                selected_object_range=object_range,
                trigger_span=(start_head, end_head),
            )
            if object_range is not None
            and object_completion is None
            and preview_hold is None
            and inventory.exact_arguments is None
            and recipient is None
            and event.scope_prerequisite is None
            else None
        ),
        time_qualifier_start=time_range.start if time_range else None,
        time_qualifier_end=time_range.end if time_range else None,
        time_qualifier_text=time_range.text if time_range else None,
        candidates=candidates,
        accepted_identity_ids=accepted,
        scope_prerequisite=event.scope_prerequisite,
        governed_action_evidence=governed_action,
        required_decisions=(
            ()
            if event.scope_prerequisite is not None
            or quotation_hold
            or (review and review.token_artifact_sha256 is not None)
            else required
        ),
        hold_reason=hold_reason,
        existing_review_id=None if review is None else review.id,
        evidence_target_id=None if review is None else review.evidence_target_id,
    )
    if head is not None and preview_hold is None and inventory.exact_arguments is None:
        packet = replace(
            packet, source_subject_option=offer_source_subject_review(packet, head, artifact.tokens)
        )
    validate_packet_bindings(packet)
    if (
        recipient is not None
        and quotation_hold is None
        and packet.scope_prerequisite is None
        and not packet.has_recipient_option
    ):
        return replace(packet, hold_reason="recipient_identity_unavailable")
    if packet.continued_quote is not None:
        return replace(
            packet,
            quoted_reporter_occurrence_ids=quoted_reporter_options(packet, reporter_evidence),
        )
    return _with_reporting_carrier(packet, reporting_arguments, origin, existing_review=review)


def _with_reporting_carrier(
    packet: EventReviewPacket,
    arguments: TriggerArguments | None,
    origin: ReportingOriginEvidence | None = None,
    *,
    existing_review: EventConstructionReview | None = None,
) -> EventReviewPacket:
    """Expose an exact outlet and preserve the unresolved attribution prerequisite."""
    if (
        arguments is None
        or (packet.existing_review_id is not None and origin is None)
        or (packet.hold_reason != "unsupported_time_place" and origin is None)
    ):
        return packet

    time = arguments.time.exact_range if arguments.time is not None else None
    projected = replace(
        packet,
        reporting_carrier=arguments.reporting_carrier,
        reporting_origin_evidence=origin,
        statement_start=min(packet.statement_start, time.start) if time else packet.statement_start,
        statement_end=max(packet.statement_end, time.end) if time else packet.statement_end,
        time_qualifier_start=time.start if time else None,
        time_qualifier_end=time.end if time else None,
        time_qualifier_text=time.text if time else None,
        required_decisions=(),
        hold_reason=AttributedStatementFailureReason.ATTRIBUTION_UNRESOLVED.value,
    )
    validate_packet_bindings(projected, existing_review=existing_review)
    return projected


def _read_saved_hold(ledger_path: Path, binding: EventCompositionBinding) -> str | None:
    store = CompositionOutcomeStore(ledger_path.parent / "composition-outcomes")
    try:
        outcome = store.load(binding.event_id)
    except FileNotFoundError:
        return None
    except ValidationError as error:
        raise EventConstructionReviewError(
            f"Saved composition outcome for {binding.event_id}: outcome is malformed."
        ) from error
    try:
        binding.verify(event_id=outcome.event_id, source_text_sha256=outcome.source_text_sha256)
    except (CompositionEventMismatchError, CompositionSourceDigestMismatchError) as error:
        raise EventConstructionReviewError(
            f"Saved composition outcome for {binding.event_id}: {error}"
        ) from error
    return outcome.hold_reason


def record_review_decision(
    *,
    ledger_path: Path,
    archive_path: Path,
    ingestion_run_id: str,
    event_id: str,
    decision: ReviewDecision | Callable[[EventReviewPacket], ReviewDecision],
    now: datetime,
) -> EventConstructionReview:
    """Record one reviewed decision and commit its accepted prerequisites."""

    def load_evidence(ledger: SQLiteLedgerRepository | None = None) -> _EventReviewEvidence:
        return _load_event_review_evidence(
            ledger_path=ledger_path,
            archive_path=archive_path,
            ingestion_run_id=ingestion_run_id,
            event_id=event_id,
            ledger=ledger,
        )

    observed = None
    packet = None
    context = None
    if callable(decision):
        observed = load_evidence()
        context = _build_event_review_context(observed)
        packet = _build_event_review_packet(
            ledger_path=ledger_path,
            ingestion_run_id=ingestion_run_id,
            context=context,
        )
        packet.require_resolved_scope()
        decision = decision(packet)

    with sqlite_ledger_transaction(ledger_path, create=False) as repository:
        current = load_evidence(repository)
        if packet is None:
            context = _build_event_review_context(current)
            packet = _build_event_review_packet(
                ledger_path=ledger_path,
                ingestion_run_id=ingestion_run_id,
                context=context,
                ledger=repository,
            )
        else:
            document = repository.get_document(packet.document_id)
            if observed != current or document is None or document.source_id != packet.source_id:
                raise EventConstructionReviewError(
                    "Event review evidence changed while preparing the decision. Reload the packet."
                )
        assert context is not None
        return _record_review_packet_decision(context, packet, decision, repository, now=now)


def _record_review_packet_decision(
    context: _EventReviewContext,
    packet: EventReviewPacket,
    decision: ReviewDecision,
    repository: SQLiteLedgerRepository,
    *,
    now: datetime,
) -> EventConstructionReview:
    if isinstance(decision, QuotedSubjectDecision):
        return record_quoted_subject_decision(
            packet,
            decision,
            repository,
            now=now,
            validate_renewal=_validate_quoted_renewal(context, packet, repository, now=now),
        )

    def validate_title_renewal(prior: EventConstructionReview, _: EventConstructionReview) -> None:
        historical = _prior_untitled_proposal(context, packet, prior, repository, now=now)
        if historical is not None and historical.review_status is not ReviewStatus.PENDING:
            raise EventConstructionReviewError("The earlier signing proposal is already closed.")

    return record_event_construction_decision(
        packet,
        decision,
        repository,
        now=now,
        validate_renewal=validate_title_renewal if decision.object_title_choice_id else None,
    )


def read_held_event_choices(
    *,
    ledger_path: Path,
    archive_path: Path,
    ingestion_run_id: str,
    event_id: str,
    repository: SQLiteLedgerRepository,
    verified_source: VerifiedHeldEventSource | None = None,
) -> HeldEventChoices:
    evidence = _load_event_review_evidence(
        ledger_path=ledger_path,
        archive_path=archive_path,
        ingestion_run_id=ingestion_run_id,
        event_id=event_id,
        ledger=repository,
        verified_source=verified_source,
    )
    return _held_event_choices_from_evidence(
        ledger_path, ingestion_run_id, evidence, repository, verified_source
    )


def read_held_event_choices_batch(
    *,
    ledger_path: Path,
    archive_path: Path,
    repository: SQLiteLedgerRepository,
    sources: tuple[VerifiedHeldEventSource, ...],
) -> Iterator[tuple[str, HeldEventChoices]]:
    """Read each exact retained paragraph once in this owned review snapshot."""
    if not sources:
        return
    first = sources[0]
    source = first.source
    _require_verified_held_scope(first, repository, source.run.id, first.event_id, archive_path)
    for members, paragraph in VerifiedHeldEventSource.load_grouped_paragraphs(
        sources,
        repository,
        state_root=str(ledger_path.parent),
        archive_root=inspection_archive_root(ledger_path, archive_path),
    ):
        events = _paragraph_events(paragraph)
        artifact = _read_review_artifact(ledger_path, paragraph)
        for item in members:
            event = next((event for event in events if event.event_id == item.event_id), None)
            if event is None:
                raise ValueError("Held choice Event differs from its verified paragraph.")
            selected = _bind_review_evidence(paragraph, events, event, artifact)
            yield (
                item.member.proposal_id,
                _held_event_choices_from_evidence(
                    ledger_path, source.run.id, selected, repository, item
                ),
            )


def _held_event_choices_from_evidence(
    ledger_path: Path,
    ingestion_run_id: str,
    evidence: _EventReviewEvidence,
    repository: SQLiteLedgerRepository,
    verified_source: VerifiedHeldEventSource | None,
) -> HeldEventChoices:
    context = _build_event_review_context(evidence)
    packet = _packet_from_evidence(
        ledger_path,
        ingestion_run_id,
        evidence,
        include_saved_hold=True,
        include_source_review_evidence=True,
        ledger=repository,
        context=context,
    )
    if verified_source is not None:
        packet = native_held_literal_packet(
            packet, verified_source, context.inventory, context.artifact.tokens
        )
    native_choice_id = native_literal_choice_id(packet)
    reporting_identity = (
        packet.native_literal_option.reporting_origin_identity
        if packet.native_literal_option is not None
        else None
    )
    reporting_disposition = (
        held_source_identity_disposition(reporting_identity, verified_source, repository)
        if reporting_identity is not None and verified_source is not None
        else None
    )
    native_choice = (
        HeldNativeLiteralChoice(
            choice_id=native_choice_id,
            option=packet.native_literal_option,
            participants=held_native_literal_participant_choices(
                packet, verified_source, repository
            )
            if verified_source is not None
            else (),
            reporting_origin_disposition=reporting_disposition,
        )
        if native_choice_id is not None and packet.native_literal_option is not None
        else None
    )
    blocker = held_event_scope_blocker(packet)
    if reporting_identity is not None and reporting_disposition not in {"pending", "accepted"}:
        blocker = "Exact reporting origin identity is unavailable for review."
    if (
        blocker is None
        and packet.native_literal_option is not None
        and packet.native_literal_option.native_inventory_required
        and packet.native_literal_option.subject_name is not None
        and verified_source is not None
        and not native_review_subject_choice_available(packet, verified_source, repository)
    ):
        blocker = "Complete native source requires its exact retained subject identity."
    reviewed_reporting_origin = None
    if (
        packet.existing_review_id is not None
        and packet.native_literal_option is not None
        and packet.native_literal_option.subject_name is None
        and verified_source is not None
    ):
        review = repository.get_event_construction_review(packet.existing_review_id)
        root = verified_source.member.proposal_id
        receipt = repository.get_review_patch_decision_receipt(
            review_patch_decision_receipt_id(packet.ingestion_run_id, root, root)
        )
        if (
            review is not None
            and review.literal_subject_value is not None
            and receipt is not None
            and receipt.commit_input.decision == "approve"
            and receipt.review_request.held_choice is not None
            and receipt.review_request.held_choice.decision.identity_decision == "literal_source"
            and receipt.results[-1].record_id is not None
            and receipt.results[-1].proposal_id
            == _assertion_proposal_id(receipt.results[-1].record_id, review)
        ):
            native_choice = None
            blocker = "Source statement already reviewed; optional Event remains pending."
            if review.reviewed_reporting_origin is not None:
                if (
                    review.reviewed_reporting_origin == reporting_identity
                    and reporting_disposition == "accepted"
                    and receipt.review_request.held_choice.decision.reporting_origin_identity
                    == reporting_identity
                ):
                    reviewed_reporting_origin = reporting_identity
                else:
                    blocker = (
                        "Reviewed source statement's reporting origin is unavailable; "
                        "inspect its existing decision."
                    )
    reference_choice = subject_reference_choice_id(packet)
    subject_reference = None
    if reference_choice is not None:
        if (
            packet.subject_reference is None
            or packet.subject_start is None
            or packet.subject_end is None
            or packet.subject_text is None
        ):
            raise EventConstructionReviewError(
                "The exact controller reference has incomplete Source."
            )
        subject_reference = HeldSubjectReferenceChoice(
            choice_id=reference_choice,
            controller=SourceRange(
                start=packet.subject_start, end=packet.subject_end, text=packet.subject_text
            ),
            evidence=packet.subject_reference,
        )
    title_choice = None
    if packet.object_title_option is not None:
        choice_id = object_title_choice_id(packet)
        if choice_id is None or packet.object_title_option.quoted_title is None:
            raise EventConstructionReviewError("The offered title has no exact Source choice.")
        title_choice = HeldObjectTitleChoice(
            choice_id=choice_id, evidence=packet.object_title_option
        )
    identities = tuple(
        HeldAcceptedIdentity(
            id=identity.id,
            name=identity.name,
            identity_kind=IdentityOccurrenceKind.ACTOR
            if isinstance(identity, Actor)
            else IdentityOccurrenceKind.ORGANIZATION,
        )
        for identity in (*repository.list_actors(), *repository.list_organizations())
    )
    return HeldEventChoices(
        event_id=evidence.event.event_id,
        packet_sha256=held_event_packet_sha256(packet),
        hold_reason=blocker or packet.hold_reason,
        supported=blocker is None,
        subject_choices=tuple(
            HeldSubjectChoice(
                start=c.start, end=c.end, exact_text=c.exact_text, identity_name=c.identity_name
            )
            for c in offered_held_subject_candidates(packet)
        ),
        accepted_identities=identities,
        pending_subject_identities=(
            held_pending_subject_identities(packet, verified_source, repository)
            if verified_source is not None
            else ()
        ),
        assertion_type=AssertionType.SOURCE_CLAIM
        if reporting_identity
        else AssertionType.REPORTED_OBSERVATION,
        attribution_basis=AttributionBasis.REPORTED_BY_SOURCE
        if reporting_identity
        else AttributionBasis.DIRECT_DOCUMENT,
        source_authorities=(SourceAuthority.SECONDARY,)
        if reporting_identity
        else tuple(SourceAuthority),
        source_subject=packet.subject_text,
        source_relation=packet.relation_label,
        source_object=packet.object_text,
        source_time=packet.time_qualifier_text,
        subject_reference_choice=subject_reference,
        object_title_choice=title_choice,
        native_literal_choice=native_choice,
        reporting_origin_evidence=packet.reporting_origin_evidence,
        reviewed_reporting_origin=reviewed_reporting_origin,
    )


def _reviewed_source_statement_connection(
    packet: EventReviewPacket,
    review: EventConstructionReview,
    statement: EvidenceTarget,
    composition: EventCompositionRecord,
) -> QualifiedSourceConnection | None:
    """One exact reviewed source proof, independent of optional Event acceptance."""
    option = packet.native_literal_option
    named_endpoints = False
    if review.reviewed_native_literal_id is None:
        if not review.reviewed_source_statement_only:
            return None
        expression = composition.supporting_relation_span
        literal = None
        selected = ()
    else:
        option = packet.native_literal_option
        selected = review.reviewed_native_literal_participants
        named_endpoints = reviewed_native_choice_has_endpoints(
            packet, review.reviewed_native_literal_id
        )
        if option is None or not exact_native_literal_participants(packet, selected):
            raise EventConstructionReviewError(
                "Complete native source choice no longer matches the review."
            )
        expression = option.predicate_expression
        literal = option.object
    if (
        expression is None
        or composition.assertion is None
        or composition.assertion.subject_entity_id != review.subject_identity_id
        or (
            review.literal_subject_value is not None
            and composition.assertion.subject_value != review.literal_subject_value
        )
        or (review.subject_identity_id is None and review.literal_subject_value is None)
    ):
        raise EventConstructionReviewError("Reviewed statement lacks its exact source relation.")
    relation = AssertionRelationSource(
        evidence_target_id=statement.id,
        start_char=packet.node_start_char + expression.start,
        end_char=packet.node_start_char + expression.end,
        exact_text=expression.text,
    )
    if not relation.matches(statement):
        raise EventConstructionReviewError("Reviewed statement relation differs from its evidence.")

    def locator(span: SourceRange) -> AssertionRelationSource:
        exact = AssertionRelationSource(
            evidence_target_id=statement.id,
            start_char=packet.node_start_char + span.start,
            end_char=packet.node_start_char + span.end,
            exact_text=span.text,
        )
        if not exact.matches(statement):
            raise EventConstructionReviewError(
                "Reviewed source endpoint differs from its evidence."
            )
        return exact

    if named_endpoints and (
        option is None
        or composition.assertion.object_value != option.object.text
        or composition.assertion.object_entity_id is not None
    ):
        raise EventConstructionReviewError("Reviewed literal object differs from its exact source.")
    return QualifiedSourceConnection(
        relation=relation,
        subject_id=review.subject_identity_id,
        event_id=None,
        literal_object_source=locator(literal)
        if (named_endpoints or selected or review.literal_subject_value is not None)
        and literal is not None
        else None,
        subject_source=locator(option.subject)
        if (named_endpoints or review.literal_subject_value is not None) and option is not None
        else None,
        object_participants=tuple(
            AssertionObjectParticipant(
                evidence_target_id=statement.id,
                start_char=packet.node_start_char + choice.start,
                end_char=packet.node_start_char + choice.end,
                exact_text=choice.exact_text,
                entity_id=choice.record_id,
            )
            for choice in selected
        ),
    )


def stage_held_event_construction(
    *,
    ledger_path: Path,
    archive_path: Path,
    ingestion_run_id: str,
    event_id: str,
    decision: EventConstructionDecisionInput,
    expected_packet_sha256: str,
    repository: SQLiteLedgerRepository,
    now: datetime,
    verified_source: VerifiedHeldEventSource | None = None,
    pending_subject_proposal_id: str | None = None,
) -> HeldEventConstruction:
    """Stage the existing effects in the caller-owned transaction.

    Handle fresh direct single-subject literal statements, including explicitly
    reviewed exact controller references and offered titles. Other scopes remain held.
    """
    evidence = _load_event_review_evidence(
        ledger_path=ledger_path,
        archive_path=archive_path,
        ingestion_run_id=ingestion_run_id,
        event_id=event_id,
        ledger=repository,
        verified_source=verified_source,
        initial_verified_binding=verified_source is not None,
    )
    context = _build_event_review_context(evidence)
    packet = _build_event_review_packet(
        ledger_path=ledger_path,
        ingestion_run_id=ingestion_run_id,
        context=context,
        ledger=repository,
        include_source_review_evidence=True,
        saved_hold=_read_saved_hold(
            ledger_path, EventCompositionBinding(event_id, context.artifact.source_text_sha256)
        ),
    )
    if verified_source is not None:
        packet = native_held_literal_packet(
            packet, verified_source, context.inventory, context.artifact.tokens
        )
    if held_event_packet_sha256(packet) != expected_packet_sha256:
        raise EventConstructionReviewError("The displayed Event review packet has changed.")
    reporting = reviewed_reporting_origin_choice(packet, decision)
    if reporting is None:
        packet.require_resolved_scope()
    elif verified_source is None:
        raise EventConstructionReviewError(
            "Reporting origin requires the exact verified graph patch."
        )
    blocker = held_event_scope_blocker(packet)
    if blocker is not None:
        raise EventConstructionReviewError(blocker)
    if (
        (
            reporting is None
            and (
                decision.assertion_type is not AssertionType.REPORTED_OBSERVATION
                or decision.attribution_basis is not AttributionBasis.DIRECT_DOCUMENT
            )
        )
        or decision.additional_subjects
        or decision.recipient is not None
        or decision.source_subject_option_id is not None
    ):
        raise EventConstructionReviewError("Choose the exact direct single subject.")
    if decision.identity_decision == "literal_source" and (
        verified_source is None
        or packet.native_literal_option is None
        or packet.native_literal_option.subject_name is not None
        or decision.native_literal_choice_id is None
        or decision.native_literal_participants
        or pending_subject_proposal_id is not None
    ):
        raise EventConstructionReviewError(
            "Literal subject requires the exact complete source patch."
        )
    if decision.source_statement_only and verified_source is None:
        raise EventConstructionReviewError("Source-only approval requires an exact graph patch.")
    if (
        packet.native_literal_option is not None
        and packet.native_literal_option.native_inventory_required
    ):
        if decision.native_literal_choice_id is None:
            raise EventConstructionReviewError(
                "Confirm the complete native source statement explicitly."
            )
        if verified_source is None or decision.native_literal_choice_id != native_literal_choice_id(
            packet
        ):
            raise EventConstructionReviewError(
                "The selected native literal differs from its exact offer."
            )
        if packet.native_literal_option.subject_name is None:
            if (
                decision.identity_decision != "literal_source"
                or pending_subject_proposal_id is not None
            ):
                raise EventConstructionReviewError(
                    "Select the exact literal subject, not an identity."
                )
        else:
            require_native_review_subject_choice(
                packet, decision, pending_subject_proposal_id, verified_source, repository
            )
    if packet.object_title_option is not None and decision.object_title_choice_id is None:
        raise EventConstructionReviewError("Confirm the exact offered object title explicitly.")
    if decision.identity_decision == "new_identity" and decision.identity_name is not None:
        assert decision.identity_kind is not None
        identity_id = new_reviewed_identity_id(decision.identity_kind, decision.identity_name)
        existing = (
            repository.get_actor(identity_id)
            if decision.identity_kind is IdentityOccurrenceKind.ACTOR
            else repository.get_organization(identity_id)
        )
        if existing is not None:
            raise EventConstructionReviewError("Select the existing accepted identity explicitly.")
    if pending_subject_proposal_id is not None and verified_source is None:
        raise EventConstructionReviewError(
            "Pending identity requires the exact verified graph patch."
        )
    validate_acceptance = validate_event_proposal_acceptance(
        ledger_path, archive_path, repository, verified_held_source=verified_source
    )
    pending_subject_acceptance = (
        stage_held_pending_subject_identity(
            packet,
            decision,
            pending_subject_proposal_id,
            verified_source,
            repository,
            reviewed_at=now,
            validate_acceptance=validate_acceptance,
        )
        if verified_source is not None
        else None
    )
    if decision.native_literal_participants and verified_source is None:
        raise EventConstructionReviewError(
            "Source participants require the exact verified graph patch."
        )
    participant_operations = (
        stage_native_literal_participant_operations(
            packet,
            decision,
            verified_source,
            repository,
            reviewed_at=now,
            validate_acceptance=validate_acceptance,
        )
        if verified_source is not None
        else ()
    )
    reporting_operation = (
        stage_reporting_origin_operation(
            packet,
            decision,
            verified_source,
            repository,
            reviewed_at=now,
            validate_acceptance=validate_acceptance,
        )
        if verified_source is not None
        else None
    )
    review = _record_review_packet_decision(context, packet, decision, repository, now=now)
    current_packet = _build_event_review_packet(
        ledger_path=ledger_path,
        ingestion_run_id=ingestion_run_id,
        context=context,
        ledger=repository,
    )
    if review.reviewed_native_literal_id is not None:
        if (
            packet.native_literal_option is not None
            and packet.native_literal_option.native_inventory_required
        ):
            current_packet = replace(
                packet,
                existing_review_id=current_packet.existing_review_id,
                evidence_target_id=current_packet.evidence_target_id,
                accepted_identity_ids=current_packet.accepted_identity_ids,
            )
        else:
            current_packet = replace(
                current_packet,
                native_literal_option=packet.native_literal_option,
                native_literal_participants=packet.native_literal_participants,
            )
    composition = _recompose_review_packet(context, current_packet, repository, now=now).record
    if composition.assertion is None:
        raise EventConstructionReviewError(f"Event remains held: {composition.hold_reason}")
    require_pending_record_absence(repository.get_assertion(composition.assertion.id))
    identity_proposal = occurrence = identity = identity_evidence = occurrence_provenance = None
    if review.literal_subject_value is None:
        if review.identity_occurrence_id is None or review.subject_identity_id is None:
            raise EventConstructionReviewError("The staged Event has no exact reviewed identity.")
        identity_proposal = repository.get_proposed_change("pcg_" + review.decision_sha256[:24])
        occurrence = repository.get_identity_occurrence(review.identity_occurrence_id)
        identity = (
            repository.get_actor(review.subject_identity_id)
            if review.subject_identity_kind is IdentityOccurrenceKind.ACTOR
            else repository.get_organization(review.subject_identity_id)
        )
        identity_evidence = repository.get_evidence_target(review.evidence_target_id)
        occurrence_provenance = (
            repository.get_provenance_activity(occurrence.provenance_activity_id)
            if occurrence
            else None
        )
        if any(
            item is None
            for item in (
                identity_proposal,
                occurrence,
                identity,
                identity_evidence,
                occurrence_provenance,
            )
        ):
            raise EventConstructionReviewError(
                "The staged Event has incomplete exact identity effects."
            )
    construction_provenance = repository.get_provenance_activity(review.provenance_activity_id)
    statement_evidence = repository.get_evidence_target(review.statement_evidence_target_id)
    statement_validation = repository.get_evidence_validation_attempt(
        _statement_validation_attempt_id(review.statement_evidence_target_id)
    )
    assertion_proposal = repository.get_proposed_change(
        _assertion_proposal_id(composition.assertion.id, review)
    )
    if (
        construction_provenance is None
        or statement_evidence is None
        or statement_validation is None
        or assertion_proposal is None
    ):
        raise EventConstructionReviewError(
            "The staged Event construction has incomplete exact effects."
        )
    connection = _reviewed_source_statement_connection(
        packet, review, statement_evidence, composition
    )
    prepared = prepare_proposed_change_approval(
        ReviewProposedChangeInput(
            assertion_proposal.id,
            decision.reviewer,
            now,
            canonical_predicate=decision.predicate,
            qualified_connection=connection,
            validate_acceptance=validate_acceptance,
        ),
        repository,
    )
    require_prepared_effect_absence(
        prepared, repository.get_provenance_activity, repository.get_assertion_evidence_link
    )
    return HeldEventConstruction(
        expected_packet_sha256,
        decision,
        review,
        identity_proposal,
        identity,
        occurrence,
        identity_evidence,
        occurrence_provenance,
        construction_provenance,
        statement_evidence,
        statement_validation,
        composition,
        assertion_proposal,
        prepared,
        pending_subject_acceptance,
        participant_operations,
        reporting_operation,
    )


def preview_held_event_construction(
    *,
    ledger_path: Path,
    archive_path: Path,
    ingestion_run_id: str,
    event_id: str,
    decision: EventConstructionDecisionInput,
    expected_packet_sha256: str,
    now: datetime,
) -> HeldEventConstruction:
    """Prepare a construction with no durable Ledger or derived artifact writes."""
    with sqlite_ledger_transaction(
        ledger_path, create=False, immediate=True, rollback_only=True
    ) as repository:
        with repository.preview_event_construction():
            return stage_held_event_construction(
                ledger_path=ledger_path,
                archive_path=archive_path,
                ingestion_run_id=ingestion_run_id,
                event_id=event_id,
                decision=decision,
                expected_packet_sha256=expected_packet_sha256,
                repository=repository,
                now=now,
            )


def _require_reviewed_subject_choice(
    packet: EventReviewPacket, review: EventConstructionReview, repository: SQLiteLedgerRepository
) -> None:
    if review.source_subject_option_id is not None:
        option = packet.source_subject_option
        if (
            option is None
            or option.id != review.source_subject_option_id
            or review.subject_identity_id != source_local_actor_id(review.evidence_target_id)
            or not review.subjects
        ):
            raise EventConstructionReviewError(
                "The reviewed source subject no longer matches this Event."
            )
        validate_reviewed_subject_occurrence(
            packet, review.subjects[0], option.occurrence, repository
        )
        evidence = repository.get_evidence_target(review.evidence_target_id)
        if evidence is None or (
            evidence.start_char != packet.node_start_char + option.occurrence.start
            or evidence.end_char != packet.node_start_char + option.occurrence.end
            or evidence.exact_text != option.occurrence.text
        ):
            raise EventConstructionReviewError(
                "The source-local Actor occurrence differs from its review."
            )
    if (
        review.reviewed_subject_reference_id is not None
        and review.reviewed_subject_reference_id != subject_reference_choice_id(packet)
    ):
        raise EventConstructionReviewError(
            "The reviewed subject reference no longer matches this Event."
        )


def _compose_review_packet(
    context: _EventReviewContext,
    packet: EventReviewPacket,
    review: EventConstructionReview,
    repository: SQLiteLedgerRepository,
    *,
    now: datetime,
) -> EventCompositionRecord:
    paragraph = context.paragraph
    artifact = context.artifact
    event_id = packet.event_id
    if review.reviewed_native_literal_id is not None:
        reviewed_native_choice_has_endpoints(packet, review.reviewed_native_literal_id)
    _require_reviewed_subject_choice(packet, review, repository)
    if review.predicate_phrase is not None and review.predicate_phrase != packet.chosen_phrase(
        review.predicate
    ):
        raise EventConstructionReviewError("The reviewed predicate no longer matches this Event.")
    if (review.recipient is None) != (packet.recipient_candidate is None):
        raise EventConstructionReviewError("The reviewed recipient no longer matches this Event.")
    if packet.unsupported_coordination or len(packet.subject_members) != (
        len(review.subjects) if review.additional_subjects else 0
    ):
        raise EventConstructionReviewError("Review every current subject before recomposition.")
    start_head, end_head = context.argument_span
    reviewed_quotation = replay_quoted_subject(packet, review, repository)
    reviewed_literal_subject = None
    if review.literal_subject_value is not None:
        option = packet.native_literal_option
        target = repository.get_evidence_target(review.evidence_target_id)
        if (
            option is None
            or option.subject_name is not None
            or option.subject.text != review.literal_subject_value
            or target is None
            or (
                target.source_id,
                target.document_id,
                target.representation_id,
                target.text_view_id,
                target.text_view_digest,
                target.start_char,
                target.end_char,
                target.exact_text,
            )
            != (
                packet.source_id,
                packet.document_id,
                packet.representation_id,
                packet.text_view_id,
                packet.text_view_digest,
                packet.node_start_char + option.subject.start,
                packet.node_start_char + option.subject.end,
                option.subject.text,
            )
        ):
            raise EventConstructionReviewError(
                "Literal subject differs from its exact reviewed source."
            )
        reviewed_literal_subject = DecontextualizationExclusion(
            exclusion_id=review.id,
            contextual_kind="non_entity_value",
            source_range=option.subject,
            rationale="Operator approved the complete source subject as a nonentity value.",
        )
    reporting_origin = None
    if review.reviewed_reporting_origin is not None:
        origin = packet.reporting_origin_evidence
        option = packet.native_literal_option
        if (
            origin is None
            or option is None
            or option.reporting_origin_identity != review.reviewed_reporting_origin
        ):
            raise EventConstructionReviewError(
                "Reviewed reporting origin differs from its exact source."
            )
        reporting_origin = ReviewedReportingOrigin(
            identity_id=review.reviewed_reporting_origin.record_id,
            origin=origin.origin,
            carrier=origin.carrier,
            governed_clause=origin.governed_clause,
        )
    return compose_ingested_event(
        repository=repository,
        event_id=event_id,
        source_text=paragraph.text,
        source_text_sha256=artifact.source_text_sha256,
        inventory=context.inventory,
        trigger_head_start=start_head,
        trigger_head_end=end_head,
        tokens=artifact.tokens,
        assertion_inputs=assertion_inputs_from_review(
            review,
            relation_label=context.nominal_action.verb.lemma.casefold()
            if context.nominal_action and context.inventory.exact_arguments is None
            else packet.relation_label,
            constructed_at=now,
        ),
        representation_id=paragraph.representation_id,
        text_view_id=context.view.id,
        node_start_char=paragraph.node_start_char,
        object_completion=packet.object_completion,
        covered_by_nominal=context.covered_by_nominal,
        reviewed_quotation=reviewed_quotation,
        reviewed_reporting_origin=reporting_origin,
        reviewed_literal_subject=reviewed_literal_subject,
        reviewed_native_literal=(
            packet.native_literal_option if review.reviewed_native_literal_id is not None else None
        ),
        capture_source_relation=review.reviewed_source_statement_only,
    )


def _verified_held_source_for_review(
    review: EventConstructionReview,
    repository: SQLiteLedgerRepository,
    archive_path: Path,
    verified_held_source: VerifiedHeldEventSource | None = None,
) -> VerifiedHeldEventSource:
    if verified_held_source is not None:
        return verified_held_source
    verified = read_verified_review_source(
        review.ingestion_run_id, repository, LocalArchiveStore(archive_path)
    )
    members = tuple(
        member
        for member in verified.board.members
        if member.record_type == "Event"
        and isinstance(lineage := member.proposed_body.get("hybrid_lineage"), dict)
        and lineage.get("source_grounded_event_id") == review.event_id
    )
    if len(members) != 1:
        raise EventConstructionReviewError(
            "Reviewed source statement lacks its exact retained source Event."
        )
    return VerifiedHeldEventSource(verified, members[0])


def _attach_reviewed_native_option(
    packet: EventReviewPacket,
    review: EventConstructionReview,
    repository: SQLiteLedgerRepository,
    archive_path: Path,
    context: _EventReviewContext,
    verified_held_source: VerifiedHeldEventSource | None = None,
) -> tuple[EventReviewPacket, VerifiedHeldEventSource | None, ProvenanceActivity | None]:
    if review.reviewed_native_literal_id is None:
        return packet, None, None
    source = _verified_held_source_for_review(
        review, repository, archive_path, verified_held_source
    )
    rebound = native_held_literal_packet(packet, source, context.inventory, context.artifact.tokens)
    approval = (
        require_approved_reporting_origin(
            rebound, review.reviewed_reporting_origin, source, repository
        )
        if review.reviewed_reporting_origin is not None
        else None
    )
    return rebound, source, approval


def recompose_reviewed_event(
    *,
    ledger_path: Path,
    archive_path: Path,
    ingestion_run_id: str,
    event_id: str,
    now: datetime,
) -> EventCompositionRecord:
    """Recompose one reviewed Event and expose its pending Assertion proposal."""
    evidence = _load_event_review_evidence(
        ledger_path=ledger_path,
        archive_path=archive_path,
        ingestion_run_id=ingestion_run_id,
        event_id=event_id,
    )
    if evidence.event.scope_prerequisite is not None:
        return EventCompositionRecord.held(
            event_id, evidence.artifact.source_text_sha256, EVENT_SCOPE_UNRESOLVED
        )
    context = _build_event_review_context(evidence)
    packet = _build_event_review_packet(
        ledger_path=ledger_path, ingestion_run_id=ingestion_run_id, context=context
    )
    with sqlite_ledger_transaction(ledger_path) as repository:
        review = repository.get_event_construction_review_for_event(event_id)
        if review is not None:
            packet, _, _ = _attach_reviewed_native_option(
                packet, review, repository, archive_path, context
            )
        recomposed = _recompose_review_packet(context, packet, repository, now=now)
    # The transaction commits the canonical proposal before any eligible derived outcome.
    if recomposed.publish_derived_outcome:
        CompositionOutcomeStore(ledger_path.parent / "composition-outcomes").save(recomposed.record)
    return recomposed.record


@dataclass(frozen=True)
class _RecomposedReview:
    record: EventCompositionRecord
    publish_derived_outcome: bool


def _recompose_review_packet(
    context: _EventReviewContext,
    packet: EventReviewPacket,
    repository: SQLiteLedgerRepository,
    *,
    now: datetime,
) -> _RecomposedReview:
    """Recompose and carry the existing outcome publication decision without writing an artifact."""
    event_id = packet.event_id
    ingestion_run_id = packet.ingestion_run_id
    artifact = context.artifact
    review = repository.get_event_construction_review_for_event(event_id)
    if review is None:
        raise EventConstructionReviewError(
            "The Event has no approved construction review; record the decisions first."
        )
    if review.source_text_sha256 != artifact.source_text_sha256:
        raise EventConstructionReviewError(
            "The approved review belongs to a different source revision."
        )
    if review.ingestion_run_id != ingestion_run_id:
        raise EventConstructionReviewError(
            "The approved review belongs to a different ingestion run. "
            f"Recompose with --run {review.ingestion_run_id}."
        )
    if review.token_artifact_sha256 is None:
        raise EventConstructionReviewError(
            "This review predates token analysis binding. Open the current event packet "
            "and repeat review decide with the same choices before recomposing."
        )
    if review.token_artifact_sha256 != packet.token_artifact_sha256:
        raise EventConstructionReviewError(
            "Reviewed token analysis has changed. Restore the reviewed analysis before recomposing."
        )
    if context.inventory.unrepresented_governed_quotation:
        return _RecomposedReview(
            EventCompositionRecord.held(
                event_id,
                artifact.source_text_sha256,
                DecontextualizationHoldReason.UNREPRESENTED_GOVERNED_QUOTATION.value,
            ),
            publish_derived_outcome=False,
        )
    title_predecessor = _title_predecessor_proposal(context, packet, review, repository, now=now)
    packet = apply_reviewed_object_title(packet, review.reviewed_object_title_id)
    packet = apply_reviewed_native_literal(
        packet, review.reviewed_native_literal_id, historical=True
    )
    record = _compose_review_packet(context, packet, review, repository, now=now)
    historical = _legacy_quote_proposal(review, repository)
    if historical is not None:
        duplicate = _check_legacy_quote_replacement(historical, record, review, repository)
        if duplicate is not None:
            predecessor, closed = historical
            if duplicate.review_status is ReviewStatus.PENDING:
                _verify_historical_quote_evidence(predecessor, repository)
                supersede_pending_proposed_change(
                    duplicate, closed, now=now, ledger_repository=repository
                )
            record = EventCompositionRecord.held(
                event_id, artifact.source_text_sha256, "historical_proposal_already_closed"
            )
    if record.assertion is not None:
        if review.quoted_subject_value is None:
            _require_reviewed_statement(packet, review, repository)
        if review.additional_subjects or review.recipient:
            bind_event_participants(packet, review, record.assertion, repository, now)
        elif review.subject_identity_id is not None:
            validate_reviewed_subject_occurrence(
                packet, review.subjects[0], record.supporting_subject_span, repository
            )
        proposal = _upsert_assertion_proposal(record.assertion, review, repository, now)
        prior_proposal = historical[1] if historical is not None else title_predecessor
        if prior_proposal is not None and prior_proposal.review_status is ReviewStatus.PENDING:
            supersede_pending_proposed_change(
                prior_proposal, proposal, now=now, ledger_repository=repository
            )
    return _RecomposedReview(record, publish_derived_outcome=True)


def _require_reviewed_statement(
    packet: EventReviewPacket, review: EventConstructionReview, repository: SQLiteLedgerRepository
) -> None:
    target = repository.get_evidence_target(review.statement_evidence_target_id)
    if target is None or (
        target.source_id != packet.source_id
        or target.document_id != packet.document_id
        or target.representation_id != packet.representation_id
        or target.text_view_id != packet.text_view_id
        or target.text_view_digest != packet.text_view_digest
        or target.start_char != packet.node_start_char + packet.statement_start
        or target.end_char != packet.node_start_char + packet.statement_end
        or target.exact_text != packet.source_text[packet.statement_start : packet.statement_end]
    ):
        raise EventConstructionReviewError(
            "The reviewed statement evidence does not match the current statement."
        )


def _prior_untitled_proposal(
    context: _EventReviewContext,
    packet: EventReviewPacket,
    prior: EventConstructionReview,
    repository: SQLiteLedgerRepository,
    *,
    now: datetime,
) -> ProposedChange | None:
    _require_reviewed_statement(packet, prior, repository)
    record = _compose_review_packet(context, packet, prior, repository, now=now)
    assertion = record.assertion
    if assertion is None:
        raise EventConstructionReviewError("The earlier signing review cannot be replayed.")
    matching = _source_assertion_proposals(assertion.id, prior, repository)
    if len(matching) > 1:
        raise EventConstructionReviewError("The earlier signing review has competing proposals.")
    proposal = matching[0] if matching else None
    if proposal is not None and (
        proposal.proposed_json
        != _proposal_payload(
            assertion, prior, _statement_validation_attempt_id(prior.statement_evidence_target_id)
        )
    ):
        raise EventConstructionReviewError("The earlier signing proposal differs from its review.")
    return proposal


def _title_predecessor_proposal(
    context: _EventReviewContext,
    packet: EventReviewPacket,
    review: EventConstructionReview,
    repository: SQLiteLedgerRepository,
    *,
    now: datetime,
) -> ProposedChange | None:
    if review.reviewed_object_title_id is None:
        return None
    activity = repository.get_provenance_activity(review.provenance_activity_id)
    if activity is None or activity.activity_type not in (
        RECORD_EVENT_CONSTRUCTION_REVIEW,
        RENEW_EVENT_OBJECT_TITLE,
    ):
        raise EventConstructionReviewError("The titled review has no replayable provenance.")
    if activity.activity_type == RECORD_EVENT_CONSTRUCTION_REVIEW:
        if activity.output_ids != (
            review.id,
            review.identity_occurrence_id,
            review.evidence_target_id,
        ):
            raise EventConstructionReviewError("The titled review has invalid decision provenance.")
        return None
    if len(activity.input_ids) != 1 or activity.output_ids != (
        review.id,
        review.statement_evidence_target_id,
    ):
        raise EventConstructionReviewError("The titled review has invalid renewal provenance.")
    prior = repository.get_event_construction_review(activity.input_ids[0])
    if (
        prior is None
        or prior.reviewed_object_title_id is not None
        or (prior.event_id, prior.ingestion_run_id, prior.token_artifact_sha256)
        != (review.event_id, review.ingestion_run_id, review.token_artifact_sha256)
        or (
            prior.subjects,
            prior.predicate,
            prior.assertion_type,
            prior.source_authority,
            prior.attribution_basis,
        )
        != (
            review.subjects,
            review.predicate,
            review.assertion_type,
            review.source_authority,
            review.attribution_basis,
        )
    ):
        raise EventConstructionReviewError("The titled review has no matching earlier decision.")
    proposal = _prior_untitled_proposal(context, packet, prior, repository, now=now)
    if proposal is not None and proposal.review_status not in (
        ReviewStatus.PENDING,
        ReviewStatus.SUPERSEDED,
    ):
        raise EventConstructionReviewError("The earlier signing proposal is already closed.")
    return proposal


def _proposal_payload(
    assertion: Assertion, review: EventConstructionReview, validation_attempt_id: str
) -> dict[str, Any]:
    proposed = composition_assertion_proposal(assertion, review.predicate)
    return {
        "record_type": "Assertion",
        "stable_label": assertion.id,
        "record": proposed.model_dump(mode="json"),
        "evidence_links": [
            {
                "evidence_target_id": review.statement_evidence_target_id,
                "validation_attempt_id": validation_attempt_id,
                "role": "direct_support",
                "polarity": "supports",
                "necessity": "required",
            }
        ],
    }


class AssertionProposalLedger(EvidenceTargetLedger, Protocol):
    """Proposal persistence the recomposition step requires."""

    def get_proposed_change(self, record_id: str) -> ProposedChange | None: ...

    def list_proposed_changes_for_stable_labels(
        self, stable_labels: tuple[str, ...]
    ) -> tuple[ProposedChange, ...]: ...

    def save_proposed_change(self, record: ProposedChange) -> None: ...


def _legacy_quote_proposal(
    review: EventConstructionReview, repository: SQLiteLedgerRepository
) -> tuple[EventConstructionReview, ProposedChange] | None:
    if review.quoted_subject_value is None:
        return None
    activity = repository.get_provenance_activity(review.provenance_activity_id)
    if activity is None or activity.activity_type != RENEW_EVENT_CONSTRUCTION_REVIEW:
        return None
    if len(activity.input_ids) != 1 or activity.output_ids != (
        review.id,
        review.statement_evidence_target_id,
    ):
        raise EventConstructionReviewError("The quoted review renewal has invalid provenance.")
    predecessor = repository.get_event_construction_review(activity.input_ids[0])
    if predecessor is None or predecessor.token_artifact_sha256 is not None:
        raise EventConstructionReviewError("The quoted review renewal has no historical decision.")
    return _find_historical_quote_proposal(predecessor, review, repository)


def _find_historical_quote_proposal(
    predecessor: EventConstructionReview,
    review: EventConstructionReview,
    repository: SQLiteLedgerRepository,
) -> tuple[EventConstructionReview, ProposedChange] | None:
    proposals = repository.list_proposed_changes_for_quoted_review(predecessor.id)
    if not proposals:
        return None
    renewal_fields = {
        "id",
        "decision_sha256",
        "token_artifact_sha256",
        "provenance_activity_id",
        "reviewer",
        "created_at",
        "updated_at",
    }
    if predecessor.model_dump(exclude=renewal_fields) != review.model_dump(exclude=renewal_fields):
        raise EventConstructionReviewError(
            "The quoted review renewal changed the historical decision."
        )
    if len(proposals) != 1:
        raise EventConstructionReviewError("The historical quoted review has ambiguous proposals.")
    return predecessor, proposals[0]


def _validate_quoted_renewal(
    context: _EventReviewContext,
    packet: EventReviewPacket,
    repository: SQLiteLedgerRepository,
    *,
    now: datetime,
) -> RenewalValidator:
    def validate(predecessor: EventConstructionReview, review: EventConstructionReview) -> None:
        historical = _find_historical_quote_proposal(predecessor, review, repository)
        if historical is not None:
            record = _compose_review_packet(context, packet, review, repository, now=now)
            _check_legacy_quote_replacement(historical, record, review, repository)
            _verify_historical_quote_evidence(predecessor, repository)

    return validate


def _check_legacy_quote_replacement(
    historical: tuple[EventConstructionReview, ProposedChange],
    record: EventCompositionRecord,
    review: EventConstructionReview,
    repository: SQLiteLedgerRepository,
) -> ProposedChange | None:
    """Verify equivalence and identify a duplicate overridden by an earlier decision."""
    predecessor, prior = historical
    assertion = record.assertion
    if assertion is None:
        raise EventConstructionReviewError(
            "Current analysis cannot reproduce the historical quoted proposal."
        )
    old_assertion = assertion.model_copy(
        update={"qualifiers": {**assertion.qualifiers, "quoted_value_review_id": predecessor.id}}
    )
    attempt_id = _statement_validation_attempt_id(predecessor.statement_evidence_target_id)
    if (
        (prior.source_id, prior.document_id) != (review.source_id, review.document_id)
        or prior.id != _assertion_proposal_id(old_assertion.id, predecessor)
        or prior.proposed_json != _proposal_payload(old_assertion, predecessor, attempt_id)
    ):
        raise EventConstructionReviewError(
            "Current analysis differs from the historical quoted proposal."
        )
    replacements = repository.list_proposed_changes_for_quoted_review(review.id)
    if len(replacements) > 1 or (
        replacements and replacements[0].id != _assertion_proposal_id(assertion.id, review)
    ):
        raise EventConstructionReviewError("The renewed quoted review has ambiguous proposals.")
    if prior.review_status is ReviewStatus.PENDING:
        return None
    if not replacements:
        raise EventConstructionReviewError("The historical quoted proposal is already closed.")
    if prior.review_status is ReviewStatus.SUPERSEDED:
        return None
    duplicate = replacements[0]
    if (
        duplicate.review_status not in (ReviewStatus.PENDING, ReviewStatus.SUPERSEDED)
        or (duplicate.source_id, duplicate.document_id) != (review.source_id, review.document_id)
        or duplicate.proposed_json != _proposal_payload(assertion, review, attempt_id)
    ):
        raise EventConstructionReviewError(
            "The renewed quoted proposal conflicts with the closed historical proposal."
        )
    return duplicate


def _verify_historical_quote_evidence(
    predecessor: EventConstructionReview, repository: SQLiteLedgerRepository
) -> None:
    target_id = predecessor.statement_evidence_target_id
    target = repository.get_evidence_target(target_id)
    attempt = repository.get_evidence_validation_attempt(
        _statement_validation_attempt_id(target_id)
    )
    if (
        target is None
        or attempt is None
        or not verify_evidence_target(target, attempt, repository).valid
    ):
        raise EventConstructionReviewError(
            "The historical quoted proposal has unreplayable evidence."
        )


def _statement_validation_attempt_id(target_id: str) -> str:
    return "eva_" + hashlib.sha256(f"event_review_statement:{target_id}".encode()).hexdigest()[:24]


def _assertion_proposal_id(assertion_id: str, review: EventConstructionReview) -> str:
    key = f"assertion_proposal:{review.event_id}:{review.decision_sha256}:{assertion_id}"
    return "pcg_" + hashlib.sha256(key.encode()).hexdigest()[:24]


def validate_event_proposals_acceptance(
    ledger_path: Path, archive_path: Path, proposal_ids: Sequence[str]
) -> None:
    """Verify stored proposals together in one read-only Ledger snapshot."""
    with closing(
        sqlite3.connect(f"{ledger_path.absolute().as_uri()}?mode=ro", uri=True)
    ) as connection:
        connection.execute("BEGIN")
        repository = SQLiteLedgerRepository(connection)
        proposals: list[ProposedChange] = []
        for proposal_id in proposal_ids:
            proposal = repository.get_proposed_change(proposal_id)
            if proposal is None:
                raise ValueError("The requested proposal is absent from the Ledger.")
            proposals.append(proposal)
        validate_assertion_publications(
            tuple(proposals), repository, LocalArchiveStore(archive_path)
        )
        validate = _event_proposal_scope_validator(ledger_path, archive_path, repository)
        for proposal in proposals:
            validate(proposal)


def validate_event_proposal_acceptance(
    ledger_path: Path,
    archive_path: Path,
    repository: SQLiteLedgerRepository,
    *,
    verified_held_source: VerifiedHeldEventSource | None = None,
) -> ReviewPatchAcceptanceValidator:
    """Recheck the exact proposal, using a carried source only in its owned review command."""
    validate_scope = _event_proposal_scope_validator(
        ledger_path, archive_path, repository, verified_held_source=verified_held_source
    )

    def validate(
        proposal: ProposedChange,
        *,
        verified_publication: VerifiedAssertionPublication | None = None,
    ) -> None:
        archive = (
            verified_publication.archive
            if verified_publication is not None
            else LocalArchiveStore(archive_path)
        )
        if verified_publication is not None and (
            not isinstance(archive, LocalArchiveStore)
            or archive.archive_root.resolve() != archive_path.resolve()
        ):
            raise ValueError("Verified review publication uses a foreign local Archive.")
        validate_assertion_publications(
            (proposal,), repository, archive, verified_publication=verified_publication
        )
        validate_scope(proposal)

    return validate


def _original_review_identity_proposal(
    review: EventConstructionReview, repository: SQLiteLedgerRepository
) -> ProposedChange:
    """Follow existing title/analysis renewals back to the same accepted source occurrence."""
    origin = review
    seen: set[str] = set()
    while origin.id not in seen:
        seen.add(origin.id)
        proposal = repository.get_proposed_change("pcg_" + origin.decision_sha256[:24])
        if proposal is not None:
            return proposal
        activity = repository.get_provenance_activity(origin.provenance_activity_id)
        if (
            activity is None
            or activity.activity_type
            not in (RENEW_EVENT_CONSTRUCTION_REVIEW, RENEW_EVENT_OBJECT_TITLE)
            or len(activity.input_ids) != 1
            or origin.id not in activity.output_ids
        ):
            break
        prior = repository.get_event_construction_review(activity.input_ids[0])
        if (
            prior is None
            or prior.event_id != review.event_id
            or prior.ingestion_run_id != review.ingestion_run_id
            or prior.evidence_target_id != review.evidence_target_id
            or prior.identity_occurrence_id != review.identity_occurrence_id
            or prior.subject_identity_id != review.subject_identity_id
        ):
            break
        origin = prior
    raise EventConstructionReviewError("Direct review decision binding lost its original proposal.")


def _event_proposal_scope_validator(
    ledger_path: Path,
    archive_path: Path,
    repository: SQLiteLedgerRepository,
    *,
    verified_held_source: VerifiedHeldEventSource | None = None,
) -> ProposalAcceptanceValidator:
    """Recheck lexical Event scope and exact historical Event review bindings."""

    def validate(proposal: ProposedChange) -> None:
        if proposal.proposed_json.get("record_type") == "Event":
            _validate_lexical_event_scope(proposal, archive_path, repository)
            return
        if proposal.proposed_json.get("record_type") != "Assertion":
            return
        links = proposal.proposed_json.get("evidence_links")
        if not isinstance(links, list) or len(links) != 1 or not isinstance(links[0], dict):
            return
        target_id = links[0].get("evidence_target_id")
        if not isinstance(target_id, str) or links[0].get(
            "validation_attempt_id"
        ) != _statement_validation_attempt_id(target_id):
            return

        assertion_id = proposal.proposed_json.get("stable_label")
        reviews = [
            review
            for review in repository.list_event_construction_reviews()
            if review.statement_evidence_target_id == target_id
            and isinstance(assertion_id, str)
            and proposal.id == _assertion_proposal_id(assertion_id, review)
        ]
        if len(reviews) != 1:
            raise EventConstructionReviewError(
                "The proposal does not identify one source-bound Event review."
            )
        (review,) = reviews
        current_review = repository.get_event_construction_review_for_event(review.event_id)
        if (
            current_review is not None
            and current_review.id != review.id
            and current_review.reviewed_object_title_id is not None
        ):
            raise EventConstructionReviewError(
                "This proposal uses an older signing review. Recompose the current title review."
            )
        evidence = _load_event_review_evidence(
            ledger_path=ledger_path,
            archive_path=archive_path,
            ingestion_run_id=review.ingestion_run_id,
            event_id=review.event_id,
            ledger=repository,
            verified_source=verified_held_source,
        )
        artifact = evidence.artifact
        if evidence.event.scope_prerequisite is not None:
            raise EventConstructionReviewError(
                "The proposal requires independently resolved source scope."
            )
        if review.source_text_sha256 != artifact.source_text_sha256 or (
            review.token_artifact_sha256 is not None
            and review.token_artifact_sha256 != ingestion_token_artifact_digest(artifact)
        ):
            raise EventConstructionReviewError(
                "The proposal's reviewed token analysis has changed."
            )
        context = _build_event_review_context(evidence)
        if context.inventory.unrepresented_governed_quotation:
            raise EventConstructionReviewError(
                "The proposal omits a governed quotation outside its exact reviewed object."
            )
        bound_packet = None
        if review.direct_single_statement:
            bound_packet = _build_event_review_packet(
                ledger_path=ledger_path,
                ingestion_run_id=review.ingestion_run_id,
                context=context,
                ledger=repository,
            )
            verify_direct_statement_decision_binding(
                bound_packet, review, _original_review_identity_proposal(review, repository)
            )
        if review.reviewed_native_literal_id is not None or review.reviewed_source_statement_only:
            packet = bound_packet or _build_event_review_packet(
                ledger_path=ledger_path,
                ingestion_run_id=review.ingestion_run_id,
                context=context,
                ledger=repository,
            )
            packet, native_source, reporting_approval = _attach_reviewed_native_option(
                packet, review, repository, archive_path, context, verified_held_source
            )
            packet = apply_reviewed_object_title(packet, review.reviewed_object_title_id)
            packet = apply_reviewed_native_literal(
                packet, review.reviewed_native_literal_id, historical=True
            )
            _require_reviewed_statement(packet, review, repository)
            target = repository.get_evidence_target(review.statement_evidence_target_id)
            if target is None:
                raise EventConstructionReviewError("Reviewed statement lost its source evidence.")
            replay = _compose_review_packet(
                context, packet, review, repository, now=proposal.created_at
            )
            expected_proposal = (
                _proposal_payload(
                    replay.assertion, review, _statement_validation_attempt_id(target_id)
                )
                if replay.assertion is not None
                else None
            )
            if replay.assertion is None or proposal.proposed_json != expected_proposal:
                raise EventConstructionReviewError(
                    "Proposed source statement differs from the exact human-reviewed statement."
                )
            connection = _reviewed_source_statement_connection(packet, review, target, replay)
            if connection is None:
                raise EventConstructionReviewError("Reviewed statement lost its exact connection.")
            native_first = (
                packet.native_literal_option is not None
                and packet.native_literal_option.native_inventory_required
            )
            if proposal.accepted_json is not None:
                if (
                    review.reviewed_source_statement_only
                    or review.reviewed_native_literal_id is not None
                ):
                    source = native_source or _verified_held_source_for_review(
                        review, repository, archive_path, verified_held_source
                    )
                    root = source.member.proposal_id
                    receipt = repository.get_review_patch_decision_receipt(
                        review_patch_decision_receipt_id(review.ingestion_run_id, root, root)
                    )
                    choice = receipt.review_request.held_choice if receipt is not None else None
                    subject = (
                        native_review_subject_identity(packet, source)
                        if native_first and review.literal_subject_value is None
                        else None
                    )
                    if (
                        receipt is None
                        or receipt.commit_input.decision != "approve"
                        or receipt.results[-1].proposal_id != proposal.id
                        or receipt.results[-1].record_id != replay.assertion.id
                        or choice is None
                        or choice.decision.source_statement_only
                        != review.reviewed_source_statement_only
                        or choice.decision.native_literal_choice_id
                        != review.reviewed_native_literal_id
                        or (
                            native_first
                            and review.literal_subject_value is None
                            and (
                                subject is None
                                or subject.record_id != review.subject_identity_id
                                or choice.decision.existing_identity_id != subject.record_id
                            )
                        )
                        or (
                            review.literal_subject_value is not None
                            and (
                                choice.decision.identity_decision != "literal_source"
                                or choice.decision.exact_text != review.literal_subject_value
                                or choice.pending_subject_proposal_id is not None
                            )
                        )
                        or choice.decision.native_literal_participants
                        != review.reviewed_native_literal_participants
                        or choice.decision.reporting_origin_identity
                        != review.reviewed_reporting_origin
                        or (
                            review.reviewed_reporting_origin is not None
                            and (
                                reporting_approval is None
                                or receipt.results[0].review_provenance_id != reporting_approval.id
                            )
                        )
                        or review_decision_binding_sha256(
                            packet, decision_sha256(packet, choice.decision)
                        )
                        != review.decision_sha256
                    ):
                        raise EventConstructionReviewError(
                            "Accepted source statement lacks its exact human decision receipt."
                        )
                if connection.relation is None:
                    raise EventConstructionReviewError(
                        "Reviewed source statement lacks its exact relation."
                    )
                expected = {
                    "source_relation": connection.relation.model_dump(mode="json"),
                    "subject_source": connection.subject_source.model_dump(mode="json")
                    if connection.subject_source is not None
                    else None,
                    "literal_object_source": connection.literal_object_source.model_dump(
                        mode="json"
                    )
                    if connection.literal_object_source is not None
                    else None,
                    "object_participants": [
                        item.model_dump(mode="json") for item in connection.object_participants
                    ],
                }
                if any(
                    proposal.accepted_json.get(key, [] if key == "object_participants" else None)
                    != value
                    for key, value in expected.items()
                ):
                    raise EventConstructionReviewError(
                        "Accepted source roles differ from the exact reviewed proof."
                    )
                if (
                    native_first
                    or review.reviewed_source_statement_only
                    or connection.subject_source is not None
                ):
                    # Acceptance persists the canonical ProposedAssertion record,
                    # not the bare composition Assertion's omitted relation label.
                    replayed = replay.assertion.model_dump(mode="json")
                    core_fields = (
                        "subject_entity_id",
                        "object_entity_id",
                        "object_value",
                        "qualifiers",
                        "assertion_type",
                        "epistemic_scope",
                        "source_authority",
                        "attribution_basis",
                    )
                    if (
                        review.reviewed_source_statement_only
                        or review.literal_subject_value is not None
                    ):
                        assert expected_proposal is not None
                        replayed = expected_proposal["record"]
                        core_fields += (
                            "id",
                            "relation_label",
                            "subject_value",
                            "attributed_to_id",
                            "source_ids",
                            "evidence_target_ids",
                        )
                    if (
                        (
                            review.reviewed_source_statement_only
                            or review.literal_subject_value is not None
                        )
                        and proposal.accepted_json.get("predicate") != review.predicate
                    ) or any(
                        proposal.accepted_json.get(field) != replayed.get(field)
                        for field in core_fields
                    ):
                        raise EventConstructionReviewError(
                            "Accepted literal differs from the exact human-reviewed statement."
                        )
        if not review.reviewed_source_statement_only and (
            review.source_subject_option_id is not None
            or review.reviewed_subject_reference_id is not None
            or review.reviewed_object_title_id is not None
            or signing_title_trigger(context.argument_span, artifact.tokens) is not None
        ):
            packet = bound_packet or _build_event_review_packet(
                ledger_path=ledger_path,
                ingestion_run_id=review.ingestion_run_id,
                context=context,
                ledger=repository,
            )
            if review.source_subject_option_id is not None:
                _require_reviewed_statement(packet, review, repository)
                replay = _compose_review_packet(
                    context, packet, review, repository, now=proposal.created_at
                )
                if replay.assertion is None or proposal.proposed_json != _proposal_payload(
                    replay.assertion, review, _statement_validation_attempt_id(target_id)
                ):
                    raise EventConstructionReviewError(
                        "The proposed source-local Actor differs from its exact reviewed Event."
                    )
            else:
                _require_reviewed_subject_choice(packet, review, repository)
            if (
                review.reviewed_object_title_id is not None
                or packet.object_title_option is not None
            ):
                packet = apply_reviewed_object_title(packet, review.reviewed_object_title_id)
                _require_reviewed_statement(packet, review, repository)
                record = proposal.proposed_json.get("record")
                if (
                    not isinstance(record, dict)
                    or record.get("object_value") != packet.object_text
                    or record.get("evidence_target_ids") != [review.statement_evidence_target_id]
                ):
                    raise EventConstructionReviewError(
                        "The proposed signing object or support differs from this Event's review."
                    )

    return validate


def _validate_lexical_event_scope(
    proposal: ProposedChange, archive_path: Path, repository: SQLiteLedgerRepository
) -> None:
    lineage = proposal.proposed_json.get("hybrid_lineage")
    if not isinstance(lineage, dict) or "hp4_preview_id" not in lineage:
        return
    archive = LocalArchiveStore(archive_path)
    scope_id = lineage.get("scope_prerequisite_id")
    hp6_id = lineage.get("hp6_preview_id")
    if scope_id is not None or hp6_id is not None:
        if not isinstance(scope_id, str) or not isinstance(hp6_id, str):
            raise EventConstructionReviewError("The Event's source scope reference is incomplete.")
        preview = load_hybrid_event_semantics_preview(hp6_id, repository, archive)
        scope_matches = [
            event
            for event in preview.source_grounded_events
            if event.id == lineage.get("source_grounded_event_id")
            and event.trigger_id == lineage.get("event_trigger_id")
            and event.scope_prerequisite is not None
            and event.scope_prerequisite.id == scope_id
        ]
        if len(scope_matches) != 1 or preview.parent_preview_id != lineage["hp4_preview_id"]:
            raise EventConstructionReviewError(
                "The Event's source scope reference does not replay."
            )
        raise EventConstructionReviewError(
            "The proposed Event requires independently resolved source scope."
        )

    hp4_id = lineage["hp4_preview_id"]
    if not isinstance(hp4_id, str):
        raise EventConstructionReviewError("The Event's trigger Preview reference is invalid.")
    hp4 = load_hybrid_event_trigger_preview(hp4_id, archive)
    trigger = next(
        (item for item in hp4.triggers if item.id == lineage.get("event_trigger_id")), None
    )
    raw_evidence = proposal.proposed_json.get("evidence")
    source_text = raw_evidence.get("exact_text") if isinstance(raw_evidence, dict) else None
    if trigger is None or not isinstance(source_text, str):
        raise EventConstructionReviewError("The Event's source scope evidence cannot be replayed.")
    if derive_event_scope_prerequisite(trigger, source_text, hp4.traces) is not None:
        raise EventConstructionReviewError(
            "The proposed Event requires independently resolved source scope."
        )


def _source_assertion_proposals(
    assertion_id: str, review: EventConstructionReview, repository: AssertionProposalLedger
) -> tuple[ProposedChange, ...]:
    return tuple(
        prior
        for prior in repository.list_proposed_changes_for_stable_labels((assertion_id,))
        if (prior.source_id, prior.document_id) == (review.source_id, review.document_id)
    )


def _upsert_assertion_proposal(
    assertion: Assertion,
    review: EventConstructionReview,
    repository: AssertionProposalLedger,
    now: datetime,
) -> ProposedChange:
    if assertion.evidence_target_ids != (review.statement_evidence_target_id,):
        raise EventConstructionReviewError("Assertion evidence must match the reviewed statement.")
    attempt_id = _statement_validation_attempt_id(review.statement_evidence_target_id)
    attempt = repository.get_evidence_validation_attempt(attempt_id)
    if attempt is None:
        validation = validate_evidence_target(
            EvidenceValidationInput(
                evidence_target_id=review.statement_evidence_target_id,
                attempt_id=attempt_id,
                validator_version="event_review_statement_v1",
                validated_at=now,
            ),
            repository,
        )
    else:
        target = repository.get_evidence_target(review.statement_evidence_target_id)
        if target is None:
            raise EventConstructionReviewError("The reviewed statement evidence is missing.")
        validation = verify_evidence_target(target, attempt, repository)
    if not validation.valid:
        raise EventConstructionReviewError("The reviewed statement evidence is not replayable.")
    payload = _proposal_payload(assertion, review, attempt_id)
    proposal_id = _assertion_proposal_id(assertion.id, review)
    existing = repository.get_proposed_change(proposal_id)
    if existing is not None:
        if (existing.source_id, existing.document_id, existing.proposed_json) != (
            review.source_id,
            review.document_id,
            payload,
        ):
            raise EventConstructionReviewError(
                "A different pending proposal already exists for this Event decision."
            )
        return existing
    # Renewing a legacy review can yield exactly the same evidence-backed proposal.
    for prior in _source_assertion_proposals(assertion.id, review, repository):
        if prior.proposed_json == payload:
            return prior
    proposal = ProposedChange(
        id=proposal_id,
        proposed_json=payload,
        source_id=review.source_id,
        document_id=review.document_id,
        model_name=None,
        prompt_id=None,
        created_at=now,
        updated_at=now,
    )
    repository.save_proposed_change(proposal)
    return proposal
