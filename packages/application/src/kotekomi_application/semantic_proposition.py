"""Typed complete-proposition and independent NLI evidence contracts."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.source_ranges import (
    PredicateArgumentRole,
    SourceCitationMarker,
    SourceRange,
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


NATIVE_PREDICATE_CONTEXT_ROLE_POLICY_ID = "native_literal_roles_v5"
NATIVE_NESTED_SUBJECT_ROLE_POLICY_ID = "native_literal_roles_v6"
NATIVE_LITERAL_SUBJECT_ROLE_POLICY_ID = "native_literal_roles_v7"
NATIVE_LITERAL_SCOPE_ROLE_POLICY_ID = "native_literal_roles_v8"
NATIVE_PURPOSE_ROLE_POLICY_ID = "native_literal_roles_v9"
NATIVE_LITERAL_ROLE_POLICY_ID = NATIVE_PURPOSE_ROLE_POLICY_ID
NATIVE_PREDICATE_CONTEXT_ROLE_POLICIES = (
    NATIVE_PREDICATE_CONTEXT_ROLE_POLICY_ID,
    NATIVE_NESTED_SUBJECT_ROLE_POLICY_ID,
    NATIVE_LITERAL_SUBJECT_ROLE_POLICY_ID,
    NATIVE_LITERAL_SCOPE_ROLE_POLICY_ID,
    NATIVE_PURPOSE_ROLE_POLICY_ID,
)
NATIVE_AUXILIARY_ROLE_POLICIES = (
    "native_literal_roles_v4",
    *NATIVE_PREDICATE_CONTEXT_ROLE_POLICIES,
)
NativeAuxiliaryPresentationPolicy = Literal["native_finite_perfect_presentation_v1"]
NATIVE_AUXILIARY_PRESENTATION_POLICY_ID: NativeAuxiliaryPresentationPolicy = (
    "native_finite_perfect_presentation_v1"
)
NATIVE_LITERAL_ROLE_POLICIES = (
    "native_literal_roles_v2",
    "native_literal_roles_v3",
    *NATIVE_AUXILIARY_ROLE_POLICIES,
)


class DirectSourceEvent(BaseModel):
    """One exact Source argument packet; no identity or review decisions."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    subject: SourceRange
    subject_name: SourceRange | None
    predicate: SourceRange
    predicate_label: Annotated[str, Field(min_length=1)]
    object: SourceRange
    native_object_prefix: SourceRange | None = Field(default=None, exclude_if=lambda v: v is None)
    time: SourceRange | None = None
    manner: SourceRange | None = Field(default=None, exclude_if=lambda v: v is None)
    purpose: SourceRange | None = Field(default=None, exclude_if=lambda v: v is None)
    predicate_auxiliaries: tuple[SourceRange, ...] = Field(default=(), exclude_if=lambda v: not v)
    predicate_context_roles: tuple[PredicateArgumentRole, ...] = Field(
        default=(), exclude_if=lambda v: not v
    )
    time_attachment_token_id: Annotated[str, Field(pattern=r"^t[1-9][0-9]*$")] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    citation_markers: tuple[SourceCitationMarker, ...] = Field(
        default=(), exclude_if=lambda v: not v
    )
    statement: SourceRange
    unasserted_prefix: SourceRange | None = Field(default=None, exclude_if=lambda v: v is None)
    reporting_carrier: SourceRange | None = Field(default=None, exclude_if=lambda v: v is None)

    @property
    def complete_native_literal_subject(self) -> bool:
        """Initial automatic literal-subject scope: no unasserted or inferred role extent."""
        return (
            self.subject_name is None
            and self.unasserted_prefix is None
            and self.reporting_carrier is None
            and self.native_object_prefix is None
            and not self.predicate_auxiliaries
            and not self.predicate_context_roles
            and self.time is None
            and self.manner is None
            and self.purpose is None
        )

    @property
    def predicate_expression(self) -> SourceRange:
        """The exact verbal interval, retaining auxiliaries and intervening source words."""
        start = (
            self.predicate_auxiliaries[0].start
            if self.predicate_auxiliaries
            else self.predicate.start
        )
        end = self.predicate.end
        return SourceRange(
            start=start,
            end=end,
            text=self.statement.text[start - self.statement.start : end - self.statement.start],
        )

    @model_validator(mode="after")
    def validate_ranges(self) -> Self:
        def contains(outer: SourceRange, inner: SourceRange) -> bool:
            return (
                outer.start <= inner.start < inner.end <= outer.end
                and outer.text[inner.start - outer.start : inner.end - outer.start] == inner.text
            )

        if self.native_object_prefix is not None and (
            self.native_object_prefix.start != self.object.start
            or self.native_object_prefix.end >= self.object.end
            or not contains(self.object, self.native_object_prefix)
        ):
            raise ValueError(
                "Native object completion must retain its exact shorter source prefix."
            )
        parts = sorted(
            (
                self.subject,
                self.predicate,
                *self.predicate_auxiliaries,
                *(role.source_range for role in self.predicate_context_roles),
                self.object,
                *((self.time,) if self.time else ()),
                *((self.manner,) if self.manner else ()),
                *((self.purpose,) if self.purpose else ()),
                *((self.reporting_carrier,) if self.reporting_carrier else ()),
            ),
            key=lambda r: r.start,
        )
        citations = tuple(marker.source_range for marker in self.citation_markers)
        if (
            citations != tuple(sorted(citations, key=lambda span: span.start))
            or len({marker.reference_id for marker in self.citation_markers}) != len(citations)
            or any(a.end > b.start for a, b in zip(citations, citations[1:], strict=False))
            or any(
                part.start < marker.end and marker.start < part.end
                for part in parts
                for marker in citations
            )
        ):
            raise ValueError(
                "Direct Source Event citation markers overlap semantic roles or each other."
            )
        if self.unasserted_prefix is not None and (
            self.subject_name is not None or self.unasserted_prefix.end != self.statement.start
        ):
            raise ValueError("An unasserted prefix belongs only to a literal-subject review.")
        if (
            (self.subject_name is not None and not contains(self.subject, self.subject_name))
            or (
                self.reporting_carrier is not None
                and (
                    self.subject_name is not None or self.reporting_carrier.end > self.subject.start
                )
            )
            or (self.time_attachment_token_id is not None and self.time is None)
            or (
                self.purpose is not None
                and (self.subject_name is None or self.purpose.start < self.object.end)
            )
            or self.predicate_auxiliaries
            != tuple(sorted(self.predicate_auxiliaries, key=lambda r: r.start))
            or any(
                not self.subject.end <= r.start < r.end <= self.predicate.start
                for r in self.predicate_auxiliaries
            )
            or self.predicate_context_roles
            != tuple(sorted(self.predicate_context_roles, key=lambda r: r.source_range.start))
            or any(
                role.label != "ARGM-TMP"
                or not role.token_ids
                or not self.predicate_auxiliaries
                or not self.predicate_auxiliaries[0].end
                <= role.source_range.start
                < role.source_range.end
                <= self.predicate.start
                for role in self.predicate_context_roles
            )
            or not all(contains(self.statement, part) for part in parts)
            or any(a.end > b.start for a, b in zip(parts, parts[1:], strict=False))
            or self.statement.start != parts[0].start
            or self.statement.end != parts[-1].end
            or not self.subject.end
            <= self.predicate.start
            < self.predicate.end
            <= self.object.start
        ):
            raise ValueError("Direct Source Event ranges disagree.")
        return self


