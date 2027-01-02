"""Deterministic model-free decontextualization composition (R4).

The composer assembles one decontextualized proposition per Event from the frozen
R3-A Selected Constituent Set, the pinned Stanza dependency tree, and the connection
Gold entity references. It never invokes a model, never reads the held-out partition,
and never writes canonical state.

One Event becomes either:

- a ``proposition`` carrying one content triple (subject role / relation label /
  object role) plus one attribution and one polarity/modality, or
- a ``held`` result carrying one typed hold reason and no composed content.

The relation label is the dependency-token lemma of the Event trigger head only,
never a model answer. The subject and object roles come from the selected core
event constituents whose token spans contain the trigger head's ``nsubj`` and
``obj``/``iobj`` dependents respectively. An announcement or subject-control verb can carry
its clause as a source-exact value. Attribution reuses the
reporting-predicate detection patterns introduced by the deterministic
trigger-scope split: a reporting predicate governing the trigger clause yields a
``targeted`` attribution naming the carrier reporter; no reporting predicate yields
``source_narrator``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from itertools import pairwise
from typing import Annotated, Literal, Self

from kotekomi_domain.models import ReviewedEventParticipant
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.clause_content import (
    ObjectComplementUnsupported as ObjectComplementUnsupported,
)
from kotekomi_application.clause_content import (
    derive_clause_content,
)
from kotekomi_application.coordinated_subjects import explicit_subject_group
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.exact_argument_interpretation import ExactArgumentInterpretation
from kotekomi_application.hybrid_event_semantics import EventModality, EventPolarity
from kotekomi_application.multiword_predicates import complete_action_candidate
from kotekomi_application.nominal_predicate import NominalPredicate
from kotekomi_application.parser_constituent_candidate_generation import (
    ConstituentCandidateInventory,
    ConstituentSelectionAnswer,
    ConstituentSelectionStatus,
    ParserConstituent,
)
from kotekomi_application.quoted_reporting import (
    adjacent_quotation,
    closed_characterization_before,
    continued_quotation_attribution,
    has_quotation_delimiter,
)
from kotekomi_application.recipient_roles import RecipientArguments
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.subject_names import name_after_subject_title
from kotekomi_application.trigger_dependencies import (
    children_by_head,
    dependency_subtree,
    direct_dependents,
    source_exact_range,
    trigger_head_token,
)
from kotekomi_application.trigger_scope_split import (
    ADJUNCT_RELATIONS,
    CARRIER_FUNCTION_RELATIONS,
    COMPLEMENT_FUNCTION_RELATIONS,
    COMPLEMENT_RELATIONS,
    REPORTING_PREDICATE_LEMMAS,
    fronted_reporting_carrier,
)
from kotekomi_application.trigger_time_qualifier import (
    TriggerTimeQualifier,
    TriggerTimeUnsupported,
    derive_trigger_arguments,
)

_SHA256 = r"^[a-f0-9]{64}$"
_EventId = Annotated[
    str, Field(pattern=r"^(?:(?:TGE|AHE)-[0-9]{3}|sge_[A-Za-z0-9][A-Za-z0-9_-]*)$")
]
_EntityId = Annotated[
    str,
    Field(pattern=r"^(EGE-[0-9]{3}|act_[A-Za-z0-9][A-Za-z0-9_-]*|org_[A-Za-z0-9][A-Za-z0-9_-]*)$"),
]

_SUBJECT_DEPENDENCY_RELATIONS = frozenset({"nsubj", "nsubj:pass"})
_OBJECT_DEPENDENCY_RELATIONS = frozenset({"obj", "iobj"})
_NEGATION_LEMMAS = frozenset({"not", "n't"})
_MODAL_MODALITY: tuple[tuple[str, EventModality], ...] = (
    ("can", EventModality.POSSIBLE),
    ("could", EventModality.POSSIBLE),
    ("may", EventModality.POSSIBLE),
    ("might", EventModality.POSSIBLE),
    ("must", EventModality.RECOMMENDED),
    ("should", EventModality.RECOMMENDED),
    ("will", EventModality.PLANNED),
    ("would", EventModality.HYPOTHETICAL),
    ("shall", EventModality.PLANNED),
)


class DecontextualizationStatus(StrEnum):
    """Terminal state of one deterministic decontextualization composition."""

    PROPOSITION = "proposition"
    HELD = "held"


class DecontextualizationHoldReason(StrEnum):
    """Typed reason one Event cannot be assembled deterministically."""

    SELECTION_REJECTED = "selection_rejected"
    SELECTION_EMPTY = "selection_empty"
    TRIGGER_HEAD_UNRESOLVED = "trigger_head_unresolved"
    RECIPIENT_UNAVAILABLE = "recipient_unavailable"
    SUBJECT_UNAVAILABLE = "subject_unavailable"
    ATTRIBUTION_AMBIGUOUS = "attribution_ambiguous"
    SOURCE_OFFSET_DRIFT = "source_offset_drift"
    UNSUPPORTED_TIME_PLACE = "unsupported_time_place"
    UNSUPPORTED_COORDINATION = "unsupported_coordination"
    NOMINAL_ARGUMENT_MISMATCH = "nominal_argument_mismatch"
    OBJECT_COMPLEMENT_UNSUPPORTED = "unsupported_object_complement"
    OBJECT_COMPLEMENT_MISSING = "object_complement_required"
    UNSUPPORTED_PREDICATE_COMPLEMENT = "unsupported_predicate_complement"
    UNREPRESENTED_GOVERNED_QUOTATION = "unrepresented_governed_quotation"


class DecontextualizationRoleKind(StrEnum):
    """The two core content-triple roles."""

    SUBJECT = "subject"
    OBJECT = "object"


class DecontextualizationAttributionKind(StrEnum):
    """How one Source credits the composed Event content."""

    TARGETED = "targeted"
    SOURCE_NARRATOR = "source_narrator"


class DecontextualizationEntityRef(BaseModel):
    """One connection Gold entity reference admitted for a composed role."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    entity_id: _EntityId
    entity_kind: Literal["actor", "organization"]
    canonical_name: Annotated[str, Field(min_length=1)]
    accepted_source_occurrences: tuple[SourceRange, ...]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if not self.accepted_source_occurrences:
            raise ValueError("A decontextualization entity requires one accepted occurrence.")
        ordered = tuple(
            sorted(self.accepted_source_occurrences, key=lambda item: (item.start, item.end))
        )
        if ordered != self.accepted_source_occurrences:
            raise ValueError("Decontextualization entity occurrences must be source-ordered.")
        return self


class DecontextualizationExclusion(BaseModel):
    """One reviewed exclusion from the Event-Entity Connection provider.

    A value subject is authorized only by a reviewed exclusion naming its span as
    outside the Actor and Organization kinds (``non_entity_value``). The composer
    never looks an exclusion up itself; the Application Layer use case passes these
    in through the Event-Entity Reference Provider Port.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    exclusion_id: Annotated[str, Field(min_length=1)]
    contextual_kind: Literal["non_entity_value"]
    source_range: SourceRange
    rationale: Annotated[str, Field(min_length=1)]


class ObjectContentCompletion(BaseModel):
    """One validated completion of a selected object phrase.

    The selected object range stays exactly as the selector produced it; the completed
    range starts at that range and adds one contiguous participial complement,
    nominal appositive description, nominal list or governed action.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    event_id: str
    selected_object_range: SourceRange
    completed_range: SourceRange
    quoted_title: SourceRange | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def validate_completion(self) -> Self:
        if self.completed_range.start != self.selected_object_range.start:
            raise ValueError("Object completion must start at the selected object phrase.")
        if self.completed_range.end <= self.selected_object_range.end:
            raise ValueError("Object completion must extend the selected object phrase.")
        return self


