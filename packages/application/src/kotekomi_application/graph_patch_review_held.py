"""An explicit human construction over one exact held final HP9 Event."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import groupby
from typing import Literal, Self

from kotekomi_domain import (
    Actor,
    Assertion,
    Event,
    IdentityOccurrenceKind,
    Organization,
    ProposedChange,
    ProvenanceActivity,
    ReviewStatus,
)
from kotekomi_domain.models import ReviewedSourceIdentity
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.committed_graph_delta import CommittedGraphArchive
from kotekomi_application.coordinated_subjects import SubjectMember
from kotekomi_application.direct_source_event import (
    bind_complete_predicate_arguments,
    native_literal_object_participants,
)
from kotekomi_application.event_construction_review import (
    EventConstructionDecisionInput,
    EventReviewPacket,
    NativeLiteralReviewOption,
    ReviewCandidateIdentity,
    exact_native_literal_participants,
    reviewed_reporting_origin_choice,
    subject_reference_choice_id,
)
from kotekomi_application.event_entity_connections import (
    EventEntityLinguisticToken,
    event_entity_linguistic_evidence_from_trace,
)
from kotekomi_application.graph_patch_review import (
    ReviewPatchAcceptanceValidator,
    ReviewPatchBoard,
    ReviewPatchLedger,
    ReviewPatchMember,
    VerifiedReviewSource,
    _sha,  # pyright: ignore[reportPrivateUsage]
    read_verified_review_source,
    reuse_approved_dependency,
)
from kotekomi_application.graph_patch_review_plan import (
    ReviewPatchPlanInput,
    ReviewPatchPlanLedger,
    require_review_plan_timestamp,
)
from kotekomi_application.held_event_construction import (
    HeldEventConstruction,
    HeldNativeLiteralParticipantChoice,
    HeldPendingSubjectIdentity,
    HeldSourceIdentityOperation,
)
from kotekomi_application.hybrid_document_orchestration import (
    HybridStageId,
    IngestionParagraphCheckpoint,
    ValidatedHybridParagraphReceipt,
    read_hybrid_paragraph_stage_outputs,
)
from kotekomi_application.hybrid_event_semantics import (
    HybridEventSemanticsPreview,
    source_grounded_event_record_id,
)
from kotekomi_application.hybrid_event_triggers import HybridEventTriggerPreview
from kotekomi_application.ingestion_inspection import InspectionContext, ParagraphInput
from kotekomi_application.ingestion_inspection_reader import (
    InspectParagraphInput,
    load_inspection_paragraph,
    paragraph_input_from_validated_receipt,
)
from kotekomi_application.local_identity_projection import (
    LocalIdentityAuthority,
    exact_source_local_mention,
    source_local_named_ranges,
)
from kotekomi_application.parser_constituent_candidate_generation import (
    ConstituentCandidateInventory,
    with_verified_native_literal_roles,
)
from kotekomi_application.proposed_change_review import (
    PreparedProposedChangeAcceptance,
    ReviewProposedChangeInput,
    apply_prepared_proposed_change_acceptance,
    prepare_proposed_change_approval,
    prepare_proposed_change_edit,
    require_pending_record_absence,
    require_prepared_effect_absence,
)
from kotekomi_application.quoted_reporting import source_range_outside_quotation_scope
from kotekomi_application.review_queue_packet import proposed_record_from_json
from kotekomi_application.source_grounded_events import reviewed_event_subject_body
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import (
    exact_outer_adjunct_attachment,
    native_literal_extent_owned,
    trigger_head_token,
)


def held_event_id(member: ReviewPatchMember) -> str:
    lineage = member.proposed_body.get("hybrid_lineage")
    event_id = lineage.get("source_grounded_event_id") if isinstance(lineage, dict) else None
    if (
        not isinstance(event_id, str)
        or source_grounded_event_record_id(event_id) != member.record_id
    ):
        raise ValueError("Held Event lacks an exact retained source Event identity.")
    return event_id


def has_exact_held_event_source(member: ReviewPatchMember) -> bool:
    """The ordinary held route is one unchanged Event and one exact receipt."""
    return (
        member.record_type == "Event"
        and member.disposition == "held"
        and member.held_reason != "source_statement_already_qualified"
        and member.review_status is ReviewStatus.PENDING
        and member.current_body_sha256 == member.proposed_body_sha256
        and len(member.parent_proposal_ids) == 1
        and len(member.source_receipt_ids) == 1
    )


@dataclass(frozen=True)
class VerifiedHeldEventSource:
    """One exact held source in the board's already verified, owned command."""

    source: VerifiedReviewSource
    member: ReviewPatchMember

    @property
    def event_id(self) -> str:
        return held_event_id(self.member)

    def _selected_binding(
        self, ledger: ReviewPatchLedger
    ) -> tuple[IngestionParagraphCheckpoint, ValidatedHybridParagraphReceipt]:
        error = "Verified held Event source differs from its exact selected receipt."
        if (
            ledger is not self.source.ledger
            or self.member not in self.source.board.members
            or not has_exact_held_event_source(self.member)
        ):
            raise ValueError(error)
        bindings = tuple(
            (checkpoint, validated)
            for checkpoint, validated in self.source.bindings
            if checkpoint.receipt_id == self.member.source_receipt_ids[0]
        )
        if len(bindings) != 1:
            raise ValueError(error)
        return bindings[0]

    def _require_paragraph_binding(
        self,
        paragraph: ParagraphInput,
        checkpoint: IngestionParagraphCheckpoint,
        validated: ValidatedHybridParagraphReceipt,
    ) -> ParagraphInput:
        if (
            paragraph.context is None
            or paragraph.context.ingestion_run_id != self.source.run.id
            or paragraph.context.receipt_id != checkpoint.receipt_id
            or paragraph.context.policy_manifest_id != self.source.manifest_id
            or paragraph.context.coverage_report_id != self.source.coverage_id
            or paragraph.ordinal != checkpoint.ordinal
            or paragraph.paragraph_node_id != checkpoint.paragraph_node_id
            or paragraph.node_start_char != validated.node.start_char
            or paragraph.representation_id != validated.receipt.representation_id
            or paragraph.text != validated.source_text
        ):
            raise ValueError("Verified held Event source differs from its exact selected receipt.")
        return paragraph

    def project_verified_paragraph(
        self, ledger: ReviewPatchLedger, *, state_root: str, archive_root: str | None
    ) -> ParagraphInput:
        """Initial staged preparation uses this command's fully verified board binding.

        Fresh top-level stage bytes and the owned Ledger source snapshot isolate
        the projection from mutable carried values. The acceptance owner will
        independently replay selected lower source/model evidence after effects.
        """
        self.source.verify_retained_pins()
        checkpoint, validated = self._selected_binding(ledger)
        outputs = read_hybrid_paragraph_stage_outputs(validated.receipt, self.source.archive)
        bundle = ledger.get_document_representation_bundle(validated.receipt.representation_id)
        if outputs != validated.stage_outputs or bundle is None or bundle != validated.bundle:
            raise ValueError("Verified held Event source differs from its exact selected receipt.")
        node = next((n for n in bundle.nodes if n.id == checkpoint.paragraph_node_id), None)
        view = (
            next((v for v in bundle.text_views if v.id == node.text_view_id), None)
            if node is not None
            else None
        )
        if (
            node is None
            or node != validated.node
            or view is None
            or view.text[node.start_char : node.end_char] != validated.source_text
        ):
            raise ValueError("Verified held Event source differs from its exact selected receipt.")
        context = InspectionContext(
            self.source.run.id,
            state_root,
            checkpoint.receipt_id,
            self.source.manifest_id,
            self.source.coverage_id,
            archive_root,
        )
        paragraph = paragraph_input_from_validated_receipt(
            replace(validated, bundle=bundle, stage_outputs=outputs),
            context,
            checkpoint.ordinal,
            self.source.archive,
        )
        return self._require_paragraph_binding(paragraph, checkpoint, validated)

    def load_paragraph(
        self, ledger: ReviewPatchLedger, *, state_root: str, archive_root: str | None
    ) -> ParagraphInput:
        self.source.verify_retained_pins()
        return self._load_bound_paragraph(ledger, state_root=state_root, archive_root=archive_root)

    def _load_bound_paragraph(
        self, ledger: ReviewPatchLedger, *, state_root: str, archive_root: str | None
    ) -> ParagraphInput:
        checkpoint, validated = self._selected_binding(ledger)
        # A new read, and acceptance after staged effects, independently
        # recheck the selected lower source/model evidence.
        paragraph = load_inspection_paragraph(
            InspectParagraphInput(
                ingestion_run_id=self.source.run.id,
                paragraph_node_id=checkpoint.paragraph_node_id,
                state_root=state_root,
                archive_root=archive_root,
            ),
            ledger,
            self.source.archive,
        )
        return self._require_paragraph_binding(paragraph, checkpoint, validated)

    @staticmethod
    def load_grouped_paragraphs(
        sources: tuple[VerifiedHeldEventSource, ...],
        ledger: ReviewPatchLedger,
        *,
        state_root: str,
        archive_root: str | None,
    ) -> Iterator[tuple[tuple[VerifiedHeldEventSource, ...], ParagraphInput]]:
        """Bound one complete read-only scan by the same full retained source pins.

        Each selected paragraph still independently replays its lower receipt,
        including raw execution custody. Individual reads and acceptance retain
        their own full pin checks; only this complete batch shares the outer pins.
        """
        if not sources:
            return
        source = sources[0].source
        if any(
            item.source is not source
            or source.ledger is not ledger
            or item.member not in source.board.members
            or not has_exact_held_event_source(item.member)
            for item in sources
        ):
            raise ValueError("Held choice scan differs from its exact verified board.")
        source.verify_retained_pins()
        ordered = sorted(sources, key=lambda item: item.member.source_receipt_ids[0])
        for _, group in groupby(ordered, key=lambda item: item.member.source_receipt_ids[0]):
            members = tuple(group)
            yield (
                members,
                members[0]._load_bound_paragraph(
                    ledger, state_root=state_root, archive_root=archive_root
                ),
            )
        source.verify_retained_pins()


