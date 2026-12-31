"""Narrow, read-only paragraph evidence inspection through Ledger and Archive Ports."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from typing import Literal, Protocol, cast

from kotekomi_domain import (
    DocumentRepresentationBundle,
    IngestionChangeSet,
    IngestionRun,
    IngestionRunStatus,
)
from kotekomi_domain.models import JsonValue
from pydantic import BaseModel, ConfigDict, model_validator

from kotekomi_application.context_planning import (
    ContextCandidateRole,
    ContextManifestStatus,
    load_context_manifest,
)
from kotekomi_application.hybrid_document_orchestration import (
    HybridDocumentCoverageRecord,
    HybridDocumentCoverageReport,
    HybridDocumentLedger,
    HybridParagraphWork,
    HybridPipelinePolicyManifest,
    HybridStageId,
    IngestionParagraphCheckpoint,
    ValidatedHybridParagraphReceipt,
    VerifiedInspectionCoverage,
    hybrid_document_coverage_report_from_bytes,
    hybrid_paragraph_receipt_from_bytes,
    hybrid_pipeline_policy_manifest_from_bytes,
    load_hybrid_pipeline_policy_manifest,
    read_hybrid_stage_output,
    validate_hybrid_paragraph_receipt,
)
from kotekomi_application.hybrid_document_references import HybridReferencePreview
from kotekomi_application.hybrid_entity_grounding import HybridEntityGroundingPreview
from kotekomi_application.hybrid_mention_interpretation import HybridExtractionPreview
from kotekomi_application.ingestion_debug_summary import (
    DebugSummary,
    SnapshotOperation,
    build_debug_summary,
)
from kotekomi_application.ingestion_inspection import (
    ArtifactHandle,
    InspectionContext,
    ParagraphInput,
    build_profile,
)
from kotekomi_application.ingestion_observability import (
    IngestionLinkageLedger,
    IngestionObservabilityArchive,
    read_ingestion_coverage_bytes,
    require_ingestion_analysis,
    require_ingestion_change_set,
)
from kotekomi_application.source_ranges import SourceRange


class InspectionLedger(HybridDocumentLedger, IngestionLinkageLedger, Protocol):
    def get_ingestion_run(self, record_id: str) -> IngestionRun | None: ...
    def get_ingestion_change_set(self, record_id: str) -> IngestionChangeSet | None: ...


class RunningInspectionLedger(InspectionLedger, Protocol):
    def get_ingestion_paragraph_checkpoint(
        self, ingestion_run_id: str, *, ordinal: int | None, paragraph_node_id: str | None
    ) -> IngestionParagraphCheckpoint | None: ...
    def list_ingestion_paragraph_checkpoints(
        self, ingestion_run_id: str
    ) -> tuple[IngestionParagraphCheckpoint, ...]: ...


class InspectParagraphInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    ingestion_run_id: str
    paragraph_node_id: str
    state_root: str
    phase: HybridStageId | None = None
    record_id: str | None = None
    trace_id: str | None = None
    artifact_id: str | None = None
    artifact_sha256: str | None = None
    archive_root: str | None = None
    context_exclusions: bool = False

    @model_validator(mode="after")
    def selectors(self) -> InspectParagraphInput:
        if (self.record_id or self.trace_id or self.artifact_id) and self.phase is None:
            raise ValueError("Record, trace and artifact selectors require --phase.")
        if self.record_id and self.trace_id:
            raise ValueError("Record and trace selectors are mutually exclusive.")
        if (self.artifact_id is None) != (self.artifact_sha256 is None):
            raise ValueError("An explicit artifact requires its SHA-256 digest.")
        if self.context_exclusions and (
            self.phase is not HybridStageId.HP1_MENTIONS
            or self.record_id is not None
            or self.trace_id is not None
        ):
            raise ValueError("Context exclusions require an unfiltered HP-1 phase.")
        return self


class ContextExclusionEvidence(BaseModel):
    """One recorded exclusion located in the authoritative TextView."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    node_id: str
    reason_code: str
    text_view_id: str
    span: SourceRange
    source_region_ids: tuple[str, ...]


