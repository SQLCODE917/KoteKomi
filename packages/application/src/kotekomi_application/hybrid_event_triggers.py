"""Source-bound Event trigger contracts and deterministic candidate selection."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal, Self, cast

from kotekomi_domain.models import JsonValue
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.context_planning import SourceSegment, derive_source_copy_view
from kotekomi_application.event_entity_connections import (
    EventEntityLinguisticToken,
    event_entity_linguistic_evidence_from_trace,
)
from kotekomi_application.extraction_stage_trace import (
    ExtractionStageStatus,
    ExtractionStageTrace,
    validate_extraction_stage_trace_chain,
)
from kotekomi_application.hybrid_event_trigger_model_output import EventHeadAnswerValue
from kotekomi_application.linguistic_analysis import (
    LinguisticAnalysis,
    LinguisticToken,
    UniversalPartOfSpeech,
)
from kotekomi_application.nominalization_analysis import NominalizationAnalysis
from kotekomi_application.source_occurrences import SourceOccurrence, source_occurrences
from kotekomi_application.source_ranges import SourceRange

HYBRID_EVENT_TRIGGER_POLICY_ID = "hybrid_event_trigger_v19"
TRIGGER_RECONCILIATION_POLICY_ID = "routed_event_judgment_v5"
EVENT_SUPPORT_VERBS = frozenset(
    {"conduct", "do", "express", "give", "hold", "make", "perform", "reach", "take"}
)
EVENT_HEAD_CANDIDATE_POLICY_ID = "stanza_verb_qanom_noun_v1"
QANOM_CANDIDATE_THRESHOLD = 0.45
_NON_PREDICATE_VERB_DEPENDENCIES = frozenset({"amod", "case"})
_EXPRESSION_BOUNDARY_PUNCTUATION = frozenset({",", ";", ":", ".", "!", "?"})
_SHA256 = r"^[a-f0-9]{64}$"
_OPEN_LABEL = r"^[a-z][a-z0-9]*(?:_[a-z0-9]+){0,3}$"


class HybridEventTriggerStatus(StrEnum):
    """Terminal status for one trigger Preview."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    BLOCKED = "blocked"


class TriggerDecisionDispositionValue(StrEnum):
    """Deterministic outcome for one source-bound final decision."""

    ACCEPTED = "accepted"
    REJECTED = "rejected"


class EventHeadCandidateDispositionValue(StrEnum):
    """Deterministic inclusion result for one SourceOccurrence."""

    INCLUDED = "included"
    EXCLUDED = "excluded"
    UNMAPPED = "unmapped"


class EventSemanticRoute(StrEnum):
    """One bounded semantic question used by the event-routing policy."""

    VERB_ROLE = "verb_role"
    VERB_SIMILARITY = "verb_similarity"
    NOUN_INVENTORY = "noun_inventory"
    NOUN_DEPENDENT_KIND = "noun_dependent_kind"
    NOUN_MEDIA_ARTIFACT = "noun_media_artifact"
    NOUN_GOVERNOR_DISTINCT = "noun_governor_distinct"
    NOUN_REACTION = "noun_reaction"
    NOUN_STANDING = "noun_standing"


class EventRoutingAnswerValue(StrEnum):
    """Finite model-visible answers, interpreted only with their route."""

    EVENT = "E"
    STANDING = "S"
    HELPER = "H"
    YES = "Y"
    NO = "N"


class EventHeadCandidate(BaseModel):
    """One exact SourceOccurrence selected by the pinned candidate policy."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    occurrence_id: Annotated[str, Field(pattern=r"^o[1-9][0-9]*$")]
    text: Annotated[str, Field(min_length=1)]
    start: Annotated[int, Field(ge=0)]
    end: Annotated[int, Field(gt=0)]
    linguistic_token_id: Annotated[str, Field(pattern=r"^t[1-9][0-9]*$")]
    sentence_id: Annotated[str, Field(pattern=r"^s[1-9][0-9]*$")]
    lemma: Annotated[str, Field(min_length=1)]
    part_of_speech: UniversalPartOfSpeech
    dependency_relation: Annotated[str, Field(min_length=1)]
    dependency_head_token_id: Annotated[str, Field(pattern=r"^t[1-9][0-9]*$")] | None
    lexical_nominalization_candidate: bool | None = None
    nominalization_probability: Annotated[float, Field(ge=0.0, le=1.0)] | None = None

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if self.end <= self.start or self.end - self.start != len(self.text):
            raise ValueError("EventHeadCandidate range does not match its text.")
        if self.part_of_speech not in {
            UniversalPartOfSpeech.NOUN,
            UniversalPartOfSpeech.VERB,
        }:
            raise ValueError("EventHeadCandidate requires a predicate part of speech.")
        has_nominal_evidence = self.lexical_nominalization_candidate is not None
        if has_nominal_evidence != (self.nominalization_probability is not None):
            raise ValueError("EventHeadCandidate nominal evidence must be complete.")
        if (self.part_of_speech is UniversalPartOfSpeech.NOUN) != has_nominal_evidence:
            raise ValueError("Only a noun EventHeadCandidate requires QANom evidence.")
        return self


class EventHeadCandidateDisposition(BaseModel):
    """Auditable candidate-policy result for one SourceOccurrence."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    occurrence_id: Annotated[str, Field(pattern=r"^o[1-9][0-9]*$")]
    disposition: EventHeadCandidateDispositionValue
    reason_code: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
    linguistic_token_id: Annotated[str, Field(pattern=r"^t[1-9][0-9]*$")] | None = None
    part_of_speech: UniversalPartOfSpeech | None = None

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        has_annotation = self.linguistic_token_id is not None
        if has_annotation != (self.part_of_speech is not None):
            raise ValueError("Candidate disposition linguistic annotation must be complete.")
        if self.disposition is EventHeadCandidateDispositionValue.UNMAPPED and has_annotation:
            raise ValueError("An unmapped candidate disposition has no linguistic annotation.")
        if (
            self.disposition is not EventHeadCandidateDispositionValue.UNMAPPED
            and not has_annotation
        ):
            raise ValueError("A mapped candidate disposition requires linguistic annotation.")
        return self


