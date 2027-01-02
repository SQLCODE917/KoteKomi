"""Bind the complete exact subject, predicate, object and time of one direct Event.

This deliberately does not supply an entity ID, accept an Event, or infer the
meaning of an unresolved subordinate or reported action.
"""

from __future__ import annotations

from dataclasses import dataclass

from kotekomi_application.decontextualization_composition import (
    DecontextualizationRoleKind,
    ObjectComplementUnsupported,
    derive_object_content_completion,
)
from kotekomi_application.event_entity_connections import (
    EventEntityLinguisticEvidence,
    EventEntityLinguisticToken,
)
from kotekomi_application.linguistic_analysis import NATIVE_TOKEN_METADATA_POLICY_ID
from kotekomi_application.parser_constituent_candidate_generation import (
    build_constituent_candidate_inventory,
)
from kotekomi_application.predicate_argument_receipt import (
    CORE_PREDICATE_ROLES,
    PredicateArgumentReceipt,
    PredicateArgumentRole,
    complete_predicate_frame,
)
from kotekomi_application.quoted_reporting import (
    close_literal_object_quotation,
    has_quotation_delimiter,
    source_range_outside_quotation_scope,
)
from kotekomi_application.semantic_proposition import (
    NATIVE_AUXILIARY_PRESENTATION_POLICY_ID,
    DirectSourceEvent,
    NativeAuxiliaryPresentationPolicy,
)
from kotekomi_application.source_grounded_selection import (
    SourceGroundedSelectionStatus,
    role_boundary_ranges,
    select_source_grounded_constituents,
)
from kotekomi_application.source_ranges import SourceCitationMarker, SourceRange
from kotekomi_application.subject_names import (
    exact_named_occurrence,
    exact_nested_subject_name,
    name_after_subject_title,
)
from kotekomi_application.trigger_dependencies import (
    children_by_head,
    complete_owned_native_literal,
    dependency_subtree,
    direct_dependents,
    exact_outer_adjunct_attachment,
    exact_temporal_attachment,
    is_leading_source_review_presentation,
    source_exact_range,
    trigger_head_token,
)
from kotekomi_application.trigger_scope_split import (
    REPORTING_PREDICATE_LEMMAS,
    fronted_reporting_carrier,
)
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
    time = args.time.exact_range if args.time is not None else None
    name = name_after_subject_title(subject, tokens) or subject
    return _assemble_literal_event(source_text, tokens, head, subject, name, object_range, time)


def native_auxiliary_presentation_policy(
    bound: DirectSourceEvent, evidence: EventEntityLinguisticEvidence
) -> NativeAuxiliaryPresentationPolicy | None:
    """Select a bounded presentation task, never establish actuality from morphology."""
    if (
        evidence.native_metadata_policy != NATIVE_TOKEN_METADATA_POLICY_ID
        or len(bound.predicate_auxiliaries) != 1
    ):
        return None
    (auxiliary,) = bound.predicate_auxiliaries

    def exact(span: SourceRange) -> EventEntityLinguisticToken | None:
        matches = tuple(
            token
            for token in evidence.tokens
            if (token.start, token.end, token.text) == (span.start, span.end, span.text)
        )
        return matches[0] if len(matches) == 1 else None

    aux, head = exact(auxiliary), exact(bound.predicate)
    if aux is None or head is None:
        return None

    def features_match(token: EventEntityLinguisticToken, **expected: str) -> bool:
        fields = (token.ud_features or "").split("|")
        return all(
            tuple(f for f in fields if f.startswith(key + "=")) == (f"{key}={value}",)
            for key, value in expected.items()
        )

    tense = {"VBZ": "Pres", "VBP": "Pres", "VBD": "Past"}.get(aux.xpos or "")
    if (
        tense is None
        or (aux.lemma, aux.part_of_speech, aux.dependency_relation) != ("have", "AUX", "aux")
        or aux.head_token_id != head.token_id
        or aux.sentence_id != head.sentence_id
        or (head.part_of_speech, head.dependency_relation, head.xpos) != ("VERB", "root", "VBN")
        or not features_match(aux, Mood="Ind", Tense=tense, VerbForm="Fin")
        or not features_match(head, Tense="Past", VerbForm="Part")
    ):
        return None
    dependents = direct_dependents(head, evidence.tokens)
    # Another native auxiliary, subordinate marker, or explicit outer
    # negation is not this narrowly qualified presentation candidate.
    auxiliary_dependents = direct_dependents(aux, evidence.tokens)
    if (
        tuple(t for t in dependents if t.part_of_speech == "AUX") != (aux,)
        or any(
            t.part_of_speech == "AUX" or t.dependency_relation == "aux"
            for t in auxiliary_dependents
        )
        or any(
            t.dependency_relation in {"aux:pass", "cop", "mark", "neg"}
            or "Polarity=Neg" in (t.ud_features or "").split("|")
            for t in (head, *dependents, *auxiliary_dependents)
        )
    ):
        return None
    return NATIVE_AUXILIARY_PRESENTATION_POLICY_ID