class ParagraphContextExclusions(BaseModel):
    """The excluded regions from the receipt's HP-1 ContextManifest."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    manifest_id: str
    manifest_digest: str
    prompt_id: str
    regions: tuple[ContextExclusionEvidence, ...]


class InspectParagraphResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    summary: DebugSummary | None = None
    evidence: dict[str, JsonValue] | None = None
    binding: Literal["receipt", "explicit_artifact"] = "receipt"
    context_exclusions: ParagraphContextExclusions | None = None


_RECORD_FIELDS: dict[str, tuple[str, ...]] = {
    "hp1_mentions": (
        "observations",
        "candidates",
        "boundary_decisions",
        "boundary_adjudications",
        "interpretations",
        "traces",
    ),
    "hp2_references": (
        "reference_decisions",
        "alias_declarations",
        "semantic_antecedent_spans",
        "traces",
    ),
    "hp3_grounding": ("eligibility", "link_evidence", "traces"),
    "hp4_event_triggers": ("triggers", "traces"),
    "hp6_event_semantics": (
        "source_grounded_events",
        "event_type_assignments",
        "semantic_events",
        "targets",
        "assignments",
        "qualifiers",
        "gaps",
        "statements",
        "judgments",
        "propositions",
        "nli_observations",
        "proposition_decisions",
        "traces",
    ),
    "hp7_proposal_plan": ("decisions", "proposed_changes", "traces"),
    "hp10_standing_facts": (
        "drafts",
        "propositions",
        "qualifications",
        "nli_observations",
        "proposition_decisions",
        "decisions",
        "proposed_changes",
        "traces",
    ),
}


def select_stage_record(
    output: object, phase: HybridStageId, record_id: str
) -> dict[str, JsonValue]:
    for field in _RECORD_FIELDS[phase.value]:
        members = cast(tuple[object, ...], getattr(output, field, ()))
        for record in members:
            if getattr(record, "id", None) != record_id:
                continue
            if isinstance(record, BaseModel):
                return cast(dict[str, JsonValue], record.model_dump(mode="json"))
            raise ValueError("Unsupported stage record type.")
    if isinstance(output, HybridReferencePreview):
        nested_spans = tuple(
            s for d in output.alias_declarations for s in (d.expanded_span, d.alias_span)
        ) + tuple(d.reference_span for d in output.reference_decisions)
        for span in nested_spans:
            if span.id == record_id:
                return cast(dict[str, JsonValue], span.model_dump(mode="json"))
    raise ValueError(f"Record does not belong to the requested phase: {record_id}")


def load_inspection_paragraph(
    input: InspectParagraphInput, ledger: InspectionLedger, archive: IngestionObservabilityArchive
) -> ParagraphInput:
    run = _require_inspection_run(input.ingestion_run_id, ledger)
    return _load_completed_paragraph(input, run, ledger, archive)


def _load_completed_paragraph(
    input: InspectParagraphInput,
    run: IngestionRun,
    ledger: InspectionLedger,
    archive: IngestionObservabilityArchive,
) -> ParagraphInput:
    if run.ingestion_change_set_id is None:
        raise ValueError(
            "No completed receipt yet; use --phase --artifact-id --sha256 from the copied handle."
        )
    scope = _read_inspection_coverage(run, ledger, archive)
    report = scope.report
    coverage = next(
        (r for r in report.records if r.paragraph_node_id == input.paragraph_node_id), None
    )
    if coverage is None:
        raise ValueError("Paragraph does not belong to this ingestion.")
    return _load_covered_paragraph(
        coverage,
        scope,
        ledger,
        archive,
        state_root=input.state_root,
        archive_root=input.archive_root,
    )


def load_run_inspection_paragraphs(
    ingestion_run_id: str,
    state_root: str,
    ledger: InspectionLedger,
    archive: IngestionObservabilityArchive,
    *,
    archive_root: str | None = None,
) -> tuple[ParagraphInput, ...]:
    """Use one verified coverage report to load the selected run's paragraphs in source order."""
    return _load_covered_run_paragraphs(
        _require_inspection_run(ingestion_run_id, ledger),
        state_root,
        ledger,
        archive,
        archive_root=archive_root,
    )


