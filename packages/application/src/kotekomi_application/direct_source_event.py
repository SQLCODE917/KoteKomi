"""Bind the complete exact subject, predicate, object and time of one direct Event.

This deliberately does not supply an entity ID, accept an Event, or infer the
meaning of an unresolved subordinate or reported action.
"""

from __future__ import annotations

from kotekomi_application.causal_effect import derive_causal_effect
from kotekomi_application.clause_content import (
    derive_clause_content,
    derive_governing_classification_content,
)
from kotekomi_application.coordinated_source_event import (
    derive_characterized_root_arguments,
    derive_coordinated_source_arguments,
)
from kotekomi_application.decontextualization_composition import (
    DecontextualizationRoleKind,
    ObjectComplementUnsupported,
    derive_object_content_completion,
)
from kotekomi_application.direct_source_window import source_sentence_view
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.exact_argument_interpretation import (
    ExactArgumentRule,
    interpret_exact_arguments,
)
from kotekomi_application.parser_constituent_candidate_generation import (
    build_constituent_candidate_inventory,
)
from kotekomi_application.quoted_reporting import has_quotation_delimiter, quotation_confined_to
from kotekomi_application.semantic_proposition import (
    CausalEffectScope,
    CoordinatedSourceClause,
    DirectSourceEvent,
    GoverningClassification,
    PublicPerfectPredicate,
    direct_event_scope_parts,
)
from kotekomi_application.source_grounded_selection import (
    SourceGroundedSelectionStatus,
    role_boundary_ranges,
    select_source_grounded_constituents,
)
from kotekomi_application.source_ranges import (
    SourceRange,
    map_source_range_fields,
    whitespace_separated_ranges,
)
from kotekomi_application.subject_names import name_after_subject_title, source_named_subject
from kotekomi_application.trigger_dependencies import (
    children_by_head,
    citation_token_ids,
    dependency_subtree,
    direct_dependents,
    is_regular_past_verb,
    source_exact_range,
    trigger_head_token,
    unique_direct_dependent,
)
from kotekomi_application.trigger_time_qualifier import (
    TriggerTimeUnsupported,
    derive_leading_trigger_time,
    derive_trigger_arguments,
)


def derive_direct_source_event(
    *,
    event_id: str,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    trigger_span: tuple[int, int],
) -> DirectSourceEvent | None:
    """Bind one proven linguistic sentence inside the original Source segment."""
    if len({token.sentence_id for token in tokens}) <= 1:
        return _derive_sentence_arguments(
            event_id=event_id, source_text=source_text, tokens=tokens, trigger_span=trigger_span
        )
    view = source_sentence_view(source_text, tokens, trigger_span)
    if view is None:
        return None
    bound = _derive_sentence_arguments(
        event_id=event_id,
        source_text=view.source.text,
        tokens=view.tokens,
        trigger_span=view.trigger_span,
    )
    if bound is None:
        return None
    fields = map_source_range_fields(bound, view.absolute_range)
    fields["source_sentence"] = view.source
    return DirectSourceEvent.model_validate(fields)