class EventHeadCandidateSelection(BaseModel):
    """Complete candidate policy result for one SourceOccurrence catalog."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    policy_id: Literal["stanza_verb_qanom_noun_v1"] = EVENT_HEAD_CANDIDATE_POLICY_ID
    candidates: tuple[EventHeadCandidate, ...]
    dispositions: tuple[EventHeadCandidateDisposition, ...]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        disposition_ids = tuple(item.occurrence_id for item in self.dispositions)
        if len(set(disposition_ids)) != len(disposition_ids):
            raise ValueError("Candidate selection repeats a SourceOccurrence disposition.")
        included_ids = tuple(
            item.occurrence_id
            for item in self.dispositions
            if item.disposition is EventHeadCandidateDispositionValue.INCLUDED
        )
        if tuple(item.occurrence_id for item in self.candidates) != included_ids:
            raise ValueError("Candidate selection does not match its included dispositions.")
        return self


class EventRoutingJudgment(BaseModel):
    """One validated bounded answer bound to KoteKomi-owned source evidence."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    occurrence_id: Annotated[str, Field(pattern=r"^o[1-9][0-9]*$")]
    route: EventSemanticRoute
    answer: EventRoutingAnswerValue
    extraction_task_id: Annotated[str, Field(min_length=1)]
    model_run_id: Annotated[str, Field(min_length=1)]

    @model_validator(mode="after")
    def validate_answer_for_route(self) -> Self:
        if self.route is EventSemanticRoute.VERB_ROLE:
            allowed = {
                EventRoutingAnswerValue.EVENT,
                EventRoutingAnswerValue.STANDING,
                EventRoutingAnswerValue.HELPER,
            }
        elif self.route is EventSemanticRoute.NOUN_INVENTORY:
            allowed = {EventRoutingAnswerValue.EVENT, EventRoutingAnswerValue.NO}
        else:
            allowed = {EventRoutingAnswerValue.YES, EventRoutingAnswerValue.NO}
        if self.answer not in allowed:
            raise ValueError("Event routing answer is invalid for its semantic route.")
        return self


type DeterministicEventRouteReason = Literal[
    "gerundive_compound_occurrence",
    "non_gerundive_compound_modifier",
    "support_verb_nominal_head",
    "bare_have_proform_or_state",
]


class DeterministicEventRouteEvidence(BaseModel):
    """Exact earlier source-candidate and parser authority, never a ModelRun."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    occurrence_id: Annotated[str, Field(pattern=r"^o[1-9][0-9]*$")]
    candidate_trace_id: Annotated[str, Field(pattern=r"^xst_[a-f0-9]{24}$")]
    linguistic_trace_id: Annotated[str, Field(pattern=r"^xst_[a-f0-9]{24}$")]
    reason_code: DeterministicEventRouteReason
    source_proof_sha256: Annotated[str, Field(pattern=_SHA256)]

    @property
    def answer(self) -> EventHeadAnswerValue:
        return (
            EventHeadAnswerValue.EVENT
            if self.reason_code in ("gerundive_compound_occurrence", "support_verb_nominal_head")
            else EventHeadAnswerValue.NOT_EVENT
        )


def deterministic_event_trigger_reason(
    candidate: EventHeadCandidate,
    token_by_id: Mapping[str, LinguisticToken | EventEntityLinguisticToken],
) -> DeterministicEventRouteReason | None:
    """Decide only the existing unconditional preconditions, before any model call."""
    if candidate.part_of_speech is UniversalPartOfSpeech.NOUN:
        if candidate.dependency_relation == "compound":
            return (
                "gerundive_compound_occurrence"
                if candidate.text.casefold().endswith("ing")
                else "non_gerundive_compound_modifier"
            )
        governor = (
            token_by_id.get(candidate.dependency_head_token_id)
            if candidate.dependency_head_token_id is not None
            else None
        )
        if (
            governor is not None
            and governor.part_of_speech == UniversalPartOfSpeech.VERB
            and governor.lemma.casefold() in EVENT_SUPPORT_VERBS
            and candidate.dependency_relation in {"obj", "iobj"}
        ):
            return "support_verb_nominal_head"
    elif candidate.lemma.casefold() == "have" and not any(
        token.head_token_id == candidate.linguistic_token_id
        and token.sentence_id == candidate.sentence_id
        and token.dependency_relation in {"ccomp", "iobj", "obj", "obl", "xcomp"}
        for token in token_by_id.values()
    ):
        return "bare_have_proform_or_state"
    return None


def deterministic_event_route_evidence(
    candidate: EventHeadCandidate,
    token_by_id: Mapping[str, LinguisticToken | EventEntityLinguisticToken],
    candidate_trace: ExtractionStageTrace,
    linguistic_trace: ExtractionStageTrace,
) -> DeterministicEventRouteEvidence | None:
    """The single deterministic route proof carried from source to review."""
    reason = deterministic_event_trigger_reason(candidate, token_by_id)
    if reason is None:
        return None
    if (
        linguistic_trace.id not in candidate_trace.parent_trace_ids
        or linguistic_trace.source_segment_id != candidate_trace.source_segment_id
        or linguistic_trace.source_text_sha256 != candidate_trace.source_text_sha256
    ):
        raise ValueError("Deterministic Event route source trace differs from its candidate.")
    proof = {
        "source_segment_id": linguistic_trace.source_segment_id,
        "source_text_sha256": linguistic_trace.source_text_sha256,
        "candidate": candidate.model_dump(mode="json"),
        "linguistic_configuration": linguistic_trace.configuration,
        "linguistic_output": linguistic_trace.output,
        "reason_code": reason,
    }
    return DeterministicEventRouteEvidence(
        occurrence_id=candidate.occurrence_id,
        candidate_trace_id=candidate_trace.id,
        linguistic_trace_id=linguistic_trace.id,
        reason_code=reason,
        source_proof_sha256=hashlib.sha256(_canonical_json(proof).encode()).hexdigest(),
    )


def _validate_event_route_origin(
    extraction_task_id: str | None,
    model_run_id: str | None,
    deterministic_evidence: DeterministicEventRouteEvidence | None,
) -> None:
    if deterministic_evidence is None:
        if extraction_task_id is None or model_run_id is None:
            raise ValueError("Model-backed Event route requires both execution IDs.")
    elif extraction_task_id is not None or model_run_id is not None:
        raise ValueError("Deterministic Event route cannot claim a model execution.")


class EventTriggerDecision(BaseModel):
    """One final Event decision and its actual source or model authority."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    occurrence_id: Annotated[str, Field(pattern=r"^o[1-9][0-9]*$")]
    answer: EventHeadAnswerValue
    reason_code: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
    extraction_task_id: Annotated[str, Field(min_length=1)] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    model_run_id: Annotated[str, Field(min_length=1)] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    deterministic_evidence: DeterministicEventRouteEvidence | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def validate_origin(self) -> Self:
        evidence = self.deterministic_evidence
        _validate_event_route_origin(self.extraction_task_id, self.model_run_id, evidence)
        if evidence is not None and (
            evidence.occurrence_id != self.occurrence_id
            or evidence.reason_code != self.reason_code
            or evidence.answer != self.answer
        ):
            raise ValueError("Deterministic Event decision differs from its source route.")
        return self