def _load_covered_run_paragraphs(
    run: IngestionRun,
    state_root: str,
    ledger: InspectionLedger,
    archive: IngestionObservabilityArchive,
    *,
    archive_root: str | None,
) -> tuple[ParagraphInput, ...]:
    if run.ingestion_change_set_id is None:
        raise ValueError(f"IngestionRun {run.id} has no completed Hybrid coverage report.")
    scope = _read_inspection_coverage(run, ledger, archive)
    report = scope.report
    if not report.records:
        return ()
    # Pin the Run's expected policy once. Each receipt still checks the Archive bytes.
    manifest = _read_inspection_policy(report, archive)
    remaining_work = iter(manifest.work_items)
    paragraphs: list[ParagraphInput] = []
    source_bundle: DocumentRepresentationBundle | None = None
    for record in report.records:
        work = next(
            (item for item in remaining_work if item.paragraph_node_id == record.paragraph_node_id),
            None,
        )
        if work is None:
            raise ValueError("Paragraph does not belong to the ordered policy manifest scope.")
        paragraph = _load_covered_paragraph(
            record,
            scope,
            ledger,
            archive,
            state_root=state_root,
            archive_root=archive_root,
            manifest=manifest,
            work=work,
            source_bundle=source_bundle,
        )
        paragraphs.append(paragraph)
        # The first receipt obtains the bundle from this Run's Ledger snapshot.
        source_bundle = paragraph.bundle
    return tuple(paragraphs)


def load_selected_inspection_paragraphs(
    ingestion_run_id: str,
    state_root: str,
    ledger: RunningInspectionLedger,
    archive: IngestionObservabilityArchive,
    *,
    ordinal: int | None,
    paragraph_node_id: str | None,
    archive_root: str | None,
    refresh: bool = False,
) -> tuple[tuple[ParagraphInput, ...], int | None]:
    """Choose receipt links or completed coverage within the caller's Ledger snapshot."""
    run = _require_inspection_run(ingestion_run_id, ledger)
    if run.status is IngestionRunStatus.RUNNING:
        return _load_running_inspection_paragraphs(
            run,
            state_root,
            ledger,
            archive,
            ordinal=ordinal,
            paragraph_node_id=paragraph_node_id,
            archive_root=archive_root,
            include_linked=refresh,
        )
    if refresh and run.status is not IngestionRunStatus.CAPTURED:
        raise ValueError(run.safe_failure_message or "The IngestionRun has not settled.")
    return _load_covered_run_paragraphs(
        run, state_root, ledger, archive, archive_root=archive_root
    ), None


def _load_running_inspection_paragraphs(
    run: IngestionRun,
    state_root: str,
    ledger: RunningInspectionLedger,
    archive: IngestionObservabilityArchive,
    *,
    ordinal: int | None,
    paragraph_node_id: str | None,
    archive_root: str | None,
    include_linked: bool,
) -> tuple[tuple[ParagraphInput, ...], int]:
    if ordinal is None and paragraph_node_id is None:
        raise ValueError("Running ingestion replay requires one selected paragraph.")
    linked = ledger.list_ingestion_paragraph_checkpoints(run.id) if include_linked else ()
    checkpoint = (
        next(
            (
                link
                for link in linked
                if (ordinal is None or link.ordinal == ordinal)
                and (paragraph_node_id is None or link.paragraph_node_id == paragraph_node_id)
            ),
            None,
        )
        if include_linked
        else ledger.get_ingestion_paragraph_checkpoint(
            run.id, ordinal=ordinal, paragraph_node_id=paragraph_node_id
        )
    )
    if checkpoint is None:
        raise ValueError(f"IngestionRun {run.id} has no committed receipt for that paragraph.")
    if (ordinal is not None and checkpoint.ordinal != ordinal) or (
        paragraph_node_id is not None and checkpoint.paragraph_node_id != paragraph_node_id
    ):
        raise ValueError(
            "Paragraph checkpoint does not match the selected IngestionRun and paragraph."
        )
    selected, manifest = _load_linked_checkpoint(
        checkpoint, run.id, state_root, ledger, archive, archive_root=archive_root
    )
    paragraphs = tuple(
        selected
        if link == checkpoint
        else _load_linked_checkpoint(
            link,
            run.id,
            state_root,
            ledger,
            archive,
            archive_root=archive_root,
            manifest=manifest,
            source_bundle=selected.bundle,
        )[0]
        for link in linked
    )
    return paragraphs or (selected,), len(manifest.work_items)


