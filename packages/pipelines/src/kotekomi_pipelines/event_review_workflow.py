"""Operator workflow for one ingested Event: packet, decision, recomposition.

The workflow loads stored ingestion records, builds the review packet, records
one reviewed decision, and recomposes the Event through the retained production
path. It never infers identity, predicate, or classification.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from kotekomi_adapters import sqlite_ledger_transaction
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
    SourceGroundedSelectionResult,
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
from kotekomi_application.clause_content import derive_clause_content
from kotekomi_application.coordinated_subjects import explicit_subject_group
from kotekomi_application.decontextualization_composition import (
    derive_unrepresented_governed_actions,
)
from kotekomi_application.event_participants import bind_event_participants
from kotekomi_application.evidence_targets import (
    EvidenceTargetLedger,
    EvidenceValidationInput,
    validate_evidence_target,
    verify_evidence_target,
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
from kotekomi_application.quoted_subject_review import (
    QuotedSubjectDecision,
    quoted_reporter_options,
    record_quoted_subject_decision,
    replay_quoted_subject,
)
from kotekomi_application.recipient_roles import RecipientArguments
from kotekomi_application.subject_names import name_after_honorific
from kotekomi_application.trigger_dependencies import direct_dependents, trigger_head_token
from kotekomi_application.trigger_time_qualifier import derive_trigger_arguments
from kotekomi_domain import (
    Assertion,
    EventConstructionReview,
    ProposedAssertion,
    ProposedChange,
    TextView,
)

from kotekomi_pipelines.ingestion_composition_stage import compose_ingested_event
from kotekomi_pipelines.ingestion_run_inputs import load_ingestion_run_inputs
from kotekomi_pipelines.ingestion_token_artifact import (
    IngestionTokenArtifact,
    load_ingestion_token_artifact,
)

_REQUIRED_DECISIONS = (
    "identity",
    "predicate",
    "assertion_type",
    "source_authority",
    "attribution_basis",
)


@dataclass(frozen=True)
class _EventReviewContext:
    """Validated ingestion inputs owned by one review command."""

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


def role_boundary_ranges(selection: SourceGroundedSelectionResult) -> dict[str, tuple[int, int]]:
    """Return each realized role's complete selected boundary."""
    ranges: dict[str, tuple[int, int]] = {}
    for role in selection.realized_roles:
        starts = [conjunct.canonical_boundary.start for conjunct in role.conjuncts]
        ends = [conjunct.canonical_boundary.end for conjunct in role.conjuncts]
        if starts and ends:
            ranges[role.role.value] = (min(starts), max(ends))
    return ranges


def _paragraph_event(
    paragraphs: Sequence[ParagraphInput], event_id: str
) -> tuple[ParagraphInput | None, tuple[IngestionEventInput, ...], IngestionEventInput | None]:
    for paragraph in paragraphs:
        events = ingestion_event_inputs(
            source_text=paragraph.text,
            representation_id=paragraph.representation_id,
            paragraph_node_id=paragraph.paragraph_node_id,
            node_start_char=paragraph.node_start_char,
            stage_outputs=paragraph.stage_outputs,
            bundle=paragraph.bundle,
        )
        event = next((item for item in events if item.event_id == event_id), None)
        if event is not None:
            return paragraph, events, event
    return None, (), None


def build_event_review_packet(
    *,
    ledger_path: Path,
    archive_path: Path,
    ingestion_run_id: str,
    event_id: str,
) -> EventReviewPacket:
    """Assemble one Event's review packet from stored ingestion records."""
    context = _load_event_review_context(
        ledger_path=ledger_path,
        archive_path=archive_path,
        ingestion_run_id=ingestion_run_id,
        event_id=event_id,
    )
    return _build_event_review_packet(
        ledger_path=ledger_path, ingestion_run_id=ingestion_run_id, context=context
    )


def _load_event_review_context(
    *,
    ledger_path: Path,
    archive_path: Path,
    ingestion_run_id: str,
    event_id: str,
) -> _EventReviewContext:
    """Load each ingestion input once through its existing boundary validators."""
    try:
        paragraphs = load_ingestion_run_inputs(
            ledger_path, archive_path, ingestion_run_id=ingestion_run_id
        )
    except (OSError, ValueError, sqlite3.Error) as error:
        raise EventConstructionReviewError(
            f"Ingestion run {ingestion_run_id} is not replayable: {error}"
        ) from error
    paragraph, events, event = _paragraph_event(paragraphs, event_id)
    if paragraph is None or event is None:
        raise EventConstructionReviewError(
            f"Event {event_id} does not belong to ingestion run {ingestion_run_id}."
        )
    bundle = paragraph.bundle
    if bundle is None:
        raise EventConstructionReviewError("The selected Event has no source bundle.")
    artifact = load_ingestion_token_artifact(
        ledger_path.parent / "token-artifacts" / f"{paragraph.paragraph_node_id}.json",
        paragraph_text=paragraph.text,
    )
    if event.text_view_id is None:
        raise EventConstructionReviewError("The selected Event has no bound TextView.")
    view = next(view for view in bundle.text_views if view.id == event.text_view_id)
    event_spans = frozenset((item.trigger_span.start, item.trigger_span.end) for item in events)
    trigger = (event.trigger_span.start, event.trigger_span.end)
    nominal_action = nominal_action_candidate(paragraph.text, trigger, artifact.tokens, event_spans)
    head = nominal_action.verb if nominal_action else event.trigger_span
    inventory = build_constituent_candidate_inventory(
        source_text=paragraph.text,
        event_id=event_id,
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
        view,
        trigger in covered,
        nominal_action,
    )