def _uncovered_tokens(
    tokens: tuple[EventEntityLinguisticToken, ...], parts: tuple[SourceRange, ...]
) -> tuple[EventEntityLinguisticToken, ...]:
    return tuple(
        token
        for token in tokens
        if token.part_of_speech != "PUNCT"
        and not any(part.start <= token.start < token.end <= part.end for part in parts)
    )


def _accounted_citation_markers(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    parts: tuple[SourceRange, ...],
    markers: tuple[SourceCitationMarker, ...],
) -> tuple[SourceCitationMarker, ...]:
    """Only exact whole uncovered tokens, never a fragment or literal role content."""
    used: list[SourceCitationMarker] = []
    for marker in markers:
        span = marker.source_range
        if source_text[span.start : span.end] != span.text:
            raise ValueError("Citation marker text differs from exact Source.")
        if any(part.start < span.end and span.start < part.end for part in parts):
            continue
        if any(
            token.start < span.end
            and span.start < token.end
            and not span.start <= token.start < token.end <= span.end
            for token in tokens
        ):
            continue
        if any(
            token.part_of_speech != "PUNCT" and span.start <= token.start < token.end <= span.end
            for token in tokens
        ):
            used.append(marker)
    return tuple(used)


def literal_source_coverage(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    parts: tuple[SourceRange, ...],
    citation_markers: tuple[SourceCitationMarker, ...],
) -> tuple[tuple[EventEntityLinguisticToken, ...], tuple[SourceCitationMarker, ...]]:
    """Carry exact whole source roles and native citation markers, never unknown words."""
    accounted = _accounted_citation_markers(source_text, tokens, parts, citation_markers)
    return _uncovered_tokens(
        tokens, (*parts, *(marker.source_range for marker in accounted))
    ), accounted


def _assemble_literal_event(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
    subject: SourceRange,
    name: SourceRange | None,
    object_range: SourceRange,
    time: SourceRange | None,
    *,
    manner: SourceRange | None = None,
    purpose: SourceRange | None = None,
    predicate_auxiliaries: tuple[SourceRange, ...] = (),
    predicate_context_roles: tuple[PredicateArgumentRole, ...] = (),
    time_attachment_token_id: str | None = None,
    citation_markers: tuple[SourceCitationMarker, ...] = (),
    single_line: bool = False,
    native_object_prefix: SourceRange | None = None,
    reporting_carrier: SourceRange | None = None,
) -> DirectSourceEvent | None:
    """One exact coverage/order invariant for both parser and specialist role sources."""
    predicate = SourceRange(start=head.start, end=head.end, text=head.text)
    parts = tuple(
        sorted(
            (
                subject,
                predicate,
                *predicate_auxiliaries,
                *(role.source_range for role in predicate_context_roles),
                object_range,
                *((time,) if time else ()),
                *((manner,) if manner else ()),
                *((purpose,) if purpose else ()),
                *((reporting_carrier,) if reporting_carrier else ()),
            ),
            key=lambda span: span.start,
        )
    )
    uncovered, accounted_citations = literal_source_coverage(
        source_text, tokens, parts, citation_markers
    )
    unasserted_prefix = None
    if name is None and uncovered:
        # Review can choose an exact complete clause within the surrounding
        # Source. Unlike native citation authority, this asserts nothing about
        # the explicitly retained leading presentation fragment.
        prefix = tuple(token for token in tokens if token.end <= parts[0].start)
        if (
            prefix
            and all(is_leading_source_review_presentation(token) for token in prefix)
            and all(token in prefix for token in uncovered)
        ):
            start = prefix[0].start
            unasserted_prefix = SourceRange(
                start=start, end=parts[0].start, text=source_text[start : parts[0].start]
            )
            uncovered = ()
    if (
        not subject.end <= predicate.start < predicate.end <= object_range.start
        or any(left.end > right.start for left, right in zip(parts, parts[1:], strict=False))
        or uncovered
    ):
        return None
    statement = SourceRange(
        start=parts[0].start,
        end=parts[-1].end,
        text=source_text[parts[0].start : parts[-1].end],
    )
    if single_line and ("\n" in statement.text or "\r" in statement.text):
        return None
    return DirectSourceEvent(
        subject=subject,
        subject_name=name,
        predicate=predicate,
        predicate_label=head.lemma.casefold(),
        object=object_range,
        native_object_prefix=native_object_prefix,
        time=time,
        manner=manner,
        purpose=purpose,
        predicate_auxiliaries=predicate_auxiliaries,
        predicate_context_roles=predicate_context_roles,
        time_attachment_token_id=time_attachment_token_id,
        citation_markers=accounted_citations,
        statement=statement,
        unasserted_prefix=unasserted_prefix,
        reporting_carrier=reporting_carrier,
    )