def _load_linked_checkpoint(
    checkpoint: IngestionParagraphCheckpoint,
    ingestion_run_id: str,
    state_root: str,
    ledger: InspectionLedger,
    archive: IngestionObservabilityArchive,
    *,
    archive_root: str | None,
    manifest: HybridPipelinePolicyManifest | None = None,
    source_bundle: DocumentRepresentationBundle | None = None,
) -> tuple[ParagraphInput, HybridPipelinePolicyManifest]:
    validated, manifest = _validate_linked_checkpoint(
        checkpoint,
        ingestion_run_id,
        ledger,
        archive,
        manifest=manifest,
        source_bundle=source_bundle,
    )
    receipt = validated.receipt
    work = manifest.work_items[checkpoint.ordinal]
    context = InspectionContext(
        ingestion_run_id, state_root, receipt.id, manifest.id, archive_root=archive_root
    )
    return paragraph_input_from_validated_receipt(
        validated, context, work.ordinal, archive
    ), manifest


def _validate_linked_checkpoint(
    checkpoint: IngestionParagraphCheckpoint,
    ingestion_run_id: str,
    ledger: InspectionLedger,
    archive: IngestionObservabilityArchive,
    *,
    manifest: HybridPipelinePolicyManifest | None = None,
    source_bundle: DocumentRepresentationBundle | None = None,
    verified_predecessor: tuple[ValidatedHybridParagraphReceipt, str] | None = None,
) -> tuple[ValidatedHybridParagraphReceipt, HybridPipelinePolicyManifest]:
    if checkpoint.ingestion_run_id != ingestion_run_id:
        raise ValueError(
            "Paragraph checkpoint does not match the selected IngestionRun and paragraph."
        )
    raw = archive.read_hybrid_paragraph_receipt(checkpoint.receipt_id)
    if hashlib.sha256(raw).hexdigest() != checkpoint.receipt_sha256:
        raise ValueError("Paragraph receipt digest does not match the Run checkpoint.")
    receipt = hybrid_paragraph_receipt_from_bytes(raw)
    if receipt.id != checkpoint.receipt_id:
        raise ValueError("Paragraph receipt identity does not match the Run checkpoint.")
    if manifest is None:
        manifest = load_hybrid_pipeline_policy_manifest(receipt.policy_manifest_id, archive)
    if not 0 <= checkpoint.ordinal < len(manifest.work_items):
        raise ValueError("Paragraph checkpoint is outside the policy manifest.")
    work = manifest.work_items[checkpoint.ordinal]
    if work.paragraph_node_id != checkpoint.paragraph_node_id:
        raise ValueError("Paragraph checkpoint does not match its manifest work.")
    validated = validate_hybrid_paragraph_receipt(
        receipt,
        manifest,
        work,
        ledger,
        archive,
        source_bundle=source_bundle,
        verified_predecessor=verified_predecessor,
    )
    return validated, manifest


def load_committed_paragraph_receipts(
    ingestion_run_id: str,
    ledger: RunningInspectionLedger,
    archive: IngestionObservabilityArchive,
) -> tuple[ValidatedHybridParagraphReceipt, ...]:
    return tuple(
        validated
        for _, validated in load_committed_paragraph_receipt_bindings(
            ingestion_run_id, ledger, archive
        )
    )