class CompleteProposition(BaseModel):
    """One deterministic complete meaning submitted for source-support review."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["complete_proposition_v1", "complete_proposition_v2"] = (
        "complete_proposition_v1"
    )
    id: Annotated[str, Field(pattern=r"^cpr_[a-f0-9]{24}$")]
    kind: PropositionKind
    subject_record_id: Annotated[str, Field(min_length=1)]
    text: Annotated[str, Field(min_length=1)]
    evidence_target_id: Annotated[str, Field(pattern=r"^etg_[a-f0-9]{24}$")]
    authored_quote_evidence_target_id: (
        Annotated[str, Field(pattern=r"^etg_[a-f0-9]{24}$")] | None
    ) = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        composite = self.authored_quote_evidence_target_id is not None
        if composite != (self.schema_version == "complete_proposition_v2") or (
            composite
            and (
                self.kind is not PropositionKind.EVENT
                or self.evidence_target_id == self.authored_quote_evidence_target_id
            )
        ):
            raise ValueError(
                "Complete quote proposition requires distinct reporting and quote targets."
            )
        if self.text != self.text.strip() or (
            not composite and ("\n" in self.text or "\r" in self.text)
        ):
            raise ValueError(
                "Complete proposition text must be one trimmed line."
                if not composite
                else "Complete quote proposition must preserve its exact source wording."
            )
        if self.id != complete_proposition_id(
            kind=self.kind,
            subject_record_id=self.subject_record_id,
            text=self.text,
            evidence_target_id=self.evidence_target_id,
            authored_quote_evidence_target_id=self.authored_quote_evidence_target_id,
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
    *,
    kind: PropositionKind,
    subject_record_id: str,
    text: str,
    evidence_target_id: str,
    authored_quote_evidence_target_id: str | None = None,
) -> str:
    return _id(
        "cpr",
        kind.value,
        subject_record_id,
        text,
        evidence_target_id,
        *(
            ("authored_quote", authored_quote_evidence_target_id)
            if authored_quote_evidence_target_id is not None
            else ()
        ),
    )


def build_complete_proposition(
    *,
    kind: PropositionKind,
    subject_record_id: str,
    text: str,
    evidence_target_id: str,
    authored_quote_evidence_target_id: str | None = None,
) -> CompleteProposition:
    return CompleteProposition(
        schema_version="complete_proposition_v2"
        if authored_quote_evidence_target_id is not None
        else "complete_proposition_v1",
        id=complete_proposition_id(
            kind=kind,
            subject_record_id=subject_record_id,
            text=text,
            evidence_target_id=evidence_target_id,
            authored_quote_evidence_target_id=authored_quote_evidence_target_id,
        ),
        kind=kind,
        subject_record_id=subject_record_id,
        text=text,
        evidence_target_id=evidence_target_id,
        authored_quote_evidence_target_id=authored_quote_evidence_target_id,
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
