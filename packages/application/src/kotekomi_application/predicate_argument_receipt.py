"""Source-bound, provider-neutral predicate/argument candidates at HP-4 to HP-6.

The receipt is candidate evidence only. Its complete state means the provider
frame has an exact predicate and mapped arguments, not a qualified proposition.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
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
CORE_PREDICATE_ROLES = frozenset({"ARG0", "ARG1", "ARG2", "ARG3", "ARG4", "ARG5"})
PREDICATE_ARGUMENT_STAGE = "predicate_argument_candidates"
PREDICATE_ARGUMENT_VERSION = "predicate_argument_receipt_v1"
PREDICATE_ARGUMENT_RESOURCE_PIN = "predicate_argument_specialist_v1"
PREDICATE_ARGUMENT_OBSERVATION_STAGE = "predicate_argument_observation"
PREDICATE_ARGUMENT_DISCOVERY_PIN = "predicate_argument_discovery_v1"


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


def complete_predicate_frame(
    receipt: PredicateArgumentReceipt, predicate_span: tuple[int, int]
) -> PredicateArgumentFrame | None:
    """Choose the unique complete native frame for this exact predicate."""
    matches = tuple(
        frame
        for frame in receipt.frames
        if frame.status == "complete"
        and any(
            role.label == "PRED"
            and (role.source_range.start, role.source_range.end) == predicate_span
            for role in frame.roles
        )
    )
    if len(matches) != 1 or sum(role.label == "PRED" for role in matches[0].roles) != 1:
        return None
    return matches[0]


# The exact trace/receipt pair is passed forward only after the existing source replay.
type PredicateArgumentCandidate = tuple[ExtractionStageTrace, PredicateArgumentReceipt]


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
        frames=_project_frames(window, output),
    )


def _project_frames(
    window: SourceTokenWindow, output: PredicateArgumentOutput
) -> tuple[PredicateArgumentFrame, ...]:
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
    return tuple(frames)


class PredicateArgumentWindowObservation(BaseModel):
    """Provider output for a retained HP-4 sentence, before Event decisions."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    sentence_id: str
    output: PredicateArgumentOutput


def _windows(trace: ExtractionStageTrace, source_text: str) -> tuple[SourceTokenWindow, ...]:
    linguistic = event_entity_linguistic_evidence_from_trace(trace, source_text=source_text)
    return source_token_windows(source_text, linguistic.tokens)


def _observation_trace(
    linguistic: ExtractionStageTrace,
    windows: tuple[SourceTokenWindow, ...],
    outputs: tuple[PredicateArgumentOutput, ...],
    fingerprint: str,
) -> tuple[ExtractionStageTrace, frozenset[str]]:
    if not windows or len(windows) != len(outputs):
        raise PredicateArgumentUnavailable(
            "Native predicate observation does not cover its windows."
        )
    observed: list[PredicateArgumentWindowObservation] = []
    predicates: set[str] = set()
    held: list[dict[str, JsonValue]] = []
    for window, output in zip(windows, outputs, strict=True):
        sentence = window.tokens[0].sentence_id
        frames = _project_frames(window, output)
        observed.append(PredicateArgumentWindowObservation(sentence_id=sentence, output=output))
        for index, frame in enumerate(frames):
            roles = tuple(r for r in frame.roles if r.label == "PRED")
            if len(roles) == 1 and len(roles[0].token_ids) == 1:
                predicates.add(roles[0].token_ids[0])
            else:
                held.append(
                    {
                        "sentence_id": sentence,
                        "frame_index": index,
                        "reason": "multi_token_predicate"
                        if len(roles) == 1
                        else "predicate_cardinality",
                        "token_ids": [token_id for role in roles for token_id in role.token_ids],
                    }
                )
    trace = build_extraction_stage_trace(
        trace_run_id=linguistic.trace_run_id,
        ordinal=2,
        stage_id=PREDICATE_ARGUMENT_OBSERVATION_STAGE,
        stage_version=PREDICATE_ARGUMENT_DISCOVERY_PIN,
        producer_id="predicate_argument_proposer",
        source_segment_id=linguistic.source_segment_id,
        source_text_sha256=linguistic.source_text_sha256,
        parent_trace_ids=(linguistic.id,),
        configuration={"model_fingerprint": fingerprint},
        input_payload={
            "windows": [
                {
                    "sentence_id": window.tokens[0].sentence_id,
                    "token_ids": [t.token_id for t in window.tokens],
                }
                for window in windows
            ]
        },
        output_payload={
            "observations": [cast(JsonValue, item.model_dump(mode="json")) for item in observed],
            "predicate_token_ids": cast(JsonValue, sorted(predicates)),
            "unroutable_frames": cast(JsonValue, held),
        },
        status=ExtractionStageStatus.COMPLETED,
    )
    return trace, frozenset(predicates)


