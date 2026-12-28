"""Source-bound, provider-neutral predicate/argument candidates at HP-4 to HP-6.

The receipt is candidate evidence only. Its complete state means the provider
frame has an exact predicate and mapped arguments, not a qualified proposition.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Annotated, Literal, Protocol, cast

from kotekomi_domain.models import JsonValue
from pydantic import BaseModel, ConfigDict, Field

from kotekomi_application.event_entity_connections import (
    EventEntityLinguisticToken,
    event_entity_linguistic_evidence_from_trace,
)
from kotekomi_application.extraction_stage_trace import (
    ExtractionStageStatus,
    ExtractionStageTrace,
    build_extraction_stage_trace,
)
from kotekomi_application.hybrid_event_triggers import (
    HybridEventTriggerPreview,
    HybridEventTriggerStatus,
    hybrid_event_trigger_preview_sha256,
)
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.source_token_windows import SourceTokenWindow, source_token_windows

_SHA256 = r"^[a-f0-9]{64}$"
PREDICATE_ARGUMENT_STAGE = "predicate_argument_candidates"
PREDICATE_ARGUMENT_VERSION = "predicate_argument_receipt_v1"
PREDICATE_ARGUMENT_RESOURCE_PIN = "predicate_argument_specialist_v1"


class PredicateRoleInterval(BaseModel):
    """Provider-neutral half-open interval; display text has no Source authority."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    label: Annotated[str, Field(min_length=1)]
    start: Annotated[int, Field(ge=0)]
    end: Annotated[int, Field(gt=0)]
    display_text: str | None = None


class PredicateArgumentOutput(BaseModel):
    """Exact adapter output before any Source projection or role decision."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    token_echo: tuple[str, ...]
    frames: tuple[tuple[PredicateRoleInterval, ...], ...]


class PredicateArgumentUnavailable(RuntimeError):
    """Configured specialist failed to produce a valid candidate batch."""


class PredicateArgumentProposer(Protocol):
    @property
    def model_fingerprint(self) -> str: ...

    def propose(
        self, windows: tuple[tuple[str, ...], ...]
    ) -> tuple[PredicateArgumentOutput, ...]: ...


class PredicateArgumentRole(BaseModel):
    """One role candidate bound to the original, unrenumbered parser tokens."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    label: str
    source_range: SourceRange
    token_ids: tuple[str, ...]


class PredicateArgumentFrame(BaseModel):
    """Exact projected frame or a visibly held candidate; not semantic acceptance."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    status: Literal["complete", "held"]
    roles: tuple[PredicateArgumentRole, ...]
    hold_reason: Literal["predicate_cardinality", "argument_missing"] | None = None


class PredicateArgumentReceipt(BaseModel):
    """One versioned receipt binding a specialist result to an immutable HP-4 trace."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    schema_version: Literal["predicate_argument_receipt_v1"] = "predicate_argument_receipt_v1"
    parent_preview_id: Annotated[str, Field(min_length=1)]
    parent_preview_sha256: Annotated[str, Field(pattern=_SHA256)]
    linguistic_trace_id: Annotated[str, Field(pattern=r"^xst_[a-f0-9]{24}$")]
    source_segment_id: Annotated[str, Field(min_length=1)]
    source_text_sha256: Annotated[str, Field(pattern=_SHA256)]
    sentence_id: Annotated[str, Field(min_length=1)]
    model_fingerprint: Annotated[str, Field(pattern=_SHA256)]
    raw_result: PredicateArgumentOutput
    raw_result_sha256: Annotated[str, Field(pattern=_SHA256)]
    frames: tuple[PredicateArgumentFrame, ...]