def _literal_role_span(
    source_text: str,
    ranges: tuple[SourceRange, ...],
    tokens: tuple[EventEntityLinguisticToken, ...],
    *,
    allow_punctuation: bool,
) -> SourceRange | None:
    """Combine adjacent exact literal fragments without inventing intervening words."""
    if not ranges:
        return None
    ordered = tuple(sorted(ranges, key=lambda span: span.start))
    for left, right in zip(ordered, ordered[1:], strict=False):
        if left.end > right.start:
            return None
        gap = source_text[left.end : right.start]
        if gap.strip() and (
            not allow_punctuation
            or any(
                t.part_of_speech != "PUNCT"
                for t in tokens
                if left.end <= t.start < t.end <= right.start
            )
        ):
            return None
    return SourceRange(
        start=ordered[0].start,
        end=ordered[-1].end,
        text=source_text[ordered[0].start : ordered[-1].end],
    )


def _predicate_local_context_roles(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
    auxiliaries: tuple[SourceRange, ...],
    roles: tuple[PredicateArgumentRole, ...],
) -> tuple[PredicateArgumentRole, ...]:
    """Retain native temporal modifiers in the same exact verbal interval."""
    if not auxiliaries:
        return ()
    adverbial_heads = {
        token.token_id
        for token in direct_dependents(head, tokens)
        if token.part_of_speech == "ADV" and token.dependency_relation == "advmod"
    }
    return tuple(
        role
        for role in roles
        if role.label == "ARGM-TMP"
        and auxiliaries[0].end <= role.source_range.start < role.source_range.end <= head.start
        and exact_temporal_attachment(
            source_text, tokens, head, role.source_range, allow_ud_subtypes=True
        )
        in adverbial_heads
    )


@dataclass(frozen=True)
class NativeAddressedReportArguments:
    """Exact subroles of an already qualified literal report, not new claims."""

    recipient: SourceRange
    content: SourceRange
    content_predicate: SourceRange
    modality_expression: SourceRange | None
    time_expression: SourceRange | None