class DecontextualizedRole(BaseModel):
    """One exact selected core-event fragment and its resolved reference."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    role: DecontextualizationRoleKind
    exact_fragment: SourceRange
    entity_ref: _EntityId | None = None
    participant_refs: tuple[_EntityId, ...] = Field(default=(), exclude_if=lambda value: not value)
    object_value: Annotated[str, Field(min_length=1)] | None = None
    subject_value: Annotated[str, Field(min_length=1)] | None = None
    action_verb: SourceRange | None = Field(default=None, exclude_if=lambda value: value is None)
    partners: tuple[str, str] | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if self.participant_refs and (
            self.role is not DecontextualizationRoleKind.SUBJECT
            or self.subject_value != self.exact_fragment.text
            or len(self.participant_refs) < 2
            or len(set(self.participant_refs)) != len(self.participant_refs)
        ):
            raise ValueError(
                "Coordinated subjects require distinct participants and the complete text."
            )
        if self.action_verb is not None:
            fragment = self.exact_fragment
            verb = self.action_verb
            if (
                self.role is not DecontextualizationRoleKind.OBJECT
                or self.object_value != fragment.text
                or self.partners is not None
                or not fragment.start <= verb.start < verb.end <= fragment.end
                or fragment.text[verb.start - fragment.start : verb.end - fragment.start]
                != verb.text
            ):
                raise ValueError("An action verb must belong to its complete object value.")
        if self.partners is not None:
            left, right = self.partners
            if (
                self.role is not DecontextualizationRoleKind.OBJECT
                or self.object_value != self.exact_fragment.text
                or not left.strip()
                or not right.strip()
                or left.casefold().split() == right.casefold().split()
                or not re.fullmatch(
                    rf"(?i:with)\s+{re.escape(left)}\s+(?i:and)\s+{re.escape(right)}",
                    self.exact_fragment.text,
                )
            ):
                raise ValueError("Partner names must match the complete coordinated object.")
        if self.role is DecontextualizationRoleKind.SUBJECT:
            if self.object_value is not None:
                raise ValueError("A subject role cannot carry an object value.")
            if (self.entity_ref is None) == (self.subject_value is None):
                raise ValueError(
                    "A subject role requires exactly one entity reference or subject value."
                )
        else:
            if self.subject_value is not None:
                raise ValueError("An object role cannot carry a subject value.")
            if (self.entity_ref is None) == (self.object_value is None):
                raise ValueError(
                    "An object role requires exactly one entity reference or object value."
                )
        return self


class DecontextualizedAttribution(BaseModel):
    """One reporting carrier and its resolved reporter with an attribution kind."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: DecontextualizationAttributionKind
    exact_carrier: SourceRange | None = None
    reporter_ref: _EntityId | None = None

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if self.kind is DecontextualizationAttributionKind.TARGETED:
            if self.exact_carrier is None or self.reporter_ref is None:
                raise ValueError("A targeted attribution requires a carrier and a reporter.")
        elif self.exact_carrier is not None or self.reporter_ref is not None:
            raise ValueError("A source-narrator attribution cannot name a carrier or reporter.")
        return self


@dataclass(frozen=True)
class ReviewedQuotedSubject:
    """The exact continued-quotation choices replayed from an approved review."""

    subject_authorization: DecontextualizationExclusion
    reporter: ReviewedEventParticipant
    carrier: SourceRange


@dataclass(frozen=True)
class ReviewedReportingOrigin:
    """One verified fronted source scope and its explicitly approved publisher."""

    identity_id: str
    origin: SourceRange
    carrier: SourceRange
    governed_clause: SourceRange


class DecontextualizedProposition(BaseModel):
    """One decontextualized Event proposition or a typed hold."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    event_id: _EventId
    source_text_sha256: Annotated[str, Field(pattern=_SHA256)]
    relation_label: Annotated[str, Field(min_length=1)] | None = None
    relation_range: SourceRange | None = None
    predicate_phrase: SourceRange | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    recipient: SourceRange | None = Field(default=None, exclude_if=lambda value: value is None)
    subject: DecontextualizedRole | None = None
    object: DecontextualizedRole | None = None
    polarity: EventPolarity | None = None
    modality: EventModality | None = None
    attribution: DecontextualizedAttribution | None = None
    adjunct_qualifier: TriggerTimeQualifier | None = None
    status: DecontextualizationStatus
    hold_reason: DecontextualizationHoldReason | None = None

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if self.status is DecontextualizationStatus.PROPOSITION:
            if self.relation_label is None or self.subject is None or self.attribution is None:
                raise ValueError("A composed proposition requires the complete content triple.")
            if self.polarity is None or self.modality is None:
                raise ValueError("A composed proposition requires polarity and modality.")
            if self.hold_reason is not None:
                raise ValueError("A composed proposition cannot carry a hold reason.")
        else:
            if self.hold_reason is None:
                raise ValueError("A held result requires one hold reason.")
            if any(
                value is not None
                for value in (
                    self.relation_label,
                    self.relation_range,
                    self.predicate_phrase,
                    self.recipient,
                    self.subject,
                    self.object,
                    self.polarity,
                    self.modality,
                    self.attribution,
                    self.adjunct_qualifier,
                )
            ):
                raise ValueError("A held result cannot carry composed content.")
        if (
            self.subject is not None
            and self.subject.role is not DecontextualizationRoleKind.SUBJECT
        ):
            raise ValueError("The subject field must carry a subject role.")
        if self.predicate_phrase is not None:
            phrase = self.predicate_phrase
            trigger = self.relation_range
            if trigger is None:
                raise ValueError("A predicate phrase requires a trigger.")
            if self.object is None:
                if (
                    phrase.start != trigger.start
                    or phrase.end <= trigger.end
                    or not phrase.text.startswith(trigger.text)
                ):
                    raise ValueError("A complete action must start at its verb.")
            elif (
                phrase.start >= trigger.start
                or phrase.end != trigger.end
                or not phrase.text.endswith(trigger.text)
            ):
                raise ValueError(
                    "The predicate phrase must end at its nominal trigger and have an object."
                )
        if self.object is not None and self.object.role is not DecontextualizationRoleKind.OBJECT:
            raise ValueError("The object field must carry an object role.")
        if (
            self.object is not None
            and self.object.partners is not None
            and self.relation_label != "partner"
        ):
            raise ValueError("Only a partnership can carry partner names.")
        if self.adjunct_qualifier is not None and self.adjunct_qualifier.event_id != self.event_id:
            raise ValueError("A time qualifier must identify the proposition's Event.")
        return self


class DecontextualizationCensus(BaseModel):
    """One partition's composed and held Event counts with hold-reason counts."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    partition_role: Literal["development", "validation"]
    event_count: Annotated[int, Field(ge=0)]
    composed_count: Annotated[int, Field(ge=0)]
    held_count: Annotated[int, Field(ge=0)]
    hold_reason_counts: dict[str, Annotated[int, Field(ge=0)]]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if self.event_count != self.composed_count + self.held_count:
            raise ValueError("Decontextualization census Event counts drifted.")
        if set(self.hold_reason_counts) - {item.value for item in DecontextualizationHoldReason}:
            raise ValueError("Decontextualization census names an unknown hold reason.")
        if sum(self.hold_reason_counts.values()) != self.held_count:
            raise ValueError("Decontextualization census hold-reason counts drifted.")
        return self