def load_committed_paragraph_receipt_bindings(
    ingestion_run_id: str,
    ledger: RunningInspectionLedger,
    archive: IngestionObservabilityArchive,
) -> tuple[tuple[IngestionParagraphCheckpoint, ValidatedHybridParagraphReceipt], ...]:
    """Read each ordered committed prefix receipt exactly once in one Ledger snapshot."""
    run = _require_inspection_run(ingestion_run_id, ledger)
    manifest: HybridPipelinePolicyManifest | None = None
    bundle: DocumentRepresentationBundle | None = None
    receipts: list[tuple[IngestionParagraphCheckpoint, ValidatedHybridParagraphReceipt]] = []
    for ordinal, checkpoint in enumerate(ledger.list_ingestion_paragraph_checkpoints(run.id)):
        if checkpoint.ordinal != ordinal:
            raise ValueError("Committed paragraph checkpoints must form one ordered prefix.")
        previous = receipts[-1] if receipts else None
        validated, manifest = _validate_linked_checkpoint(
            checkpoint,
            run.id,
            ledger,
            archive,
            manifest=manifest,
            source_bundle=bundle,
            verified_predecessor=(previous[1], previous[0].receipt_sha256) if previous else None,
        )
        bundle = validated.bundle
        if (
            run.representation_id is not None and run.representation_id != bundle.representation.id
        ) or (run.document_id is not None and run.document_id != bundle.representation.document_id):
            raise ValueError("Committed receipt source differs from its IngestionRun.")
        receipts.append((checkpoint, validated))
    return tuple(receipts)


def _require_inspection_run(ingestion_run_id: str, ledger: InspectionLedger) -> IngestionRun:
    run = ledger.get_ingestion_run(ingestion_run_id)
    if run is None:
        raise ValueError(f"IngestionRun not found: {ingestion_run_id}")
    if run.id != ingestion_run_id:
        raise ValueError(
            f"IngestionRun {ingestion_run_id}: Ledger row identity does not match its payload."
        )
    return run


def _read_inspection_coverage(
    run: IngestionRun, ledger: InspectionLedger, archive: IngestionObservabilityArchive
) -> VerifiedInspectionCoverage:
    analysis = require_ingestion_analysis(run, ledger)
    change_set = require_ingestion_change_set(run, analysis, ledger)
    coverage = read_ingestion_coverage_bytes(change_set, archive)
    if coverage is None:
        raise ValueError(f"IngestionRun {run.id}: coverage report is missing from the Archive.")
    report_id, raw, digest = coverage
    if digest != change_set.coverage_report_digest:
        raise ValueError(f"Coverage report digest mismatch for IngestionRun {run.id}.")
    report = hybrid_document_coverage_report_from_bytes(raw)
    if report.id != report_id or report.representation_id != change_set.representation_id:
        raise ValueError("Coverage report source identity is invalid.")
    return VerifiedInspectionCoverage(run, change_set, report)


def _load_covered_paragraph(
    coverage: HybridDocumentCoverageRecord,
    scope: VerifiedInspectionCoverage,
    ledger: InspectionLedger,
    archive: IngestionObservabilityArchive,
    *,
    state_root: str,
    archive_root: str | None,
    manifest: HybridPipelinePolicyManifest | None = None,
    work: HybridParagraphWork | None = None,
    source_bundle: DocumentRepresentationBundle | None = None,
) -> ParagraphInput:
    run, report = scope.run, scope.report
    raw_receipt = archive.read_hybrid_paragraph_receipt(coverage.receipt_id)
    if hashlib.sha256(raw_receipt).hexdigest() != coverage.receipt_sha256:
        raise ValueError("Paragraph receipt digest does not match coverage.")
    receipt = hybrid_paragraph_receipt_from_bytes(raw_receipt)
    if manifest is None:
        manifest = _read_inspection_policy(report, archive)
    if receipt.id != coverage.receipt_id or receipt.status != coverage.status:
        raise ValueError("Coverage receipt or manifest identity mismatch.")
    if work is None:
        work = next(
            (
                item
                for item in manifest.work_items
                if item.paragraph_node_id == coverage.paragraph_node_id
            ),
            None,
        )
    if work is None:
        raise ValueError("Paragraph does not belong to the policy manifest.")
    validated = validate_hybrid_paragraph_receipt(
        receipt,
        manifest,
        work,
        ledger,
        archive,
        source_bundle=source_bundle,
        inspection_scope=scope,
    )
    context = InspectionContext(
        run.id, state_root, receipt.id, manifest.id, report.id, archive_root
    )
    return paragraph_input_from_validated_receipt(validated, context, coverage.ordinal, archive)