def observe_predicate_arguments(
    inputs: tuple[tuple[ExtractionStageTrace, str], ...],
    proposer: PredicateArgumentProposer,
) -> dict[str, tuple[ExtractionStageTrace, frozenset[str]]]:
    """One native batch across all authoritative linguistic windows of a paragraph."""
    batches = tuple((trace, _windows(trace, source)) for trace, source in inputs)
    windows = tuple(window.token_texts for _, batch in batches for window in batch)
    if not windows:
        return {}
    outputs = proposer.propose(windows)
    if len(outputs) != len(windows):
        raise PredicateArgumentUnavailable(
            "Predicate argument batch returned incomplete window coverage."
        )
    observations: dict[str, tuple[ExtractionStageTrace, frozenset[str]]] = {}
    offset = 0
    for trace, batch in batches:
        end = offset + len(batch)
        if trace.id in observations:
            raise ValueError("Native predicate observation repeats linguistic evidence.")
        observations[trace.id] = _observation_trace(
            trace, batch, outputs[offset:end], proposer.model_fingerprint
        )
        offset = end
    return observations


@dataclass(frozen=True)
class PredicateArgumentStageEvidence:
    receipt: PredicateArgumentReceipt
    observation: ExtractionStageTrace | None = None
    derived: ExtractionStageTrace | None = None


def _observed_predicate_arguments(
    parent: HybridEventTriggerPreview,
    sources: Mapping[str, str],
) -> tuple[PredicateArgumentStageEvidence, ...]:
    """Cold-project the one earlier native observation onto the retained HP-4 parent."""
    receipts: list[PredicateArgumentStageEvidence] = []
    linguistic_by_id = {t.id: t for t in parent.traces if t.stage_id == "linguistic_analysis"}
    consumed: set[str] = set()
    for trace in parent.traces:
        if trace.stage_id != PREDICATE_ARGUMENT_OBSERVATION_STAGE:
            continue
        if len(trace.parent_trace_ids) != 1 or trace.parent_trace_ids[0] not in linguistic_by_id:
            raise ValueError("Native predicate observation lacks its exact linguistic parent.")
        linguistic = linguistic_by_id[trace.parent_trace_ids[0]]
        if linguistic.id in consumed or trace.source_segment_id not in sources:
            raise ValueError("Native predicate observation repeats or leaves its Source.")
        consumed.add(linguistic.id)
        windows = _windows(linguistic, sources[trace.source_segment_id])
        observations = trace.output.get("observations")
        fingerprint = trace.configuration.get("model_fingerprint")
        if not isinstance(observations, list) or not isinstance(fingerprint, str):
            raise ValueError("Native predicate observation has invalid typed output.")
        outputs = tuple(
            PredicateArgumentWindowObservation.model_validate_json(json.dumps(item)).output
            for item in observations
        )
        expected, _ = _observation_trace(linguistic, windows, outputs, fingerprint)
        if trace != expected:
            raise ValueError(
                "Native predicate observation differs from retained Source and geometry."
            )
        receipts.extend(
            PredicateArgumentStageEvidence(
                _project_receipt(parent, linguistic, window, fingerprint, output),
                observation=trace,
            )
            for window, output in zip(windows, outputs, strict=True)
        )
    if consumed and consumed != set(linguistic_by_id):
        raise ValueError("Native predicate observations omit retained linguistic evidence.")
    if consumed and len({t.source_segment_id for t in linguistic_by_id.values()}) != len(
        linguistic_by_id
    ):
        raise ValueError("Predicate argument receipt requires one retained linguistic trace.")
    if len(
        {(item.receipt.source_segment_id, item.receipt.sentence_id) for item in receipts}
    ) != len(receipts):
        raise ValueError("Predicate argument receipts repeat a Source sentence window.")
    return tuple(receipts)


def receipts_from_predicate_argument_observations(
    parent: HybridEventTriggerPreview,
    sources: Mapping[str, str],
) -> tuple[PredicateArgumentReceipt, ...]:
    return tuple(item.receipt for item in _observed_predicate_arguments(parent, sources))


