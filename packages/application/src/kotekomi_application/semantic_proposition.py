"""Typed complete-proposition and independent NLI evidence contracts."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.hybrid_document_references import ReferenceSpan
from kotekomi_application.source_ranges import (
    SourceRange,
    map_source_range_fields,
    whitespace_separated_ranges,
)


class PropositionKind(StrEnum):
    EVENT = "event"
    STANDING_ASSERTION = "standing_assertion"


class NliLabel(StrEnum):
    CONTRADICTION = "contradiction"
    ENTAILMENT = "entailment"
    NEUTRAL = "neutral"


class PropositionDisposition(StrEnum):
    SUPPORTED = "supported"
    HELD = "held"


class PropositionHoldReason(StrEnum):
    NLI_CONTRADICTION = "nli_contradiction"
    NLI_LOW_CONFIDENCE = "nli_low_confidence"
    NLI_NEUTRAL = "nli_neutral"
    NLI_UNAVAILABLE = "nli_unavailable"
    QWEN_NON_DIRECT_SUPPORT = "qwen_non_direct_support"
    QWEN_UNAVAILABLE = "qwen_unavailable"


@dataclass(frozen=True)
class NaturalLanguageInferenceInput:
    premise: str
    hypothesis: str

    def __post_init__(self) -> None:
        if not self.premise or not self.hypothesis:
            raise ValueError("NLI premise and hypothesis must be non-empty.")


@dataclass(frozen=True)
class NaturalLanguageInferenceExecution:
    model_id: str
    model_revision: str
    resource_identity: str
    contradiction_score: float
    entailment_score: float
    neutral_score: float
    elapsed_milliseconds: int

    def __post_init__(self) -> None:
        if not self.model_id or not self.model_revision or not self.resource_identity:
            raise ValueError("NLI execution requires complete model identity.")
        scores = (self.contradiction_score, self.entailment_score, self.neutral_score)
        if any(not math.isfinite(item) or item < 0 or item > 1 for item in scores):
            raise ValueError("NLI execution scores must be finite probabilities.")
        if not math.isclose(sum(scores), 1.0, rel_tol=0, abs_tol=1e-5):
            raise ValueError("NLI execution scores must sum to one.")
        if self.elapsed_milliseconds < 0:
            raise ValueError("NLI execution elapsed time must be non-negative.")

    @property
    def selected_label(self) -> NliLabel:
        values = {
            NliLabel.CONTRADICTION: self.contradiction_score,
            NliLabel.ENTAILMENT: self.entailment_score,
            NliLabel.NEUTRAL: self.neutral_score,
        }
        return max(values, key=values.__getitem__)


class NaturalLanguageInferencePort(Protocol):
    def classify(
        self, request: NaturalLanguageInferenceInput
    ) -> NaturalLanguageInferenceExecution: ...


class CoordinatedSourceClause(BaseModel):
    """An exact conjunct and the source attachment that owns its shared context."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    governor: SourceRange
    coordinator: SourceRange
    clause: SourceRange

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if (
            self.coordinator.text.casefold() not in {"and", "but"}
            or not self.governor.end
            <= self.coordinator.start
            < self.coordinator.end
            <= self.clause.start
        ):
            raise ValueError("Coordinated Source clause has no ordered additive attachment.")
        return self


PUBLIC_PERFECT_MANNER = frozenset({"publicly", "openly"})


class PublicPerfectPredicate(BaseModel):
    """The exact auxiliary and public manner that qualify a realized action."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    auxiliary: SourceRange
    manner: SourceRange

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if (
            self.auxiliary.text.casefold() not in {"has", "have"}
            or self.manner.text.casefold() not in PUBLIC_PERFECT_MANNER
            or self.auxiliary.end > self.manner.start
        ):
            raise ValueError("Public perfect predicate requires ordered exact scope.")
        return self


class GoverningClassification(BaseModel):
    """Exact prospective classification and the conditional consequence left unasserted."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    classification: SourceRange
    additive: SourceRange | None = None
    conditional_consequence: SourceRange | None = None

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if (
            self.additive is not None
            and self.additive.text.casefold() not in {"also", "additionally"}
        ) or (
            self.conditional_consequence is not None
            and self.classification.end > self.conditional_consequence.start
        ):
            raise ValueError("Governing classification has inconsistent source scope.")
        return self