class TriggerDecisionDisposition(BaseModel):
    """Auditable reconciliation result for one final Event decision."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    occurrence_id: Annotated[str, Field(pattern=r"^o[1-9][0-9]*$")]
    answer: EventHeadAnswerValue
    disposition: TriggerDecisionDispositionValue
    reason_code: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]


class EventTriggerDraft(BaseModel):
    """One Event trigger mapped to exact authoritative SourceSegment characters."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=r"^etd_[a-f0-9]{24}$")]
    source_segment_id: Annotated[str, Field(min_length=1)]
    source_text_sha256: Annotated[str, Field(pattern=_SHA256)]
    start: Annotated[int, Field(ge=0)]
    end: Annotated[int, Field(gt=0)]
    text: Annotated[str, Field(min_length=1)]
    head_start: Annotated[int, Field(ge=0)]
    head_end: Annotated[int, Field(gt=0)]
    head_text: Annotated[str, Field(min_length=1)]
    event_type_label: Annotated[str, Field(pattern=_OPEN_LABEL)]
    extraction_task_id: Annotated[str, Field(min_length=1)] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    model_run_id: Annotated[str, Field(min_length=1)] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    deterministic_evidence: DeterministicEventRouteEvidence | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    trace_id: Annotated[str, Field(pattern=r"^xst_[a-f0-9]{24}$")]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        _validate_event_route_origin(
            self.extraction_task_id, self.model_run_id, self.deterministic_evidence
        )
        if (
            self.deterministic_evidence is not None
            and self.deterministic_evidence.answer is not EventHeadAnswerValue.EVENT
        ):
            raise ValueError("Only a positive deterministic route can resolve an Event trigger.")
        if self.end <= self.start or self.end - self.start != len(self.text):
            raise ValueError("EventTriggerDraft range does not match its text.")
        if not (
            self.start <= self.head_start < self.head_end <= self.end
            and self.head_end - self.head_start == len(self.head_text)
        ):
            raise ValueError("EventTriggerDraft head range does not match its expression.")
        relative_head_start = self.head_start - self.start
        relative_head_end = self.head_end - self.start
        if self.text[relative_head_start:relative_head_end] != self.head_text:
            raise ValueError("EventTriggerDraft head text does not match its expression text.")
        expected = event_trigger_id(
            source_segment_id=self.source_segment_id,
            source_text_sha256=self.source_text_sha256,
            start=self.start,
            end=self.end,
            text=self.text,
            head_start=self.head_start,
            head_end=self.head_end,
            head_text=self.head_text,
            event_type_label=self.event_type_label,
            extraction_task_id=self.extraction_task_id,
            model_run_id=self.model_run_id,
            trace_id=self.trace_id,
            deterministic_evidence=self.deterministic_evidence,
        )
        if self.id != expected:
            raise ValueError("EventTriggerDraft ID does not match its evidence.")
        return self

    @property
    def model_run_ids(self) -> tuple[str, ...]:
        return (self.model_run_id,) if self.model_run_id is not None else ()