def _build_event_review_packet(
    *, ledger_path: Path, ingestion_run_id: str, context: _EventReviewContext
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
    role_ranges = role_boundary_ranges(selection)
    subject_range = role_ranges.get("subject")
    object_range = role_ranges.get("object")
    subject_text = None if subject_range is None else paragraph.text[slice(*subject_range)]
    recipient: RecipientArguments | None = None
    time_hold: str | None = None
    try:
        arguments = derive_trigger_arguments(
            review_recipient=not context.covered_by_nominal,
            exact_arguments=inventory.exact_arguments,
            event_id=event_id,
            source_text=paragraph.text,
            tokens=artifact.tokens,
            trigger_head_start=start_head,
            trigger_head_end=end_head,
        )
        if isinstance(arguments.bound, RecipientArguments):
            recipient = arguments.bound
        time_qualifier = arguments.time
        partners = arguments.partners
    except TriggerTimeUnsupported:
        partners = None
        time_qualifier = None
        time_hold = "unsupported_time_place"
    time_range = (
        None
        if time_qualifier is None
        else (time_qualifier.exact_range.start, time_qualifier.exact_range.end)
    )
    object_completion = None
    complement_hold: str | None = None
    try:
        clause = derive_clause_content(
            source_text=paragraph.text,
            tokens=artifact.tokens,
            trigger_span=(start_head, end_head),
        )
        phrase = partners.phrase if partners is not None else clause.phrase if clause else None
        if phrase is not None:
            object_range = (phrase.start, phrase.end)
        elif object_range is not None and recipient is None and inventory.exact_arguments is None:
            # Recognized prepositional content already includes its complete subtree.
            object_completion = derive_object_content_completion(
                event_id=event_id,
                source_text=paragraph.text,
                tokens=artifact.tokens,
                trigger_span=(start_head, end_head),
                selected_object_range=SourceRange(
                    start=object_range[0],
                    end=object_range[1],
                    text=paragraph.text[slice(*object_range)],
                ),
            )
    except ObjectComplementUnsupported:
        complement_hold = "unsupported_object_complement"
    if object_range is None:
        completed_object_range: tuple[int, int] | None = None
    elif object_completion is None:
        completed_object_range = object_range
    else:
        completed_object_range = (
            object_completion.completed_range.start,
            object_completion.completed_range.end,
        )
    object_text = (
        None if completed_object_range is None else paragraph.text[slice(*completed_object_range)]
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
        represented_role_ranges: list[SourceRange] = []
        for fragment in (subject_range, completed_object_range):
            if fragment is None:
                continue
            start, end = fragment
            represented_role_ranges.append(
                SourceRange(start=start, end=end, text=paragraph.text[start:end])
            )
        governed_actions = derive_unrepresented_governed_actions(
            source_text=paragraph.text,
            tokens=artifact.tokens,
            trigger_head_start=start_head,
            trigger_head_end=end_head,
            represented_ranges=tuple(represented_role_ranges),
        )
    preview_hold = (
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
    members = (
        group.members if group and subject_range == (group.phrase.start, group.phrase.end) else ()
    )
    if coordinated and not members:
        preview_hold = "unsupported_coordination"
    subject_spans: set[tuple[int, int]] = set()
    name = None
    if members:
        for member in members:
            subject_spans.add((member.phrase.start, member.phrase.end))
            subject_spans.add((member.name_start, member.phrase.end))
    elif subject_range is not None and subject_text is not None:
        subject_spans.add(subject_range)
        name = name_after_honorific(
            SourceRange(start=subject_range[0], end=subject_range[1], text=subject_text),
            artifact.tokens,
        )
        if name is not None:
            subject_spans.add((name.start, name.end))
    candidates = tuple(
        sorted(
            (
                ReviewCandidateIdentity(
                    **candidate.model_dump(),
                    subject_role=(candidate.start, candidate.end) in subject_spans,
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
    outcome = _outcome_for(ledger_path, event_id)
    with sqlite_ledger_transaction(ledger_path) as repository:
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
    persisted_hold = None if outcome is None else outcome.hold_reason
    # Before review, the packet shows its actionable structural preview. After
    # review, the persisted recomposition result is the authoritative readback.
    hold_reason = (
        preview_hold
        if review is None and preview_hold is not None
        else (persisted_hold if persisted_hold is not None else preview_hold)
    )
    candidate_phrase = None
    if head and completed_object_range and subject_range and preview_hold is None:
        action = context.nominal_action
        if action is None:
            candidate_phrase = complete_action_candidate(
                paragraph.text, head, artifact.tokens, completed_object_range
            )
        elif completed_object_range == action.object_range:
            candidate_phrase = action.phrase
    required = _REQUIRED_DECISIONS
    if recipient:
        required = (*required, "recipient")
        if not any(
            (c.start, c.end) == (recipient.name.start, recipient.name.end) for c in candidates
        ):
            hold_reason = "recipient_identity_unavailable"
    packet = EventReviewPacket(
        continued_quote=continued_quote,
        recipient_candidate=recipient,
        predicate_candidate=candidate_phrase,
        reviewed_predicate_phrase=review.predicate_phrase if review else None,
        ingestion_run_id=ingestion_run_id,
        event_id=event_id,
        paragraph_node_id=paragraph.paragraph_node_id,
        representation_id=paragraph.representation_id,
        text_view_id=view.id,
        text_view_digest=view.content_digest,
        source_text_sha256=artifact.source_text_sha256,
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
        subject_start=None if subject_range is None else subject_range[0],
        subject_end=None if subject_range is None else subject_range[1],
        subject_text=subject_text,
        subject_name_start=None if name is None else name.start,
        subject_members=members,
        unsupported_coordination=coordinated and not members,
        object_start=(None if completed_object_range is None else completed_object_range[0]),
        object_end=(None if completed_object_range is None else completed_object_range[1]),
        object_text=object_text,
        statement_start=_statement_start(event, subject_range, completed_object_range, time_range),
        statement_end=max(
            [
                _statement_end(event, subject_range, completed_object_range, time_range),
                recipient.name.end if recipient else 0,
                *(action.end for action in governed_actions),
            ]
        ),
        object_completion=object_completion,
        time_qualifier_start=None if time_range is None else time_range[0],
        time_qualifier_end=None if time_range is None else time_range[1],
        time_qualifier_text=None if time_range is None else paragraph.text[slice(*time_range)],
        candidates=candidates,
        accepted_identity_ids=accepted,
        required_decisions=() if review is not None else required,
        hold_reason=hold_reason,
        existing_review_id=None if review is None else review.id,
        evidence_target_id=None if review is None else review.evidence_target_id,
    )
    validate_packet_bindings(packet)
    if packet.continued_quote is not None:
        return replace(
            packet,
            quoted_reporter_occurrence_ids=quoted_reporter_options(packet, reporter_evidence),
        )
    return packet


def _statement_start(
    event: IngestionEventInput,
    subject_range: tuple[int, int] | None,
    object_range: tuple[int, int] | None,
    time_range: tuple[int, int] | None = None,
) -> int:
    starts = [event.trigger_span.start]
    if subject_range is not None:
        starts.append(subject_range[0])
    if object_range is not None:
        starts.append(object_range[0])
    if time_range is not None:
        starts.append(time_range[0])
    return min(starts)


def _statement_end(
    event: IngestionEventInput,
    subject_range: tuple[int, int] | None,
    object_range: tuple[int, int] | None,
    time_range: tuple[int, int] | None = None,
) -> int:
    ends = [event.trigger_span.end]
    if subject_range is not None:
        ends.append(subject_range[1])
    if object_range is not None:
        ends.append(object_range[1])
    if time_range is not None:
        ends.append(time_range[1])
    return max(ends)


def _outcome_for(ledger_path: Path, event_id: str) -> EventCompositionRecord | None:
    store = CompositionOutcomeStore(ledger_path.parent / "composition-outcomes")
    try:
        return store.load(event_id)
    except FileNotFoundError:
        return None


def record_review_decision(
    *,
    ledger_path: Path,
    archive_path: Path,
    ingestion_run_id: str,
    event_id: str,
    decision: EventConstructionDecisionInput | QuotedSubjectDecision,
    now: datetime,
) -> EventConstructionReview:
    """Record one reviewed decision and commit its accepted prerequisites."""
    packet = build_event_review_packet(
        ledger_path=ledger_path,
        archive_path=archive_path,
        ingestion_run_id=ingestion_run_id,
        event_id=event_id,
    )
    with sqlite_ledger_transaction(ledger_path) as repository:
        if isinstance(decision, QuotedSubjectDecision):
            return record_quoted_subject_decision(packet, decision, repository, now=now)
        return record_event_construction_decision(packet, decision, repository, now=now)


def recompose_reviewed_event(
    *,
    ledger_path: Path,
    archive_path: Path,
    ingestion_run_id: str,
    event_id: str,
    now: datetime,
) -> EventCompositionRecord:
    """Recompose one reviewed Event and expose its pending Assertion proposal."""
    context = _load_event_review_context(
        ledger_path=ledger_path,
        archive_path=archive_path,
        ingestion_run_id=ingestion_run_id,
        event_id=event_id,
    )
    packet = _build_event_review_packet(
        ledger_path=ledger_path, ingestion_run_id=ingestion_run_id, context=context
    )
    paragraph = context.paragraph
    artifact = context.artifact
    with sqlite_ledger_transaction(ledger_path) as repository:
        review = repository.get_event_construction_review_for_event(event_id)
        if review is None:
            raise EventConstructionReviewError(
                "The Event has no approved construction review; record the decisions first."
            )
        if review.source_text_sha256 != artifact.source_text_sha256:
            raise EventConstructionReviewError(
                "The approved review belongs to a different source revision."
            )
        if review.predicate_phrase is not None and review.predicate_phrase != packet.chosen_phrase(
            review.predicate
        ):
            raise EventConstructionReviewError(
                "The reviewed predicate no longer matches this Event."
            )
        if (review.recipient is None) != (packet.recipient_candidate is None):
            raise EventConstructionReviewError(
                "The reviewed recipient no longer matches this Event."
            )
        if packet.unsupported_coordination or len(packet.subject_members) != (
            len(review.subjects) if review.additional_subjects else 0
        ):
            raise EventConstructionReviewError("Review every current subject before recomposition.")
        start_head, end_head = context.argument_span
        record = compose_ingested_event(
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
            text_view_id=artifact.text_view_id,
            node_start_char=paragraph.node_start_char,
            object_completion=packet.object_completion,
            covered_by_nominal=context.covered_by_nominal,
            subject_value_authorization=replay_quoted_subject(packet, review, repository),
        )
        if record.assertion is not None:
            target = repository.get_evidence_target(review.statement_evidence_target_id)
            if target is None or (
                target.text_view_id != packet.text_view_id
                or target.start_char != packet.node_start_char + packet.statement_start
                or target.end_char != packet.node_start_char + packet.statement_end
                or target.exact_text
                != packet.source_text[packet.statement_start : packet.statement_end]
            ):
                raise EventConstructionReviewError(
                    "The reviewed statement evidence does not match the current statement."
                )
            if review.additional_subjects or review.recipient:
                bind_event_participants(packet, review, record.assertion, repository, now)
            _upsert_assertion_proposal(record.assertion, review, repository, now)
    # The transaction commits the canonical proposal before the derived outcome.
    CompositionOutcomeStore(ledger_path.parent / "composition-outcomes").save(record)
    return record


def _proposal_payload(
    assertion: Assertion, review: EventConstructionReview, validation_attempt_id: str
) -> dict[str, Any]:
    proposed = ProposedAssertion(
        id=assertion.id,
        assertion_type=assertion.assertion_type,
        epistemic_scope=assertion.epistemic_scope,
        subject_entity_id=assertion.subject_entity_id,
        subject_value=assertion.subject_value,
        relation_label=review.predicate,
        object_entity_id=assertion.object_entity_id,
        object_value=assertion.object_value,
        source_authority=assertion.source_authority,
        attribution_basis=assertion.attribution_basis,
        attributed_to_id=assertion.attributed_to_id,
        qualifiers=assertion.qualifiers,
        source_ids=assertion.source_ids,
        evidence_target_ids=assertion.evidence_target_ids,
    )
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

    def save_proposed_change(self, record: ProposedChange) -> None: ...


def _upsert_assertion_proposal(
    assertion: Assertion,
    review: EventConstructionReview,
    repository: AssertionProposalLedger,
    now: datetime,
) -> ProposedChange:
    if assertion.evidence_target_ids != (review.statement_evidence_target_id,):
        raise EventConstructionReviewError("Assertion evidence must match the reviewed statement.")
    attempt_id = (
        "eva_"
        + hashlib.sha256(
            f"event_review_statement:{review.statement_evidence_target_id}".encode()
        ).hexdigest()[:24]
    )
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
    proposal_id = (
        "pcg_"
        + hashlib.sha256(
            f"assertion_proposal:{review.event_id}:{review.decision_sha256}:{assertion.id}".encode()
        ).hexdigest()[:24]
    )
    existing = repository.get_proposed_change(proposal_id)
    if existing is not None:
        if existing.proposed_json != payload:
            raise EventConstructionReviewError(
                "A different pending proposal already exists for this Event decision."
            )
        return existing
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