class DecontextualizationReport(BaseModel):
    """Sealed R4 report with both partition censuses and a semantic fingerprint."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    development: DecontextualizationCensus
    validation: DecontextualizationCensus
    model_execution_count: Annotated[int, Field(ge=0)]
    canonical_write_count: Annotated[int, Field(ge=0)]
    proposed_change_count: Annotated[int, Field(ge=0)]
    result_fingerprint: Annotated[str, Field(pattern=_SHA256)]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        expected = decontextualization_report_fingerprint(self)
        if self.result_fingerprint != expected:
            raise ValueError("Decontextualization report fingerprint does not match its contents.")
        if (
            self.development.partition_role != "development"
            or self.validation.partition_role != "validation"
        ):
            raise ValueError("Decontextualization report carries a misplaced partition census.")
        return self


def decontextualization_report_fingerprint(value: BaseModel | dict[str, object]) -> str:
    """Return the semantic digest of one Decontextualization Report."""
    if isinstance(value, BaseModel):
        payload = value.model_dump(mode="json", exclude={"result_fingerprint"})
    else:
        payload = {key: item for key, item in value.items() if key != "result_fingerprint"}
    return hashlib.sha256(
        json.dumps(
            payload,
            allow_nan=False,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


class _ReportingCarrierStatus(StrEnum):
    """Terminal state of the reusable reporting-carrier detection."""

    COMPLETE = "complete"
    PREDICATE_MISSING = "reporting_predicate_missing"
    PREDICATE_AMBIGUOUS = "reporting_predicate_ambiguous"
    COMPLEMENT_MISSING = "governed_complement_missing"


def _selected_constituents(
    answer: ConstituentSelectionAnswer,
    inventory: ConstituentCandidateInventory,
) -> tuple[ParserConstituent, ...]:
    if answer.status is not ConstituentSelectionStatus.SELECTED:
        return ()
    return tuple(inventory.constituents[index - 1] for index in answer.selected_label_indexes)


def _maximal_constituent(
    token: EventEntityLinguisticToken,
    head: EventEntityLinguisticToken,
    constituents: tuple[ParserConstituent, ...],
) -> ParserConstituent | None:
    candidates = [
        item
        for item in constituents
        if token.token_id in item.token_ids and head.token_id not in item.token_ids
    ]
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda item: (
            item.constituent_range.end - item.constituent_range.start,
            -item.constituent_range.start,
        ),
    )


def _resolve_entity(
    exact_fragment: SourceRange,
    entities: tuple[DecontextualizationEntityRef, ...],
    *,
    name: SourceRange | None = None,
) -> str | None:
    matches: set[str] = set()
    for entity in entities:
        for occurrence in entity.accepted_source_occurrences:
            if exact_fragment.start <= occurrence.start and occurrence.end <= exact_fragment.end:
                if name is not None and occurrence not in (name, exact_fragment):
                    return None
                matches.add(entity.entity_id)
    if len(matches) == 1:
        return next(iter(matches))
    return None


def _has_coordination(
    root: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> bool:
    """Return whether one role head carries a `conj` dependent (a second conjunct)."""
    return any(
        token.dependency_relation == "conj" and token.head_token_id == root.token_id
        for token in tokens
    )


def _validate_subject_value_authorizations(
    authorizations: tuple[DecontextualizationExclusion, ...],
    source_text: str,
) -> None:
    """Reject drift, duplicates, and overlapping non-entity exclusions.

    A reviewed subject-value exclusion must be source-exact. Two exclusions that
    overlap the same region are ambiguous (a conflict for the same offsets or a
    redundant duplicate), so they fail fast instead of silently authorizing text.
    """
    spans: list[tuple[int, int]] = []
    for authorization in authorizations:
        fragment = authorization.source_range
        if source_text[fragment.start : fragment.end] != fragment.text:
            raise ValueError("Subject value authorization drifted from its source text.")
        span = (fragment.start, fragment.end)
        for previous in spans:
            if fragment.start < previous[1] and previous[0] < fragment.end:
                raise ValueError("Duplicate or conflicting subject value authorizations overlap.")
        spans.append(span)


def _subject_value_authorized(
    fragment: SourceRange,
    authorizations: tuple[DecontextualizationExclusion, ...],
) -> bool:
    """Return whether one subject span source-exactly equals a reviewed exclusion."""
    return any(
        authorization.source_range.start == fragment.start
        and authorization.source_range.end == fragment.end
        and authorization.source_range.text == fragment.text
        for authorization in authorizations
    )


def _held(
    event_id: str,
    source_text_sha256: str,
    hold_reason: DecontextualizationHoldReason,
) -> DecontextualizedProposition:
    return DecontextualizedProposition(
        event_id=event_id,
        source_text_sha256=source_text_sha256,
        status=DecontextualizationStatus.HELD,
        hold_reason=hold_reason,
    )


def _clause_ancestors(
    head: EventEntityLinguisticToken,
    by_id: Mapping[str, EventEntityLinguisticToken],
) -> tuple[EventEntityLinguisticToken, ...]:
    found: list[EventEntityLinguisticToken] = []
    seen: set[str] = set()
    cursor: EventEntityLinguisticToken = head
    while cursor.token_id not in seen:
        seen.add(cursor.token_id)
        found.append(cursor)
        if cursor.head_token_id is None:
            break
        cursor = by_id[cursor.head_token_id]
    return tuple(found)


def _subtree_ids(
    root_id: str,
    children: Mapping[str, tuple[EventEntityLinguisticToken, ...]],
) -> frozenset[str]:
    found: set[str] = set()
    pending = [root_id]
    while pending:
        token_id = pending.pop()
        if token_id in found:
            continue
        found.add(token_id)
        pending.extend(item.token_id for item in children.get(token_id, ()))
    return frozenset(found)


def _governed_action_subtrees(
    head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> tuple[tuple[EventEntityLinguisticToken, ...], ...]:
    """Keep token ownership for completion as well as the missing-action check."""
    children = children_by_head(tuple(t for t in tokens if t.sentence_id == head.sentence_id))
    subtrees: list[tuple[EventEntityLinguisticToken, ...]] = []
    for complement in direct_dependents(head, tokens):
        if complement.dependency_relation != "xcomp" or complement.part_of_speech != "VERB":
            continue
        markers = tuple(
            child
            for child in children.get(complement.token_id, ())
            if child.dependency_relation == "mark" and child.lemma.casefold() == "to"
        )
        if not markers:
            continue
        subtree = _subtree_ids(complement.token_id, children)
        subtrees.append(tuple(token for token in tokens if token.token_id in subtree))
    return tuple(subtrees)


def derive_unrepresented_governed_actions(
    *,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    trigger_head_start: int,
    trigger_head_end: int,
    represented_ranges: tuple[SourceRange, ...],
) -> tuple[SourceRange, ...]:
    """Return each verbal ``to``-complement the trigger governs outside its roles.

    A permitted action can attach to the Event trigger as an open clausal
    complement while the trigger's direct object names only the recipient. The
    composed triple then represents the recipient and drops the action. Return
    the exact source range from the ``to`` marker through the action subtree so
    callers can hold instead of composing a truncated proposition.

    Each verbal ``xcomp`` with a ``to`` marker needs full coverage by a single role.
    This excludes noun-attached clauses and complements of other triggers.
    """
    if not 0 <= trigger_head_start < trigger_head_end <= len(source_text):
        raise ValueError("Trigger coordinates are outside the source text.")
    for token in tokens:
        if not 0 <= token.start < token.end <= len(source_text):
            raise ValueError("Governed-action token coordinates are outside the source text.")
        if source_text[token.start : token.end] != token.text:
            raise ValueError("Governed-action token text disagrees with the source text.")
    head = trigger_head_token(trigger_head_start, trigger_head_end, tokens)
    if head is None:
        return ()
    actions: list[SourceRange] = []
    for action_tokens in _governed_action_subtrees(head, tokens):
        start = min(token.start for token in action_tokens)
        end = max(token.end for token in action_tokens)
        if any(fragment.start <= start and end <= fragment.end for fragment in represented_ranges):
            continue
        actions.append(SourceRange(start=start, end=end, text=source_text[start:end]))
    return tuple(sorted(actions, key=lambda action: (action.start, action.end)))


def _reporting_carrier(
    source_text: str,
    head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> tuple[SourceRange | None, _ReportingCarrierStatus]:
    by_id = {token.token_id: token for token in tokens}
    children = children_by_head(tokens)

    sentence_tokens = tuple(token for token in tokens if token.sentence_id == head.sentence_id)
    ancestor_ids = {token.token_id for token in _clause_ancestors(head, by_id)}

    candidates: dict[str, tuple[EventEntityLinguisticToken, EventEntityLinguisticToken | None]] = {}
    cursor: EventEntityLinguisticToken = head
    seen: set[str] = set()
    while cursor.token_id not in seen:
        seen.add(cursor.token_id)
        parent_id = cursor.head_token_id
        if parent_id is None:
            break
        parent = by_id[parent_id]
        if (
            parent.lemma.casefold() in REPORTING_PREDICATE_LEMMAS
            and cursor.dependency_relation in COMPLEMENT_RELATIONS
        ):
            candidates[parent.token_id] = (parent, cursor)
        cursor = parent

    for token in sentence_tokens:
        if token.token_id in candidates:
            continue
        if token.lemma.casefold() not in REPORTING_PREDICATE_LEMMAS:
            continue
        if token.head_token_id not in ancestor_ids:
            continue
        if token.dependency_relation not in ADJUNCT_RELATIONS:
            continue
        candidates[token.token_id] = (token, None)

    if not candidates:
        return None, _ReportingCarrierStatus.PREDICATE_MISSING
    if len(candidates) > 1:
        return None, _ReportingCarrierStatus.PREDICATE_AMBIGUOUS

    reporting, complement_child = next(iter(candidates.values()))
    if complement_child is not None:
        complement_ids = _subtree_ids(complement_child.token_id, children)
        carrier_ids = _subtree_ids(reporting.token_id, children) - complement_ids
    else:
        carrier_ids = _subtree_ids(reporting.token_id, children)
        complement_ids = frozenset(token.token_id for token in sentence_tokens) - carrier_ids

    carrier_tokens = tuple(
        token
        for token in tokens
        if token.token_id in carrier_ids
        and token.dependency_relation not in CARRIER_FUNCTION_RELATIONS
    )
    complement_tokens = tuple(
        token
        for token in tokens
        if token.token_id in complement_ids
        and token.dependency_relation not in COMPLEMENT_FUNCTION_RELATIONS
    )
    carrier = source_exact_range(source_text, carrier_tokens, sentence_tokens)
    complement = source_exact_range(source_text, complement_tokens, sentence_tokens)
    if carrier is None or complement is None:
        return None, _ReportingCarrierStatus.COMPLEMENT_MISSING
    return carrier, _ReportingCarrierStatus.COMPLETE


def _modality(dependents: tuple[EventEntityLinguisticToken, ...]) -> EventModality:
    for lemma, modality in _MODAL_MODALITY:
        if any(
            token.part_of_speech == "AUX"
            and token.dependency_relation == "aux"
            and token.lemma.casefold() == lemma
            for token in dependents
        ):
            return modality
    return EventModality.ACTUAL


_COMPLEMENT_CLAUSE_RELATIONS = frozenset(
    {"acl", "acl:relcl", "advcl", "ccomp", "xcomp", "parataxis", "conj", "cc"}
)
_NOMINAL_MODIFIER_RELATIONS = frozenset(
    {"det", "amod", "compound", "flat", "nummod", "punct", "case", "fixed", "nmod", "nmod:poss"}
)
_NOMINAL_LIST_RELATIONS = _NOMINAL_MODIFIER_RELATIONS | {"obl", "appos", "cc", "conj"}


def _nominal_appositive_range(
    *,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    selected: SourceRange,
    complement: EventEntityLinguisticToken,
) -> SourceRange:
    """Validate one nominal description without changing the core object selection."""
    if complement.part_of_speech not in {"NOUN", "PROPN"}:
        raise ObjectComplementUnsupported("The appositive description must have a nominal head.")
    subtree_ids = {complement.token_id}
    pending = [complement.token_id]
    outer_complements: set[str] = set()
    while pending:
        parent_id = pending.pop()
        for token in tokens:
            if token.head_token_id != parent_id:
                continue
            if (
                token.token_id in subtree_ids
                or token.dependency_relation not in _NOMINAL_MODIFIER_RELATIONS
                or token.sentence_id != complement.sentence_id
                or token.part_of_speech in {"VERB", "AUX"}
            ):
                raise ObjectComplementUnsupported(
                    "The nominal description contains unsupported content."
                )
            if token.dependency_relation == "nmod":
                if not any(
                    child.head_token_id == token.token_id and child.dependency_relation == "case"
                    for child in tokens
                ):
                    raise ObjectComplementUnsupported(
                        "A nominal complement requires a case marker."
                    )
                if parent_id == complement.token_id:
                    outer_complements.add(token.token_id)
            subtree_ids.add(token.token_id)
            pending.append(token.token_id)
    if len(outer_complements) > 1:
        raise ObjectComplementUnsupported(
            "The nominal description has competing prepositional complements."
        )
    subtree = [token for token in tokens if token.token_id in subtree_ids]
    start = min(token.start for token in subtree)
    end = max(token.end for token in subtree)
    if start < selected.end or source_text[selected.end : start].strip():
        raise ObjectComplementUnsupported(
            "The nominal description is not contiguous with the object."
        )
    if any(
        token.start < end and start < token.end and token.token_id not in subtree_ids
        for token in tokens
    ):
        raise ObjectComplementUnsupported("The nominal description is disconnected.")
    while end > start and source_text[end - 1] in ",;:":
        end -= 1
    return SourceRange(start=selected.start, end=end, text=source_text[selected.start : end])


def derive_nominal_list_object_completion(
    *,
    event_id: str,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    selected: SourceRange,
    object_head: EventEntityLinguisticToken,
    trigger: EventEntityLinguisticToken,
) -> ObjectContentCompletion | None:
    """Bind one complete nominal-list modifier of the trigger's direct object."""
    if (
        object_head.head_token_id != trigger.token_id
        or object_head.dependency_relation != "obj"
        or object_head.part_of_speech != "NOUN"
        or not trigger.end <= selected.start <= object_head.start < object_head.end <= selected.end
    ):
        return None
    children = children_by_head(tokens)
    modifiers = [
        child
        for child in direct_dependents(object_head, tokens)
        if child.dependency_relation == "nmod" and child.end > selected.end
    ]
    lists = tuple(dependency_subtree(child, children) for child in modifiers)
    if not any(token.dependency_relation in {"cc", "conj"} for branch in lists for token in branch):
        return None
    if (
        len(modifiers) != 1
        or modifiers[0].part_of_speech not in {"NOUN", "PROPN"}
        or sum(
            child.dependency_relation == "case" for child in children.get(modifiers[0].token_id, ())
        )
        != 1
        or trigger.dependency_relation != "root"
        or trigger.part_of_speech != "VERB"
        or any(
            child.dependency_relation in _COMPLEMENT_CLAUSE_RELATIONS
            for child in direct_dependents(trigger, tokens)
        )
    ):
        raise ObjectComplementUnsupported(
            "The nominal list has competing scope or object modifiers."
        )

    (listing,) = lists
    object_tokens = dependency_subtree(object_head, children)
    span = source_exact_range(source_text, object_tokens, tokens)
    if (
        span is None
        or span.start != selected.start
        or span.end <= selected.end
        or source_text[selected.start : selected.end] != selected.text
        or tuple(token for token in object_tokens if token.end > selected.end) != listing
        or listing[0].start < selected.end
        or any(
            left.end > right.start or source_text[left.end : right.start].strip()
            for left, right in pairwise(object_tokens)
        )
    ):
        raise ObjectComplementUnsupported("The nominal list is not a complete, contiguous object.")

    listing_by_id = {token.token_id: token for token in listing}
    nominal = {"NOUN", "PROPN"}
    for token in listing:
        if (
            token.sentence_id != trigger.sentence_id
            or token.dependency_relation not in _NOMINAL_LIST_RELATIONS
            or (token.part_of_speech in {"VERB", "AUX"} and token.dependency_relation != "case")
        ):
            raise ObjectComplementUnsupported("The object list contains non-nominal content.")
        if token.dependency_relation == "conj":
            parent = listing_by_id.get(token.head_token_id or "")
            if (
                token.part_of_speech not in nominal
                or parent is None
                or parent.part_of_speech not in nominal
                or sum(
                    child.dependency_relation == "cc" for child in children.get(token.token_id, ())
                )
                != 1
            ):
                raise ObjectComplementUnsupported(
                    "The object does not have a complete nominal list."
                )
        elif token.dependency_relation == "cc":
            parent = listing_by_id.get(token.head_token_id or "")
            if parent is None or parent.dependency_relation != "conj":
                raise ObjectComplementUnsupported("A list connector has no nominal conjunct.")
    return ObjectContentCompletion(
        event_id=event_id,
        selected_object_range=selected,
        completed_range=span,
    )