def _derive_sentence_arguments(
    *,
    event_id: str,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    trigger_span: tuple[int, int],
) -> DirectSourceEvent | None:
    """Account for every substantive local token by an owned exact role or scope."""
    if not tokens or len({token.sentence_id for token in tokens}) != 1 or "?" in source_text:
        return None
    head = trigger_head_token(*trigger_span, tokens)
    if head is None:
        return None
    if any(source_text[token.start : token.end] != token.text for token in tokens):
        raise ValueError("Direct Event tokens do not match exact Source.")
    if not is_regular_past_verb(head):
        causal = derive_causal_effect(source_text, tokens, head)
        if causal is None:
            return None
        return _bound_event(
            source_text,
            tokens,
            head,
            causal.controller,
            causal.controller,
            causal.object,
            None,
            causal_effect=causal.scope,
        )
    if head.dependency_relation not in {"root", "conj"}:
        return None
    if head.dependency_relation == "root" and head.lemma.casefold() in {"announce", "state"}:
        projected = _root_source_report(event_id, source_text, tokens, head)
        if projected is not None:
            return projected
    if head.dependency_relation == "root" and head.lemma.casefold() == "threaten":
        return _governed_threat(event_id, source_text, tokens, head)
    if head.dependency_relation == "root" and head.lemma.casefold() == "move":
        governed = derive_governing_classification_content(
            source_text=source_text, tokens=tokens, governor=head
        )
        if governed is not None:
            return _bound_event(
                source_text,
                tokens,
                head,
                governed.subject,
                governed.subject_name,
                governed.clause.phrase,
                None,
                governed_action=governed.clause.action_verb,
                governing_classification=governed.scope,
                excluded_token_ids=governed.excluded_token_ids,
            )
    if head.dependency_relation == "root" and any(
        t.dependency_relation == "aux" for t in direct_dependents(head, tokens)
    ):
        exact = interpret_exact_arguments(
            source_text=source_text, predicate_head=head, tokens=tokens
        )
        if exact is not None and exact.rule is ExactArgumentRule.PUBLIC_PERFECT_TRANSITIVE:
            assert (
                exact.source_named_subject is not None
                and exact.public_perfect_predicate is not None
            )
            return _bound_event(
                source_text,
                tokens,
                head,
                exact.subject,
                exact.source_named_subject,
                exact.object,
                None,
                public_perfect_predicate=exact.public_perfect_predicate,
            )
    if head.dependency_relation == "conj" or has_quotation_delimiter(source_text):
        derive_shared = (
            derive_coordinated_source_arguments
            if head.dependency_relation == "conj"
            else derive_characterized_root_arguments
        )
        shared = derive_shared(event_id=event_id, source_text=source_text, tokens=tokens, head=head)
        if shared is None:
            return None
        return _bound_event(
            source_text,
            shared.owned_tokens,
            head,
            shared.subject,
            shared.subject_name,
            shared.object,
            shared.time,
            coordinated_clause=shared.scope,
        )
    dependents = direct_dependents(head, tokens)
    if (
        sum(
            token.dependency_relation == "nsubj" and token.part_of_speech == "PROPN"
            for token in dependents
        )
        != 1
        or sum(token.dependency_relation == "nsubj" for token in dependents) != 1
        or sum(token.dependency_relation == "obj" for token in dependents) != 1
        or any(
            token.dependency_relation not in {"nsubj", "obj", "obl", "punct"}
            for token in dependents
        )
        or any(
            token.dependency_relation
            in {
                "conj",
                "cc",
                "ccomp",
                "xcomp",
                "advcl",
                "acl",
                "acl:relcl",
                "aux",
                "aux:pass",
                "neg",
                "cop",
            }
            for token in tokens
        )
    ):
        return None
    inventory = build_constituent_candidate_inventory(
        source_text=source_text,
        event_id=event_id,
        tokens=tokens,
        event_expression_start=head.start,
        event_expression_end=head.end,
    )
    selection = select_source_grounded_constituents(
        event_id=event_id,
        source_text=source_text,
        inventory=inventory,
        trigger_head_start=head.start,
        trigger_head_end=head.end,
        tokens=tokens,
    )
    if selection.status is not SourceGroundedSelectionStatus.SELECTED:
        return None
    roles = role_boundary_ranges(selection, source_text)
    subject = roles.get(DecontextualizationRoleKind.SUBJECT)
    object_range = roles.get(DecontextualizationRoleKind.OBJECT)
    if subject is None or object_range is None or inventory.unrepresented_governed_quotation:
        return None
    try:
        args = derive_trigger_arguments(
            exact_arguments=inventory.exact_arguments,
            event_id=event_id,
            source_text=source_text,
            tokens=tokens,
            trigger_head_start=head.start,
            trigger_head_end=head.end,
        )
        completion = derive_object_content_completion(
            event_id=event_id,
            source_text=source_text,
            tokens=tokens,
            trigger_span=(head.start, head.end),
            selected_object_range=object_range,
        )
    except (TriggerTimeUnsupported, ObjectComplementUnsupported):
        return None
    if args.bound is not None or args.partners is not None or args.prepositional is not None:
        return None
    if completion is not None:
        object_range = completion.completed_range
    time = args.time.exact_range if args.time is not None else None
    name = name_after_subject_title(subject, tokens) or subject
    return _bound_event(source_text, tokens, head, subject, name, object_range, time)