class CausalEffectScope(BaseModel):
    """A realized causative with a literal cause and an independently controlled effect."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    cause: SourceRange
    governor: SourceRange
    marker: SourceRange
    appositive_context: SourceRange | None = None

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if (
            self.governor.text.casefold() != "caused"
            or self.marker.text.casefold() != "to"
            or not self.cause.end <= self.governor.start < self.marker.start
            or (
                self.appositive_context is not None
                and (
                    not self.appositive_context.text.startswith(",")
                    or not self.appositive_context.text.endswith(",")
                    or not self.governor.end
                    <= self.appositive_context.start
                    < self.appositive_context.end
                    <= self.marker.start
                )
            )
        ):
            raise ValueError("Causal effect requires an exact ordered cause and controller.")
        return self


def direct_event_scope_parts(
    public: PublicPerfectPredicate | None,
    classification: GoverningClassification | None,
    causal: CausalEffectScope | None,
) -> tuple[SourceRange, ...]:
    """Account for source scope in construction and replay with the same range owner."""
    return (
        *((public.auxiliary, public.manner) if public else ()),
        *((classification.additive,) if classification and classification.additive else ()),
        *((causal.cause, causal.governor, causal.marker) if causal else ()),
        *((causal.appositive_context,) if causal and causal.appositive_context else ()),
    )


class EventReferenceRole(StrEnum):
    SUBJECT = "subject"
    POSSESSIVE = "possessive"
    OBJECT = "object"
    REPORTED_SUBJECT = "reported_subject"


@dataclass(frozen=True)
class EventReferenceRequirement:
    occurrence: SourceRange
    role: EventReferenceRole

    @property
    def possessive(self) -> bool:
        return self.role is EventReferenceRole.POSSESSIVE

    @property
    def requires_local_name(self) -> bool:
        return self.role in {EventReferenceRole.SUBJECT, EventReferenceRole.REPORTED_SUBJECT}


class DirectSourceEvent(BaseModel):
    """One exact Source argument packet; no identity or review decisions."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    subject: SourceRange
    subject_name: SourceRange
    predicate: SourceRange
    predicate_label: Annotated[str, Field(min_length=1)]
    object: SourceRange
    time: SourceRange | None = None
    statement: SourceRange
    governed_action: SourceRange | None = Field(default=None, exclude_if=lambda v: v is None)
    coordinated_clause: CoordinatedSourceClause | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    required_references: tuple[SourceRange, ...] = Field(default=(), exclude_if=lambda v: not v)
    public_perfect_predicate: PublicPerfectPredicate | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    governing_classification: GoverningClassification | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    reported_unasserted_context: SourceRange | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    causal_effect: CausalEffectScope | None = Field(default=None, exclude_if=lambda v: v is None)
    source_sentence: SourceRange | None = Field(default=None, exclude_if=lambda v: v is None)
    reported_subject_reference: SourceRange | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @property
    def reference_requirements(self) -> tuple[EventReferenceRequirement, ...]:
        # Preserve the existing serialized threat ranges; this is their one role interpretation.
        if self.reported_subject_reference is not None:
            return (
                EventReferenceRequirement(
                    self.reported_subject_reference, EventReferenceRole.REPORTED_SUBJECT
                ),
            )
        if not self.required_references:
            return ()
        return tuple(
            EventReferenceRequirement(occurrence, role)
            for occurrence, role in zip(
                self.required_references,
                (
                    EventReferenceRole.SUBJECT,
                    EventReferenceRole.POSSESSIVE,
                    EventReferenceRole.OBJECT,
                ),
                strict=True,
            )
        )

    def reference_for_role(
        self, references: tuple[ResolvedEventReference, ...], role: EventReferenceRole
    ) -> ResolvedEventReference | None:
        return next(
            (
                reference
                for requirement, reference in zip(
                    self.reference_requirements, references, strict=True
                )
                if requirement.role is role
            ),
            None,
        )

    def reference_bindings_match(
        self, references: tuple[ResolvedEventReference, ...], subject_candidate_id: str
    ) -> bool:
        if tuple((r.occurrence, r.possessive) for r in references) != tuple(
            (r.occurrence, r.possessive) for r in self.reference_requirements
        ):
            return False
        subject = self.reference_for_role(references, EventReferenceRole.SUBJECT)
        possession = self.reference_for_role(references, EventReferenceRole.POSSESSIVE)
        reported = self.reference_for_role(references, EventReferenceRole.REPORTED_SUBJECT)
        return (
            subject is None
            or (
                possession is not None
                and subject.antecedent_candidate_id == subject_candidate_id
                and subject.antecedent == possession.antecedent
            )
        ) and (reported is None or reported.antecedent_candidate_id == subject_candidate_id)

    @model_validator(mode="after")
    def validate_ranges(self) -> Self:
        def contains(outer: SourceRange, inner: SourceRange) -> bool:
            return (
                outer.start <= inner.start < inner.end <= outer.end
                and outer.text[inner.start - outer.start : inner.end - outer.start] == inner.text
            )

        sentence = self.source_sentence
        if sentence is not None:

            def require_sentence_range(span: SourceRange) -> SourceRange:
                if not contains(sentence, span):
                    raise ValueError("Direct Event range is outside its exact Source sentence.")
                return span

            map_source_range_fields(self, require_sentence_range)

        public = self.public_perfect_predicate
        classification = self.governing_classification
        causal = self.causal_effect
        scope_parts = direct_event_scope_parts(public, classification, causal)
        parts = tuple(
            sorted(
                (
                    self.subject,
                    self.predicate,
                    self.object,
                    *scope_parts,
                    *((self.time,) if self.time else ()),
                ),
                key=lambda r: r.start,
            )
        )
        if (
            not contains(self.subject, self.subject_name)
            or not all(contains(self.statement, part) for part in parts)
            or any(a.end > b.start for a, b in zip(parts, parts[1:], strict=False))
            or (
                public is not None
                and (
                    self.governed_action is not None
                    or classification is not None
                    or self.coordinated_clause is not None
                    or self.required_references
                    or self.time is not None
                    or not self.subject.end
                    <= public.auxiliary.start
                    < public.auxiliary.end
                    <= public.manner.start
                    < public.manner.end
                    <= self.predicate.start
                )
            )
            or (
                causal is not None
                and (
                    self.subject != self.subject_name
                    or self.time is not None
                    or self.governed_action is not None
                    or self.coordinated_clause is not None
                    or self.required_references
                    or public is not None
                    or classification is not None
                    or self.reported_unasserted_context is not None
                    or not causal.governor.end <= self.subject.start
                    or not self.subject.end
                    <= causal.marker.start
                    < causal.marker.end
                    <= self.predicate.start
                    or (
                        causal.appositive_context is not None
                        and causal.appositive_context.start != self.subject.end
                    )
                    or not whitespace_separated_ranges(
                        self.statement.text, parts, origin=self.statement.start
                    )
                )
            )
            or (
                self.reported_subject_reference is not None
                and (
                    self.predicate_label != "announce"
                    or self.time is None
                    or self.governed_action is not None
                    or self.coordinated_clause is not None
                    or self.required_references
                    or public is not None
                    or classification is not None
                    or causal is not None
                    or self.reported_unasserted_context is not None
                    or not contains(self.object, self.reported_subject_reference)
                    or self.object.text[: self.reported_subject_reference.start - self.object.start]
                    .casefold()
                    .split()
                    != ["that"]
                    or self.object.text[self.reported_subject_reference.end - self.object.start :]
                    .casefold()
                    .split()[:1]
                    != ["would"]
                )
            )
            or (self.governed_action is None and self.required_references)
            or (
                self.governed_action is not None and not contains(self.object, self.governed_action)
            )
            or (
                self.governed_action is not None
                and classification is None
                and (
                    len(self.required_references) != 3
                    or self.required_references[0] != self.subject
                    or any(not contains(self.object, r) for r in self.required_references[1:])
                    or any(
                        a.end > b.start
                        for a, b in zip(
                            self.required_references, self.required_references[1:], strict=False
                        )
                    )
                )
            )
            or (
                classification is not None
                and (
                    self.predicate_label != "move"
                    or self.governed_action is None
                    or self.governed_action.text.casefold() != "label"
                    or self.required_references
                    or self.time is not None
                    or not contains(self.object, classification.classification)
                    or self.governed_action.end > classification.classification.start
                    or classification.classification.end != self.object.end
                    or (
                        classification.additive is not None
                        and not self.subject.end
                        <= classification.additive.start
                        < classification.additive.end
                        <= self.predicate.start
                    )
                    or (
                        classification.conditional_consequence is not None
                        and self.statement.end > classification.conditional_consequence.start
                    )
                )
            )
            or (
                self.reported_unasserted_context is not None
                and (
                    self.predicate_label != "announce"
                    or self.time is None
                    or self.governed_action is not None
                    or self.coordinated_clause is not None
                    or self.required_references
                    or public is not None
                    or classification is not None
                    or not self.object.text.casefold().startswith("that ")
                    or self.object.end != self.statement.end
                    or self.object.end != self.reported_unasserted_context.start
                    or not self.reported_unasserted_context.text.startswith(",")
                )
            )
            or (
                self.coordinated_clause is not None
                and (
                    self.governed_action is not None
                    or self.required_references
                    or self.coordinated_clause.clause.start != self.predicate.start
                    or self.coordinated_clause.clause.end != self.object.end
                    or not all(
                        contains(self.statement, part)
                        for part in (
                            self.coordinated_clause.governor,
                            self.coordinated_clause.coordinator,
                            self.coordinated_clause.clause,
                        )
                    )
                    or self.subject.end > self.coordinated_clause.governor.start
                    or (self.time is not None and self.time.end > self.subject.start)
                )
            )
            or self.statement.start != parts[0].start
            or self.statement.end != parts[-1].end
            or not self.subject.end
            <= self.predicate.start
            < self.predicate.end
            <= self.object.start
        ):
            raise ValueError("Direct Source Event ranges disagree.")
        return self