def _recipient_action_range(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    trigger_span: tuple[int, int],
    recipient: EventEntityLinguisticToken,
    selected: SourceRange,
) -> SourceRange | None:
    """Extend only an independent, unambiguous direct object through its entire action."""
    trigger = trigger_head_token(*trigger_span, tokens)
    if (
        trigger is None
        or trigger.dependency_relation != "root"
        or trigger.part_of_speech != "VERB"
        or recipient.head_token_id != trigger.token_id
        or recipient.sentence_id != trigger.sentence_id
        or recipient.dependency_relation != "obj"
        or recipient.end != selected.end
    ):
        return None
    # An embedded, modal, coordinated or otherwise qualified predicate needs
    # separate scope handling. Keep the existing hold for these shapes.
    relations = sorted(
        t.dependency_relation
        for t in direct_dependents(trigger, tokens)
        if t.dependency_relation not in {"discourse", "punct"}
    )
    if relations != ["nsubj", "obj", "xcomp"] or _has_coordination(recipient, tokens):
        return None
    actions = _governed_action_subtrees(trigger, tokens)
    if len(actions) != 1:
        return None
    action = sorted(actions[0], key=lambda t: t.start)
    markers = [t for t in action if t.dependency_relation == "mark"]
    if markers != [action[0]] or not source_text[selected.end : action[0].start].isspace():
        return None
    cursor = selected.end
    for token in action:
        if (
            token.start < cursor
            or source_text[cursor : token.start].strip()
            or (
                token.dependency_relation in _COMPLEMENT_CLAUSE_RELATIONS
                and token.head_token_id != trigger.token_id
            )
            or token.dependency_relation in _SUBJECT_DEPENDENCY_RELATIONS
        ):
            return None
        cursor = token.end
    # A following unattached phrase could be a lost restriction on the action.
    if any(
        token.sentence_id == trigger.sentence_id
        and token.start >= cursor
        and token.dependency_relation != "punct"
        for token in tokens
    ):
        return None
    return SourceRange(start=selected.start, end=cursor, text=source_text[selected.start : cursor])