def _root_source_report(
    event_id: str,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
) -> DirectSourceEvent | None:
    """Use the shared reported-content owner; do not assert its prospective content as action."""
    subject_head = unique_direct_dependent(head, tokens, "nsubj")
    if subject_head is None:
        return None
    named = source_named_subject(source_text, subject_head, tokens, children_by_head(tokens))
    if named is None:
        return None
    subject, name = named
    try:
        content = derive_clause_content(
            source_text=source_text, tokens=tokens, trigger_span=(head.start, head.end)
        )
        time = derive_leading_trigger_time(
            event_id=event_id, source_text=source_text, tokens=tokens, head=head, subject=subject
        )
    except (ObjectComplementUnsupported, TriggerTimeUnsupported):
        return None
    if content is None or time is None:
        return None
    citations = citation_token_ids(source_text, tokens)
    if head.lemma.casefold() == "state":
        return _bound_event(
            source_text,
            tokens,
            head,
            subject,
            name,
            content.phrase,
            time.exact_range,
            excluded_token_ids=citations,
        )
    projection = content.projected_report
    if projection is None:
        if content.reported_subject_reference is None:
            return None
        return _bound_event(
            source_text,
            tokens,
            head,
            subject,
            name,
            content.phrase,
            time.exact_range,
            reported_subject_reference=content.reported_subject_reference,
            excluded_token_ids=citations,
        )
    return _bound_event(
        source_text,
        tokens,
        head,
        subject,
        name,
        projection.phrase,
        time.exact_range,
        reported_unasserted_context=projection.unasserted_context,
        excluded_token_ids=citations | projection.excluded_token_ids,
    )


def _governed_threat(
    event_id: str,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
) -> DirectSourceEvent | None:
    """Bind the governing threat, its prospective action, and exact reference roles."""
    try:
        args = derive_trigger_arguments(
            event_id=event_id,
            source_text=source_text,
            tokens=tokens,
            trigger_head_start=head.start,
            trigger_head_end=head.end,
        )
        content = derive_clause_content(
            source_text=source_text,
            tokens=tokens,
            trigger_span=(head.start, head.end),
            relative_time_clause_head_id=args.relative_time_clause_head_id,
        )
    except (TriggerTimeUnsupported, ObjectComplementUnsupported):
        return None
    if (
        content is None
        or content.action_verb is None
        or args.bound is not None
        or args.partners is not None
        or args.prepositional is not None
        or args.reporting_carrier is not None
    ):
        return None
    time = args.time.exact_range if args.time else None
    if not quotation_confined_to(source_text, tokens, time):
        return None
    citations = citation_token_ids(source_text, tokens)
    if any(t.dependency_relation == "discourse" and t.token_id not in citations for t in tokens):
        return None
    children = children_by_head(tokens)
    subject_head = next(
        t for t in direct_dependents(head, tokens) if t.dependency_relation == "nsubj"
    )
    subject_tokens = dependency_subtree(subject_head, children)
    subject = source_exact_range(source_text, subject_tokens, tokens)
    if (
        subject is None
        or subject_head.part_of_speech != "NOUN"
        or len(subject_tokens) != 2
        or subject_tokens[0].dependency_relation != "det"
        or subject_tokens[0].lemma.casefold() != "the"
    ):
        return None
    # No independently completed action is inferred from an infinitival threat.
    action = trigger_head_token(content.action_verb.start, content.action_verb.end, tokens)
    if action is None:
        return None
    object_heads = tuple(
        t for t in direct_dependents(action, tokens) if t.dependency_relation == "obj"
    )
    if len(object_heads) != 1:
        return None
    (object_head,) = object_heads
    object_dependents = direct_dependents(object_head, tokens)
    possessives = tuple(t for t in object_dependents if t.dependency_relation == "nmod:poss")
    counterparts = tuple(t for t in object_dependents if t.dependency_relation == "nmod")
    if (
        len(possessives) != 1
        or possessives[0].part_of_speech != "PRON"
        or len(counterparts) != 1
        or counterparts[0].part_of_speech != "NOUN"
    ):
        return None
    counterpart = counterparts[0]
    modifiers = direct_dependents(counterpart, tokens)
    determiners = tuple(t for t in modifiers if t.dependency_relation == "det")
    if (
        len(determiners) != 1
        or determiners[0].lemma.casefold() != "the"
        or len(modifiers) != 2
        or sum(t.dependency_relation == "case" for t in modifiers) != 1
    ):
        return None
    counterpart_range = source_exact_range(source_text, (determiners[0], counterpart), tokens)
    possession = possessives[0]
    possession_range = SourceRange(start=possession.start, end=possession.end, text=possession.text)
    if counterpart_range is None or any(
        t.part_of_speech == "PRON"
        and t != possession
        and content.phrase.start <= t.start < t.end <= content.phrase.end
        for t in tokens
    ):
        return None
    return _bound_event(
        source_text,
        tokens,
        head,
        subject,
        subject,
        content.phrase,
        time,
        governed_action=content.action_verb,
        required_references=(subject, possession_range, counterpart_range),
        excluded_token_ids=citations,
    )