class HybridEventTriggerPreview(BaseModel):
    """Immutable derived evidence for one terminal event-trigger run."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[
        "hybrid_event_trigger_preview_v14", "hybrid_event_trigger_preview_v15"
    ] = "hybrid_event_trigger_preview_v15"
    id: Annotated[str, Field(pattern=r"^htp_[a-f0-9]{24}$")]
    parent_preview_id: Annotated[str, Field(pattern=r"^hgp_[a-f0-9]{24}$")]
    parent_preview_sha256: Annotated[str, Field(pattern=_SHA256)]
    reference_preview_id: Annotated[str, Field(pattern=r"^hrp_[a-f0-9]{24}$")]
    reference_preview_sha256: Annotated[str, Field(pattern=_SHA256)]
    mention_preview_id: Annotated[str, Field(pattern=r"^hxp_[a-f0-9]{24}$")]
    mention_preview_sha256: Annotated[str, Field(pattern=_SHA256)]
    representation_id: Annotated[str, Field(min_length=1)]
    paragraph_node_id: Annotated[str, Field(min_length=1)]
    context_manifest_ids: tuple[Annotated[str, Field(min_length=1)], ...]
    policy_id: Literal["hybrid_event_trigger_v18", "hybrid_event_trigger_v19"] = (
        HYBRID_EVENT_TRIGGER_POLICY_ID
    )
    triggers: tuple[EventTriggerDraft, ...] = ()
    extraction_task_ids: tuple[Annotated[str, Field(min_length=1)], ...] = ()
    model_run_ids: tuple[Annotated[str, Field(min_length=1)], ...] = ()
    traces: tuple[ExtractionStageTrace, ...] = ()
    terminal_status: HybridEventTriggerStatus
    diagnostics: tuple[Annotated[str, Field(min_length=1)], ...] = ()

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        for label, values in (
            ("ContextManifest IDs", self.context_manifest_ids),
            ("ExtractionTask IDs", self.extraction_task_ids),
            ("ModelRun IDs", self.model_run_ids),
            ("diagnostics", self.diagnostics),
        ):
            _ordered_distinct(label, values)
        legacy = self.policy_id == "hybrid_event_trigger_v18"
        if legacy != (self.schema_version == "hybrid_event_trigger_preview_v14") or (
            legacy and any(t.deterministic_evidence is not None for t in self.triggers)
        ):
            raise ValueError("Event-trigger Preview policy and provenance version disagree.")
        if len({item.id for item in self.triggers}) != len(self.triggers):
            raise ValueError("HybridEventTriggerPreview repeats a trigger.")
        if len(self.extraction_task_ids) != len(self.model_run_ids):
            raise ValueError("Event-trigger task and ModelRun coverage must match.")
        trace_ids = {item.id for item in self.traces}
        if len(trace_ids) != len(self.traces):
            raise ValueError("HybridEventTriggerPreview repeats a trace.")
        if any(item.trace_id not in trace_ids for item in self.triggers):
            raise ValueError("Event trigger trace lineage is missing.")
        execution_ids = set(self.extraction_task_ids) | set(self.model_run_ids)
        traced_execution_ids = {
            item for trace in self.traces for item in trace.execution_record_ids
        }
        if traced_execution_ids != execution_ids:
            raise ValueError("Event-trigger Preview must trace every execution record.")
        traces_by_run: dict[str, list[ExtractionStageTrace]] = defaultdict(list)
        for trace in self.traces:
            traces_by_run[trace.trace_run_id].append(trace)
        for trace_run in traces_by_run.values():
            validate_extraction_stage_trace_chain(tuple(trace_run))
        if self.terminal_status is HybridEventTriggerStatus.PARTIAL and not self.diagnostics:
            raise ValueError("A partial Event-trigger Preview requires a diagnostic.")
        if self.terminal_status is HybridEventTriggerStatus.BLOCKED:
            if self.triggers or not self.diagnostics:
                raise ValueError("A blocked Event-trigger Preview requires only diagnostics.")
        if self.id != _preview_id(self.model_dump(mode="json", exclude={"id"})):
            raise ValueError("HybridEventTriggerPreview ID does not match its contents.")
        return self


def event_trigger_id(
    *,
    source_segment_id: str,
    source_text_sha256: str,
    start: int,
    end: int,
    text: str,
    head_start: int,
    head_end: int,
    head_text: str,
    event_type_label: str,
    extraction_task_id: str | None,
    model_run_id: str | None,
    trace_id: str,
    deterministic_evidence: DeterministicEventRouteEvidence | None = None,
) -> str:
    _validate_event_route_origin(extraction_task_id, model_run_id, deterministic_evidence)
    if deterministic_evidence is not None:
        authority = (
            "source_route",
            _canonical_json(deterministic_evidence.model_dump(mode="json")),
        )
    else:
        assert extraction_task_id is not None and model_run_id is not None
        authority = (extraction_task_id, model_run_id)
    return _id(
        "etd",
        source_segment_id,
        source_text_sha256,
        str(start),
        str(end),
        text,
        str(head_start),
        str(head_end),
        head_text,
        event_type_label,
        *authority,
        trace_id,
    )


def event_trigger_grounding_error(trigger: EventTriggerDraft, source_text: str) -> str | None:
    """Check one trigger's exact expression and head against its SourceSegment."""
    if hashlib.sha256(source_text.encode()).hexdigest() != trigger.source_text_sha256:
        return "source_text_digest_mismatch"
    if not (0 <= trigger.start < trigger.end <= len(source_text)):
        return "expression_range_outside_source"
    if source_text[trigger.start : trigger.end] != trigger.text:
        return "expression_text_mismatch"
    if not (trigger.start <= trigger.head_start < trigger.head_end <= trigger.end):
        return "head_range_outside_expression"
    if source_text[trigger.head_start : trigger.head_end] != trigger.head_text:
        return "head_text_mismatch"
    return None


def event_trigger_paragraph_ranges(
    trigger: EventTriggerDraft, segments: Mapping[str, SourceSegment]
) -> tuple[SourceRange, SourceRange]:
    """Bind a trigger once before projecting its expression and head into paragraph coordinates."""
    segment = segments.get(trigger.source_segment_id)
    if segment is None:
        raise ValueError("Event trigger references an unknown SourceSegment.")
    error = event_trigger_grounding_error(trigger, segment.exact_text)
    if error is not None:
        raise ValueError(f"Event trigger SourceSegment evidence disagrees: {error}.")
    offset = segment.start_char
    return (
        SourceRange(start=offset + trigger.start, end=offset + trigger.end, text=trigger.text),
        SourceRange(
            start=offset + trigger.head_start, end=offset + trigger.head_end, text=trigger.head_text
        ),
    )