class ResolvedEventReference(BaseModel):
    """An exact role occurrence bound to one already decided HP-2 antecedent."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    occurrence: SourceRange
    decision_id: Annotated[str, Field(pattern=r"^rfd_[a-f0-9]{24}$")]
    antecedent: ReferenceSpan
    antecedent_candidate_id: Annotated[str, Field(pattern=r"^mnc_[a-f0-9]{24}$")]
    possessive: bool = False


def render_event_reference_ranges(
    fragment: SourceRange, references: tuple[ResolvedEventReference, ...]
) -> str:
    """Render only the admitted exact local occurrences, retaining all other text."""
    result = fragment.text
    for reference in reversed(references):
        r = reference.occurrence
        if fragment.start <= r.start < r.end <= fragment.end:
            start, end = r.start - fragment.start, r.end - fragment.start
            if fragment.text[start:end] != r.text:
                raise ValueError("Resolved Event reference differs from its Source occurrence.")
            replacement = reference.antecedent.text + ("'s" if reference.possessive else "")
            result = result[:start] + replacement + result[end:]
    return result


def render_bound_event_proposition(
    bound: DirectSourceEvent,
    references: tuple[ResolvedEventReference, ...] = (),
) -> str:
    """Render the qualified meaning, not a misleading contiguous evidence envelope."""
    if bound.causal_effect is not None:
        if references:
            raise ValueError("Unresolved causal reference rendering is not admitted.")
        causal = bound.causal_effect
        return " ".join(
            (
                causal.cause.text,
                causal.governor.text,
                bound.subject.text,
                causal.marker.text,
                bound.predicate.text,
                bound.object.text,
            )
        )
    if bound.coordinated_clause is None:
        return render_event_reference_ranges(bound.statement, references)
    if references:
        raise ValueError("Unresolved coordinated reference rendering is not admitted.")
    prefix = bound.time.text + ", " if bound.time is not None else ""
    return prefix + " ".join((bound.subject.text, bound.predicate.text, bound.object.text))


class CompleteProposition(BaseModel):
    """One deterministic complete meaning submitted for source-support review."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["complete_proposition_v1"] = "complete_proposition_v1"
    id: Annotated[str, Field(pattern=r"^cpr_[a-f0-9]{24}$")]
    kind: PropositionKind
    subject_record_id: Annotated[str, Field(min_length=1)]
    text: Annotated[str, Field(min_length=1)]
    evidence_target_id: Annotated[str, Field(pattern=r"^etg_[a-f0-9]{24}$")]

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        if self.text != self.text.strip() or "\n" in self.text or "\r" in self.text:
            raise ValueError("Complete proposition text must be one trimmed line.")
        if self.id != complete_proposition_id(
            kind=self.kind,
            subject_record_id=self.subject_record_id,
            text=self.text,
            evidence_target_id=self.evidence_target_id,
        ):
            raise ValueError("CompleteProposition ID does not match its contents.")
        return self