def validate_predicate_argument_policy(
    parent: HybridEventTriggerPreview,
    traces: tuple[ExtractionStageTrace, ...],
    expected_fingerprint: str | None,
    *,
    native_discovery: bool = False,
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
    if native_discovery:
        expected_parents = {
            trace.id
            for trace in parent.traces
            if trace.stage_id == "linguistic_analysis"
            and trace.status is ExtractionStageStatus.COMPLETED
        }
        observations = tuple(
            t for t in parent.traces if t.stage_id == PREDICATE_ARGUMENT_OBSERVATION_STAGE
        )
        if (
            len(observations) != len(expected_parents)
            or {p for t in observations for p in t.parent_trace_ids} != expected_parents
            or any(
                t.configuration.get("model_fingerprint") != expected_fingerprint
                for t in observations
            )
        ):
            raise ValueError(
                "Native predicate discovery lacks exact specialist observation coverage."
            )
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
    return _trace_for_verified_receipt(receipt, parent)


def _trace_for_verified_receipt(
    receipt: PredicateArgumentReceipt, parent: HybridEventTriggerPreview
) -> ExtractionStageTrace:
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


def predicate_argument_receipt_from_trace(trace: ExtractionStageTrace) -> PredicateArgumentReceipt:
    """Decode the typed receipt; callers still own source/lineage verification."""
    if trace.stage_id != PREDICATE_ARGUMENT_STAGE:
        raise ValueError("Not a Predicate argument candidate trace.")
    return PredicateArgumentReceipt.model_validate_json(json.dumps(trace.output.get("receipt")))


def replay_predicate_argument_trace(
    trace: ExtractionStageTrace,
    parent: HybridEventTriggerPreview,
    source_text: str,
) -> PredicateArgumentReceipt:
    """Cold replay rejects fabricated, stale or unsupported receipt wrappers."""
    receipt = predicate_argument_receipt_from_trace(trace)
    if trace != predicate_argument_trace(receipt, parent, source_text):
        raise ValueError("Predicate argument trace differs from retained Source and lineage.")
    return receipt


def replay_predicate_argument_stage_evidence(
    parent: HybridEventTriggerPreview,
    sources: Mapping[str, str],
    *,
    derived_traces: tuple[ExtractionStageTrace, ...] | None,
) -> tuple[PredicateArgumentStageEvidence, ...]:
    """Read actual HP4 observations, and join HP6 only when its output exists.

    Reuse exact HP4 role projection for current receipts. Legacy HP6-only
    archives retain their independent source replay. Never create a stage
    output merely to make a live candidate visible.
    """
    observed = _observed_predicate_arguments(parent, sources)
    if derived_traces is None:
        return observed
    by_window = {
        (item.receipt.source_segment_id, item.receipt.sentence_id): item for item in observed
    }
    verified: list[PredicateArgumentStageEvidence] = []
    seen: set[tuple[str, str]] = set()
    for trace in derived_traces:
        if trace.source_segment_id not in sources:
            raise ValueError("Predicate argument trace references a foreign Source segment.")
        receipt = predicate_argument_receipt_from_trace(trace)
        key = (receipt.source_segment_id, receipt.sentence_id)
        if key in seen:
            raise ValueError("Predicate argument receipts repeat a Source sentence window.")
        seen.add(key)
        earlier = by_window.get(key)
        if observed:
            if earlier is None or earlier.receipt != receipt:
                raise ValueError(
                    "Predicate argument trace differs; HP-6 predicate receipts differ "
                    "from earlier native observations."
                )
            if trace != _trace_for_verified_receipt(earlier.receipt, parent):
                raise ValueError(
                    "Predicate argument trace differs from retained Source and lineage."
                )
        else:
            receipt = replay_predicate_argument_trace(
                trace, parent, sources[trace.source_segment_id]
            )
        verified.append(
            PredicateArgumentStageEvidence(receipt, earlier.observation if earlier else None, trace)
        )
    if observed and seen != set(by_window):
        raise ValueError(
            "Predicate argument trace differs; HP-6 predicate receipts differ "
            "from earlier native observations."
        )
    if observed:
        # Archive order of the derived wrappers can differ. The same live
        # source observation order remains authoritative for candidate display.
        by_verified_window = {
            (item.receipt.source_segment_id, item.receipt.sentence_id): item for item in verified
        }
        return tuple(by_verified_window[key] for key in by_window)
    return tuple(verified)