def event_trigger_expression_range(
    candidate: EventHeadCandidate,
    source_text: str,
    tokens: tuple[LinguisticToken, ...],
) -> tuple[int, int]:
    """Derive one conservative exact Event expression around a selected head.

    Most selected heads are already complete expressions. A nominal Event head with one
    directly attached marked infinitival clause retains that clause up to the first strong
    punctuation boundary. This preserves source meaning such as ``decision to attend ...``
    while keeping the source-bound Stanza observation fallible and non-authoritative.
    """
    if (
        candidate.end > len(source_text)
        or source_text[candidate.start : candidate.end] != candidate.text
    ):
        raise ValueError("EventHeadCandidate does not match exact SourceCopy characters.")
    token_by_id = {item.token_id: item for item in tokens}
    if len(token_by_id) != len(tokens):
        raise ValueError("LinguisticToken IDs must be distinct for expression mapping.")
    head = token_by_id.get(candidate.linguistic_token_id)
    if (
        head is None
        or head.start != candidate.start
        or head.end != candidate.end
        or head.text != candidate.text
    ):
        raise ValueError("EventHeadCandidate linguistic token does not match its source head.")
    if candidate.part_of_speech is not UniversalPartOfSpeech.NOUN:
        return candidate.start, candidate.end

    direct_clauses = tuple(
        item
        for item in tokens
        if item.sentence_id == head.sentence_id
        and item.head_token_id == head.token_id
        and item.dependency_relation.casefold() == "acl"
        and any(
            marker.sentence_id == head.sentence_id
            and marker.head_token_id == item.token_id
            and marker.dependency_relation.casefold() == "mark"
            and marker.lemma.casefold() == "to"
            for marker in tokens
        )
    )
    if len(direct_clauses) != 1:
        return candidate.start, candidate.end

    clause = direct_clauses[0]
    punctuation_start = next(
        (
            item.start
            for item in tokens
            if item.sentence_id == head.sentence_id
            and item.start > clause.start
            and item.part_of_speech is UniversalPartOfSpeech.PUNCTUATION
            and item.text in _EXPRESSION_BOUNDARY_PUNCTUATION
        ),
        len(source_text),
    )
    descendant_ids = {clause.token_id}
    changed = True
    while changed:
        changed = False
        for item in tokens:
            if (
                item.sentence_id == head.sentence_id
                and item.start < punctuation_start
                and item.head_token_id in descendant_ids
                and item.token_id not in descendant_ids
            ):
                descendant_ids.add(item.token_id)
                changed = True
    expression_end = max(
        (
            item.end
            for item in tokens
            if item.token_id in descendant_ids and item.start < punctuation_start
        ),
        default=candidate.end,
    )
    if expression_end <= candidate.end:
        return candidate.start, candidate.end
    return candidate.start, expression_end


def select_event_head_candidates(
    source_text: str,
    occurrences: tuple[SourceOccurrence, ...],
    analysis: LinguisticAnalysis,
    nominalization_analysis: NominalizationAnalysis,
    *,
    native_predicate_token_ids: frozenset[str] = frozenset(),
) -> EventHeadCandidateSelection:
    """Map specialist observations to exact source-owned candidate records."""
    source_digest = hashlib.sha256(source_text.encode()).hexdigest()
    if analysis.source_text_sha256 != source_digest:
        raise ValueError("LinguisticAnalysis source digest does not match the SourceCopy.")
    if nominalization_analysis.source_text_sha256 != source_digest:
        raise ValueError("NominalizationAnalysis source digest does not match the SourceCopy.")
    for token in analysis.tokens:
        if token.end > len(source_text) or source_text[token.start : token.end] != token.text:
            raise ValueError("LinguisticToken does not match exact SourceCopy characters.")
    tokens_by_range = {(item.start, item.end): item for item in analysis.tokens}
    if len(tokens_by_range) != len(analysis.tokens):
        raise ValueError("LinguisticAnalysis repeats one exact source range.")
    if not native_predicate_token_ids.issubset(t.token_id for t in analysis.tokens):
        raise ValueError("Native predicate candidate references an unknown linguistic token.")
    nominal_by_token = {
        item.linguistic_token_id: item for item in nominalization_analysis.candidates
    }
    if any(
        token_id not in {item.token_id for item in analysis.tokens} for token_id in nominal_by_token
    ):
        raise ValueError("NominalizationAnalysis references an unknown LinguisticToken.")

    candidates: list[EventHeadCandidate] = []
    dispositions: list[EventHeadCandidateDisposition] = []
    for occurrence in occurrences:
        if (
            occurrence.end > len(source_text)
            or source_text[occurrence.start : occurrence.end] != occurrence.text
        ):
            raise ValueError("SourceOccurrence does not match exact SourceCopy characters.")
        token = tokens_by_range.get((occurrence.start, occurrence.end))
        if token is None:
            dispositions.append(
                EventHeadCandidateDisposition(
                    occurrence_id=occurrence.occurrence_id,
                    disposition=EventHeadCandidateDispositionValue.UNMAPPED,
                    reason_code="linguistic_token_unmapped",
                )
            )
            continue
        include = False
        reason = "non_event_candidate"
        nominal = nominal_by_token.get(token.token_id)
        if token.part_of_speech is UniversalPartOfSpeech.VERB:
            if token.dependency_relation.casefold() in _NON_PREDICATE_VERB_DEPENDENCIES:
                reason = "non_predicate_verb_dependency"
            else:
                include = True
                reason = "stanza_predicate_verb"
        elif token.part_of_speech is UniversalPartOfSpeech.NOUN:
            if nominal is None:
                raise ValueError("QANom omitted a Stanza common noun.")
            if (
                nominal.lexical_candidate
                and nominal.nominalization_probability >= nominalization_analysis.threshold
            ):
                include = True
                reason = "qanom_nominalization_candidate"
            elif not nominal.lexical_candidate:
                reason = "qanom_lexical_filter_excluded"
            else:
                reason = "qanom_probability_below_threshold"
        if not include and token.token_id in native_predicate_token_ids:
            if token.part_of_speech in {UniversalPartOfSpeech.VERB, UniversalPartOfSpeech.NOUN}:
                include = True
                reason = "specialist_predicate_candidate"
            else:
                reason = "specialist_predicate_unsupported_route"
        disposition = (
            EventHeadCandidateDispositionValue.INCLUDED
            if include
            else EventHeadCandidateDispositionValue.EXCLUDED
        )
        dispositions.append(
            EventHeadCandidateDisposition(
                occurrence_id=occurrence.occurrence_id,
                disposition=disposition,
                reason_code=reason,
                linguistic_token_id=token.token_id,
                part_of_speech=token.part_of_speech,
            )
        )
        if include:
            candidates.append(
                EventHeadCandidate(
                    occurrence_id=occurrence.occurrence_id,
                    text=occurrence.text,
                    start=occurrence.start,
                    end=occurrence.end,
                    linguistic_token_id=token.token_id,
                    sentence_id=token.sentence_id,
                    lemma=token.lemma,
                    part_of_speech=token.part_of_speech,
                    dependency_relation=token.dependency_relation,
                    dependency_head_token_id=token.head_token_id,
                    lexical_nominalization_candidate=(
                        nominal.lexical_candidate if nominal is not None else None
                    ),
                    nominalization_probability=(
                        nominal.nominalization_probability if nominal is not None else None
                    ),
                )
            )
    return EventHeadCandidateSelection(
        candidates=tuple(candidates),
        dispositions=tuple(dispositions),
    )