@dataclass(frozen=True)
class NativeHeldLiteralOffer:
    option: NativeLiteralReviewOption
    participants: tuple[ReviewedSourceIdentity, ...]


def native_held_literal_option(
    packet: EventReviewPacket, source: VerifiedHeldEventSource
) -> NativeHeldLiteralOffer | None:
    """Offer one exact retained native statement, independent of absent legacy roles."""
    if (
        packet.event_id != source.event_id
        or packet.ingestion_run_id != source.source.run.id
        or packet.scope_prerequisite is not None
        or (packet.reporting_carrier is not None and packet.reporting_origin_evidence is None)
        or packet.continued_quote is not None
        or packet.subject_members
        or packet.unsupported_coordination
        or packet.recipient_candidate is not None
        or packet.source_subject_option is not None
        or packet.subject_reference is not None
        or packet.object_title_option is not None
        or packet.governed_action_evidence
    ):
        return None
    selected_names = tuple(c for c in packet.candidates if c.subject_role)
    legacy_roles = (
        len(selected_names) == 1
        and packet.subject_start is not None
        and packet.subject_end is not None
        and packet.subject_text is not None
        and packet.object_start is not None
        and packet.object_end is not None
        and packet.object_text is not None
    )
    bindings = tuple(
        v
        for checkpoint, v in source.source.bindings
        if checkpoint.receipt_id in source.member.source_receipt_ids
    )
    if len(bindings) != 1:
        return None
    (validated,) = bindings
    if (
        validated.source_text != packet.source_text
        or validated.node.start_char != packet.node_start_char
        or validated.receipt.representation_id != packet.representation_id
        or validated.receipt.paragraph_node_id != packet.paragraph_node_id
    ):
        raise ValueError("Native held choice differs from the exact selected paragraph.")
    semantics = validated.stage_outputs.get(HybridStageId.HP6_EVENT_SEMANTICS)
    triggers = validated.stage_outputs.get(HybridStageId.HP4_EVENT_TRIGGERS)
    if not isinstance(semantics, HybridEventSemanticsPreview) or not isinstance(
        triggers, HybridEventTriggerPreview
    ):
        return None
    events = tuple(e for e in semantics.source_grounded_events if e.id == source.event_id)
    if len(events) != 1 or events[0].scope_prerequisite is not None:
        return None
    (event,) = events
    matched = tuple(t for t in triggers.triggers if t.id == event.trigger_id)
    if len(matched) != 1:
        return None
    (trigger,) = matched
    options: list[NativeHeldLiteralOffer] = []
    for evidence in validated.native_role_sources:
        trace, receipt = evidence.candidate
        if receipt.source_segment_id != trigger.source_segment_id:
            continue
        support = evidence.support_target
        offset = support.start_char - packet.node_start_char
        if (
            support.source_id != packet.source_id
            or support.document_id != packet.document_id
            or support.representation_id != packet.representation_id
            or support.text_view_id != packet.text_view_id
            or offset < 0
            or packet.source_text[offset : offset + len(support.exact_text)] != support.exact_text
        ):
            raise ValueError("Native held role support differs from the exact review source.")
        reporting = packet.reporting_origin_evidence
        reporting_identity = None
        review_reporting_carrier = None
        if reporting is not None:
            if (
                reporting.support_evidence_target_id != support.id
                or reporting.linguistic_trace_id != receipt.linguistic_trace_id
                or reporting.source_segment_id != receipt.source_segment_id
                or reporting.support.start != offset
                or reporting.support.text != support.exact_text
            ):
                continue
            reporting_identity = _held_source_identity(
                packet,
                source,
                reporting.origin,
                candidate_id=reporting.mention_candidate_id,
                interpretation_id=reporting.mention_interpretation_id,
            )
            if (
                reporting_identity is None
                or reporting_identity.identity_kind is not IdentityOccurrenceKind.ORGANIZATION
            ):
                continue
            review_reporting_carrier = SourceRange(
                start=reporting.carrier.start - offset,
                end=reporting.carrier.end - offset,
                text=reporting.carrier.text,
            )
        names = selected_names if legacy_roles else packet.candidates
        exact_names: list[SourceRange] = []
        compatible: dict[str, list[SourceRange]] = {}
        for candidate in names:
            if not offset <= candidate.start < candidate.end <= offset + len(support.exact_text):
                continue
            span = SourceRange(start=candidate.start, end=candidate.end, text=candidate.exact_text)
            relative = SourceRange(start=span.start - offset, end=span.end - offset, text=span.text)
            if not legacy_roles:
                identity = _held_source_identity(packet, source, span)
                if identity is None:
                    continue
                compatible.setdefault(identity.record_id, []).append(relative)
            exact_names.append(relative)
        linguistic = tuple(t for t in triggers.traces if t.id == receipt.linguistic_trace_id)
        if len(linguistic) != 1:
            raise ValueError("Native held role lacks its exact linguistic trace.")
        tokens = event_entity_linguistic_evidence_from_trace(
            linguistic[0], source_text=support.exact_text
        ).tokens
        bound = bind_complete_predicate_arguments(
            receipt=receipt,
            source_text=support.exact_text,
            tokens=tokens,
            trigger_span=(trigger.head_start, trigger.head_end),
            named_subjects=tuple(exact_names),
            compatible_nested_names=tuple(
                tuple(values) for values in compatible.values() if len(values) > 1
            ),
            carry_source_context=True,
            carry_source_bound_time=True,
            carry_predicate_context=True,
            complete_owned_object_extent=True,
            citation_markers=evidence.citation_markers,
            review_literal_subject=True,
            review_reporting_carrier=review_reporting_carrier,
        )
        if bound is None:
            continue
        if bound.manner is not None:
            head = trigger_head_token(bound.predicate.start, bound.predicate.end, tokens)
            if (
                head is None
                or exact_outer_adjunct_attachment(support.exact_text, tokens, head, bound.manner)
                is None
            ):
                # The native frame's manner label alone is not an independently
                # scoped direct adjunct; disagreeing subject/inner attachment stays held.
                continue
        literal_subject = bound.subject_name is None
        if literal_subject and (
            bound.predicate_auxiliaries or bound.time is not None or bound.manner is not None
        ):
            continue

        def paragraph_span(span: SourceRange, offset: int = offset) -> SourceRange:
            return SourceRange(start=span.start + offset, end=span.end + offset, text=span.text)

        subject = paragraph_span(bound.subject)
        subject_name = (
            paragraph_span(bound.subject_name) if bound.subject_name is not None else None
        )
        predicate = paragraph_span(bound.predicate)
        expression = paragraph_span(bound.predicate_expression)
        literal = paragraph_span(bound.object)
        time = paragraph_span(bound.time) if bound.time is not None else None
        manner = paragraph_span(bound.manner) if bound.manner is not None else None
        statement = paragraph_span(bound.statement)
        if reporting is not None and (
            bound.reporting_carrier != review_reporting_carrier
            or not literal_subject
            or subject.start != reporting.governed_clause.start
            or statement.start != reporting.carrier.start
            or statement.end > reporting.governed_clause.end
        ):
            continue
        native_inventory_required = (
            literal_subject
            or not legacy_roles
            or bound.native_object_prefix is not None
            or manner is not None
        )
        if native_inventory_required:
            if (
                subject_name is not None
                and _held_source_identity(packet, source, subject_name) is None
            ):
                continue
            selected = (
                paragraph_span(bound.native_object_prefix)
                if bound.native_object_prefix
                else literal
            )
        else:
            assert subject_name is not None
            assert (
                packet.object_start is not None
                and packet.object_end is not None
                and packet.object_text is not None
            )
            (named,) = selected_names
            selected = SourceRange(
                start=packet.object_start, end=packet.object_end, text=packet.object_text
            )
            if (subject.start, subject.end, subject.text) != (
                packet.subject_start,
                packet.subject_end,
                packet.subject_text,
            ) or (subject_name.start, subject_name.end, subject_name.text) != (
                named.start,
                named.end,
                named.exact_text,
            ):
                continue
        if not packet.trigger_start <= predicate.start < predicate.end <= packet.trigger_end:
            continue
        expected_time = (
            (packet.time_qualifier_start, packet.time_qualifier_end, packet.time_qualifier_text)
            if packet.time_qualifier_text is not None
            else None
        )
        if ((time.start, time.end, time.text) if time else None) != expected_time and (
            not native_inventory_required
            or expected_time is not None
            or bound.time_attachment_token_id is None
        ):
            continue
        if (
            statement.start > packet.statement_start
            or (not native_inventory_required and statement.start != packet.statement_start)
            or statement.end < packet.statement_end
            or selected.start != literal.start
            or selected.end > literal.end
            or not literal.text.startswith(selected.text)
            or not native_literal_extent_owned(
                SourceRange(
                    start=selected.start - offset, end=selected.end - offset, text=selected.text
                ),
                bound.object,
                bound.predicate,
                tokens,
            )
            or (not native_inventory_required and literal == selected and expression == predicate)
        ):
            continue
        option = NativeLiteralReviewOption(
            predicate_argument_trace_id=trace.id,
            linguistic_trace_id=linguistic[0].id,
            support_target_id=support.id,
            subject=subject,
            subject_name=subject_name,
            predicate=predicate,
            predicate_expression=expression,
            selected_object=selected,
            object=literal,
            time=time,
            manner=manner,
            statement=statement,
            native_inventory_required=native_inventory_required,
            unasserted_prefix=paragraph_span(bound.unasserted_prefix)
            if bound.unasserted_prefix is not None
            else None,
            reporting_origin_identity=reporting_identity,
        )
        if literal_subject:
            options.append(NativeHeldLiteralOffer(option, ()))
            continue
        names = source_local_named_ranges(source.source.prefix.identities.mentions, support)
        spans = native_literal_object_participants(
            bound=bound,
            receipt=receipt,
            source_text=support.exact_text,
            tokens=tokens,
            named_occurrences=names,
        )
        participants = tuple(
            choice
            for role in spans
            if (choice := _held_source_identity(packet, source, paragraph_span(role))) is not None
        )
        options.append(NativeHeldLiteralOffer(option, participants))
    return options[0] if len(options) == 1 else None