def _bound_event(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
    subject: SourceRange,
    name: SourceRange,
    object_range: SourceRange,
    time: SourceRange | None,
    *,
    governed_action: SourceRange | None = None,
    coordinated_clause: CoordinatedSourceClause | None = None,
    public_perfect_predicate: PublicPerfectPredicate | None = None,
    governing_classification: GoverningClassification | None = None,
    reported_unasserted_context: SourceRange | None = None,
    causal_effect: CausalEffectScope | None = None,
    required_references: tuple[SourceRange, ...] = (),
    reported_subject_reference: SourceRange | None = None,
    excluded_token_ids: frozenset[str] = frozenset(),
) -> DirectSourceEvent | None:
    predicate = SourceRange(start=head.start, end=head.end, text=head.text)
    if not (subject.end <= predicate.start < predicate.end <= object_range.start):
        return None
    scope_parts = direct_event_scope_parts(
        public_perfect_predicate, governing_classification, causal_effect
    )
    parts = tuple(
        sorted(
            (
                subject,
                predicate,
                object_range,
                *scope_parts,
                *((time,) if time is not None else ()),
            ),
            key=lambda r: r.start,
        )
    )
    if any(left.end > right.start for left, right in zip(parts, parts[1:], strict=False)):
        return None
    if causal_effect is not None and not whitespace_separated_ranges(source_text, parts):
        return None
    if any(
        token.part_of_speech != "PUNCT"
        and token.token_id not in excluded_token_ids
        and not any(part.start <= token.start < token.end <= part.end for part in parts)
        for token in tokens
    ):
        return None
    statement = SourceRange(
        start=parts[0].start,
        end=parts[-1].end,
        text=source_text[parts[0].start : parts[-1].end],
    )
    return DirectSourceEvent(
        subject=subject,
        subject_name=name,
        predicate=predicate,
        predicate_label=head.lemma.casefold(),
        object=object_range,
        time=time,
        statement=statement,
        governed_action=governed_action,
        coordinated_clause=coordinated_clause,
        public_perfect_predicate=public_perfect_predicate,
        governing_classification=governing_classification,
        reported_unasserted_context=reported_unasserted_context,
        causal_effect=causal_effect,
        required_references=required_references,
        reported_subject_reference=reported_subject_reference,
    )