def signing_title_trigger(
    trigger_span: tuple[int, int], tokens: tuple[EventEntityLinguisticToken, ...]
) -> EventEntityLinguisticToken | None:
    """Locate the signing verb whose document title can be reviewed."""
    head = trigger_head_token(*trigger_span, tokens)
    if head is None or head.lemma.casefold() != "sign" or head.part_of_speech != "VERB":
        return None
    return head


def derive_object_title_option(
    *,
    event_id: str,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    selected_object_range: SourceRange,
    trigger_span: tuple[int, int],
) -> ObjectContentCompletion | None:
    """Offer one exact signing-object quote for review, without interpreting its attachment."""
    head = signing_title_trigger(trigger_span, tokens)
    if head is None:
        return None
    children = children_by_head(tokens)
    dependents = children.get(head.token_id, ())
    if _modality(dependents) is not EventModality.ACTUAL:
        return None
    objects = tuple(token for token in dependents if token.dependency_relation == "obj")
    clauses = tuple(token for token in dependents if token.dependency_relation == "advcl")
    if len(objects) != 1 or len(clauses) != 1:
        return None
    sentence = tuple(token for token in tokens if token.sentence_id == head.sentence_id)
    if (
        objects[0].part_of_speech != "NOUN"
        or head.end > selected_object_range.start
        or source_exact_range(source_text, dependency_subtree(objects[0], children), sentence)
        != selected_object_range
    ):
        return None
    (clause,) = clauses
    subtree = dependency_subtree(clause, children)
    words = tuple(token for token in subtree if token.dependency_relation != "punct")
    if (
        not words
        or clause.part_of_speech != "VERB"
        or not (clause.text[0].isupper() and clause.text.casefold().endswith("ing"))
        or any(
            token.token_id != clause.token_id
            and (
                token.part_of_speech in {"VERB", "AUX"}
                or token.dependency_relation.startswith("nsubj")
            )
            for token in words
        )
    ):
        return None
    start, end = min(token.start for token in words), max(token.end for token in words)
    quote = adjacent_quotation(
        source_text=source_text,
        after=selected_object_range.end,
        containing_start=start,
        containing_end=end,
    )
    if quote is None or (
        source_text[quote.start + 1 : start].strip()
        or source_text[end : quote.end - 1].strip()
        or any(token.end > quote.end and token.text != "." for token in sentence)
    ):
        return None
    included = tuple(token for token in sentence if quote.start <= token.start < quote.end)
    if set(included) != set(subtree) or source_exact_range(source_text, subtree, sentence) != quote:
        return None
    first, last = (
        min(included, key=lambda token: token.start),
        max(included, key=lambda token: token.end),
    )
    if (first.start, first.end, last.start, last.end) != (
        quote.start,
        quote.start + 1,
        quote.end - 1,
        quote.end,
    ):
        return None
    return ObjectContentCompletion(
        event_id=event_id,
        selected_object_range=selected_object_range,
        completed_range=SourceRange(
            start=selected_object_range.start,
            end=quote.end,
            text=source_text[selected_object_range.start : quote.end],
        ),
        quoted_title=quote,
    )


def derive_object_content_completion(
    *,
    event_id: str,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    selected_object_range: SourceRange,
    trigger_span: tuple[int, int] | None = None,
) -> ObjectContentCompletion | None:
    """Return one Source-bound noun completion or trigger-governed action.

    The object head keeps its selection. A single ``acl`` or nominal ``appos`` dependent
    contributes one contiguous complement. With a trigger, a direct recipient
    may instead extend through one complete action. Unrepresented actions
    remain subject to the independent predicate-complement hold.
    """
    if (
        not 0 <= selected_object_range.start < selected_object_range.end <= len(source_text)
        or source_text[selected_object_range.start : selected_object_range.end]
        != selected_object_range.text
    ):
        raise ValueError("Object completion range disagrees with source text.")
    for token in tokens:
        if (
            not 0 <= token.start < token.end <= len(source_text)
            or source_text[token.start : token.end] != token.text
        ):
            raise ValueError("Object completion token disagrees with source text.")
    inside = [
        token
        for token in tokens
        if selected_object_range.start <= token.start and token.end <= selected_object_range.end
    ]
    inside_ids = {token.token_id for token in inside}
    head = next((token for token in inside if token.head_token_id not in inside_ids), None)
    if head is None:
        return None
    complements = [
        token
        for token in tokens
        if token.head_token_id == head.token_id and token.dependency_relation in {"acl", "appos"}
    ]
    if not complements:
        if trigger_span is None:
            return None
        completed = _recipient_action_range(
            source_text, tokens, trigger_span, head, selected_object_range
        )
        if completed is None:
            trigger = trigger_head_token(*trigger_span, tokens)
            if trigger is None:
                return None
            return derive_nominal_list_object_completion(
                event_id=event_id,
                source_text=source_text,
                tokens=tokens,
                selected=selected_object_range,
                object_head=head,
                trigger=trigger,
            )
        return ObjectContentCompletion(
            event_id=event_id,
            selected_object_range=selected_object_range,
            completed_range=completed,
        )
    if len(complements) > 1:
        raise ObjectComplementUnsupported("The object head has more than one content complement.")
    complement = complements[0]
    if complement.dependency_relation == "appos":
        return ObjectContentCompletion(
            event_id=event_id,
            selected_object_range=selected_object_range,
            completed_range=_nominal_appositive_range(
                source_text=source_text,
                tokens=tokens,
                selected=selected_object_range,
                complement=complement,
            ),
        )
    children = children_by_head(tokens)
    completed_end = complement.end
    pending = [complement.token_id]
    visited_heads: set[str] = set()
    while pending:
        parent_id = pending.pop()
        if parent_id in visited_heads:
            continue
        visited_heads.add(parent_id)
        for token in children.get(parent_id, ()):
            if token.token_id == complement.token_id and token == complement:
                continue
            if token.dependency_relation in _COMPLEMENT_CLAUSE_RELATIONS:
                raise ObjectComplementUnsupported(
                    "The participial complement governs a further clause or coordination."
                )
            completed_end = max(completed_end, token.end)
            pending.append(token.token_id)
    gap = source_text[selected_object_range.end : complement.start]
    if gap.strip():
        raise ObjectComplementUnsupported(
            "The participial complement is not contiguous with the object phrase."
        )
    while completed_end > selected_object_range.end and source_text[completed_end - 1] in ",;:":
        completed_end -= 1
    if completed_end <= selected_object_range.end:
        raise ValueError("The participial complement does not extend the object phrase.")
    completed_text = source_text[selected_object_range.start : completed_end]
    return ObjectContentCompletion(
        event_id=event_id,
        selected_object_range=selected_object_range,
        completed_range=SourceRange(
            start=selected_object_range.start, end=completed_end, text=completed_text
        ),
    )


def _derive_attribution(
    source_text: str,
    head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
    exact_arguments: ExactArgumentInterpretation | None,
    entities: tuple[DecontextualizationEntityRef, ...],
) -> DecontextualizedAttribution | None:
    carrier, carrier_status = _reporting_carrier(source_text, head, tokens)
    continued = None
    if carrier_status is _ReportingCarrierStatus.PREDICATE_MISSING:
        continued = (
            exact_arguments.continued_attribution
            if exact_arguments is not None
            else continued_quotation_attribution(
                source_text=source_text,
                event_head=head,
                tokens=tokens,
            )
        )
        if continued is not None:
            carrier = continued.carrier
            carrier_status = _ReportingCarrierStatus.COMPLETE
    if carrier_status is _ReportingCarrierStatus.PREDICATE_MISSING:
        return DecontextualizedAttribution(kind=DecontextualizationAttributionKind.SOURCE_NARRATOR)
    if carrier_status is not _ReportingCarrierStatus.COMPLETE:
        return None

    assert carrier is not None
    if continued is None:
        reporter = _resolve_entity(carrier, entities)
    else:
        # The carrier can contain other entities beside the exact speaker.
        reporters = {
            entity.entity_id
            for entity in entities
            if continued.speaker in entity.accepted_source_occurrences
        }
        reporter = next(iter(reporters)) if len(reporters) == 1 else None
    if reporter is None:
        return None
    return DecontextualizedAttribution(
        kind=DecontextualizationAttributionKind.TARGETED,
        exact_carrier=carrier,
        reporter_ref=reporter,
    )