def native_held_literal_packet(
    packet: EventReviewPacket,
    source: VerifiedHeldEventSource,
    inventory: ConstituentCandidateInventory,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> EventReviewPacket:
    offer = native_held_literal_option(packet, source)
    if offer is None:
        return packet
    option = offer.option
    if option.subject_name is None and not source_range_outside_quotation_scope(
        option.statement, tokens
    ):
        return packet
    if (
        with_verified_native_literal_roles(
            inventory,
            packet.source_text,
            tokens,
            option.predicate,
            option.subject,
            option.object,
            time=option.time,
        )
        is None
    ):
        return packet
    if option.native_inventory_required:
        subject = (
            SubjectMember(option.subject, option.subject_name.start)
            if option.subject_name is not None
            else None
        )
        candidates = tuple(
            sorted(
                (
                    candidate.model_copy(
                        update={
                            "subject_role": subject is not None
                            and subject.matches(candidate.start, candidate.end)
                        }
                    )
                    for candidate in packet.candidates
                ),
                key=lambda item: (not item.subject_role, item.start),
            )
        )
        packet = replace(
            packet,
            subject_start=option.subject.start,
            subject_end=option.subject.end,
            subject_text=option.subject.text,
            subject_name_start=(
                option.subject_name.start
                if option.subject_name is not None
                and option.subject_name.start > option.subject.start
                else None
            ),
            object_start=option.object.start,
            object_end=option.object.end,
            object_text=option.object.text,
            statement_start=option.statement.start,
            statement_end=option.statement.end,
            time_qualifier_start=option.time.start if option.time else None,
            time_qualifier_end=option.time.end if option.time else None,
            time_qualifier_text=option.time.text if option.time else None,
            candidates=candidates,
        )
    return replace(
        packet, native_literal_option=option, native_literal_participants=offer.participants
    )


def _held_source_identity(
    packet: EventReviewPacket,
    source: VerifiedHeldEventSource,
    span: SourceRange,
    *,
    candidate_id: str | None = None,
    interpretation_id: str | None = None,
) -> ReviewedSourceIdentity | None:
    """Map an exact role occurrence to its verified current HP9 identity proposal."""
    if (
        packet.event_id != source.event_id
        or packet.ingestion_run_id != source.source.run.id
        or packet.representation_id != source.source.run.representation_id
    ):
        raise ValueError("Held source identity belongs to another held source.")
    absolute = SourceRange(
        start=packet.node_start_char + span.start,
        end=packet.node_start_char + span.end,
        text=span.text,
    )
    mention = exact_source_local_mention(
        source.source.prefix.identities.mentions,
        source_id=packet.source_id,
        document_id=packet.document_id,
        representation_id=packet.representation_id,
        text_view_id=packet.text_view_id,
        span=absolute,
    )
    if (
        mention is None
        or mention.authority is LocalIdentityAuthority.HELD
        or mention.receipt_id not in source.member.source_receipt_ids
        or packet.paragraph_node_id not in mention.occurrence.evidence.location.node_ids
        or (
            candidate_id is not None
            and mention.occurrence.hybrid_lineage.get("mention_candidate_id") != candidate_id
        )
        or (
            interpretation_id is not None
            and interpretation_id
            not in (
                v
                if isinstance(
                    v := mention.occurrence.hybrid_lineage.get("mention_interpretation_ids"), list
                )
                else ()
            )
        )
    ):
        return None
    matches = tuple(
        member
        for member in source.source.board.members
        if mention.occurrence.proposed_change_id in member.parent_proposal_ids
    )
    if len(matches) != 1:
        raise ValueError("Exact held source identity has ambiguous HP9 membership.")
    (member,) = matches
    body = member.proposed_body.get("record")
    if not isinstance(body, dict):
        raise ValueError("Exact held identity proposal has no record body.")
    record = proposed_record_from_json(record_type=member.record_type, record_json=body)
    if not isinstance(record, (Actor, Organization)) or record.id != member.record_id:
        raise ValueError("Exact held identity proposal is not its verified named record.")
    return ReviewedSourceIdentity(
        proposal_id=member.proposal_id,
        record_id=record.id,
        mention_id=mention.mention_id,
        identity_kind=IdentityOccurrenceKind.ACTOR
        if isinstance(record, Actor)
        else IdentityOccurrenceKind.ORGANIZATION,
        name=record.name,
        start=span.start,
        end=span.end,
        exact_text=span.text,
    )


def offered_held_subject_candidates(
    packet: EventReviewPacket,
) -> tuple[ReviewCandidateIdentity, ...]:
    """Native exact identity choice is narrower than titled-subject geometric eligibility."""
    option = packet.native_literal_option
    if option is not None and option.subject_name is None:
        return ()
    return tuple(
        candidate
        for candidate in packet.candidates
        if candidate.subject_role
        and (
            option is None
            or not option.native_inventory_required
            or (
                option.subject_name is not None
                and (candidate.start, candidate.end, candidate.exact_text)
                == (option.subject_name.start, option.subject_name.end, option.subject_name.text)
            )
        )
    )


def _held_source_subject_identities(
    packet: EventReviewPacket, source: VerifiedHeldEventSource
) -> tuple[HeldPendingSubjectIdentity, ...]:
    reference = packet.subject_reference
    reference_choice = subject_reference_choice_id(packet)
    choices: list[HeldPendingSubjectIdentity] = []
    for candidate in offered_held_subject_candidates(packet):
        # The validated packet has already bound the controller to its exact
        # earlier named occurrence. Keep the two ranges distinct.
        span = (
            SourceRange(
                start=reference.antecedent.start_char - packet.node_start_char,
                end=reference.antecedent.end_char - packet.node_start_char,
                text=reference.antecedent.text,
            )
            if reference is not None
            else SourceRange(start=candidate.start, end=candidate.end, text=candidate.exact_text)
        )
        identity = _held_source_identity(packet, source, span)
        if identity is not None:
            choices.append(
                HeldPendingSubjectIdentity.model_validate(
                    {**identity.model_dump(), "subject_reference_choice_id": reference_choice}
                )
            )
    return tuple(choices)


def _matches_held_subject_identity(
    packet: EventReviewPacket,
    decision: EventConstructionDecisionInput,
    choice: HeldPendingSubjectIdentity,
) -> bool:
    selected = (decision.candidate_start, decision.candidate_end, decision.exact_text)
    if choice.subject_reference_choice_id is None:
        span_matches = selected == (choice.start, choice.end, choice.exact_text)
    else:
        span_matches = (
            choice.subject_reference_choice_id
            == decision.subject_reference_choice_id
            == subject_reference_choice_id(packet)
            and selected == (packet.subject_start, packet.subject_end, packet.subject_text)
        )
    return span_matches and decision.identity_kind == choice.identity_kind


def _current_held_source_identity(
    choice: ReviewedSourceIdentity, ledger: ReviewPatchPlanLedger
) -> Actor | Organization | None:
    return (
        ledger.get_actor(choice.record_id)
        if choice.identity_kind is IdentityOccurrenceKind.ACTOR
        else ledger.get_organization(choice.record_id)
    )


def _pending_source_identity_available(
    choice: ReviewedSourceIdentity,
    source: VerifiedHeldEventSource,
    ledger: ReviewPatchPlanLedger,
) -> bool:
    member = next(m for m in source.source.board.members if m.proposal_id == choice.proposal_id)
    return (
        member.review_status is ReviewStatus.PENDING
        and member.current_body_sha256 == member.proposed_body_sha256
        and _current_held_source_identity(choice, ledger) is None
    )


def held_pending_subject_identities(
    packet: EventReviewPacket, source: VerifiedHeldEventSource, ledger: ReviewPatchPlanLedger
) -> tuple[HeldPendingSubjectIdentity, ...]:
    return tuple(
        choice
        for choice in _held_source_subject_identities(packet, source)
        if _pending_source_identity_available(choice, source, ledger)
    )


def stage_held_pending_subject_identity(
    packet: EventReviewPacket,
    decision: EventConstructionDecisionInput,
    pending_proposal_id: str | None,
    source: VerifiedHeldEventSource,
    ledger: ReviewPatchPlanLedger,
    *,
    reviewed_at: datetime,
    validate_acceptance: ReviewPatchAcceptanceValidator,
) -> PreparedProposedChangeAcceptance | None:
    """Stage the explicitly reviewed existing source identity in the owning transaction."""
    exact = tuple(
        choice
        for choice in _held_source_subject_identities(packet, source)
        if _matches_held_subject_identity(packet, decision, choice)
    )
    offers = tuple(
        choice for choice in exact if _pending_source_identity_available(choice, source, ledger)
    )
    if pending_proposal_id is None:
        if decision.identity_decision == "new_identity" and any(
            _current_held_source_identity(choice, ledger) is not None for choice in exact
        ):
            raise ValueError("Select the existing accepted identity explicitly.")
        if exact and decision.identity_decision == "new_identity":
            if offers:
                raise ValueError(
                    "Choose the exact pending source identity instead of creating a duplicate."
                )
            raise ValueError(
                "The exact source identity is changed or rejected; review that decision explicitly."
            )
        return None
    matches = tuple(
        choice
        for choice in offers
        if choice.proposal_id == pending_proposal_id
        and choice.record_id == decision.existing_identity_id
        and choice.identity_kind == decision.identity_kind
        and decision.identity_decision == "existing_identity"
    )
    if len(matches) != 1:
        raise ValueError("Pending subject identity differs from the exact displayed source choice.")
    (choice,) = matches
    return _stage_pending_source_identity(
        choice,
        source,
        ledger,
        reviewer=decision.reviewer,
        reviewed_at=reviewed_at,
        validate_acceptance=validate_acceptance,
    )


def _stage_pending_source_identity(
    choice: ReviewedSourceIdentity,
    source: VerifiedHeldEventSource,
    ledger: ReviewPatchPlanLedger,
    *,
    reviewer: str,
    reviewed_at: datetime,
    validate_acceptance: ReviewPatchAcceptanceValidator,
) -> PreparedProposedChangeAcceptance:
    member = next(m for m in source.source.board.members if m.proposal_id == choice.proposal_id)
    current = ledger.get_proposed_change(choice.proposal_id)
    if (
        current is None
        or current.review_status is not ReviewStatus.PENDING
        or current.proposed_json != member.current_body
        or current.updated_at != member.current_updated_at
    ):
        raise ValueError("Pending source identity changed after the displayed source choice.")
    require_pending_record_absence(_current_held_source_identity(choice, ledger))
    prepared = prepare_proposed_change_approval(
        ReviewProposedChangeInput(
            choice.proposal_id,
            reviewer,
            reviewed_at,
            validate_acceptance=validate_acceptance,
        ),
        ledger,
    )
    if prepared.accepted_record.id != choice.record_id:
        raise ValueError("Pending source acceptance changed its selected canonical identity.")
    require_prepared_effect_absence(
        prepared, ledger.get_provenance_activity, ledger.get_assertion_evidence_link
    )
    apply_prepared_proposed_change_acceptance(prepared, ledger)
    return prepared


def _accepted_held_identity_provenance(
    choice: ReviewedSourceIdentity, source: VerifiedHeldEventSource, ledger: ReviewPatchPlanLedger
) -> ProvenanceActivity:
    member = next(m for m in source.source.board.members if m.proposal_id == choice.proposal_id)
    current = ledger.get_proposed_change(choice.proposal_id)
    if (
        current is None
        or current.review_status is not member.review_status
        or current.updated_at != member.current_updated_at
        or current.proposed_json != member.current_body
    ):
        raise ValueError("Source participant identity changed after the displayed choice.")
    return _require_exact_approved_identity(choice, member, current, ledger)


def _require_exact_approved_identity(
    choice: ReviewedSourceIdentity,
    member: ReviewPatchMember,
    current: ProposedChange,
    ledger: ReviewPatchPlanLedger,
) -> ProvenanceActivity:
    """Validate the exact approved original body, accepted record and approval provenance."""
    return reuse_approved_dependency(
        member.proposed_body,
        member.record_type,
        member.record_id,
        current,
        _current_held_source_identity(choice, ledger),
        ledger.list_provenance_activities_for_input(current.id),
    )


def native_review_subject_identity(
    packet: EventReviewPacket, source: VerifiedHeldEventSource
) -> ReviewedSourceIdentity | None:
    """Exact source identity proof, independent of later approval status."""
    choices = _held_source_subject_identities(packet, source)
    return choices[0] if len(choices) == 1 else None


def _native_review_subject_offer(
    packet: EventReviewPacket, source: VerifiedHeldEventSource, ledger: ReviewPatchPlanLedger
) -> tuple[ReviewedSourceIdentity, bool] | None:
    choice = native_review_subject_identity(packet, source)
    if choice is None:
        return None
    if _pending_source_identity_available(choice, source, ledger):
        return choice, True
    try:
        _accepted_held_identity_provenance(choice, source, ledger)
    except ValueError:
        return None
    return choice, False


def native_review_subject_choice_available(
    packet: EventReviewPacket, source: VerifiedHeldEventSource, ledger: ReviewPatchPlanLedger
) -> bool:
    return _native_review_subject_offer(packet, source, ledger) is not None


def require_native_review_subject_choice(
    packet: EventReviewPacket,
    decision: EventConstructionDecisionInput,
    pending_proposal_id: str | None,
    source: VerifiedHeldEventSource,
    ledger: ReviewPatchPlanLedger,
) -> None:
    offer = _native_review_subject_offer(packet, source, ledger)
    if offer is None:
        raise ValueError("Complete native source requires its exact retained subject identity.")
    choice, pending = offer
    if (
        decision.identity_decision != "existing_identity"
        or decision.existing_identity_id != choice.record_id
        or decision.identity_kind != choice.identity_kind
        or (decision.candidate_start, decision.candidate_end, decision.exact_text)
        != (choice.start, choice.end, choice.exact_text)
        or pending_proposal_id != (choice.proposal_id if pending else None)
    ):
        raise ValueError(
            "Complete native source requires explicit selection of its exact retained identity."
        )


def held_source_identity_disposition(
    identity: ReviewedSourceIdentity, source: VerifiedHeldEventSource, ledger: ReviewPatchPlanLedger
) -> Literal["pending", "accepted", "held"]:
    if _pending_source_identity_available(identity, source, ledger):
        return "pending"
    try:
        _accepted_held_identity_provenance(identity, source, ledger)
    except ValueError:
        return "held"
    return "accepted"


def held_native_literal_participant_choices(
    packet: EventReviewPacket, source: VerifiedHeldEventSource, ledger: ReviewPatchPlanLedger
) -> tuple[HeldNativeLiteralParticipantChoice, ...]:
    return tuple(
        HeldNativeLiteralParticipantChoice(
            identity=identity,
            disposition=held_source_identity_disposition(identity, source, ledger),
        )
        for identity in packet.native_literal_participants
    )


def stage_native_literal_participant_operations(
    packet: EventReviewPacket,
    decision: EventConstructionDecisionInput,
    source: VerifiedHeldEventSource,
    ledger: ReviewPatchPlanLedger,
    *,
    reviewed_at: datetime,
    validate_acceptance: ReviewPatchAcceptanceValidator,
) -> tuple[HeldSourceIdentityOperation, ...]:
    """Stage only explicitly selected exact identities in the caller's same transaction."""
    selected = decision.native_literal_participants
    if not selected:
        return ()
    if (
        decision.native_literal_choice_id is None
        or not exact_native_literal_participants(packet, selected)
        or any(item.record_id == decision.existing_identity_id for item in selected)
        or len({item.record_id for item in selected}) != len(selected)
    ):
        raise ValueError("Select only the exact distinct offered source participants.")
    return tuple(
        _stage_held_source_identity_operation(
            choice,
            source,
            ledger,
            reviewer=decision.reviewer,
            reviewed_at=reviewed_at,
            validate_acceptance=validate_acceptance,
        )
        for choice in selected
    )


def _stage_held_source_identity_operation(
    choice: ReviewedSourceIdentity,
    source: VerifiedHeldEventSource,
    ledger: ReviewPatchPlanLedger,
    *,
    reviewer: str,
    reviewed_at: datetime,
    validate_acceptance: ReviewPatchAcceptanceValidator,
) -> HeldSourceIdentityOperation:
    """Reuse the same pending/accepted exact identity authority for separate source roles."""
    if _pending_source_identity_available(choice, source, ledger):
        prepared = _stage_pending_source_identity(
            choice,
            source,
            ledger,
            reviewer=reviewer,
            reviewed_at=reviewed_at,
            validate_acceptance=validate_acceptance,
        )
        record = prepared.accepted_record
        if not isinstance(record, (Actor, Organization)):
            raise ValueError("Source identity acceptance must be a named identity.")
        return HeldSourceIdentityOperation(
            choice,
            record,
            prepared.provenance_activity,
            prepared,
        )
    provenance = _accepted_held_identity_provenance(choice, source, ledger)
    current = ledger.get_proposed_change(choice.proposal_id)
    accepted = _current_held_source_identity(choice, ledger)
    if current is None or accepted is None:
        raise ValueError("Selected source identity lacks exact approved reuse.")
    validate_acceptance(current)
    return HeldSourceIdentityOperation(choice, accepted, provenance)


def stage_reporting_origin_operation(
    packet: EventReviewPacket,
    decision: EventConstructionDecisionInput,
    source: VerifiedHeldEventSource,
    ledger: ReviewPatchPlanLedger,
    *,
    reviewed_at: datetime,
    validate_acceptance: ReviewPatchAcceptanceValidator,
) -> HeldSourceIdentityOperation | None:
    reporting = reviewed_reporting_origin_choice(packet, decision)
    if reporting is None:
        return None
    return _stage_held_source_identity_operation(
        reporting,
        source,
        ledger,
        reviewer=decision.reviewer,
        reviewed_at=reviewed_at,
        validate_acceptance=validate_acceptance,
    )


def require_approved_reporting_origin(
    packet: EventReviewPacket,
    choice: ReviewedSourceIdentity,
    source: VerifiedHeldEventSource,
    ledger: ReviewPatchPlanLedger,
) -> ProvenanceActivity:
    option = packet.native_literal_option
    if option is None or option.reporting_origin_identity != choice:
        raise ValueError("Reviewed reporting origin differs from its exact source choice.")
    member = next(m for m in source.source.board.members if m.proposal_id == choice.proposal_id)
    current = ledger.get_proposed_change(choice.proposal_id)
    if (
        current is None
        or member.review_status not in {ReviewStatus.PENDING, ReviewStatus.APPROVED}
        or member.current_body_sha256 != member.proposed_body_sha256
    ):
        raise ValueError("Reviewed reporting origin is not an exact approved source identity.")
    # During Assertion preparation the same transaction has just staged the
    # explicit pending→approved choice. Revalidate the *approved* transition,
    # rather than asking the immutable pre-stage board to have its new status.
    return _require_exact_approved_identity(choice, member, current, ledger)


type HeldConstructionStage = Callable[
    [ReviewPatchPlanInput, VerifiedHeldEventSource], HeldEventConstruction
]


def selected_held_event(
    board: ReviewPatchBoard, request: ReviewPatchPlanInput
) -> ReviewPatchMember:
    member = next((m for m in board.members if m.proposal_id == request.proof_proposal_id), None)
    if (
        board.ingestion_run_id != request.ingestion_run_id
        or board.revision_sha256 != request.expected_revision_sha256
        or board.current_head_sha256 is None
        or request.patch_id != request.proof_proposal_id
        or request.held_choice is None
        or member is None
        or not has_exact_held_event_source(member)
    ):
        raise ValueError("Held Event no longer matches the selected exact HP9 board revision.")
    held_event_id(member)
    return member


class HeldReviewPatchPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    revision_sha256: str = ""
    request: ReviewPatchPlanInput
    pinned_base_sha256: str
    current_head_sha256: str
    hp9_plan_sha256: str
    committed_delta_sha256s: tuple[str, ...]
    selected_member: ReviewPatchMember
    construction: HeldEventConstruction
    prepared_event: PreparedProposedChangeAcceptance | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def validate_revision(self) -> Self:
        choice = self.request.held_choice
        if (
            choice is None
            or self.request.patch_id != self.selected_member.proposal_id
            or self.request.proof_proposal_id != self.selected_member.proposal_id
            or self.construction.packet_sha256 != choice.packet_sha256
            or self.construction.decision != choice.decision
            or self.construction.review.reviewed_subject_reference_id
            != choice.decision.subject_reference_choice_id
            or self.construction.review.reviewed_object_title_id
            != choice.decision.object_title_choice_id
            or self.construction.review.event_id != held_event_id(self.selected_member)
            or self.construction.review.reviewed_source_statement_only
            != choice.decision.source_statement_only
            or self.construction.review.reviewed_native_literal_id
            != choice.decision.native_literal_choice_id
            or not isinstance(self.construction.prepared_assertion.accepted_record, Assertion)
        ):
            raise ValueError("Held plan differs from the exact displayed human construction.")
        source_only = choice.decision.source_only
        identity_effects = (
            self.construction.identity_proposal,
            self.construction.identity,
            self.construction.occurrence,
            self.construction.identity_evidence,
            self.construction.occurrence_provenance,
        )
        literal_subject = self.construction.review.literal_subject_value
        if (
            (literal_subject is not None) != (choice.decision.identity_decision == "literal_source")
            or (
                literal_subject is not None
                and (not source_only or any(effect is not None for effect in identity_effects))
            )
            or (literal_subject is None and any(effect is None for effect in identity_effects))
        ):
            raise ValueError("Held plan differs from its reviewed subject disposition.")
        if choice.decision.source_statement_only:
            assertion = self.construction.prepared_assertion.accepted_record
            span = self.construction.composition.supporting_relation_span
            if (
                span is None
                or assertion.source_relation is None
                or assertion.source_relation.exact_text != span.text
                or not assertion.source_relation.matches(self.construction.statement_evidence)
            ):
                raise ValueError("Source-only plan lacks its exact reviewed relation.")
        event = self.prepared_event
        if (event is None) != source_only or (
            event is not None
            and (
                event.reviewed_change.id != self.selected_member.proposal_id
                or not isinstance(event.accepted_record, Event)
                or event.accepted_record.id != self.selected_member.record_id
            )
        ):
            raise ValueError("Held plan differs from the explicitly selected Event context.")
        pending = self.construction.pending_subject_acceptance
        pending_id = choice.pending_subject_proposal_id
        if (pending is None) != (pending_id is None) or (
            pending is not None
            and (
                pending.reviewed_change.id != pending_id
                or self.construction.identity is None
                or pending.accepted_record.id != self.construction.identity.id
            )
        ):
            raise ValueError("Held plan differs from the exact pending source identity choice.")
        operations = self.construction.native_participant_operations
        selected = choice.decision.native_literal_participants
        reporting = choice.decision.reporting_origin_identity
        origin_operation = self.construction.reporting_origin_operation
        if (
            (origin_operation is None) != (reporting is None)
            or self.construction.review.reviewed_reporting_origin != reporting
            or (
                reporting is not None
                and (
                    origin_operation is None
                    or origin_operation.identity != reporting
                    or self.construction.prepared_assertion.accepted_record.attributed_to_id
                    != reporting.record_id
                )
            )
        ):
            raise ValueError("Held plan differs from the exact reviewed reporting origin.")
        identity_operations = (*operations, *((origin_operation,) if origin_operation else ()))
        if (
            tuple(op.identity for op in operations) != selected
            or self.construction.review.reviewed_native_literal_participants != selected
            or any(
                self.construction.identity is not None
                and item.record_id == self.construction.identity.id
                for item in selected
            )
            or any(
                op.accepted_record.id != op.identity.record_id
                or (
                    op.prepared_acceptance is not None
                    and (
                        op.prepared_acceptance.reviewed_change.id != op.identity.proposal_id
                        or op.prepared_acceptance.accepted_record != op.accepted_record
                        or op.prepared_acceptance.provenance_activity != op.approval_provenance
                    )
                )
                for op in identity_operations
            )
        ):
            raise ValueError("Held plan differs from exact source identity choices.")
        digest = _sha(self.model_dump(mode="json", exclude={"revision_sha256"}))
        if self.revision_sha256 and self.revision_sha256 != digest:
            raise ValueError("Held plan revision differs from exact content.")
        object.__setattr__(self, "revision_sha256", digest)
        return self


def prepare_held_review_patch(
    request: ReviewPatchPlanInput,
    ledger: ReviewPatchPlanLedger,
    archive: CommittedGraphArchive,
    validate_acceptance: ReviewPatchAcceptanceValidator,
    stage: HeldConstructionStage,
) -> HeldReviewPatchPlan:
    """Revalidate exact retained HP9 and stage only the explicitly selected human meaning.

    Caller owns the transaction; preview must roll this work back, while commit
    repeats the exact same preparation and verifies displayed bytes.
    """
    require_review_plan_timestamp(request)
    source = read_verified_review_source(request.ingestion_run_id, ledger, archive)
    board = source.board
    member = selected_held_event(board, request)
    assert board.current_head_sha256 is not None
    assert request.held_choice is not None
    source_only = request.held_choice.decision.source_only
    if not source_only:
        require_pending_record_absence(ledger.get_event(member.record_id))
    construction = stage(request, VerifiedHeldEventSource(source, member))
    if (
        construction.review.source_id != construction.assertion_proposal.source_id
        or construction.review.document_id != construction.assertion_proposal.document_id
        or construction.review.event_id != held_event_id(member)
        or construction.composition.assertion is None
        or construction.composition.assertion.subject_entity_id
        != (construction.identity.id if construction.identity is not None else None)
        or (
            construction.identity is None
            and (
                construction.review.literal_subject_value is None
                or construction.composition.assertion.subject_value
                != construction.review.literal_subject_value
            )
        )
    ):
        raise ValueError("Held Event and explicit composed subject do not match.")
    current = ledger.get_proposed_change(member.proposal_id)
    if (
        current is None
        or current.proposed_json != member.current_body
        or current.updated_at != member.current_updated_at
        or current.review_status is not ReviewStatus.PENDING
        or (current.source_id, current.document_id)
        != (construction.review.source_id, construction.review.document_id)
    ):
        raise ValueError("Held Event changed while preparing the reviewed construction.")
    prepared_event = None
    if not source_only:
        if construction.identity is None:
            raise ValueError("Literal source subjects cannot accept an Event.")
        original = prepare_proposed_change_approval(
            ReviewProposedChangeInput(
                member.proposal_id,
                request.reviewer,
                request.reviewed_at,
                validate_acceptance=validate_acceptance,
            ),
            ledger,
        ).accepted_record
        if (
            not isinstance(original, Event)
            or original.participant_actor_ids
            or original.participant_organization_ids
        ):
            raise ValueError("Held Event is not an unchanged source Event without participants.")
        revised = reviewed_event_subject_body(
            original.model_dump(mode="json"),
            "Actor" if isinstance(construction.identity, Actor) else "Organization",
            construction.identity.id,
            present=True,
        )
        prepared_event = prepare_proposed_change_edit(
            ReviewProposedChangeInput(
                member.proposal_id,
                request.reviewer,
                request.reviewed_at,
                accepted_record_json=revised,
                validate_acceptance=validate_acceptance,
            ),
            ledger,
        )
        require_prepared_effect_absence(
            prepared_event, ledger.get_provenance_activity, ledger.get_assertion_evidence_link
        )
    return HeldReviewPatchPlan(
        request=request,
        pinned_base_sha256=board.pinned_base_sha256,
        current_head_sha256=board.current_head_sha256,
        hp9_plan_sha256=board.hp9_plan_sha256,
        committed_delta_sha256s=board.committed_delta_sha256s,
        selected_member=member,
        construction=construction,
        prepared_event=prepared_event,
    )
