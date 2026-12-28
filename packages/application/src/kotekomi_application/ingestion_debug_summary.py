"""Compact, typed debugging handoff for an agent with local Archive access."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from typing import Literal

from kotekomi_domain import DocumentReferenceKind
from kotekomi_domain.models import JsonValue
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.composition_inspection import (
    COMPOSITION_LAYER,
    INSPECTION_LAYERS,
    composition_inspection_records,
    validate_composition_outcome_handle,
)
from kotekomi_application.ingestion_inspection import (
    STAGE_ORDER,
    ArtifactHandle,
    InspectionContext,
    InspectionRecord,
    ParagraphAnnotationProfile,
    ParagraphInput,
    ParagraphSnapshot,
    build_profile,
)
from kotekomi_application.source_ranges import document_reference_sha256

OperationMode = Literal["ingestion", "replay"]
OperationStatus = Literal["running", "complete", "failed", "source_captured_composition_failed"]


class SummaryRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class SnapshotOperation(SummaryRecord):
    mode: OperationMode
    status: OperationStatus
    exit_code: int | None = None
    ingestion_run_id: str | None = None

    @model_validator(mode="after")
    def validate_captured_source(self) -> SnapshotOperation:
        if self.status != "source_captured_composition_failed":
            return self
        if self.exit_code != 0:
            raise ValueError("Retained capture with failed Composition preserves exit code zero.")
        if self.ingestion_run_id is None:
            raise ValueError(
                "Retained capture with failed Composition requires its IngestionRun ID."
            )
        return self


class DebugSource(SummaryRecord):
    representation_id: str
    paragraph_node_id: str
    text_view_id: str | None = None
    node_start_char: int
    text: str
    coordinate_system: Literal["zero_based_paragraph_characters_half_open"] = (
        "zero_based_paragraph_characters_half_open"
    )


class DebugPhase(SummaryRecord):
    stage: str
    status: str
    enabled: bool
    diagnostic_count: int = Field(default=0, ge=0)


class DebugRecord(SummaryRecord):
    record_id: str
    record_type: str
    spans: tuple[int, ...]
    data: dict[str, JsonValue]
    related_ids: tuple[str, ...] = ()
    trace_ids: tuple[str, ...] = ()


class DebugSummary(SummaryRecord):
    schema_version: Literal["kotekomi_debug_summary_v2"] = "kotekomi_debug_summary_v2"
    captured_at: datetime
    context: InspectionContext | None = None
    operation: SnapshotOperation
    paragraph_ordinal: int = Field(ge=0)
    paragraph_status: str
    source: DebugSource
    spans: tuple[tuple[int, int], ...] = ()
    phases: tuple[DebugPhase, ...]
    records: dict[str, tuple[DebugRecord, ...]] = Field(default_factory=dict)
    composition_enabled: bool = False
    artifacts: tuple[ArtifactHandle, ...] = ()
    selected_record_id: str | None = None
    errors: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_scope(self) -> DebugSummary:
        if tuple(p.stage for p in self.phases) != STAGE_ORDER:
            raise ValueError("Summary must cover every canonical phase.")
        visible = {p.stage for p in self.phases if p.enabled}
        if self.composition_enabled:
            visible.add(COMPOSITION_LAYER)
        for start, end in self.spans:
            if not 0 <= start < end <= len(self.source.text):
                raise ValueError("Summary span falls outside the paragraph.")
        for stage, records in self.records.items():
            if stage not in visible:
                raise ValueError("Summary record belongs to a hidden phase.")
            for record in records:
                if any(index < 0 or index >= len(self.spans) for index in record.spans):
                    raise ValueError("Summary record references a missing span.")
                if stage == COMPOSITION_LAYER and (
                    "outcome_path" in record.data or "outcome_sha256" in record.data
                ):
                    path = record.data.get("outcome_path")
                    digest = record.data.get("outcome_sha256")
                    if not isinstance(path, str) or not isinstance(digest, str):
                        raise ValueError("Composition summary requires a typed file handle.")
                    validate_composition_outcome_handle(path, digest)
        for artifact in self.artifacts:
            if (
                artifact.stage not in STAGE_ORDER
                or len(artifact.sha256) != 64
                or any(c not in "0123456789abcdef" for c in artifact.sha256)
            ):
                raise ValueError("Invalid stage artifact handle.")
            if not artifact.path.startswith("archive/") or ".." in artifact.path.split("/"):
                raise ValueError("Artifact path must stay in the archive/ namespace.")
        if self.selected_record_id is not None and self.selected_record_id not in {
            r.record_id for records in self.records.values() for r in records
        }:
            raise ValueError("Selected record is not included in the summary.")
        return self

    def clipboard_json(self) -> str:
        # Version and coordinate convention remain explicit; optional empties are omitted.
        payload = self.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
        payload["schema_version"] = self.schema_version
        payload["source"]["coordinate_system"] = self.source.coordinate_system
        import json

        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def resolve_copied_witness(
    summary: DebugSummary,
    paragraphs: Collection[ParagraphInput],
    *,
    projections: Mapping[int, ParagraphSnapshot] | None = None,
) -> tuple[int, InspectionRecord]:
    """Locate a copied semantic-stage or native Source witness in validated saved inputs."""
    selected = [
        (stage, record)
        for stage, records in summary.records.items()
        for record in records
        if record.record_id == summary.selected_record_id
    ]
    context = summary.context
    if context is None or len(selected) != 1:
        raise ValueError("The copied summary must identify one witness and its IngestionRun.")
    ((stage, record),) = selected
    source_owned = record.record_type == "DocumentReference" and stage == "hp2_references"
    native_role = record.record_type == "PredicateArgumentRoleCandidate"
    source = summary.source
    paragraph = next(
        (item for item in paragraphs if item.paragraph_node_id == source.paragraph_node_id), None
    )
    if (
        paragraph is None
        or paragraph.context is None
        or paragraph.context.ingestion_run_id != context.ingestion_run_id
        or (
            not source_owned
            and (
                paragraph.context.receipt_id is None
                or (
                    context.receipt_id is not None
                    and context.receipt_id != paragraph.context.receipt_id
                )
            )
        )
        or paragraph.representation_id != source.representation_id
        or paragraph.node_start_char != source.node_start_char
        or paragraph.text != source.text
    ):
        raise ValueError("The copied witness does not match this Run's saved paragraph.")

    if source_owned:
        bundle = paragraph.bundle
        reference = (
            next((item for item in bundle.references if item.id == record.record_id), None)
            if bundle is not None
            else None
        )
        if (
            bundle is None
            or reference is None
            or reference.kind is not DocumentReferenceKind.CITATION
            or reference.pdf_native_evidence is None
            or reference.marker_node_id != paragraph.paragraph_node_id
            or record.data.get("source_bundle_sha256")
            != bundle.representation.canonical_output_digest
            or record.data.get("source_reference_sha256") != document_reference_sha256(reference)
        ):
            raise ValueError(
                "The copied Source reference does not match the retained Source bundle."
            )
    else:
        artifact = next((item for item in summary.artifacts if item.stage == stage), None)
        if (
            artifact is None
            or artifact not in paragraph.artifacts
            or not any(
                phase.stage_id.value == stage and phase.terminal_status == "complete"
                for phase in paragraph.phase_records
            )
        ):
            raise ValueError("The copied witness does not match a completed stage in the receipt.")

    snapshot = None if projections is None else projections.get(paragraph.ordinal)
    profile = (
        snapshot.profile
        if snapshot is not None and snapshot.context == paragraph.context and snapshot.error is None
        else build_profile(
            text=paragraph.text,
            representation_id=paragraph.representation_id,
            paragraph_node_id=paragraph.paragraph_node_id,
            node_start_char=paragraph.node_start_char,
            stage_outputs=paragraph.stage_outputs,
            bundle=paragraph.bundle,
            receipt_stages=paragraph.phase_records,
        )
    )
    witness = next(
        (
            item
            for item in profile.records
            if (
                _matches_native_role_witness(stage, record, item, profile)
                if native_role
                else item.stage == stage and item.record_id == record.record_id
            )
        ),
        None,
    )
    if (
        witness is None
        or (
            source_owned
            and (
                witness.record_type != record.record_type
                or witness.data != record.data
                or witness.related_ids != record.related_ids
                or witness.trace_ids != record.trace_ids
            )
        )
        or profile.text_view_id is None
        or profile.text_view_id != source.text_view_id
        or tuple((span.start, span.end) for span in witness.spans)
        != tuple(summary.spans[index] for index in record.spans)
    ):
        raise ValueError("The copied witness or its exact TextView range is unavailable.")
    return paragraph.ordinal, witness


def _matches_native_role_witness(
    stage: str, record: DebugRecord, item: InspectionRecord, profile: ParagraphAnnotationProfile
) -> bool:
    """Resolve the same verified role before HP6 and old HP6-only copy IDs.

    Dynamic later assessments may be absent from an earlier copy. The exact
    native frame, token spans, source/receipt lineage and copied evidence
    must otherwise match; unrelated stages retain the normal completed gate.
    """
    if item.record_type != record.record_type:
        return False
    expected_data = dict(item.data)
    expected_traces = item.trace_ids
    expected_related = item.related_ids
    expected_id = item.record_id
    derived = expected_data.get("derived_receipt_trace_id")
    if stage == "hp6_event_semantics" and item.stage == "hp4_event_triggers":
        if not isinstance(derived, str) or len(expected_traces) != 3:
            return False
        # Older Viewers placed this very same, already validated role at HP6.
        suffix = item.record_id.rsplit(":frame:", 1)[1]
        expected_id = f"{derived}:frame:{suffix}"
        expected_data["frame_id"] = expected_id.rsplit(":role:", 1)[0]
        expected_data.pop("source_observation_trace_id")
        expected_data.pop("derived_receipt_trace_id")
        expected_traces = (derived, item.trace_ids[1])
        trigger_ids = {trigger.trigger_id for trigger in profile.triggers}
        expected_related = tuple(i for i in expected_related if i not in trigger_ids)
    elif stage != item.stage:
        return False
    elif stage == "hp4_event_triggers" and "derived_receipt_trace_id" not in record.data:
        expected_data.pop("derived_receipt_trace_id", None)
        expected_data["native_assessments"] = []
        if "auxiliary_role_diagnostics" in expected_data:
            expected_data["auxiliary_role_diagnostics"] = []
        expected_traces = item.trace_ids[:2]
        event_ids = {event.event_id for event in profile.events}
        expected_related = tuple(i for i in expected_related if i not in event_ids)
    return (
        expected_id == record.record_id
        and expected_data == record.data
        and expected_traces == record.trace_ids
        and expected_related == record.related_ids
    )


def phase_statuses(
    profile: ParagraphAnnotationProfile, paragraph_status: str, finished: bool
) -> dict[str, str]:
    pending = (
        "not run" if finished or paragraph_status not in {"processing", "replaying"} else "pending"
    )
    recorded = dict(profile.stage_statuses)
    return {
        stage: recorded.get(stage, "received" if stage in profile.present_stages else pending)
        for stage in STAGE_ORDER
    }


def build_debug_summary(
    profile: ParagraphAnnotationProfile,
    *,
    ordinal: int,
    paragraph_status: str,
    operation: SnapshotOperation,
    visible_stages: Collection[str],
    selected_key: str | None,
    context: InspectionContext | None,
    errors: tuple[str, ...] = (),
) -> DebugSummary:
    if set(visible_stages) - set(INSPECTION_LAYERS):
        raise ValueError("Unknown inspection layer.")
    spans: list[tuple[int, int]] = []
    records: dict[str, list[DebugRecord]] = {}
    selected_id = None
    for item in (*profile.records, *composition_inspection_records(profile)):
        if item.stage not in visible_stages:
            continue
        indices: list[int] = []
        for span in item.spans:
            if profile.text[span.start : span.end] != span.text:
                raise ValueError("Inspection span differs from authoritative text.")
            pair = (span.start, span.end)
            if pair not in spans:
                spans.append(pair)
            indices.append(spans.index(pair))
        selected = item.key == selected_key
        if selected:
            selected_id = item.record_id
        records.setdefault(item.stage, []).append(
            DebugRecord(
                record_id=item.record_id,
                record_type=item.record_type,
                spans=tuple(indices),
                data={
                    k: v
                    for k, v in item.data.items()
                    if selected
                    or item.stage != "hp1_mentions"
                    or k not in {"referentiality", "discourse_role"}
                },
                related_ids=item.related_ids if selected or item.stage == COMPOSITION_LAYER else (),
                trace_ids=item.trace_ids if selected else (),
            )
        )
    if selected_key is not None and selected_id is None:
        raise ValueError("Selected annotation has no canonical record in the enabled layers.")
    statuses = phase_statuses(profile, paragraph_status, operation.status != "running")
    diagnostics = dict(profile.phase_diagnostics)
    return DebugSummary(
        captured_at=datetime.now(UTC),
        context=context,
        operation=operation,
        paragraph_ordinal=ordinal,
        paragraph_status=paragraph_status,
        source=DebugSource(
            representation_id=profile.representation_id,
            paragraph_node_id=profile.paragraph_node_id,
            text_view_id=profile.text_view_id,
            node_start_char=profile.node_start_char,
            text=profile.text,
        ),
        spans=tuple(spans),
        phases=tuple(
            DebugPhase(
                stage=s,
                status=statuses[s],
                enabled=s in visible_stages,
                diagnostic_count=len(diagnostics.get(s, ())),
            )
            for s in STAGE_ORDER
        ),
        records={stage: tuple(rows) for stage, rows in records.items()},
        composition_enabled=COMPOSITION_LAYER in visible_stages and bool(profile.composition),
        artifacts=profile.artifacts,
        selected_record_id=selected_id,
        errors=errors,
    )
