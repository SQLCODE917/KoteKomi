"""Bind the complete exact subject, predicate, object and time of one direct Event.

This deliberately does not supply an entity ID, accept an Event, or infer the
meaning of an unresolved subordinate or reported action.
"""

from __future__ import annotations

from kotekomi_application.decontextualization_composition import (
    DecontextualizationRoleKind,
    ObjectComplementUnsupported,
    derive_object_content_completion,
)
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.parser_constituent_candidate_generation import (
    build_constituent_candidate_inventory,
)
from kotekomi_application.quoted_reporting import has_quotation_delimiter
from kotekomi_application.semantic_proposition import DirectSourceEvent
from kotekomi_application.source_grounded_selection import (
    SourceGroundedSelectionStatus,
    role_boundary_ranges,
    select_source_grounded_constituents,
)
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.subject_names import name_after_subject_title
from kotekomi_application.trigger_dependencies import direct_dependents, trigger_head_token
from kotekomi_application.trigger_time_qualifier import (
    TriggerTimeUnsupported,
    derive_trigger_arguments,
)


def derive_direct_source_event(
    *,
    event_id: str,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    trigger_span: tuple[int, int],
) -> DirectSourceEvent | None:
    """Admit a single exact regular past main-clause verb with complete nominal arguments.

    Every substantive token must be accounted for by an owned argument, predicate,
    or exact time. Doubt about subject, scope, complements, or adjuncts is a hold.
    The ordinary role and qualifier selectors supply the ranges.
    """
    if (
        not tokens
        or len({token.sentence_id for token in tokens}) != 1
        or "?" in source_text
        or has_quotation_delimiter(source_text)
    ):
        return None
    head = trigger_head_token(*trigger_span, tokens)
    if (
        head is None
        or (head.part_of_speech, head.dependency_relation) != ("VERB", "root")
        or not head.text.casefold().endswith("ed")
        or head.text.casefold() == head.lemma.casefold()
    ):
        return None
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
    if any(source_text[token.start : token.end] != token.text for token in tokens):
        raise ValueError("Direct Event tokens do not match exact Source.")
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
    predicate = SourceRange(start=head.start, end=head.end, text=head.text)
    time = args.time.exact_range if args.time is not None else None
    name = name_after_subject_title(subject, tokens) or subject
    if not (subject.end <= predicate.start < predicate.end <= object_range.start):
        return None
    parts = tuple(
        sorted(
            (subject, predicate, object_range, *((time,) if time is not None else ())),
            key=lambda r: r.start,
        )
    )
    if any(left.end > right.start for left, right in zip(parts, parts[1:], strict=False)):
        return None
    if any(
        token.part_of_speech != "PUNCT"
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
    )