def paragraph_input_from_validated_receipt(
    validated: ValidatedHybridParagraphReceipt,
    context: InspectionContext,
    ordinal: int,
    archive: IngestionObservabilityArchive,
) -> ParagraphInput:
    """Project an already verified paragraph without replaying its lower evidence."""
    receipt = validated.receipt
    artifacts: list[ArtifactHandle] = []
    for stage in receipt.stages:
        if stage.output_id is None:
            continue
        assert stage.output_sha256 is not None
        artifacts.append(
            ArtifactHandle(
                stage.stage_id.value,
                stage.output_id,
                "archive/" + archive.ingestion_evidence_path(stage.stage_id.value, stage.output_id),
                stage.output_sha256,
            )
        )
    return ParagraphInput(
        ordinal,
        validated.source_text,
        receipt.representation_id,
        validated.node.id,
        validated.node.start_char,
        receipt.status.value,
        receipt.gap_reasons,
        {stage.value: output for stage, output in validated.stage_outputs.items()},
        validated.bundle,
        context,
        artifacts=tuple(artifacts),
        phase_records=receipt.stages,
    )


def _read_inspection_policy(
    report: HybridDocumentCoverageReport, archive: IngestionObservabilityArchive
) -> HybridPipelinePolicyManifest:
    payload = archive.read_hybrid_pipeline_policy_manifest(report.policy_manifest_id)
    if hashlib.sha256(payload).hexdigest() != report.policy_manifest_sha256:
        raise ValueError("Coverage policy digest mismatch.")
    manifest = hybrid_pipeline_policy_manifest_from_bytes(payload)
    if (
        manifest.id != report.policy_manifest_id
        or manifest.representation_id != report.representation_id
    ):
        raise ValueError("Coverage receipt or manifest identity mismatch.")
    return manifest


def inspect_ingestion_paragraph(
    input: InspectParagraphInput, ledger: InspectionLedger, archive: IngestionObservabilityArchive
) -> InspectParagraphResult:
    run = _require_inspection_run(input.ingestion_run_id, ledger)
    if input.context_exclusions and run.ingestion_change_set_id is None:
        raise ValueError("Context exclusions require a completed Run's paragraph receipt.")
    context_exclusions = None
    if input.artifact_id is not None and run.ingestion_change_set_id is None:
        # Without coverage this is an artifact diagnostic, not proof of Run membership.
        assert input.phase is not None
        raw, output = read_hybrid_stage_output(input.phase, input.artifact_id, archive)
        if getattr(output, "id", None) != input.artifact_id:
            raise ValueError("Explicit artifact identity mismatch.")
        if hashlib.sha256(raw).hexdigest() != input.artifact_sha256:
            raise ValueError("Explicit artifact digest mismatch.")
        paragraph_node_id = getattr(output, "paragraph_node_id", None)
        if paragraph_node_id is None and isinstance(output, HybridEntityGroundingPreview):
            parent_raw, parent = read_hybrid_stage_output(
                HybridStageId.HP1_MENTIONS, output.mention_preview_id, archive
            )
            if hashlib.sha256(parent_raw).hexdigest() != output.mention_preview_sha256:
                raise ValueError("Grounding mention evidence digest mismatch.")
            paragraph_node_id = getattr(parent, "paragraph_node_id", None)
        if paragraph_node_id != input.paragraph_node_id:
            raise ValueError("Artifact belongs to another paragraph.")
        representation_id = getattr(output, "representation_id", None)
        if not isinstance(representation_id, str):
            raise ValueError("Artifact source identity is missing.")
        bundle = ledger.get_document_representation_bundle(representation_id)
        if bundle is None or not any(
            n.id == input.paragraph_node_id and n.node_type == "paragraph" for n in bundle.nodes
        ):
            raise ValueError("Artifact authoritative source is missing.")
        binding = "explicit_artifact"
    else:
        paragraph = _load_completed_paragraph(input, run, ledger, archive)
        if input.phase is None:
            profile = build_profile(
                text=paragraph.text,
                representation_id=paragraph.representation_id,
                paragraph_node_id=paragraph.paragraph_node_id,
                node_start_char=paragraph.node_start_char,
                stage_outputs=paragraph.stage_outputs,
                bundle=paragraph.bundle,
                receipt_stages=paragraph.phase_records,
            )
            profile = replace(profile, artifacts=paragraph.artifacts)
            return InspectParagraphResult(
                summary=build_debug_summary(
                    profile,
                    ordinal=paragraph.ordinal,
                    paragraph_status=paragraph.status,
                    operation=SnapshotOperation(mode="replay", status="complete", exit_code=0),
                    visible_stages=tuple(s.value for s in HybridStageId),
                    selected_key=None,
                    context=paragraph.context,
                )
            )
        if input.artifact_id is not None:
            handle = next((a for a in paragraph.artifacts if a.stage == input.phase.value), None)
            if handle is None or handle.output_id != input.artifact_id:
                raise ValueError(
                    "Explicit artifact is not in the selected Run's paragraph receipt."
                )
            if handle.sha256 != input.artifact_sha256:
                raise ValueError("Explicit artifact digest does not match the paragraph receipt.")
        output = paragraph.stage_outputs.get(input.phase.value)
        if input.context_exclusions:
            if not isinstance(output, HybridExtractionPreview) or paragraph.bundle is None:
                raise ValueError("The paragraph receipt has no HP-1 context evidence.")
            context_exclusions = _read_context_exclusions(output, paragraph.bundle, ledger)
        if output is None:
            if input.record_id is not None or input.trace_id is not None:
                raise ValueError("Requested phase did not produce an artifact.")
            recorded = next((s for s in paragraph.phase_records if s.stage_id == input.phase), None)
            if recorded is None:
                raise ValueError("Requested phase has no receipt record.")
            return InspectParagraphResult(
                evidence=cast(dict[str, JsonValue], recorded.model_dump(mode="json"))
            )
        binding = "receipt"
    assert input.phase is not None
    if input.trace_id is not None:
        traces = cast(tuple[BaseModel, ...], getattr(output, "traces", ()))
        trace = next((t for t in traces if getattr(t, "id", None) == input.trace_id), None)
        if trace is None:
            raise ValueError("Trace does not belong to the requested phase.")
        evidence = cast(dict[str, JsonValue], trace.model_dump(mode="json"))
    elif input.record_id is not None:
        evidence = select_stage_record(output, input.phase, input.record_id)
    elif isinstance(output, BaseModel):
        evidence = cast(dict[str, JsonValue], output.model_dump(mode="json"))
    else:
        raise ValueError("Unsupported phase output.")
    return InspectParagraphResult(
        evidence=evidence, binding=binding, context_exclusions=context_exclusions
    )