def native_literal_object_participants(
    *,
    bound: DirectSourceEvent,
    receipt: PredicateArgumentReceipt,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    named_occurrences: tuple[SourceRange, ...],
) -> tuple[SourceRange, ...]:
    """Carry independently named exact source participants of a qualified literal.

    The native core-role receipt supplies the object boundary. The independent
    parser supplies direct argument or additive nominal coordination ownership.
    Neither a nested name nor co-occurrence makes a participant.
    """
    head = trigger_head_token(bound.predicate.start, bound.predicate.end, tokens)
    if (
        head is None
        or (head.start, head.end) != (bound.predicate.start, bound.predicate.end)
        or head.sentence_id != receipt.sentence_id
    ):
        return ()
    frame = complete_predicate_frame(receipt, (head.start, head.end))
    if frame is None:
        return ()
    sentence = tuple(t for t in tokens if t.sentence_id == head.sentence_id)
    core = tuple(role for role in frame.roles if role.label in CORE_PREDICATE_ROLES)
    subjects = tuple(role for role in core if role.source_range == bound.subject)
    if len(subjects) != 1:
        return ()
    object_roles = tuple(role for role in core if role not in subjects)
    if (
        _literal_role_span(
            source_text,
            tuple(role.source_range for role in object_roles),
            sentence,
            allow_punctuation=True,
        )
        != bound.object
    ):
        return ()
    object_ids = {token_id for role in object_roles for token_id in role.token_ids}
    children = children_by_head(sentence)
    direct = {
        t.token_id: t
        for t in direct_dependents(head, sentence)
        if t.token_id in object_ids
        and t.dependency_relation in {"obj", "obl"}
        and t.part_of_speech == "PROPN"
    }
    heads: set[str] = set()
    for root_id in direct:
        # A nested coordination can change the meaning of the whole connected
        # component. Visit every conjunct, even when it is not independently
        # named. Promote only an explicitly additive path inside the core role.
        component: set[str] = {root_id}
        additive_heads: set[str] = {root_id}
        pending = [root_id]
        ambiguous = False
        while pending:
            parent_id = pending.pop()
            for child in children.get(parent_id, ()):
                if child.dependency_relation != "conj":
                    continue
                connectors = tuple(
                    c for c in children.get(child.token_id, ()) if c.dependency_relation == "cc"
                )
                if (
                    child.token_id in component
                    or child.token_id not in object_ids
                    or len(connectors) > 1
                    or any(
                        c.token_id not in object_ids or c.text.casefold() != "and"
                        for c in connectors
                    )
                ):
                    ambiguous = True
                    continue
                component.add(child.token_id)
                pending.append(child.token_id)
                if (
                    parent_id in additive_heads
                    and len(connectors) == 1
                    and child.part_of_speech == "PROPN"
                ):
                    additive_heads.add(child.token_id)
        if not ambiguous:
            heads.update(additive_heads)

    names = tuple(sorted(set(named_occurrences), key=lambda r: (r.start, r.end, r.text)))
    selected: list[SourceRange] = []
    for name in names:
        if not bound.object.start <= name.start < name.end <= bound.object.end or any(
            other != name and name.start < other.end and other.start < name.end for other in names
        ):
            continue
        binding = exact_named_occurrence(source_text, name, sentence)
        if binding is None:
            continue
        named_head, name_ids = binding
        if named_head.token_id not in heads or not name_ids <= object_ids:
            continue
        # The exact named head must retain all of its proper-name components;
        # a partial surname/company token cannot become a separate identity.
        if any(
            child.part_of_speech == "PROPN"
            and child.dependency_relation in {"compound", "flat"}
            and child.token_id not in name_ids
            for token_id in name_ids
            for child in children.get(token_id, ())
        ):
            continue
        if any(
            t.token_id in name_ids
            and t != named_head
            and (t.part_of_speech != "PROPN" or t.dependency_relation not in {"compound", "flat"})
            for t in sentence
        ):
            continue
        selected.append(name)
    return tuple(selected)