class NliObservation(BaseModel):
    """One fallible specialist observation over one CompleteProposition."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["nli_observation_v1"] = "nli_observation_v1"
    id: Annotated[str, Field(pattern=r"^nlo_[a-f0-9]{24}$")]
    proposition_id: Annotated[str, Field(pattern=r"^cpr_[a-f0-9]{24}$")]
    premise_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    hypothesis_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    model_id: Annotated[str, Field(min_length=1)]
    model_revision: Annotated[str, Field(min_length=1)]
    resource_identity: Annotated[str, Field(min_length=1)]
    contradiction_score: Annotated[float, Field(ge=0, le=1)]
    entailment_score: Annotated[float, Field(ge=0, le=1)]
    neutral_score: Annotated[float, Field(ge=0, le=1)]
    selected_label: NliLabel
    elapsed_milliseconds: Annotated[int, Field(ge=0)]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        execution = NaturalLanguageInferenceExecution(
            model_id=self.model_id,
            model_revision=self.model_revision,
            resource_identity=self.resource_identity,
            contradiction_score=self.contradiction_score,
            entailment_score=self.entailment_score,
            neutral_score=self.neutral_score,
            elapsed_milliseconds=self.elapsed_milliseconds,
        )
        if self.selected_label is not execution.selected_label:
            raise ValueError("NLI selected label does not match its scores.")
        if self.id != nli_observation_id(
            proposition_id=self.proposition_id,
            premise_sha256=self.premise_sha256,
            hypothesis_sha256=self.hypothesis_sha256,
            execution=execution,
        ):
            raise ValueError("NliObservation ID does not match its contents.")
        return self


class PropositionDecision(BaseModel):
    """KoteKomi's admission decision over Qwen and NLI evidence."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["proposition_decision_v1"] = "proposition_decision_v1"
    id: Annotated[str, Field(pattern=r"^pdc_[a-f0-9]{24}$")]
    proposition_id: Annotated[str, Field(pattern=r"^cpr_[a-f0-9]{24}$")]
    qwen_judgment_id: Annotated[str, Field(pattern=r"^spj_[a-f0-9]{24}$")] | None
    nli_observation_id: Annotated[str, Field(pattern=r"^nlo_[a-f0-9]{24}$")] | None
    disposition: PropositionDisposition
    hold_reason: PropositionHoldReason | None
    entailment_threshold: Annotated[float, Field(ge=0, le=1)]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if self.disposition is PropositionDisposition.SUPPORTED:
            if self.hold_reason is not None or self.nli_observation_id is None:
                raise ValueError("A supported proposition requires complete evidence.")
        elif self.hold_reason is None:
            raise ValueError("A held proposition requires a reason.")
        expected = _id(
            "pdc",
            self.proposition_id,
            self.qwen_judgment_id or "",
            self.nli_observation_id or "",
            self.disposition.value,
            self.hold_reason.value if self.hold_reason else "",
            format(self.entailment_threshold, ".8f"),
        )
        if self.id != expected:
            raise ValueError("PropositionDecision ID does not match its contents.")
        return self