def _independent_additive_report(
    source_text: str,
    head: EventEntityLinguisticToken,
    coordinator: EventEntityLinguisticToken,
    sentence: tuple[EventEntityLinguisticToken, ...],
) -> bool:
    """Prove the supported copular statement, closed characterization, then additive action."""
    by_id = {t.token_id: t for t in sentence}
    children = children_by_head(sentence)
    prior = tuple(t for t in sentence if t.start < coordinator.start)
    roots = tuple(t for t in prior if t.dependency_relation == "root")
    reports = tuple(t for t in prior if t.lemma.casefold() == "call" and t.part_of_speech == "VERB")
    if len(roots) != 1 or len(reports) != 1:
        return False
    root, report = roots[0], reports[0]
    if (
        root.part_of_speech != "ADJ"
        or report.dependency_relation != "conj"
        or report.head_token_id != root.token_id
        or by_id.get(head.head_token_id or "") not in (root, report)
    ):
        return False

    def args(token: EventEntityLinguisticToken) -> tuple[EventEntityLinguisticToken, ...]:
        return tuple(t for t in direct_dependents(token, sentence) if t != head and t != report)

    def single(
        items: tuple[EventEntityLinguisticToken, ...], relation: str
    ) -> EventEntityLinguisticToken | None:
        found = tuple(t for t in items if t.dependency_relation == relation)
        return found[0] if len(found) == 1 else None

    root_args = tuple(t for t in args(root) if t.dependency_relation != "punct")
    root_subject, cop, location = (single(root_args, rel) for rel in ("nsubj", "cop", "obl"))
    report_args = tuple(t for t in args(report) if t.dependency_relation != "punct")
    report_subject, report_object, complement, contrast = (
        single(report_args, rel) for rel in ("nsubj", "obj", "xcomp", "cc")
    )
    if (
        len(root_args) != 3
        or root_subject is None
        or cop is None
        or location is None
        or cop.text.casefold() not in {"is", "are", "was", "were"}
        or len(report_args) != 4
        or report_subject is None
        or report_object is None
        or complement is None
        or contrast is None
        or contrast.text.casefold() != "but"
        or not root_subject.start
        < cop.start
        < root.start
        < location.start
        < contrast.start
        < report_subject.start
        < report.start
        < report_object.start
        < complement.start
        < coordinator.start
    ):
        return False
    location_parts = dependency_subtree(location, children)
    if sum(
        t.dependency_relation == "case" and t.text.casefold() == "at" for t in location_parts
    ) != 1 or any(
        t.dependency_relation not in {"obl", "case", "compound", "flat", "det"}
        for t in location_parts
    ):
        return False
    for nominal in (root_subject, report_subject, report_object):
        if nominal.part_of_speech not in {"NOUN", "PROPN"} or any(
            t != nominal and t.dependency_relation not in {"det", "compound", "flat", "amod"}
            for t in dependency_subtree(nominal, children)
        ):
            return False
    covered = {root.token_id, cop.token_id, report.token_id, contrast.token_id}
    for branch in (root_subject, location, report_subject, report_object, complement):
        covered.update(t.token_id for t in dependency_subtree(branch, children))
    return all(
        t.token_id in covered or t.text == "," for t in prior
    ) and closed_characterization_before(source_text, complement, coordinator, sentence)