def build_hybrid_event_trigger_preview(**values: object) -> HybridEventTriggerPreview:
    payload = dict(values)
    payload.pop("id", None)
    payload.setdefault("schema_version", "hybrid_event_trigger_preview_v15")
    payload.setdefault("policy_id", HYBRID_EVENT_TRIGGER_POLICY_ID)
    for name in (
        "context_manifest_ids",
        "triggers",
        "extraction_task_ids",
        "model_run_ids",
        "traces",
        "diagnostics",
    ):
        payload.setdefault(name, ())
    payload["triggers"] = [
        item.model_dump(mode="json")
        for item in cast(tuple[EventTriggerDraft, ...], payload["triggers"])
    ]
    payload["traces"] = [
        item.model_dump(mode="json")
        for item in cast(tuple[ExtractionStageTrace, ...], payload["traces"])
    ]
    normalized = cast(dict[str, JsonValue], json.loads(json.dumps(payload)))
    normalized["id"] = _preview_id(normalized)
    return HybridEventTriggerPreview.model_validate_json(_canonical_json(normalized))


def canonical_hybrid_event_trigger_preview_bytes(preview: HybridEventTriggerPreview) -> bytes:
    return _canonical_json(preview.model_dump(mode="json")).encode()


def hybrid_event_trigger_preview_sha256(preview: HybridEventTriggerPreview) -> str:
    return hashlib.sha256(canonical_hybrid_event_trigger_preview_bytes(preview)).hexdigest()


def _trace_rows(
    trace: ExtractionStageTrace, field: str, *, input_rows: bool = False
) -> list[JsonValue]:
    value = (trace.input if input_rows else trace.output).get(field)
    if not isinstance(value, list):
        raise ValueError(f"Event route trace lacks typed {field}.")
    return value


@dataclass(frozen=True)
class _EventRouteSource:
    source: str
    candidate_trace: ExtractionStageTrace
    linguistic_trace: ExtractionStageTrace
    candidates: tuple[EventHeadCandidate, ...]
    tokens: dict[str, EventEntityLinguisticToken]


def _event_route_source(
    reconciliation: ExtractionStageTrace, trace_by_id: Mapping[str, ExtractionStageTrace]
) -> _EventRouteSource:
    """Read the same exact source/token/candidate authority for cold replay and review."""
    (candidate_trace,) = [
        trace_by_id[id_]
        for id_ in reconciliation.parent_trace_ids
        if trace_by_id[id_].stage_id == "event_head_candidate_selection"
    ]
    (linguistic_trace,) = [
        trace_by_id[id_]
        for id_ in candidate_trace.parent_trace_ids
        if trace_by_id[id_].stage_id == "linguistic_analysis"
    ]
    (nominalization_trace,) = [
        trace_by_id[id_]
        for id_ in candidate_trace.parent_trace_ids
        if trace_by_id[id_].stage_id == "nominalization_analysis"
    ]
    source = nominalization_trace.input.get("source_text")
    if (
        not isinstance(source, str)
        or any(
            trace.source_segment_id != reconciliation.source_segment_id
            or trace.source_text_sha256 != reconciliation.source_text_sha256
            or trace.status is not ExtractionStageStatus.COMPLETED
            for trace in (
                candidate_trace,
                linguistic_trace,
                nominalization_trace,
                reconciliation,
            )
        )
        or nominalization_trace.parent_trace_ids != (linguistic_trace.id,)
    ):
        raise ValueError("Deterministic Event route lacks its exact Source parent.")
    source_copy = derive_source_copy_view(source)
    candidates = tuple(
        EventHeadCandidate.model_validate_json(json.dumps(item))
        for item in _trace_rows(candidate_trace, "candidates")
    )
    if not candidates:
        if (
            source_copy.authoritative_text_sha256 != linguistic_trace.source_text_sha256
            or linguistic_trace.input.get("source_copy_text") != source_copy.text
            or linguistic_trace.output.get("source_text_sha256")
            != hashlib.sha256(source_copy.text.encode()).hexdigest()
            or not isinstance(linguistic_trace.output.get("tokens"), list)
            or _trace_rows(reconciliation, "event_head_candidates", input_rows=True)
        ):
            raise ValueError("Empty Event candidate trace differs from its retained Source.")
        return _EventRouteSource(source, candidate_trace, linguistic_trace, (), {})
    linguistic = event_entity_linguistic_evidence_from_trace(linguistic_trace, source_text=source)
    tokens = {token.token_id: token for token in linguistic.tokens}
    occurrences = {item.occurrence_id: item for item in source_occurrences(source_copy.text)}
    if len({item.occurrence_id for item in candidates}) != len(candidates):
        raise ValueError("Event route repeats a Source candidate.")
    if _trace_rows(reconciliation, "event_head_candidates", input_rows=True) != _trace_rows(
        candidate_trace, "candidates"
    ):
        raise ValueError("Event reconciliation differs from its retained candidates.")
    for candidate in candidates:
        occurrence = occurrences.get(candidate.occurrence_id)
        token = tokens.get(candidate.linguistic_token_id)
        if (
            occurrence is None
            or token is None
            or (candidate.start, candidate.end, candidate.text)
            != (occurrence.start, occurrence.end, occurrence.text)
            or (token.start, token.end)
            != source_copy.authoritative_range(candidate.start, candidate.end)
            or (
                token.text,
                token.lemma,
                token.part_of_speech,
                token.sentence_id,
                token.dependency_relation,
                token.head_token_id,
            )
            != (
                candidate.text,
                candidate.lemma,
                candidate.part_of_speech,
                candidate.sentence_id,
                candidate.dependency_relation,
                candidate.dependency_head_token_id,
            )
        ):
            raise ValueError("Deterministic Event route candidate differs from its source token.")
    return _EventRouteSource(source, candidate_trace, linguistic_trace, candidates, tokens)