def complete_proposition_id(
    *, kind: PropositionKind, subject_record_id: str, text: str, evidence_target_id: str
) -> str:
    return _id("cpr", kind.value, subject_record_id, text, evidence_target_id)


def build_complete_proposition(
    *, kind: PropositionKind, subject_record_id: str, text: str, evidence_target_id: str
) -> CompleteProposition:
    return CompleteProposition(
        id=complete_proposition_id(
            kind=kind,
            subject_record_id=subject_record_id,
            text=text,
            evidence_target_id=evidence_target_id,
        ),
        kind=kind,
        subject_record_id=subject_record_id,
        text=text,
        evidence_target_id=evidence_target_id,
    )


def build_nli_observation(
    *,
    proposition_id: str,
    premise: str,
    hypothesis: str,
    execution: NaturalLanguageInferenceExecution,
) -> NliObservation:
    premise_digest = hashlib.sha256(premise.encode()).hexdigest()
    hypothesis_digest = hashlib.sha256(hypothesis.encode()).hexdigest()
    return NliObservation(
        id=nli_observation_id(
            proposition_id=proposition_id,
            premise_sha256=premise_digest,
            hypothesis_sha256=hypothesis_digest,
            execution=execution,
        ),
        proposition_id=proposition_id,
        premise_sha256=premise_digest,
        hypothesis_sha256=hypothesis_digest,
        model_id=execution.model_id,
        model_revision=execution.model_revision,
        resource_identity=execution.resource_identity,
        contradiction_score=execution.contradiction_score,
        entailment_score=execution.entailment_score,
        neutral_score=execution.neutral_score,
        selected_label=execution.selected_label,
        elapsed_milliseconds=execution.elapsed_milliseconds,
    )