def build_predicate_argument_receipt(
    *,
    parent: HybridEventTriggerPreview,
    source_text: str,
    source_segment_id: str,
    sentence_id: str,
    model_fingerprint: str,
    output: PredicateArgumentOutput,
) -> PredicateArgumentReceipt:
    """Project candidate evidence only from the retained authoritative HP-4 tokens."""
    traces = tuple(
        t
        for t in parent.traces
        if t.stage_id == "linguistic_analysis" and t.source_segment_id == source_segment_id
    )
    if len(traces) != 1:
        raise ValueError("Predicate argument receipt requires one retained linguistic trace.")
    (trace,) = traces
    linguistic = event_entity_linguistic_evidence_from_trace(trace, source_text=source_text)
    windows = tuple(
        w
        for w in source_token_windows(source_text, linguistic.tokens)
        if w.tokens[0].sentence_id == sentence_id
    )
    if len(windows) != 1:
        raise ValueError("Predicate argument receipt requires one exact sentence window.")
    return _project_receipt(parent, trace, windows[0], model_fingerprint, output)


def _project_receipt(
    parent: HybridEventTriggerPreview,
    trace: ExtractionStageTrace,
    window: SourceTokenWindow,
    model_fingerprint: str,
    output: PredicateArgumentOutput,
) -> PredicateArgumentReceipt:
    aligned = window.bind_echo(output.token_echo)
    frames: list[PredicateArgumentFrame] = []
    for frame in output.frames:
        roles: list[PredicateArgumentRole] = []
        for interval in frame:
            projected = aligned.project_role(interval.label, interval.start, interval.end)
            roles.append(
                PredicateArgumentRole(
                    label=projected.label,
                    source_range=projected.source_range,
                    token_ids=projected.token_ids,
                )
            )
        predicates = sum(role.label == "PRED" for role in roles)
        reason: Literal["predicate_cardinality", "argument_missing"] | None = (
            "predicate_cardinality"
            if predicates != 1
            else "argument_missing"
            if len(roles) <= 1
            else None
        )
        frames.append(
            PredicateArgumentFrame(
                status="held" if reason else "complete",
                roles=tuple(roles),
                hold_reason=reason,
            )
        )
    return PredicateArgumentReceipt(
        parent_preview_id=parent.id,
        parent_preview_sha256=hybrid_event_trigger_preview_sha256(parent),
        linguistic_trace_id=trace.id,
        source_segment_id=trace.source_segment_id,
        source_text_sha256=window.source_text_sha256,
        sentence_id=window.tokens[0].sentence_id,
        model_fingerprint=model_fingerprint,
        raw_result=output,
        raw_result_sha256=hashlib.sha256(output.model_dump_json().encode()).hexdigest(),
        frames=tuple(frames),
    )


def propose_predicate_argument_receipts(
    parent: HybridEventTriggerPreview,
    sources: Mapping[str, str],
    proposer: PredicateArgumentProposer,
) -> tuple[PredicateArgumentReceipt, ...]:
    """One provider batch for the retained HP-4 windows; no re-tokenization."""
    windows: list[tuple[ExtractionStageTrace, SourceTokenWindow]] = []
    for trace in parent.traces:
        if (
            trace.stage_id != "linguistic_analysis"
            or trace.status is not ExtractionStageStatus.COMPLETED
        ):
            continue
        if trace.source_segment_id not in sources:
            raise ValueError("Predicate argument linguistic trace references foreign Source.")
        text = sources[trace.source_segment_id]
        linguistic = event_entity_linguistic_evidence_from_trace(trace, source_text=text)
        windows.extend((trace, window) for window in source_token_windows(text, linguistic.tokens))
    if not windows:
        return ()
    if len(
        {(trace.source_segment_id, window.tokens[0].sentence_id) for trace, window in windows}
    ) != len(windows):
        raise ValueError("Predicate argument batch repeats Source sentence windows.")
    outputs = proposer.propose(tuple(window.token_texts for _, window in windows))
    if len(outputs) != len(windows):
        raise PredicateArgumentUnavailable(
            "Predicate argument batch returned incomplete window coverage."
        )
    return tuple(
        _project_receipt(parent, trace, window, proposer.model_fingerprint, output)
        for (trace, window), output in zip(windows, outputs, strict=True)
    )