def _replay_deterministic_event_routes(preview: HybridEventTriggerPreview) -> None:
    """Recheck only unconditional decisions from exact retained candidate/token evidence."""
    if preview.policy_id != HYBRID_EVENT_TRIGGER_POLICY_ID:
        return
    trace_by_id = {trace.id: trace for trace in preview.traces}
    candidate_trace_ids = {
        trace.id
        for trace in preview.traces
        if trace.stage_id == "event_head_candidate_selection"
        and trace.status is ExtractionStageStatus.COMPLETED
    }
    reconciliations = tuple(
        trace for trace in preview.traces if trace.stage_id == "event_trigger_reconciliation"
    )
    parents = [
        parent
        for trace in reconciliations
        for parent in trace.parent_trace_ids
        if parent in candidate_trace_ids
    ]
    if (
        len(parents) != len(candidate_trace_ids)
        or set(parents) != candidate_trace_ids
        or any(
            trace.status is not ExtractionStageStatus.COMPLETED
            or len(candidate_trace_ids.intersection(trace.parent_trace_ids)) != 1
            for trace in reconciliations
        )
    ):
        raise ValueError("Current Event route reconciliation coverage is invalid.")
    traces_by_run: dict[str, list[ExtractionStageTrace]] = defaultdict(list)
    for trace in preview.traces:
        traces_by_run[trace.trace_run_id].append(trace)
    verified_triggers: set[str] = set()
    for reconciliation in reconciliations:
        if (
            reconciliation.stage_version != TRIGGER_RECONCILIATION_POLICY_ID
            or reconciliation.configuration.get("policy_id") != TRIGGER_RECONCILIATION_POLICY_ID
        ):
            raise ValueError("Current Event route has stale reconciliation policy.")
        source_evidence = _event_route_source(reconciliation, trace_by_id)
        source = source_evidence.source
        candidate_trace = source_evidence.candidate_trace
        linguistic_trace = source_evidence.linguistic_trace
        candidates, tokens = source_evidence.candidates, source_evidence.tokens
        decisions = tuple(
            EventTriggerDecision.model_validate_json(json.dumps(item))
            for item in _trace_rows(reconciliation, "event_decisions")
        )
        by_occurrence = {item.occurrence_id: item for item in decisions}
        unclassified = _trace_rows(reconciliation, "unclassified_occurrence_ids")
        if (
            len(by_occurrence) != len(decisions)
            or any(not isinstance(item, str) for item in unclassified)
            or set(by_occurrence).intersection(
                item for item in unclassified if isinstance(item, str)
            )
            or set(by_occurrence) | {item for item in unclassified if isinstance(item, str)}
            != {item.occurrence_id for item in candidates}
        ):
            raise ValueError("Event route decision coverage differs from its exact candidates.")
        judgments = tuple(
            EventRoutingJudgment.model_validate_json(json.dumps(item))
            for item in _trace_rows(reconciliation, "routing_judgments", input_rows=True)
        )
        model_occurrences = {item.occurrence_id for item in judgments}
        for trace in traces_by_run[reconciliation.trace_run_id]:
            if trace.execution_record_ids:
                binding = trace.input.get("source_binding")
                candidate_binding = binding.get("candidate") if isinstance(binding, dict) else None
                if not isinstance(candidate_binding, dict) or not isinstance(
                    occurrence_id := candidate_binding.get("occurrence_id"), str
                ):
                    raise ValueError("Current Event route execution lacks its source occurrence.")
                model_occurrences.add(occurrence_id)
        if model_occurrences - {c.occurrence_id for c in candidates} or (
            not candidates
            and (
                _trace_rows(reconciliation, "dispositions")
                or any(trigger.trace_id == reconciliation.id for trigger in preview.triggers)
            )
        ):
            raise ValueError("Empty or foreign Event route cannot carry decisions or model work.")
        for candidate in candidates:
            token = tokens[candidate.linguistic_token_id]
            expected = deterministic_event_route_evidence(
                candidate, tokens, candidate_trace, linguistic_trace
            )
            decision = by_occurrence.get(candidate.occurrence_id)
            if expected is None:
                if decision is not None and decision.deterministic_evidence is not None:
                    raise ValueError("Unproved Event route claims deterministic authority.")
                continue
            if (
                decision is None
                or decision.deterministic_evidence != expected
                or candidate.occurrence_id in model_occurrences
            ):
                raise ValueError("Deterministic Event route differs from its source decision.")
            matching = tuple(
                trigger
                for trigger in preview.triggers
                if trigger.trace_id == reconciliation.id
                and trigger.deterministic_evidence == expected
            )
            if len(matching) != int(expected.answer is EventHeadAnswerValue.EVENT):
                raise ValueError(
                    "Deterministic Event decision lacks its exact trigger disposition."
                )
            for trigger in matching:
                if event_trigger_grounding_error(trigger, source) is not None or (
                    trigger.head_start,
                    trigger.head_end,
                ) != (token.start, token.end):
                    raise ValueError("Deterministic Event trigger differs from its source head.")
                verified_triggers.add(trigger.id)
    if verified_triggers != {
        t.id for t in preview.triggers if t.deterministic_evidence is not None
    }:
        raise ValueError("Deterministic Event trigger has no verified route.")