def nli_observation_id(
    *,
    proposition_id: str,
    premise_sha256: str,
    hypothesis_sha256: str,
    execution: NaturalLanguageInferenceExecution,
) -> str:
    return _id(
        "nlo",
        proposition_id,
        premise_sha256,
        hypothesis_sha256,
        execution.model_id,
        execution.model_revision,
        execution.resource_identity,
        format(execution.contradiction_score, ".8f"),
        format(execution.entailment_score, ".8f"),
        format(execution.neutral_score, ".8f"),
        str(execution.elapsed_milliseconds),
    )


def build_proposition_decision(
    *,
    proposition_id: str,
    qwen_judgment_id: str | None,
    nli_observation: NliObservation | None,
    qwen_directly_supported: bool | None,
    entailment_threshold: float,
) -> PropositionDecision:
    disposition = PropositionDisposition.HELD
    reason: PropositionHoldReason | None = PropositionHoldReason.QWEN_UNAVAILABLE
    if qwen_directly_supported is False:
        reason = PropositionHoldReason.QWEN_NON_DIRECT_SUPPORT
    elif qwen_directly_supported:
        if nli_observation is None:
            reason = PropositionHoldReason.NLI_UNAVAILABLE
        elif nli_observation.selected_label is NliLabel.CONTRADICTION:
            reason = PropositionHoldReason.NLI_CONTRADICTION
        elif nli_observation.selected_label is NliLabel.NEUTRAL:
            reason = PropositionHoldReason.NLI_NEUTRAL
        elif nli_observation.entailment_score < entailment_threshold:
            reason = PropositionHoldReason.NLI_LOW_CONFIDENCE
        else:
            disposition = PropositionDisposition.SUPPORTED
            reason = None
    identifier = _id(
        "pdc",
        proposition_id,
        qwen_judgment_id or "",
        nli_observation.id if nli_observation else "",
        disposition.value,
        reason.value if reason else "",
        format(entailment_threshold, ".8f"),
    )
    return PropositionDecision(
        id=identifier,
        proposition_id=proposition_id,
        qwen_judgment_id=qwen_judgment_id,
        nli_observation_id=nli_observation.id if nli_observation else None,
        disposition=disposition,
        hold_reason=reason,
        entailment_threshold=entailment_threshold,
    )


def canonical_complete_proposition_bytes(proposition: CompleteProposition) -> bytes:
    return _canonical_bytes(proposition)


def _canonical_bytes(value: BaseModel) -> bytes:
    return (
        json.dumps(
            value.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )
        + "\n"
    ).encode()


def _id(prefix: str, *parts: str) -> str:
    payload = "\x1f".join(parts).encode()
    return f"{prefix}_{hashlib.sha256(payload).hexdigest()[:24]}"