def validate_predicate_argument_policy(
    parent: HybridEventTriggerPreview,
    traces: tuple[ExtractionStageTrace, ...],
    expected_fingerprint: str | None,
) -> None:
    """Bind ordinary cold receipt coverage to the actual specialist policy pin.

    Exact Source/role replay remains in replay_predicate_argument_trace. Here
    the retained HP-4 sentence membership detects omitted, foreign, or stale
    specialist receipts before a Paragraph Receipt is reused.
    """
    receipts = tuple(
        PredicateArgumentReceipt.model_validate_json(json.dumps(t.output.get("receipt")))
        for t in traces
        if t.stage_id == PREDICATE_ARGUMENT_STAGE
    )
    if expected_fingerprint is None:
        if receipts:
            raise ValueError("Ordinary Paragraph Receipt has unconfigured specialist evidence.")
        return
    expected: set[tuple[str, str]] = set()
    if parent.terminal_status is not HybridEventTriggerStatus.BLOCKED:
        for trace in parent.traces:
            if (
                trace.stage_id != "linguistic_analysis"
                or trace.status is not ExtractionStageStatus.COMPLETED
            ):
                continue
            tokens = trace.output.get("tokens")
            if not isinstance(tokens, list):
                raise ValueError("Predicate argument policy requires a retained token list.")
            expected.update(
                (
                    trace.source_segment_id,
                    EventEntityLinguisticToken.model_validate(item).sentence_id,
                )
                for item in tokens
            )
    actual = {(r.source_segment_id, r.sentence_id) for r in receipts}
    if (
        actual != expected
        or len(actual) != len(receipts)
        or any(r.model_fingerprint != expected_fingerprint for r in receipts)
    ):
        raise ValueError(
            "Paragraph Receipt specialist fingerprint or Source window coverage is stale."
        )


def predicate_argument_trace(
    receipt: PredicateArgumentReceipt,
    parent: HybridEventTriggerPreview,
    source_text: str,
) -> ExtractionStageTrace:
    """Reproject receipt bytes, then attach them to HP-6 as derived evidence."""
    expected = build_predicate_argument_receipt(
        parent=parent,
        source_text=source_text,
        source_segment_id=receipt.source_segment_id,
        sentence_id=receipt.sentence_id,
        model_fingerprint=receipt.model_fingerprint,
        output=receipt.raw_result,
    )
    if receipt != expected:
        raise ValueError("Predicate argument receipt differs from retained Source and lineage.")
    ready = any(frame.status == "complete" for frame in receipt.frames)
    return build_extraction_stage_trace(
        trace_run_id=f"predicate_arguments:{parent.id}:{receipt.source_segment_id}:{receipt.sentence_id}",
        ordinal=0,
        stage_id=PREDICATE_ARGUMENT_STAGE,
        stage_version=PREDICATE_ARGUMENT_VERSION,
        producer_id="predicate_argument_receipt",
        source_segment_id=receipt.source_segment_id,
        source_text_sha256=receipt.source_text_sha256,
        parent_trace_ids=(receipt.linguistic_trace_id,),
        input_record_ids=(parent.id,),
        configuration={"model_fingerprint": receipt.model_fingerprint},
        input_payload={
            "parent_preview_sha256": receipt.parent_preview_sha256,
            "raw_result_sha256": receipt.raw_result_sha256,
        },
        output_payload={"receipt": cast(JsonValue, receipt.model_dump(mode="json"))},
        status=ExtractionStageStatus.COMPLETED if ready else ExtractionStageStatus.BLOCKED,
        diagnostics=() if ready else ("predicate_argument_candidates_held",),
    )


def replay_predicate_argument_trace(
    trace: ExtractionStageTrace,
    parent: HybridEventTriggerPreview,
    source_text: str,
) -> PredicateArgumentReceipt:
    """Cold replay rejects fabricated, stale or unsupported receipt wrappers."""
    if trace.stage_id != PREDICATE_ARGUMENT_STAGE:
        raise ValueError("Not a Predicate argument candidate trace.")
    receipt = PredicateArgumentReceipt.model_validate_json(json.dumps(trace.output.get("receipt")))
    if trace != predicate_argument_trace(receipt, parent, source_text):
        raise ValueError("Predicate argument trace differs from retained Source and lineage.")
    return receipt