def verified_deterministic_event_trigger_review_proofs(
    preview: HybridEventTriggerPreview,
) -> dict[str, str]:
    """Replay source-only review authority once per retained source segment.

    Historical v18 unconditional decisions still have their actual ignored
    execution. Only exact matching source-owned positive decisions may share
    review authority with today's source-only route.
    """
    if preview.policy_id == HYBRID_EVENT_TRIGGER_POLICY_ID:
        return {
            trigger.id: trigger.deterministic_evidence.source_proof_sha256
            for trigger in preview.triggers
            if trigger.deterministic_evidence is not None
        }
    traces = {trace.id: trace for trace in preview.traces}
    by_reconciliation: dict[str, list[EventTriggerDraft]] = defaultdict(list)
    for trigger in preview.triggers:
        by_reconciliation[trigger.trace_id].append(trigger)
    proofs: dict[str, str] = {}
    for trace_id, triggers in by_reconciliation.items():
        reconciliation = traces[trace_id]
        if (
            reconciliation.stage_id != "event_trigger_reconciliation"
            or reconciliation.stage_version
            not in ("routed_event_judgment_v4", TRIGGER_RECONCILIATION_POLICY_ID)
        ):
            continue
        decisions = tuple(
            EventTriggerDecision.model_validate_json(json.dumps(row))
            for row in _trace_rows(reconciliation, "event_decisions")
        )
        if not any(
            d.answer is EventHeadAnswerValue.EVENT
            and d.reason_code in ("gerundive_compound_occurrence", "support_verb_nominal_head")
            for d in decisions
        ):
            continue
        judgments = tuple(
            EventRoutingJudgment.model_validate_json(json.dumps(row))
            for row in _trace_rows(reconciliation, "routing_judgments", input_rows=True)
        )
        source = _event_route_source(reconciliation, traces)
        for trigger in triggers:
            proof = _source_route_review_proof(
                preview, reconciliation, source, trigger, decisions, judgments
            )
            if proof is not None:
                proofs[trigger.id] = proof
    return proofs


def _source_route_review_proof(
    preview: HybridEventTriggerPreview,
    reconciliation: ExtractionStageTrace,
    source: _EventRouteSource,
    trigger: EventTriggerDraft,
    decisions: tuple[EventTriggerDecision, ...],
    judgments: tuple[EventRoutingJudgment, ...],
) -> str | None:
    candidates = tuple(
        candidate
        for candidate in source.candidates
        if (
            source.tokens[candidate.linguistic_token_id].start,
            source.tokens[candidate.linguistic_token_id].end,
        )
        == (trigger.head_start, trigger.head_end)
    )
    if len(candidates) != 1 or event_trigger_grounding_error(trigger, source.source) is not None:
        raise ValueError("Event review trigger differs from exact source occurrence.")
    (candidate,) = candidates
    evidence = deterministic_event_route_evidence(
        candidate, source.tokens, source.candidate_trace, source.linguistic_trace
    )
    if evidence is None:
        return None
    matching = tuple(d for d in decisions if d.occurrence_id == candidate.occurrence_id)
    if len(matching) != 1:
        raise ValueError("Event review route lacks its exact retained decision.")
    (decision,) = matching
    if (
        decision.reason_code != evidence.reason_code
        or decision.answer is not EventHeadAnswerValue.EVENT
        or evidence.answer is not EventHeadAnswerValue.EVENT
    ):
        return None
    if (
        preview.policy_id != "hybrid_event_trigger_v18"
        or reconciliation.stage_version != "routed_event_judgment_v4"
        or trigger.deterministic_evidence is not None
    ):
        return None
    actual = tuple(j for j in judgments if j.occurrence_id == candidate.occurrence_id)
    if (
        len(actual) != 1
        or actual[0].route is not EventSemanticRoute.NOUN_INVENTORY
        or decision.model_run_id != trigger.model_run_id
        or decision.extraction_task_id != trigger.extraction_task_id
        or (actual[0].extraction_task_id, actual[0].model_run_id)
        != (trigger.extraction_task_id, trigger.model_run_id)
        or not any(
            set(t.execution_record_ids) == {trigger.extraction_task_id, trigger.model_run_id}
            and t.trace_run_id == reconciliation.trace_run_id
            and source.candidate_trace.id in t.parent_trace_ids
            for t in preview.traces
        )
    ):
        raise ValueError(
            "Historical deterministic Event decision lacks its actual unused execution."
        )
    return evidence.source_proof_sha256


def hybrid_event_trigger_preview_from_bytes(payload: bytes) -> HybridEventTriggerPreview:
    try:
        json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("HybridEventTriggerPreview is not valid JSON.") from error
    preview = HybridEventTriggerPreview.model_validate_json(payload)
    if canonical_hybrid_event_trigger_preview_bytes(preview) != payload:
        raise ValueError("HybridEventTriggerPreview does not use canonical encoding.")
    _replay_deterministic_event_routes(preview)
    return preview


def _ordered_distinct(label: str, values: tuple[str, ...]) -> None:
    if len(set(values)) != len(values):
        raise ValueError(f"{label} must be distinct.")
    if values != tuple(sorted(values)):
        raise ValueError(f"{label} must be ordered.")


def _preview_id(payload: dict[str, JsonValue]) -> str:
    return f"htp_{hashlib.sha256(_canonical_json(payload).encode()).hexdigest()[:24]}"


def _id(prefix: str, *parts: str) -> str:
    return f"{prefix}_{hashlib.sha256(chr(31).join(parts).encode()).hexdigest()[:24]}"


def _canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