def _read_context_exclusions(
    preview: HybridExtractionPreview,
    bundle: DocumentRepresentationBundle,
    ledger: InspectionLedger,
) -> ParagraphContextExclusions:
    manifest = load_context_manifest(preview.context_manifest_id, ledger, verified_bundle=bundle)
    focus_nodes = tuple(
        candidate.node_id
        for candidate in manifest.selected_candidates
        if candidate.role is ContextCandidateRole.FOCUS
    )
    if manifest.status is not ContextManifestStatus.READY or focus_nodes != (
        preview.paragraph_node_id,
    ):
        raise ValueError("HP-1 ContextManifest does not match its selected paragraph.")
    nodes = {node.id: node for node in bundle.nodes}
    views = {view.id: view for view in bundle.text_views}
    regions: list[ContextExclusionEvidence] = []
    for item in manifest.excluded_candidates:
        node = nodes.get(item.candidate.node_id)
        if node is None or item.candidate.source_node_ids != (node.id,):
            raise ValueError("Context exclusion does not match a Source node.")
        if node.start_char == node.end_char:
            raise ValueError("Context exclusion is outside its authoritative TextView.")
        view = views[node.text_view_id]
        regions.append(
            ContextExclusionEvidence(
                node_id=node.id,
                reason_code=item.reason_code,
                text_view_id=view.id,
                span=SourceRange(
                    start=node.start_char,
                    end=node.end_char,
                    text=view.text[node.start_char : node.end_char],
                ),
                source_region_ids=node.source_region_ids,
            )
        )
    return ParagraphContextExclusions(
        manifest_id=manifest.id,
        manifest_digest=manifest.manifest_digest,
        prompt_id=manifest.prompt_id,
        regions=tuple(regions),
    )