def has_source_subject_report_scope(
    source_text: str,
    head: EventEntityLinguisticToken,
    subject: EventEntityLinguisticToken,
    object_range: SourceRange,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> bool:
    """Prove a plain direct report before offering an explicit source-local Actor."""
    sentence = tuple(t for t in tokens if t.sentence_id == head.sentence_id)
    if has_quotation_delimiter(source_text[: min(t.start for t in sentence)]):
        return False
    dependents = direct_dependents(head, sentence)
    args = tuple(t for t in dependents if t.dependency_relation not in {"cc", "punct"})
    objects = tuple(t for t in args if t.dependency_relation == "obj")
    if (
        len(args) != 2
        or subject not in args
        or len(objects) != 1
        or not source_text[subject.end : head.start].isspace()
        or not source_text[head.end : object_range.start].isspace()
    ):
        return False
    obj = objects[0]
    children = children_by_head(sentence)
    object_tokens = dependency_subtree(obj, children)
    next_sentence = min(
        (
            t.start
            for t in tokens
            if t.start >= object_range.end and t.sentence_id != head.sentence_id
        ),
        default=len(source_text),
    )
    if (
        obj.part_of_speech not in {"NOUN", "PROPN"}
        or any(
            t.dependency_relation not in {"obj", "det", "amod", "compound", "flat", "nummod"}
            for t in object_tokens
        )
        or source_exact_range(source_text, object_tokens, sentence) != object_range
        or source_text[object_range.end : next_sentence].strip() not in {"", "."}
        or has_quotation_delimiter(source_text[subject.start : object_range.end])
    ):
        return False
    coordinators = tuple(t for t in dependents if t.dependency_relation == "cc")
    if head.dependency_relation == "root":
        prior = max(
            (t.end for t in tokens if t.end <= subject.start and t.sentence_id != head.sentence_id),
            default=0,
        )
        if (
            coordinators
            or any(t.start < subject.start for t in sentence)
            or source_text[prior : subject.start].strip()
        ):
            return False
    elif head.dependency_relation == "conj" and len(coordinators) == 1:
        coordinator = coordinators[0]
        if (
            coordinator.text.casefold() != "and"
            or not coordinator.end <= subject.start
            or not source_text[coordinator.end : subject.start].isspace()
            or not _independent_additive_report(source_text, head, coordinator, sentence)
        ):
            return False
    else:
        return False
    attribution = _derive_attribution(source_text, head, tokens, None, ())
    return (
        attribution is not None
        and attribution.kind is DecontextualizationAttributionKind.SOURCE_NARRATOR
    )


def build_decontextualized_proposition(
    *,
    event_id: str,
    source_text: str,
    source_text_sha256: str,
    inventory: ConstituentCandidateInventory,
    answer: ConstituentSelectionAnswer,
    trigger_head_start: int,
    trigger_head_end: int,
    tokens: tuple[EventEntityLinguisticToken, ...],
    entities: tuple[DecontextualizationEntityRef, ...],
    subject_value_authorizations: tuple[DecontextualizationExclusion, ...] = (),
    reviewed_quotation: ReviewedQuotedSubject | None = None,
    reviewed_reporting_origin: ReviewedReportingOrigin | None = None,
    object_completion: ObjectContentCompletion | None = None,
    reviewed_subject_ids: tuple[str, ...] = (),
    reviewed_predicate_phrase: str | None = None,
    reviewed_recipient_id: str | None = None,
) -> DecontextualizedProposition:
    """Compose one Event's decontextualized proposition or a typed hold.

    The composer derives only from the frozen selection, the pinned dependency tree,
    and the connection Gold entity references. It never reads a model answer for the
    relation label, never invents a subject/object/reporter, and never writes state.
    """
    if inventory.event_id != event_id or answer.event_id != event_id:
        raise ValueError("Decontextualization inputs reference inconsistent Events.")
    if hashlib.sha256(source_text.encode()).hexdigest() != source_text_sha256:
        raise ValueError("Decontextualization source digest drifted from its text.")
    if inventory.source_text_sha256 != source_text_sha256:
        raise ValueError("Decontextualization inventory digest drifted from its source text.")
    if inventory.unrepresented_governed_quotation:
        return _held(
            event_id,
            source_text_sha256,
            DecontextualizationHoldReason.UNREPRESENTED_GOVERNED_QUOTATION,
        )
    if reviewed_quotation is not None:
        subject_value_authorizations = (reviewed_quotation.subject_authorization,)
    _validate_subject_value_authorizations(subject_value_authorizations, source_text)

    if answer.status is ConstituentSelectionStatus.REJECTED:
        return _held(event_id, source_text_sha256, DecontextualizationHoldReason.SELECTION_REJECTED)
    if answer.status is ConstituentSelectionStatus.NONE:
        return _held(event_id, source_text_sha256, DecontextualizationHoldReason.SELECTION_EMPTY)

    selected = _selected_constituents(answer, inventory)
    for item in selected:
        exact = source_text[item.constituent_range.start : item.constituent_range.end]
        if exact != item.constituent_range.text:
            return _held(
                event_id,
                source_text_sha256,
                DecontextualizationHoldReason.SOURCE_OFFSET_DRIFT,
            )

    head = trigger_head_token(trigger_head_start, trigger_head_end, tokens)
    if head is None:
        return _held(
            event_id,
            source_text_sha256,
            DecontextualizationHoldReason.TRIGGER_HEAD_UNRESOLVED,
        )

    exact_arguments = inventory.exact_arguments
    if exact_arguments is not None and exact_arguments.predicate_head_token_id != head.token_id:
        raise ValueError("Stored exact arguments belong to another predicate head.")
    relation_label = (
        head.lemma.casefold() if exact_arguments is None else exact_arguments.relation_label
    )
    relation_range = (
        SourceRange(start=head.start, end=head.end, text=source_text[head.start : head.end])
        if exact_arguments is None
        else exact_arguments.relation_range
    )
    dependents = direct_dependents(head, tokens)

    object_dependents = tuple(
        token for token in dependents if token.dependency_relation in _OBJECT_DEPENDENCY_RELATIONS
    )
    copula_dependents = tuple(token for token in dependents if token.dependency_relation == "cop")
    is_copular = bool(copula_dependents) and not object_dependents

    try:
        arguments = derive_trigger_arguments(
            review_recipient=reviewed_recipient_id is not None,
            exact_arguments=exact_arguments,
            event_id=event_id,
            source_text=source_text,
            tokens=tokens,
            trigger_head_start=trigger_head_start,
            trigger_head_end=trigger_head_end,
        )
    except TriggerTimeUnsupported:
        return _held(
            event_id, source_text_sha256, DecontextualizationHoldReason.UNSUPPORTED_TIME_PLACE
        )
    prepositional = arguments.prepositional

    subject_dependents = tuple(
        token for token in dependents if token.dependency_relation in _SUBJECT_DEPENDENCY_RELATIONS
    )
    if exact_arguments is not None:
        subject_dependents = (
            next(
                token for token in tokens if token.token_id == exact_arguments.subject_head_token_id
            ),
        )
    elif prepositional is not None:
        subject_dependents = (
            next(
                token for token in tokens if token.token_id == prepositional.subject_head_token_id
            ),
        )
    bound = arguments.bound
    if bound is not None:
        # Recheck the frozen answer before resolving any identity. A wider
        # selection could incorrectly give the first verb's object this role.
        ranges = tuple(item.constituent_range for item in selected)
        if ranges != (bound.subject_range, bound.object_range):
            reason = (
                DecontextualizationHoldReason.NOMINAL_ARGUMENT_MISMATCH
                if isinstance(bound, NominalPredicate)
                else DecontextualizationHoldReason.UNSUPPORTED_COORDINATION
            )
            return _held(event_id, source_text_sha256, reason)
        subject_dependents = (bound.subject,)
    recipient = None
    if isinstance(bound, RecipientArguments):
        if (
            reviewed_recipient_id is None
            or _resolve_entity(bound.name, entities, name=bound.name) != reviewed_recipient_id
        ):
            return _held(
                event_id, source_text_sha256, DecontextualizationHoldReason.RECIPIENT_UNAVAILABLE
            )
        recipient = bound.name
        relation_range = SourceRange(
            start=bound.verb.start, end=bound.verb.end, text=bound.verb.text
        )
    elif reviewed_recipient_id is not None:
        raise ValueError("The reviewed recipient is no longer supported.")
    group = None
    if reviewed_subject_ids:
        group = explicit_subject_group(source_text, head, tokens)
        if group is None or len(group.members) != len(reviewed_subject_ids):
            return _held(
                event_id, source_text_sha256, DecontextualizationHoldReason.UNSUPPORTED_COORDINATION
            )
    elif subject_dependents and _has_coordination(subject_dependents[0], tokens):
        return _held(
            event_id, source_text_sha256, DecontextualizationHoldReason.UNSUPPORTED_COORDINATION
        )
    if not subject_dependents:
        return _held(
            event_id,
            source_text_sha256,
            DecontextualizationHoldReason.SUBJECT_UNAVAILABLE,
        )
    subject_token = subject_dependents[0]
    subject_constituent = _maximal_constituent(subject_token, head, selected)
    if subject_constituent is None:
        return _held(
            event_id,
            source_text_sha256,
            DecontextualizationHoldReason.SUBJECT_UNAVAILABLE,
        )
    if group is not None:
        selected_ranges = tuple(item.constituent_range for item in selected)
        covered = group.phrase in selected_ranges or all(
            member.phrase in selected_ranges for member in group.members
        )
        if not covered or len(set(reviewed_subject_ids)) != len(group.members):
            return _held(
                event_id, source_text_sha256, DecontextualizationHoldReason.UNSUPPORTED_COORDINATION
            )
        for member, expected in zip(group.members, reviewed_subject_ids, strict=True):
            found = {
                entity.entity_id
                for entity in entities
                for occurrence in entity.accepted_source_occurrences
                if member.matches(occurrence.start, occurrence.end)
            }
            if found != {expected}:
                return _held(
                    event_id, source_text_sha256, DecontextualizationHoldReason.SUBJECT_UNAVAILABLE
                )
        subject_role = DecontextualizedRole(
            role=DecontextualizationRoleKind.SUBJECT,
            exact_fragment=group.phrase,
            subject_value=group.phrase.text,
            participant_refs=reviewed_subject_ids,
        )
    else:
        subject_entity = _resolve_entity(
            subject_constituent.constituent_range,
            entities,
            name=name_after_subject_title(subject_constituent.constituent_range, tokens),
        )
        if subject_entity is not None:
            subject_role = DecontextualizedRole(
                role=DecontextualizationRoleKind.SUBJECT,
                exact_fragment=subject_constituent.constituent_range,
                entity_ref=subject_entity,
            )
        elif _subject_value_authorized(
            subject_constituent.constituent_range, subject_value_authorizations
        ):
            subject_role = DecontextualizedRole(
                role=DecontextualizationRoleKind.SUBJECT,
                exact_fragment=subject_constituent.constituent_range,
                subject_value=subject_constituent.constituent_range.text,
            )
        else:
            return _held(
                event_id,
                source_text_sha256,
                DecontextualizationHoldReason.SUBJECT_UNAVAILABLE,
            )

    object_role: DecontextualizedRole | None = None
    clause = None
    pair = None
    phrase = None
    if exact_arguments is not None:
        object_role = DecontextualizedRole(
            role=DecontextualizationRoleKind.OBJECT,
            exact_fragment=exact_arguments.object,
            object_value=exact_arguments.object.text,
        )
    else:
        try:
            clause = derive_clause_content(
                source_text=source_text,
                tokens=tokens,
                trigger_span=(trigger_head_start, trigger_head_end),
                relative_time_clause_head_id=arguments.relative_time_clause_head_id,
            )
        except ObjectComplementUnsupported:
            return _held(
                event_id,
                source_text_sha256,
                DecontextualizationHoldReason.OBJECT_COMPLEMENT_UNSUPPORTED,
            )
        pair = arguments.partners
        phrase = pair.phrase if pair is not None else clause.phrase if clause else None
        if bound is not None:
            phrase = bound.object_range
    if object_role is None and phrase is not None:
        # A resolved name inside a phrase cannot stand for its full content.
        object_role = DecontextualizedRole(
            role=DecontextualizationRoleKind.OBJECT,
            exact_fragment=phrase,
            object_value=phrase.text,
            partners=pair.names if pair is not None else None,
            action_verb=clause.action_verb if clause else None,
        )
    elif object_role is None and is_copular:
        copula = copula_dependents[0]
        relation_label = copula.text.casefold()
        relation_range = SourceRange(
            start=copula.start, end=copula.end, text=source_text[copula.start : copula.end]
        )
        object_role = DecontextualizedRole(
            role=DecontextualizationRoleKind.OBJECT,
            exact_fragment=SourceRange(
                start=head.start, end=head.end, text=source_text[head.start : head.end]
            ),
            object_value=source_text[head.start : head.end],
        )
    elif object_role is None and object_dependents:
        object_token = object_dependents[0]
        if _has_coordination(object_token, tokens):
            return _held(
                event_id,
                source_text_sha256,
                DecontextualizationHoldReason.UNSUPPORTED_COORDINATION,
            )
        object_constituent = _maximal_constituent(object_token, head, selected)
        if object_constituent is not None:
            fragment = object_constituent.constituent_range
            # The completion requirement is decided before role dispatch, so an
            # entity-backed object cannot bypass a required complement.
            try:
                required_completion = derive_object_content_completion(
                    event_id=event_id,
                    source_text=source_text,
                    tokens=tokens,
                    selected_object_range=fragment,
                    trigger_span=(trigger_head_start, trigger_head_end),
                )
            except ObjectComplementUnsupported:
                return _held(
                    event_id,
                    source_text_sha256,
                    DecontextualizationHoldReason.OBJECT_COMPLEMENT_UNSUPPORTED,
                )
            if object_completion is not None and object_completion.quoted_title is not None:
                if required_completion is not None:
                    raise ValueError(
                        "A reviewed title cannot replace an existing object complement."
                    )
                required_completion = derive_object_title_option(
                    event_id=event_id,
                    source_text=source_text,
                    tokens=tokens,
                    selected_object_range=fragment,
                    trigger_span=(trigger_head_start, trigger_head_end),
                )
                if object_completion != required_completion:
                    raise ValueError("The reviewed title no longer matches this Event.")
            if required_completion is not None and object_completion is None:
                return _held(
                    event_id,
                    source_text_sha256,
                    DecontextualizationHoldReason.OBJECT_COMPLEMENT_MISSING,
                )
            if required_completion is None and object_completion is not None:
                raise ValueError("Object completion supplied for an object that requires none.")
            if object_completion is not None:
                if object_completion.event_id != event_id:
                    raise ValueError("Object completion belongs to another Event.")
                if object_completion.selected_object_range != fragment:
                    raise ValueError("Object completion does not match the selected object phrase.")
                if (
                    required_completion is None
                    or required_completion.completed_range != object_completion.completed_range
                ):
                    raise ValueError("Object completion does not match its permitted derivation.")
            object_entity = _resolve_entity(fragment, entities)
            if object_entity is not None:
                if required_completion is not None:
                    return _held(
                        event_id,
                        source_text_sha256,
                        DecontextualizationHoldReason.OBJECT_COMPLEMENT_UNSUPPORTED,
                    )
                object_role = DecontextualizedRole(
                    role=DecontextualizationRoleKind.OBJECT,
                    exact_fragment=fragment,
                    entity_ref=object_entity,
                )
            else:
                if required_completion is not None:
                    fragment = required_completion.completed_range
                object_role = DecontextualizedRole(
                    role=DecontextualizationRoleKind.OBJECT,
                    exact_fragment=fragment,
                    object_value=fragment.text,
                )

    # A direct object can name only the recipient of an action the trigger
    # governs as an open clausal complement. Representing that object alone would
    # drop the permitted action and its limit, so hold instead. An indirect
    # object alone keeps its existing composition behavior.
    direct_object_selected = exact_arguments is None and (
        bool(object_dependents) and object_dependents[0].dependency_relation == "obj"
    )
    if (
        direct_object_selected
        and object_role is not None
        and derive_unrepresented_governed_actions(
            source_text=source_text,
            tokens=tokens,
            trigger_head_start=trigger_head_start,
            trigger_head_end=trigger_head_end,
            represented_ranges=(subject_role.exact_fragment, object_role.exact_fragment),
        )
    ):
        return _held(
            event_id,
            source_text_sha256,
            DecontextualizationHoldReason.UNSUPPORTED_PREDICATE_COMPLEMENT,
        )

    polarity = (
        EventPolarity.NEGATED
        if any(
            token.dependency_relation == "neg"
            or (
                token.dependency_relation == "advmod" and token.lemma.casefold() in _NEGATION_LEMMAS
            )
            for token in dependents
        )
        else EventPolarity.AFFIRMED
    )
    modality = _modality(dependents)

    if reviewed_reporting_origin is not None:
        scope = reviewed_reporting_origin
        sentence = tuple(t for t in tokens if t.sentence_id == head.sentence_id)
        reporter = fronted_reporting_carrier(
            source_text,
            head,
            direct_dependents(head, sentence),
            children_by_head(sentence),
            sentence,
        )
        if (
            reviewed_quotation is not None
            or reporter is None
            or reporter[1] != scope.carrier
            or (reporter[0].start, reporter[0].end, reporter[0].text)
            != (scope.origin.start, scope.origin.end, scope.origin.text)
            or source_text[scope.governed_clause.start : scope.governed_clause.end]
            != scope.governed_clause.text
            or subject_role.subject_value is None
            or subject_role.exact_fragment.start != scope.governed_clause.start
            or object_role is None
            or object_role.exact_fragment.end > scope.governed_clause.end
            or _reporting_carrier(source_text, head, tokens)[1]
            is not _ReportingCarrierStatus.PREDICATE_MISSING
        ):
            return _held(
                event_id, source_text_sha256, DecontextualizationHoldReason.ATTRIBUTION_AMBIGUOUS
            )
        attribution = DecontextualizedAttribution(
            kind=DecontextualizationAttributionKind.TARGETED,
            exact_carrier=scope.carrier,
            reporter_ref=scope.identity_id,
        )
    elif reviewed_quotation is None:
        attribution = _derive_attribution(source_text, head, tokens, exact_arguments, entities)
    else:
        attribution = DecontextualizedAttribution(
            kind=DecontextualizationAttributionKind.TARGETED,
            exact_carrier=reviewed_quotation.carrier,
            reporter_ref=reviewed_quotation.reporter.identity_id,
        )
    if attribution is None:
        return _held(
            event_id, source_text_sha256, DecontextualizationHoldReason.ATTRIBUTION_AMBIGUOUS
        )

    phrase = bound.predicate_phrase if isinstance(bound, NominalPredicate) else None
    if reviewed_predicate_phrase is not None:
        if object_role is None or object_role.entity_ref is not None or phrase is not None:
            return _held(
                event_id,
                source_text_sha256,
                DecontextualizationHoldReason.UNSUPPORTED_PREDICATE_COMPLEMENT,
            )
        fragment = object_role.exact_fragment
        phrase = complete_action_candidate(
            source_text, head, tokens, (fragment.start, fragment.end)
        )
        if phrase is None or phrase.text != reviewed_predicate_phrase:
            return _held(
                event_id,
                source_text_sha256,
                DecontextualizationHoldReason.UNSUPPORTED_PREDICATE_COMPLEMENT,
            )
        object_role = None

    return DecontextualizedProposition(
        event_id=event_id,
        source_text_sha256=source_text_sha256,
        relation_label=relation_label,
        relation_range=relation_range,
        predicate_phrase=phrase,
        recipient=recipient,
        subject=subject_role,
        object=object_role,
        polarity=polarity,
        modality=modality,
        attribution=attribution,
        adjunct_qualifier=arguments.time,
        status=DecontextualizationStatus.PROPOSITION,
    )


def build_decontextualization_census(
    *,
    partition_role: Literal["development", "validation"],
    event_ids: tuple[str, ...],
    propositions: Mapping[str, DecontextualizedProposition],
) -> DecontextualizationCensus:
    """Score one partition's composed and held Events with hold-reason counts."""
    composed_count = 0
    held_count = 0
    reason_counts: dict[str, int] = {}
    for event_id in event_ids:
        proposition = propositions[event_id]
        if proposition.event_id != event_id:
            raise ValueError("Decontextualization census encountered an Event ID mismatch.")
        if proposition.status is DecontextualizationStatus.PROPOSITION:
            composed_count += 1
        else:
            held_count += 1
            assert proposition.hold_reason is not None
            reason_counts[proposition.hold_reason.value] = (
                reason_counts.get(proposition.hold_reason.value, 0) + 1
            )
    return DecontextualizationCensus(
        partition_role=partition_role,
        event_count=len(event_ids),
        composed_count=composed_count,
        held_count=held_count,
        hold_reason_counts=reason_counts,
    )


def build_decontextualization_report(
    *,
    development: DecontextualizationCensus,
    validation: DecontextualizationCensus,
) -> DecontextualizationReport:
    """Assemble and seal the complete R4 report."""
    draft = DecontextualizationReport.model_construct(
        development=development,
        validation=validation,
        model_execution_count=0,
        canonical_write_count=0,
        proposed_change_count=0,
        result_fingerprint="0" * 64,
    )
    return DecontextualizationReport(
        **draft.model_dump(exclude={"result_fingerprint"}),
        result_fingerprint=decontextualization_report_fingerprint(draft),
    )