def native_addressed_report_arguments(
    *,
    bound: DirectSourceEvent,
    receipt: PredicateArgumentReceipt,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> NativeAddressedReportArguments | None:
    """Carry a native report recipient and complement without reinterpreting the claim.

    Both native core-role intervals and the independent parser's direct attachment
    must agree. No role label alone supplies a recipient, and the inner content
    remains reported wording rather than an independently qualified Event.
    """
    head = trigger_head_token(bound.predicate.start, bound.predicate.end, tokens)
    if (
        head is None
        or (head.start, head.end) != (bound.predicate.start, bound.predicate.end)
        or head.sentence_id != receipt.sentence_id
        or head.lemma.casefold() not in REPORTING_PREDICATE_LEMMAS
    ):
        return None
    frame = complete_predicate_frame(receipt, (head.start, head.end))
    if frame is None:
        return None
    sentence = tuple(t for t in tokens if t.sentence_id == head.sentence_id)
    direct = direct_dependents(head, sentence)
    recipients = tuple(t for t in direct if t.dependency_relation == "iobj")
    complements = tuple(t for t in direct if t.dependency_relation == "ccomp")
    if len(recipients) != 1 or len(complements) != 1:
        return None
    (recipient_head,), (content_head,) = recipients, complements
    children = children_by_head(sentence)

    def exact_role(label: str, words: tuple[EventEntityLinguisticToken, ...]) -> SourceRange | None:
        roles = tuple(role for role in frame.roles if role.label == label)
        if len(roles) != 1 or roles[0].token_ids != tuple(t.token_id for t in words):
            return None
        span = source_exact_range(source_text, words, sentence)
        return span if span == roles[0].source_range else None

    recipient = exact_role("ARG2", dependency_subtree(recipient_head, children))
    content = exact_role("ARG1", dependency_subtree(content_head, children))
    core_roles = tuple(role for role in frame.roles if role.label in CORE_PREDICATE_ROLES)
    if (
        recipient is None
        or content is None
        or len(core_roles) != 3
        or sum(role.source_range == bound.subject for role in core_roles) != 1
        or recipient.start != bound.object.start
        or recipient.end > content.start
        or content.end != bound.object.end
        or source_text[recipient.end : content.start].strip()
    ):
        return None
    predicate = SourceRange(start=content_head.start, end=content_head.end, text=content_head.text)
    inner = complete_predicate_frame(receipt, (predicate.start, predicate.end))

    def inner_role(label: str) -> PredicateArgumentRole | None:
        candidates = tuple(role for role in inner.roles if role.label == label) if inner else ()
        if len(candidates) != 1:
            return None
        (candidate,) = candidates
        span = candidate.source_range
        if not content.start <= span.start < span.end <= content.end:
            return None
        return candidate

    modal = inner_role("ARGM-MOD")
    auxiliaries = tuple(
        token
        for token in direct_dependents(content_head, sentence)
        if token.part_of_speech == "AUX" and token.dependency_relation == "aux"
    )
    modality_expression = (
        modal.source_range
        if modal is not None
        and len(auxiliaries) == 1
        and modal.token_ids == (auxiliaries[0].token_id,)
        and modal.source_range == source_exact_range(source_text, auxiliaries, sentence)
        else None
    )
    time = inner_role("ARGM-TMP")
    time_expression = (
        time.source_range
        if time is not None
        and exact_temporal_attachment(
            source_text, sentence, content_head, time.source_range, allow_ud_subtypes=True
        )
        else None
    )
    return NativeAddressedReportArguments(
        recipient, content, predicate, modality_expression, time_expression
    )


def bind_complete_predicate_arguments(
    *,
    receipt: PredicateArgumentReceipt,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    trigger_span: tuple[int, int],
    named_subjects: tuple[SourceRange, ...] | None = None,
    compatible_nested_names: tuple[tuple[SourceRange, ...], ...] = (),
    missing_object_candidate: bool = False,
    carry_source_context: bool = False,
    carry_source_bound_time: bool = False,
    carry_predicate_context: bool = False,
    carry_source_purpose: bool = False,
    complete_owned_object_extent: bool = False,
    citation_markers: tuple[SourceCitationMarker, ...] = (),
    review_literal_subject: bool = False,
    review_reporting_carrier: SourceRange | None = None,
) -> DirectSourceEvent | None:
    """Bind one exact native literal candidate to a source name, never publish it.

    Finite core role labels do not assign business roles. For current observations
    the retained parser's grammatical subject and independently admitted named
    occurrence must select one exact role. Historical receipts keep their original
    conservative interpretation for immutable replay. The explicit gap mode
    returns only a candidate for one absent literal object, requiring a separate
    retained role decision before qualification.
    """
    current = named_subjects is not None
    if review_literal_subject and (not current or missing_object_candidate):
        raise ValueError("Literal subjects require current complete native review arguments.")
    if review_reporting_carrier is not None and not review_literal_subject:
        raise ValueError("Reporting carrier is only supported for exact human literal review.")
    head = trigger_head_token(*trigger_span, tokens)
    if (
        head is None
        or "?" in source_text
        or (not current and has_quotation_delimiter(source_text))
        or head.sentence_id != receipt.sentence_id
        or (head.part_of_speech, head.dependency_relation) != ("VERB", "root")
    ):
        return None
    sentence = tuple(t for t in tokens if t.sentence_id == receipt.sentence_id)
    frame = complete_predicate_frame(receipt, trigger_span)
    if frame is None:
        return None
    roles = frame.roles
    core = CORE_PREDICATE_ROLES
    labels = {role.label for role in roles}
    allowed = set(core) | {"PRED", "ARGM-TMP"}
    if current:
        allowed.add("ARGM-MNR")
    if current and carry_source_purpose and not missing_object_candidate:
        allowed.add("ARGM-PRP")
    if review_reporting_carrier is not None:
        carrier = fronted_reporting_carrier(
            source_text,
            head,
            direct_dependents(head, sentence),
            children_by_head(sentence),
            sentence,
        )
        if (
            carrier is None
            or carrier[1] != review_reporting_carrier
            or tuple(r.source_range for r in roles if r.label == "ARGM-ADV")
            != (review_reporting_carrier,)
        ):
            return None
        allowed.add("ARGM-ADV")
    if not labels <= allowed:
        return None
    if not current and (len(labels) != len(roles) or not {"ARG0", "PRED"} <= labels):
        return None
    subjects = [r for r in direct_dependents(head, tokens) if r.dependency_relation == "nsubj"]
    if len(subjects) != 1:
        return None
    (subject_head,) = subjects
    predicate = next(role.source_range for role in roles if role.label == "PRED")
    subject_candidates = tuple(
        role
        for role in roles
        if role.label in (core if current else {"ARG0"})
        and role.source_range.start
        <= subject_head.start
        < subject_head.end
        <= role.source_range.end
    )
    if len(subject_candidates) != 1:
        return None
    (subject_role,) = subject_candidates
    subject = subject_role.source_range
    if (
        review_literal_subject
        and subject_head.part_of_speech == "NOUN"
        and (
            not any(
                name.start <= subject_head.start < subject_head.end <= name.end
                for name in named_subjects or ()
            )
            or (
                review_reporting_carrier is not None
                and "Number=Plur" in (subject_head.ud_features or "").split("|")
            )
        )
    ):
        # A nonentity review concerns the complete native nominal expression,
        # not a guessed identity for a nested named participant or a pronoun.
        if not source_range_outside_quotation_scope(
            SourceRange(start=0, end=len(source_text), text=source_text), sentence
        ):
            return None
        subject_name = None
    elif named_subjects is None:
        subject_name = name_after_subject_title(subject, tokens) or subject
    else:
        exact_names = tuple(
            name
            for name in named_subjects
            if subject.start
            <= name.start
            <= subject_head.start
            < subject_head.end
            <= name.end
            <= subject.end
            and source_text[name.start : name.end] == name.text
        )
        if len(exact_names) == 1:
            (subject_name,) = exact_names
        elif (
            exact_names
            and sum(set(exact_names) <= set(group) for group in compatible_nested_names) == 1
        ):
            selected_name = exact_nested_subject_name(
                source_text, exact_names, subject_head, sentence
            )
            if selected_name is None:
                return None
            subject_name = selected_name
        else:
            return None
    if review_reporting_carrier is not None and subject_name is not None:
        return None
    # The literal complement preserves every original role separately in the
    # receipt. It is not a decision that distinct role labels mean the same thing.
    objects = tuple(
        role.source_range for role in roles if role.label in core and role is not subject_role
    )
    # Preserve parser-supplied auxiliaries literally, never interpret their
    # tense/modality as semantic fact here. The presentation gate still decides.
    predicate_auxiliaries = (
        tuple(
            SourceRange(start=t.start, end=t.end, text=t.text)
            for t in direct_dependents(head, sentence)
            if t.part_of_speech == "AUX"
            and t.dependency_relation == "aux"
            and subject.end <= t.start < t.end <= head.start
        )
        if current and carry_source_context
        else ()
    )
    predicate_context_roles = (
        _predicate_local_context_roles(source_text, sentence, head, predicate_auxiliaries, roles)
        if current and carry_source_context and carry_predicate_context
        else ()
    )
    time_ranges = tuple(
        role.source_range
        for role in roles
        if role.label == "ARGM-TMP" and role not in predicate_context_roles
    )
    manner_ranges = tuple(role.source_range for role in roles if role.label == "ARGM-MNR")
    purpose_ranges = tuple(role.source_range for role in roles if role.label == "ARGM-PRP")
    time = _literal_role_span(source_text, time_ranges, sentence, allow_punctuation=current)
    manner = _literal_role_span(source_text, manner_ranges, sentence, allow_punctuation=current)
    if (time_ranges and time is None) or (manner_ranges and manner is None):
        return None
    purpose = _literal_role_span(source_text, purpose_ranges, sentence, allow_punctuation=current)
    if purpose_ranges and (
        purpose is None
        or subject_name is None
        or exact_outer_adjunct_attachment(source_text, sentence, head, purpose) is None
    ):
        return None
    # The native model supplies temporal role semantics; the independent
    # retained parser can prove its exact attachment to this predicate. Only
    # agreement on a complete source interval resolves the scope.
    time_attachment_token_id = (
        exact_temporal_attachment(
            source_text, sentence, head, time, allow_ud_subtypes=carry_source_bound_time
        )
        if current
        and carry_source_context
        and time is not None
        and (not carry_source_bound_time or len(time_ranges) == 1)
        else None
    )
    if missing_object_candidate:
        if not current or objects:
            return None
        known = (
            subject,
            predicate,
            *predicate_auxiliaries,
            *(role.source_range for role in predicate_context_roles),
            *((time,) if time else ()),
            *((manner,) if manner else ()),
        )
        # Only source intervals left uncovered by every supplied role are candidates.
        # The same coverage/order/quotation checks below still apply; do not infer
        # that these words really fill the role until the bounded selector says so.
        uncovered, _ = literal_source_coverage(source_text, sentence, known, citation_markers)
        objects = tuple(SourceRange(start=t.start, end=t.end, text=t.text) for t in uncovered)
    object_range = _literal_role_span(source_text, objects, sentence, allow_punctuation=current)
    if object_range is None:
        return None
    native_object_prefix = None
    if current:
        object_range = close_literal_object_quotation(source_text, object_range, tokens)
        if object_range is None:
            return None
    if (
        current
        and complete_owned_object_extent
        and time is not None
        and time_attachment_token_id is None
        and object_range.end <= time.start
    ):
        # The independent parser may attach the native temporal words inside
        # the single action complement, not to the outer predicate. Carry them
        # as literal content only when both native ranges cover its whole subtree.
        combined = _literal_role_span(
            source_text, (object_range, time), sentence, allow_punctuation=current
        )
        complete = complete_owned_native_literal(
            source_text, object_range, predicate, sentence, root_relation="xcomp"
        )
        if combined is not None and complete == combined:
            native_object_prefix = object_range
            object_range = complete
            time = None
    if current and complete_owned_object_extent:
        known = (
            subject,
            predicate,
            *predicate_auxiliaries,
            *(role.source_range for role in predicate_context_roles),
            object_range,
            *((time,) if time else ()),
            *((manner,) if manner else ()),
            *((review_reporting_carrier,) if review_reporting_carrier else ()),
        )
        uncovered, _ = literal_source_coverage(source_text, sentence, known, citation_markers)
        if uncovered:
            complete = complete_owned_native_literal(source_text, object_range, predicate, sentence)
            if complete != object_range:
                native_object_prefix = object_range
                object_range = close_literal_object_quotation(source_text, complete, tokens)
                if object_range is None:
                    return None
    if purpose is not None and purpose.start < object_range.end:
        return None
    # A projected native singleton supplies the same exact retained head.
    if (predicate.start, predicate.end) != (head.start, head.end):
        return None
    return _assemble_literal_event(
        source_text,
        sentence,
        head,
        subject,
        subject_name,
        object_range,
        time,
        manner=manner,
        purpose=purpose,
        predicate_auxiliaries=predicate_auxiliaries,
        predicate_context_roles=predicate_context_roles,
        time_attachment_token_id=time_attachment_token_id,
        citation_markers=citation_markers,
        single_line=True,
        native_object_prefix=native_object_prefix,
        reporting_carrier=review_reporting_carrier,
    )
