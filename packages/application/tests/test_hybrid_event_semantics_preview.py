from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import cast

import pytest
from kotekomi_application import (
    ContextModelProfile,
    EventTypeAssignmentStatus,
    ExecutionSetting,
    HybridEntityGroundingStatus,
    HybridEventSemanticsCommand,
    HybridEventSemanticsStatus,
    HybridEventTriggerCommand,
    HybridEventTriggerPrompts,
    HybridEventTriggerResult,
    HybridEventTriggerStatus,
    HybridMentionPreviewCommand,
    HybridProposalPlan,
    HybridReferencePreviewCommand,
    LinguisticAnalysis,
    LinguisticAnalysisInput,
    LinguisticAnalyzer,
    LinguisticToken,
    MentionProposal,
    MentionProposalBatch,
    MentionProposalInput,
    ModelExecutionReceipt,
    ModelIdentitySnapshot,
    ModelInputInspectionRequest,
    ModelInputMeasurement,
    ModelTaskRequest,
    ModelTaskResponse,
    NaturalLanguageInferenceExecution,
    NaturalLanguageInferenceInput,
    NominalizationAnalysis,
    NominalizationAnalysisInput,
    NominalizationCandidate,
    PlannedProposedChange,
    SemanticCoverageGapCode,
    UniversalPartOfSpeech,
    build_hybrid_entity_grounding_preview_record,
    build_hybrid_event_trigger_preview,
    build_hybrid_proposal_plan,
    build_hybrid_proposal_plan_record,
    canonical_hybrid_entity_grounding_preview_bytes,
    canonical_hybrid_event_semantics_preview_bytes,
    canonical_hybrid_event_trigger_preview_bytes,
    generation_parameters_digest,
    hybrid_event_semantics_preview_from_bytes,
    hybrid_event_trigger_preview_from_bytes,
    load_hybrid_proposal_plan,
    model_identity_snapshot_digest,
    run_hybrid_event_semantics_preview,
    run_hybrid_event_trigger_preview,
    run_hybrid_mention_preview,
    run_hybrid_reference_preview,
)
from kotekomi_application.hybrid_document_references import (
    HybridReferencePreview,
    ReferenceStatus,
    hybrid_reference_preview_from_bytes,
)
from kotekomi_application.hybrid_event_semantics import (
    HybridEventSemanticsPreview,
    SourceGroundedEventDraft,
    build_hybrid_event_semantics_preview,
    build_source_grounded_event_draft,
    event_subject_draft_id,
)
from kotekomi_application.hybrid_event_semantics_preview import (
    HybridEventSemanticsArchive,
    HybridEventSemanticsLedger,
    publish_hybrid_event_semantics_preview,
)
from kotekomi_application.hybrid_event_trigger_preview import (
    HybridEventTriggerArchive,
    HybridEventTriggerLedger,
)
from kotekomi_application.hybrid_event_triggers import (
    EventTriggerDraft,
    HybridEventTriggerPreview,
    event_trigger_id,
)
from kotekomi_application.hybrid_mention_interpretation import HybridExtractionPreview
from kotekomi_application.hybrid_mention_preview import HybridMentionArchive, HybridMentionLedger
from kotekomi_application.hybrid_proposed_changes import (
    _canonical_candidate_id,  # pyright: ignore[reportPrivateUsage]
    _load_lineage,  # pyright: ignore[reportPrivateUsage]
    _TypedTarget,  # pyright: ignore[reportPrivateUsage]
    publish_hybrid_proposal_plan,
)
from kotekomi_application.hybrid_reference_preview import (
    HybridReferenceArchive,
    HybridReferenceLedger,
)
from kotekomi_application.ingestion_event_inputs import ingestion_event_inputs
from kotekomi_application.ports import ArchiveObject, ArchivePutDisposition, ArchivePutOutcome
from kotekomi_application.predicate_argument_receipt import (
    PredicateArgumentProposer,
    PredicateArgumentReceipt,
)
from kotekomi_application.proposed_change_review import PendingProposalSupersession
from kotekomi_application.source_occurrences import source_occurrences
from kotekomi_domain import (
    Actor,
    AnalysisUnitArtifact,
    ContextManifestArtifact,
    Document,
    DocumentNode,
    DocumentRepresentation,
    DocumentRepresentationBundle,
    Event,
    EvidenceTarget,
    EvidenceValidationAttempt,
    ExtractionTask,
    ModelRun,
    Organization,
    ParseQualityReport,
    ProposedChange,
    ProvenanceActivity,
    RepresentationAnalyzability,
    SemanticArgumentTargetKind,
    Source,
    SourceType,
    TextView,
    TextViewKind,
    canonical_representation_digest,
)
from kotekomi_domain.models import JsonValue

NOW = datetime(2026, 9, 7, tzinfo=UTC)
type JsonObject = dict[str, JsonValue]


class _Tokenizer:
    tokenizer_id = "fixture_whitespace_v1"

    def count_tokens(self, rendered_input: bytes) -> int:
        return len(rendered_input.decode().split())


class _LinguisticAnalyzer:
    def __init__(
        self,
        parts_by_text: dict[str, UniversalPartOfSpeech] | None = None,
    ) -> None:
        self._parts_by_text = parts_by_text or {}

    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        occurrences = source_occurrences(request.source_text)
        root_id = "t1"
        return LinguisticAnalysis(
            source_text_sha256=hashlib.sha256(request.source_text.encode()).hexdigest(),
            producer_id="fixture",
            model_id="fixture",
            model_version="1",
            resource_identity="f" * 64,
            tokens=tuple(
                LinguisticToken(
                    token_id=f"t{ordinal}",
                    sentence_id="s1",
                    text=item.text,
                    start=item.start,
                    end=item.end,
                    lemma=(
                        "hold"
                        if item.text == "held"
                        else "have"
                        if item.text == "had"
                        else item.text.casefold()
                    ),
                    part_of_speech=self._parts_by_text.get(
                        item.text,
                        UniversalPartOfSpeech.NOUN,
                    ),
                    dependency_relation="root" if ordinal == 1 else "dep",
                    head_token_id=None if ordinal == 1 else root_id,
                )
                for ordinal, item in enumerate(occurrences, start=1)
            ),
        )


class _NoCandidateLinguisticAnalyzer:
    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        occurrences = source_occurrences(request.source_text)
        root_id = "t1"
        return LinguisticAnalysis(
            source_text_sha256=hashlib.sha256(request.source_text.encode()).hexdigest(),
            producer_id="fixture",
            model_id="fixture",
            model_version="1",
            resource_identity="f" * 64,
            tokens=tuple(
                LinguisticToken(
                    token_id=f"t{ordinal}",
                    sentence_id="s1",
                    text=item.text,
                    start=item.start,
                    end=item.end,
                    lemma=item.text.casefold(),
                    part_of_speech=UniversalPartOfSpeech.PROPER_NOUN,
                    dependency_relation="root" if ordinal == 1 else "dep",
                    head_token_id=None if ordinal == 1 else root_id,
                )
                for ordinal, item in enumerate(occurrences, start=1)
            ),
        )


class _UnavailableLinguisticAnalyzer:
    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        del request
        raise FileNotFoundError("Pinned Stanza Resource Installation is unavailable.")


class _DirectDependencyLinguisticAnalyzer:
    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        occurrences = source_occurrences(request.source_text)
        parts = {
            "Officials": UniversalPartOfSpeech.PROPER_NOUN,
            "held": UniversalPartOfSpeech.VERB,
            "discussions": UniversalPartOfSpeech.NOUN,
        }
        token_ids = {item.text: f"t{ordinal}" for ordinal, item in enumerate(occurrences, 1)}
        return LinguisticAnalysis(
            source_text_sha256=hashlib.sha256(request.source_text.encode()).hexdigest(),
            producer_id="fixture",
            model_id="fixture",
            model_version="1",
            resource_identity="f" * 64,
            tokens=tuple(
                LinguisticToken(
                    token_id=token_ids[item.text],
                    sentence_id="s1",
                    text=item.text,
                    start=item.start,
                    end=item.end,
                    lemma="hold" if item.text == "held" else item.text.casefold(),
                    part_of_speech=parts[item.text],
                    dependency_relation=(
                        "root"
                        if item.text == "held"
                        else "obj"
                        if item.text == "discussions"
                        else "nsubj"
                    ),
                    head_token_id=None if item.text == "held" else token_ids["held"],
                )
                for item in occurrences
            ),
        )


class _EvaluationDependencyLinguisticAnalyzer:
    def __init__(
        self,
        *,
        nested_time: bool = False,
        native_metadata: bool = False,
        native_object_suffix: str = "",
        temporal_subtype: bool = False,
        literal_nominal: bool = False,
    ) -> None:
        self.literal_nominal = literal_nominal
        self.nested_time = nested_time
        self.native_metadata = native_metadata
        self.native_object_suffix = native_object_suffix
        self.temporal_subtype = temporal_subtype

    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        occurrences = source_occurrences(request.source_text)
        predicate = next(
            item
            for item in ("announced", "announce", "saw", "ended")
            if item in {o.text for o in occurrences}
        )
        token_ids = {item.text: f"t{ordinal}" for ordinal, item in enumerate(occurrences, 1)}
        return LinguisticAnalysis(
            source_text_sha256=hashlib.sha256(request.source_text.encode()).hexdigest(),
            producer_id="fixture",
            model_id="fixture",
            model_version="1",
            resource_identity="f" * 64,
            native_metadata_policy="linguistic_native_metadata_v1"
            if self.native_metadata
            else None,
            tokens=tuple(
                LinguisticToken(
                    token_id=token_ids[item.text],
                    sentence_id="s1",
                    text=item.text
                    + (self.native_object_suffix if item.text == "regulation" else ""),
                    start=item.start,
                    end=item.end
                    + (len(self.native_object_suffix) if item.text == "regulation" else 0),
                    lemma=(
                        "announce"
                        if predicate in ("announced", "announce")
                        else "end"
                        if predicate == "ended"
                        else "see"
                    )
                    if item.text == predicate
                    else "have"
                    if item.text == "has"
                    else item.text.casefold(),
                    part_of_speech=(
                        UniversalPartOfSpeech.VERB
                        if item.text == predicate
                        else UniversalPartOfSpeech.NOUN
                        if item.text == "regulation"
                        or (
                            self.literal_nominal
                            and item.text in ("Delays", "negotiations", "exchange")
                        )
                        else UniversalPartOfSpeech.DETERMINER
                        if self.literal_nominal and item.text == "The"
                        else UniversalPartOfSpeech.ADVERB
                        if item.text in ("publicly", "already")
                        else UniversalPartOfSpeech.AUXILIARY
                        if item.text in ("has", "would")
                        else UniversalPartOfSpeech.ADPOSITION
                        if item.text == "In"
                        else UniversalPartOfSpeech.NUMERAL
                        if item.text in ("2026", "1")
                        else UniversalPartOfSpeech.PROPER_NOUN
                    ),
                    dependency_relation=(
                        "root"
                        if item.text == predicate
                        else "obj"
                        if item.text in ("regulation", "negotiations")
                        else "compound"
                        if self.literal_nominal and item.text == "ISO"
                        else "det"
                        if self.literal_nominal and item.text == "The"
                        else "advmod"
                        if item.text in ("publicly", "already")
                        else "aux"
                        if item.text in ("has", "would")
                        else "case"
                        if item.text == "In"
                        else "nmod:unmarked"
                        if item.text == "2026"
                        else (
                            "nmod"
                            if self.nested_time
                            else "obl:unmarked"
                            if self.temporal_subtype
                            else "obl"
                        )
                        if item.text == "April"
                        else "discourse"
                        if item.text == "1"
                        else "nsubj"
                    ),
                    xpos={"has": "VBZ", "announced": "VBN"}.get(item.text)
                    if self.native_metadata
                    else None,
                    ud_features={
                        "has": "Mood=Ind|Tense=Pres|VerbForm=Fin",
                        "announced": "Tense=Past|VerbForm=Part",
                    }.get(item.text)
                    if self.native_metadata
                    else None,
                    head_token_id=(
                        None
                        if item.text == predicate
                        else token_ids["negotiations"]
                        if self.literal_nominal and item.text == "ISO"
                        else token_ids["exchange"]
                        if self.literal_nominal and item.text == "The"
                        else token_ids["April"]
                        if item.text in ("In", "2026")
                        else token_ids["regulation"]
                        if item.text == "April" and self.nested_time
                        else token_ids[predicate]
                    ),
                )
                for item in occurrences
            ),
        )


class _ParticularizedNominalLinguisticAnalyzer:
    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        occurrences = source_occurrences(request.source_text)
        token_ids = {item.text: f"t{ordinal}" for ordinal, item in enumerate(occurrences, 1)}
        parts = {
            "Officials": UniversalPartOfSpeech.PROPER_NOUN,
            "opposed": UniversalPartOfSpeech.VERB,
            "the": UniversalPartOfSpeech.DETERMINER,
            "use": UniversalPartOfSpeech.NOUN,
        }
        heads = {
            "Officials": token_ids["opposed"],
            "opposed": None,
            "the": token_ids["use"],
            "use": token_ids["opposed"],
        }
        relations = {
            "Officials": "nsubj",
            "opposed": "root",
            "the": "det",
            "use": "obj",
        }
        return LinguisticAnalysis(
            source_text_sha256=hashlib.sha256(request.source_text.encode()).hexdigest(),
            producer_id="fixture",
            model_id="fixture",
            model_version="1",
            resource_identity="f" * 64,
            tokens=tuple(
                LinguisticToken(
                    token_id=token_ids[item.text],
                    sentence_id="s1",
                    text=item.text,
                    start=item.start,
                    end=item.end,
                    lemma="oppose" if item.text == "opposed" else item.text.casefold(),
                    part_of_speech=parts[item.text],
                    dependency_relation=relations[item.text],
                    head_token_id=heads[item.text],
                )
                for item in occurrences
            ),
        )


class _NominalizationAnalyzer:
    def analyze(self, request: NominalizationAnalysisInput) -> NominalizationAnalysis:
        candidates = tuple(
            NominalizationCandidate(
                linguistic_token_id=token.token_id,
                text=token.text,
                start=token.start,
                end=token.end,
                lexical_candidate=True,
                positive_logit=2.0,
                negative_logit=-2.0,
                nominalization_probability=0.9,
            )
            for token in request.linguistic_analysis.tokens
            if token.part_of_speech is UniversalPartOfSpeech.NOUN
        )
        return NominalizationAnalysis(
            source_text_sha256=hashlib.sha256(request.source_text.encode()).hexdigest(),
            producer_id="fixture-qanom",
            model_id="fixture-qanom",
            model_revision="v1",
            resource_identity="e" * 64,
            threshold=0.45,
            candidates=candidates,
        )


class _NliRuntime:
    def classify(self, request: NaturalLanguageInferenceInput) -> NaturalLanguageInferenceExecution:
        assert request.premise
        assert request.hypothesis
        return NaturalLanguageInferenceExecution(
            model_id="fixture-nli",
            model_revision="v1",
            resource_identity="fixture-nli-resource",
            contradiction_score=0.01,
            entailment_score=0.98,
            neutral_score=0.01,
            elapsed_milliseconds=1,
        )


class _RunIds:
    def __init__(self, prefix: str) -> None:
        self.prefix = prefix
        self.ordinal = 0

    def new_model_run_id(self) -> str:
        self.ordinal += 1
        return f"mrn_{self.prefix}_{self.ordinal}"


class _MentionProposer:
    def __init__(self, mentions: tuple[tuple[str, str], ...]) -> None:
        self.mentions = mentions

    def propose(self, proposal_input: MentionProposalInput) -> MentionProposalBatch:
        proposals: list[MentionProposal] = []
        for segment in proposal_input.source_segments:
            for text, kind in self.mentions:
                proposals.extend(
                    MentionProposal(
                        segment.label,
                        text,
                        match.start(),
                        match.end(),
                        (kind,),
                        0.95,
                    )
                    for match in re.finditer(re.escape(text), segment.exact_text)
                )
        return MentionProposalBatch(
            proposer_id="fixture-gliner",
            model_id="fixture-gliner",
            model_revision="v1",
            configuration=(),
            load_elapsed_milliseconds=0,
            inference_elapsed_milliseconds=0,
            proposals=tuple(proposals),
        )


class _Runtime:
    def __init__(
        self,
        *,
        mentions: tuple[tuple[str, str], ...],
        trigger_output: bytes,
        semantic_output: bytes | dict[str, bytes],
        event_head_outputs: dict[str, bytes] | None = None,
        route_outputs: dict[tuple[str, str], bytes] | None = None,
        frame_fit_output: bytes = b"fit: yes\nreason: The selected frame fits this event.\n",
        mention_interpretations: dict[str, tuple[str, str, str]] | None = None,
        support_output: bytes | None = None,
    ) -> None:
        self.mentions = mentions
        self.trigger_output = trigger_output
        self.semantic_output = semantic_output
        self.event_head_outputs = event_head_outputs
        self.route_outputs = route_outputs or {}
        self.frame_fit_output = frame_fit_output
        self.mention_interpretations = mention_interpretations or {}
        self.support_output = support_output
        self.requests: list[ModelTaskRequest] = []
        self._identity = ModelIdentitySnapshot(
            "qwen2.5-fixture",
            "d" * 64,
            "fixture-runtime",
            _Tokenizer.tokenizer_id,
        )

    @property
    def configured_identity(self) -> ModelIdentitySnapshot:
        return self._identity

    @property
    def task_deadline_seconds(self) -> float:
        return 300.0

    @property
    def tokenizer_id(self) -> str:
        return self._identity.tokenizer_id

    def count_tokens(self, rendered_input: bytes) -> int:
        return len(rendered_input.decode().split())

    def inspect_model_input(self, request: ModelInputInspectionRequest) -> ModelInputMeasurement:
        return ModelInputMeasurement(
            model_identity_digest=model_identity_snapshot_digest(request.model_identity),
            runtime_identity=self._identity.runtime,
            model_instance_id=self._identity.name,
            tokenizer_id=self.tokenizer_id,
            prompt_template_identity="fixture_no_prompt_template_v1",
            logical_input_digest=request.logical_input_digest,
            formatted_input_digest=request.logical_input_digest,
            formatted_input_token_count=self.count_tokens(request.logical_input),
            loaded_context_limit=65_536,
        )

    def run_model_task(self, task: ModelTaskRequest) -> ModelTaskResponse:
        self.requests.append(task)
        rendered = task.rendered_input
        if b"task: propose_mentions" in rendered:
            output = b"".join(
                f"mention: s1 | {kind} | {text}\n".encode()
                for text, kind in self.mentions
                if text.encode() in rendered
            )
        elif b"task: interpret_mention" in rendered:
            candidate_text = next(
                line.removeprefix("candidate_text: ")
                for line in rendered.decode().splitlines()
                if line.startswith("candidate_text: ")
            )
            kind = dict(self.mentions)[candidate_text]
            referentiality, contextual_kind, discourse_role = self.mention_interpretations.get(
                candidate_text,
                (
                    "specific_entity",
                    "person" if kind == "person" else "organization",
                    "actor",
                ),
            )
            output = (
                f"referentiality: {referentiality}\n"
                f"contextual_kind: {contextual_kind}\n"
                f"discourse_role: {discourse_role}\n"
                "support: s1\n"
            ).encode()
        elif task.task_type.startswith("event_"):
            output = self._event_route_output(task.task_type, rendered)
        elif b"task: select_one_event_frame" in rendered:
            output = self._frame_selection_output(rendered)
        elif b"task: challenge_one_event_frame_fit" in rendered:
            output = self.frame_fit_output
        elif b"task: select_one_frame_role" in rendered:
            output = self._role_selection_output(rendered)
        elif b"task: classify_one_event_presentation" in rendered:
            output = self._presentation_output(rendered)
        elif b'"task":"judge_one_semantic_statement"' in rendered:
            output = self.support_output or (
                b"outcome: directly_supported\n"
                b"reason: The exact source segment directly states this component.\n"
            )
        else:
            raise AssertionError(f"Unexpected fixture model task: {rendered!r}")
        return ModelTaskResponse(
            output,
            ModelExecutionReceipt(
                model_identity_digest=model_identity_snapshot_digest(
                    task.execution_spec.model_identity
                ),
                generation_parameters_digest=generation_parameters_digest(
                    task.execution_spec.generation_parameters
                ),
                rendered_input_digest=task.rendered_input_digest,
                input_token_count=task.input_admission.formatted_input_token_count,
                output_token_count=len(output.decode().split()),
            ),
        )

    def _event_route_output(self, task_type: str, rendered: bytes) -> bytes:
        if not self.trigger_output:
            return b""
        lines = rendered.decode().splitlines()

        def value_after(label: str) -> str:
            index = lines.index(label)
            return cast(str, json.loads(lines[index + 1]))

        target_label = (
            "Marked noun as a JSON string:"
            if task_type.startswith("event_noun_")
            else "Marked verb as a JSON string:"
        )
        target = value_after(target_label)
        configured_route_output = self.route_outputs.get((task_type, target))
        if configured_route_output is not None:
            return configured_route_output
        if self.event_head_outputs is not None:
            configured = self.event_head_outputs.get(target)
            if configured is not None and task_type in {
                "event_verb_role",
                "event_noun_inventory",
            }:
                return configured
        if task_type not in {"event_verb_role", "event_noun_inventory"}:
            return b"N"
        before_label = (
            "Text before the marked verb as a JSON string:"
            if target_label.startswith("Marked verb")
            else "Text before the marked noun as a JSON string:"
        )
        before = value_after(before_label)
        after = value_after(before_label.replace("before", "after"))
        source = before + target + after
        occurrence_id = next(
            item.occurrence_id
            for item in source_occurrences(source)
            if (item.start, item.end) == (len(before), len(before) + len(target))
        )
        event_ids = {
            line.removeprefix("event: ").split(" | ", maxsplit=1)[0]
            for line in self.trigger_output.decode().splitlines()
            if line.startswith("event: ")
        }
        if task_type == "event_verb_role":
            return b"E" if occurrence_id in event_ids else b"S"
        return b"E" if occurrence_id in event_ids else b"N"

    def _semantic_lines(self, rendered: bytes) -> tuple[str, ...]:
        if isinstance(self.semantic_output, bytes):
            output = self.semantic_output
        else:
            trigger = next(
                line.removeprefix("target_trigger_expression: ")
                for line in rendered.decode().splitlines()
                if line.startswith("target_trigger_expression: ")
            )
            output = self.semantic_output[trigger]
        return tuple(output.decode().splitlines())

    def _frame_selection_output(self, rendered: bytes) -> bytes:
        frame = next(
            (line for line in self._semantic_lines(rendered) if line.startswith("frame: ")),
            "frame: unresolved",
        )
        reason = next(
            (
                line
                for line in reversed(self._semantic_lines(rendered))
                if line.startswith("reason: ")
            ),
            "reason: The fixture has no governed frame decision.",
        )
        return f"{frame}\n{reason}\n".encode()

    def _role_selection_output(self, rendered: bytes) -> bytes:
        target_role = next(
            line.removeprefix("target_role: ").split(" | ", maxsplit=1)[0]
            for line in rendered.decode().splitlines()
            if line.startswith("target_role: ")
        )
        argument = next(
            (
                line.removeprefix(f"argument: {target_role} | ")
                for line in self._semantic_lines(rendered)
                if line.startswith(f"argument: {target_role} | ")
            ),
            "absent",
        )
        return (f"target: {argument}\nreason: The fixture selected only {target_role}.\n").encode()

    def _presentation_output(self, rendered: bytes) -> bytes:
        prefixes = ("polarity: ", "modality: ", "attribution: ", "qualifier: ")
        lines = [line for line in self._semantic_lines(rendered) if line.startswith(prefixes)]
        reason = next(
            (
                line
                for line in reversed(self._semantic_lines(rendered))
                if line.startswith("reason: ")
            ),
            "reason: The fixture classified only event presentation.",
        )
        return ("\n".join((*lines, reason)) + "\n").encode()


class _Ledger:
    def __init__(self, text: str, source_key: str = "hsq6-fixture") -> None:
        self.source = Source(
            id=f"src_{source_key.replace('-', '_')}",
            source_type=SourceType.MANUAL_FILE,
            identity_policy_id="fixture_v1",
            canonical_identity_key=source_key,
        )
        self.document = Document(
            id="doc_hsq6_fixture",
            source_id=self.source.id,
            content_sha256=hashlib.sha256(text.encode()).hexdigest(),
        )
        self.bundle = _bundle(self.document.id, text)
        self.manifests: dict[str, ContextManifestArtifact] = {}
        self.analysis_units: dict[str, AnalysisUnitArtifact] = {}
        self.extraction_tasks: dict[str, ExtractionTask] = {}
        self.model_runs: dict[str, ModelRun] = {}
        self.evidence_targets: dict[str, EvidenceTarget] = {}
        self.evidence_attempts: dict[str, EvidenceValidationAttempt] = {}
        self.proposed_changes: dict[str, ProposedChange] = {}
        self.provenance_activities: dict[str, ProvenanceActivity] = {}
        self.actors: dict[str, Actor] = {}
        self.organizations: dict[str, Organization] = {}
        self.events: dict[str, Event] = {}
        self.accepted_state_called = False

    def get_source(self, record_id: str) -> Source | None:
        return self.source if record_id == self.source.id else None

    def get_document(self, record_id: str) -> Document | None:
        return self.document if record_id == self.document.id else None

    def get_document_representation_bundle(
        self, record_id: str
    ) -> DocumentRepresentationBundle | None:
        return self.bundle if record_id == self.bundle.representation.id else None

    def save_context_manifest_artifact(self, record: ContextManifestArtifact) -> None:
        self.manifests[record.id] = record

    def get_context_manifest_artifact(self, record_id: str) -> ContextManifestArtifact | None:
        return self.manifests.get(record_id)

    def save_analysis_unit_artifact(self, record: AnalysisUnitArtifact) -> None:
        self.analysis_units[record.id] = record

    def get_analysis_unit_artifact(self, record_id: str) -> AnalysisUnitArtifact | None:
        return self.analysis_units.get(record_id)

    def commit_context_planning_outcome(
        self,
        *,
        manifest: ContextManifestArtifact,
        child_analysis_units: tuple[AnalysisUnitArtifact, ...],
    ) -> None:
        self.manifests[manifest.id] = manifest
        self.analysis_units.update({item.id: item for item in child_analysis_units})

    def get_extraction_task(self, record_id: str) -> ExtractionTask | None:
        return self.extraction_tasks.get(record_id)

    def get_model_run(self, record_id: str) -> ModelRun | None:
        return self.model_runs.get(record_id)

    def save_extraction_task(self, record: ExtractionTask) -> None:
        self.extraction_tasks[record.id] = record

    def save_model_run(self, record: ModelRun) -> None:
        self.model_runs[record.id] = record

    def get_evidence_target(self, record_id: str) -> EvidenceTarget | None:
        return self.evidence_targets.get(record_id)

    def save_evidence_target(self, record: EvidenceTarget) -> None:
        self.evidence_targets[record.id] = record

    def get_evidence_validation_attempt(self, record_id: str) -> EvidenceValidationAttempt | None:
        return self.evidence_attempts.get(record_id)

    def save_evidence_validation_attempt(self, record: EvidenceValidationAttempt) -> None:
        self.evidence_attempts[record.id] = record

    def get_actor(self, record_id: str) -> Actor | None:
        return self.actors.get(record_id)

    def get_organization(self, record_id: str) -> Organization | None:
        return self.organizations.get(record_id)

    def get_event(self, record_id: str) -> Event | None:
        return self.events.get(record_id)

    def get_proposed_change(self, record_id: str) -> ProposedChange | None:
        return self.proposed_changes.get(record_id)

    def get_provenance_activity(self, record_id: str) -> ProvenanceActivity | None:
        return self.provenance_activities.get(record_id)

    def save_actor(self, record: Actor) -> None:
        self.actors[record.id] = record

    def save_organization(self, record: Organization) -> None:
        self.organizations[record.id] = record

    def save_event(self, record: Event) -> None:
        self.events[record.id] = record

    def save_proposed_change(self, record: ProposedChange) -> None:
        self.proposed_changes[record.id] = record

    def save_provenance_activity(self, record: ProvenanceActivity) -> None:
        self.provenance_activities[record.id] = record

    def commit_hybrid_proposal_batch(
        self,
        *,
        provenance_activity: ProvenanceActivity,
        proposed_changes: tuple[ProposedChange, ...],
        supersessions: tuple[PendingProposalSupersession, ...] = (),
    ) -> None:
        self.provenance_activities[provenance_activity.id] = provenance_activity
        self.proposed_changes.update({item.id: item for item in proposed_changes})
        for item in supersessions:
            self.provenance_activities[item.provenance.id] = item.provenance
            self.proposed_changes[item.transition.id] = item.transition

    def commit_successful_model_run_and_candidate_batch(
        self, *, model_run: ModelRun, batch: object
    ) -> None:
        del model_run, batch
        self.accepted_state_called = True
        raise AssertionError("Derived extraction must not create accepted state.")


class _Archive:
    def __init__(self) -> None:
        self.model_outputs: dict[str, bytes] = {}
        self.mention_previews: dict[str, bytes] = {}
        self.reference_previews: dict[str, bytes] = {}
        self.grounding_previews: dict[str, bytes] = {}
        self.trigger_previews: dict[str, bytes] = {}
        self.semantic_previews: dict[str, bytes] = {}
        self.proposal_plans: dict[str, bytes] = {}

    def put_model_run_output(
        self, model_run_id: str, payload: bytes, expected_digest: str
    ) -> object:
        assert hashlib.sha256(payload).hexdigest() == expected_digest
        self.model_outputs[model_run_id] = payload
        return object()

    def read_model_run_output(self, model_run_id: str) -> bytes:
        return self.model_outputs[model_run_id]

    def put_hybrid_extraction_preview(
        self, preview: HybridExtractionPreview, payload: bytes, expected: str
    ) -> ArchivePutOutcome:
        assert hashlib.sha256(payload).hexdigest() == expected
        self.mention_previews[preview.id] = payload
        return ArchivePutOutcome(
            ArchivePutDisposition.CREATED,
            ArchiveObject(f"fixture/previews/{preview.id}.json", len(payload)),
        )

    def read_hybrid_extraction_preview(self, preview_id: str) -> bytes:
        return self.mention_previews[preview_id]

    def put_hybrid_reference_preview(
        self, preview: HybridReferencePreview, payload: bytes, expected: str
    ) -> ArchivePutOutcome:
        assert hashlib.sha256(payload).hexdigest() == expected
        self.reference_previews[preview.id] = payload
        return ArchivePutOutcome(
            ArchivePutDisposition.CREATED,
            ArchiveObject(f"fixture/reference-previews/{preview.id}.json", len(payload)),
        )

    def read_hybrid_reference_preview(self, preview_id: str) -> bytes:
        return self.reference_previews[preview_id]

    def read_hybrid_entity_grounding_preview(self, preview_id: str) -> bytes:
        return self.grounding_previews[preview_id]

    def put_hybrid_event_trigger_preview(
        self,
        preview: HybridEventTriggerPreview,
        payload: bytes,
        expected_sha256: str,
    ) -> ArchivePutOutcome:
        assert hashlib.sha256(payload).hexdigest() == expected_sha256
        self.trigger_previews[preview.id] = payload
        return ArchivePutOutcome(
            ArchivePutDisposition.CREATED,
            ArchiveObject(f"fixture/event-trigger-previews/{preview.id}.json", len(payload)),
        )

    def read_hybrid_event_trigger_preview(
        self, preview_id: str
    ) -> tuple[bytes, HybridEventTriggerPreview]:
        payload = self.trigger_previews[preview_id]
        return payload, hybrid_event_trigger_preview_from_bytes(payload)

    def put_hybrid_event_semantics_preview(
        self,
        preview: HybridEventSemanticsPreview,
        payload: bytes,
        expected_sha256: str,
    ) -> ArchivePutOutcome:
        assert hashlib.sha256(payload).hexdigest() == expected_sha256
        self.semantic_previews[preview.id] = payload
        return ArchivePutOutcome(
            ArchivePutDisposition.CREATED,
            ArchiveObject(f"fixture/event-semantic-previews/{preview.id}.json", len(payload)),
        )

    def read_hybrid_event_semantics_preview(
        self, preview_id: str
    ) -> tuple[bytes, HybridEventSemanticsPreview]:
        payload = self.semantic_previews[preview_id]
        return payload, hybrid_event_semantics_preview_from_bytes(payload)

    def put_hybrid_proposal_plan(
        self,
        plan: HybridProposalPlan,
        payload: bytes,
        expected_sha256: str,
    ) -> ArchivePutOutcome:
        assert hashlib.sha256(payload).hexdigest() == expected_sha256
        self.proposal_plans[plan.id] = payload
        return ArchivePutOutcome(
            ArchivePutDisposition.CREATED,
            ArchiveObject(f"fixture/proposal-plans/{plan.id}.json", len(payload)),
        )

    def read_hybrid_proposal_plan(self, plan_id: str) -> bytes:
        return self.proposal_plans[plan_id]


def test_source_bound_event_reaches_review_without_accepted_state() -> None:
    text = 'Events\nDario Amodei criticized Stargate as "chaotic" in January 2025.'
    mentions = (("Dario Amodei", "person"), ("Stargate", "organization"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"event: o3 | criticism\n",
        semantic_output=(
            b"frame: criticism\n"
            b"polarity: affirmed\n"
            b"modality: actual\n"
            b"attribution: source_narrator\n"
            b"argument: criticism.critic | c1\n"
            b"argument: criticism.target | c2\n"
            b"argument: criticism.assessment | o6\n"
            b"qualifier: time | at | o8-o9\n"
            b"reason: The source explicitly states the criticism.\n"
        ),
    )

    ledger, archive, hp4 = _run_to_triggers(
        text,
        mentions,
        runtime,
        linguistic_analyzer=_LinguisticAnalyzer({"criticized": UniversalPartOfSpeech.VERB}),
    )
    hp6 = _run_semantics(ledger, archive, hp4, runtime)
    plan = build_hybrid_proposal_plan(hp6.preview.id, ledger, archive)

    trigger_request = next(
        request
        for request in runtime.requests
        if request.task_type == "event_verb_role" and b'"criticized"' in request.rendered_input
    )
    trigger_settings = {
        item.key: item.value for item in trigger_request.execution_spec.generation_parameters
    }
    assert trigger_settings["max_output_tokens"] == 2
    assert b'Marked verb as a JSON string:\n"criticized"' in trigger_request.rendered_input
    assert any(
        request.task_type == "event_noun_inventory"
        and b'Marked noun as a JSON string:\n"Stargate"' in request.rendered_input
        for request in runtime.requests
    )
    candidate_trace = next(
        item for item in hp4.preview.traces if item.stage_id == "event_head_candidate_selection"
    )
    stargate_disposition = next(
        item
        for item in cast(list[dict[str, JsonValue]], candidate_trace.output["dispositions"])
        if item.get("occurrence_id") == "o4"
    )
    assert stargate_disposition["reason_code"] == "qanom_nominalization_candidate"
    for internal_marker in (
        b"o3",
        b"occurrence_id",
        b"linguistic_token",
        b"dependency_relation",
        b"event_type_label",
        b"lemma=",
        b"pos=",
    ):
        assert internal_marker not in trigger_request.rendered_input
    assert hp4.preview.terminal_status is HybridEventTriggerStatus.COMPLETE
    assert [item.text for item in hp4.preview.triggers] == ["criticized"]
    assert len(hp6.preview.semantic_events) == 1
    assert hp6.preview.semantic_events[0].frame_id == "criticism"
    assert len(hp6.preview.event_type_assignments) == 1
    assert hp6.preview.event_type_assignments[0].status is (EventTypeAssignmentStatus.CLASSIFIED)
    assert hp6.preview.event_type_assignments[0].type_id == "criticism"
    assert {item.text for item in hp6.preview.targets} >= {
        "Dario Amodei",
        "Stargate",
        "chaotic",
    }
    time_qualifier = hp6.preview.qualifiers[0]
    assert time_qualifier.temporal_relation is not None
    assert time_qualifier.temporal_relation.value == "at"
    assert any(
        item.code is SemanticCoverageGapCode.MISSING_OPTIONAL_ROLE for item in hp6.preview.gaps
    )
    role_requests = tuple(
        request
        for request in runtime.requests
        if request.task_type == "hybrid_event_role_selection"
    )
    frame_requests = tuple(
        request
        for request in runtime.requests
        if request.task_type == "hybrid_event_frame_selection"
    )
    assert len(frame_requests) == 1
    assert b"governed_frame_catalog:" in frame_requests[0].rendered_input
    assert b"target_role:" not in frame_requests[0].rendered_input
    assert b"role |" not in frame_requests[0].rendered_input
    fit_requests = tuple(
        request for request in runtime.requests if request.task_type == "hybrid_event_frame_fit"
    )
    assert len(fit_requests) == 1
    assert b"selected_frame: criticism" in fit_requests[0].rendered_input
    assert b"target_role:" not in fit_requests[0].rendered_input
    assert len(role_requests) == 5
    assert all(request.rendered_input.count(b"target_role: ") == 1 for request in role_requests)
    assert all(b"sibling_role_catalog:" in request.rendered_input for request in role_requests)
    assert all(
        b"criticism.critic | required |" in request.rendered_input for request in role_requests
    )
    assert [
        next(
            line.removeprefix("target_role: ").split(" | ", maxsplit=1)[0]
            for line in request.rendered_input.decode().splitlines()
            if line.startswith("target_role: ")
        )
        for request in role_requests
    ] == [
        "criticism.critic",
        "criticism.target",
        "criticism.assessment",
        "criticism.reason",
        "criticism.topic",
    ]
    target_request = role_requests[1]
    assert b"criticism.critic | c1" in target_request.rendered_input
    presentation_requests = tuple(
        request for request in runtime.requests if request.task_type == "hybrid_event_presentation"
    )
    assert len(presentation_requests) == 1
    assert b"selected_role_targets:" in presentation_requests[0].rendered_input
    assert b"target_role:" not in presentation_requests[0].rendered_input
    support_requests = tuple(
        request
        for request in runtime.requests
        if request.task_type == "hybrid_semantic_source_support"
    )
    assert len(support_requests) == 1
    assert b'"task":"judge_one_semantic_statement"' in support_requests[0].rendered_input
    event_requests = tuple(
        request for request in runtime.requests if request.task_type.startswith("hybrid_event_")
    )
    assert event_requests
    assert all(b"[heading]" not in request.rendered_input for request in event_requests)
    assert all(
        b'Dario Amodei criticized Stargate as "chaotic" in January 2025.' in request.rendered_input
        for request in event_requests
    )
    assert plan.decisions[0].disposition == "proposed"
    assert any(item.proposed_json.get("record_type") == "Event" for item in plan.proposed_changes)
    assert ledger.accepted_state_called is False
    assert not ledger.actors
    assert not ledger.organizations
    assert not ledger.events


def test_proposal_replay_uses_the_trigger_checked_by_hp6(monkeypatch: pytest.MonkeyPatch) -> None:
    text = "Events\nHegseth has publicly rebuked Amodei."
    mentions = (("Hegseth", "person"), ("Amodei", "person"))
    runtime = _Runtime(
        mentions=mentions, trigger_output=b"event: o4 | public_rebuke\n", semantic_output=b""
    )
    ledger, archive, hp4 = _run_to_triggers(
        text,
        mentions,
        runtime,
        linguistic_analyzer=_LinguisticAnalyzer({"rebuked": UniversalPartOfSpeech.VERB}),
    )
    hp6 = _run_source_grounding(ledger, archive, hp4, runtime)
    assert hp6.preview.source_grounded_events
    plan = build_hybrid_proposal_plan(hp6.preview.id, ledger, archive)
    publish_hybrid_proposal_plan(plan, archive)

    trigger_fields = {
        name: getattr(hp4.preview, name)
        for name in HybridEventTriggerPreview.model_fields
        if name != "id"
    }
    trigger_fields["diagnostics"] = ("fixture_changed_after_read",)
    wrong_trigger = build_hybrid_event_trigger_preview(**trigger_fields)
    replacement = canonical_hybrid_event_trigger_preview_bytes(wrong_trigger)
    read = archive.read_hybrid_event_trigger_preview

    def read_then_replace(preview_id: str) -> tuple[bytes, HybridEventTriggerPreview]:
        evidence = read(preview_id)
        archive.trigger_previews[preview_id] = replacement
        return evidence

    monkeypatch.setattr(archive, "read_hybrid_event_trigger_preview", read_then_replace)
    assert load_hybrid_proposal_plan(plan.id, ledger, archive) == plan
    with pytest.raises(ValueError, match="Event-trigger Preview identity"):
        load_hybrid_proposal_plan(plan.id, ledger, archive)


def test_trigger_head_is_source_mapped_from_one_target_bound_answer() -> None:
    text = "Events\nHegseth has publicly rebuked Amodei."
    mentions = (("Hegseth", "person"), ("Amodei", "person"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"event: o4 | public_rebuke\n",
        semantic_output=b"",
    )

    _, _, hp4 = _run_to_triggers(
        text,
        mentions,
        runtime,
        short_answer_limit=16,
        linguistic_analyzer=_LinguisticAnalyzer({"rebuked": UniversalPartOfSpeech.VERB}),
    )

    request = next(r for r in runtime.requests if r.task_type == "event_verb_role")
    assert ExecutionSetting("max_output_tokens", 16) in request.execution_spec.generation_parameters
    assert [(item.text, item.head_text) for item in hp4.preview.triggers] == [
        ("rebuked", "rebuked")
    ]
    judgment = next(
        item
        for item in hp4.preview.traces
        if item.stage_id == "event_verb_role" and item.output["parsed_answer"] == "E"
    )
    source_binding = cast(dict[str, JsonValue], judgment.input["source_binding"])
    candidate_binding = cast(dict[str, JsonValue], source_binding["candidate"])
    assert candidate_binding["occurrence_id"] == "o4"
    assert "o4" not in cast(str, judgment.input["model_visible_task"])


def test_unrepresentable_diagnostic_lemma_cannot_erase_an_accepted_event() -> None:
    text = "Events\n发生."
    runtime = _Runtime(
        mentions=(),
        trigger_output=b"event: o1 | fixture\n",
        semantic_output=b"",
    )

    _, _, hp4 = _run_to_triggers(text, (), runtime)

    assert [(item.text, item.event_type_label) for item in hp4.preview.triggers] == [
        ("发生", "event")
    ]


def test_each_candidate_gets_exactly_one_primary_routing_judgment() -> None:
    text = "Events\nHegseth has publicly rebuked Amodei."
    mentions = (("Hegseth", "person"), ("Amodei", "person"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=(b"event: o4 | public_rebuke\nevent: o4 | public_rebuke\n"),
        semantic_output=b"",
    )

    _, _, hp4 = _run_to_triggers(text, mentions, runtime)

    assert [(item.text, item.head_text) for item in hp4.preview.triggers] == [
        ("rebuked", "rebuked")
    ]
    candidates = next(
        item for item in hp4.preview.traces if item.stage_id == "event_head_candidate_selection"
    ).output["candidates"]
    assert isinstance(candidates, list)
    candidate_count = len(candidates)
    primary = tuple(
        item
        for item in hp4.preview.traces
        if item.stage_id in {"event_verb_role", "event_noun_inventory"}
    )
    assert len(primary) == candidate_count
    assert {
        cast(
            str,
            cast(
                dict[str, JsonValue],
                cast(dict[str, JsonValue], item.input["source_binding"])["candidate"],
            )["occurrence_id"],
        )
        for item in primary
    } == {
        cast(str, cast(dict[str, JsonValue], item)["occurrence_id"])
        for item in cast(list[object], candidates)
        if isinstance(item, dict)
    }


@pytest.mark.parametrize("ignored_inventory", [b"E", b"N", b"invalid nominal response"])
def test_support_verb_is_suppressed_for_accepted_direct_object_nominal_event(
    ignored_inventory: bytes,
) -> None:
    text = "Events\nOfficials held discussions."
    runtime = _Runtime(
        mentions=(),
        trigger_output=b"event: o2 | held\nevent: o3 | discussions\n",
        semantic_output=b"",
        event_head_outputs={"discussions": ignored_inventory},
    )

    ledger, archive, hp4 = _run_to_triggers(
        text,
        (),
        runtime,
        linguistic_analyzer=_DirectDependencyLinguisticAnalyzer(),
    )

    assert [(item.text, item.event_type_label) for item in hp4.preview.triggers] == [
        ("discussions", "discussions")
    ]
    assert not any(
        request.task_type == "event_noun_inventory"
        and b'Marked noun as a JSON string:\n"discussions"' in request.rendered_input
        for request in runtime.requests
    )
    assert any(
        request.task_type == "event_verb_role"
        and b'Marked verb as a JSON string:\n"held"' in request.rendered_input
        for request in runtime.requests
    )
    reconciliation = next(
        item for item in hp4.preview.traces if item.stage_id == "event_trigger_reconciliation"
    )
    dispositions = cast(list[dict[str, JsonValue]], reconciliation.output["dispositions"])
    assert {item["occurrence_id"]: item["reason_code"] for item in dispositions} == {
        "o2": "support_verb_for_selected_nominal",
        "o3": "support_verb_nominal_head",
    }

    (trigger,) = hp4.preview.triggers
    assert trigger.extraction_task_id is None and trigger.model_run_id is None
    assert trigger.deterministic_evidence is not None
    assert trigger.deterministic_evidence.reason_code == "support_verb_nominal_head"
    decisions = cast(list[dict[str, JsonValue]], reconciliation.output["event_decisions"])
    noun = next(row for row in decisions if row["occurrence_id"] == "o3")
    assert "extraction_task_id" not in noun and "model_run_id" not in noun
    assert noun["deterministic_evidence"] == trigger.deterministic_evidence.model_dump(mode="json")
    assert all(
        task.task_type != "event_noun_inventory" for task in ledger.extraction_tasks.values()
    )
    from kotekomi_application.hybrid_event_trigger_preview import load_hybrid_event_trigger_preview

    assert load_hybrid_event_trigger_preview(hp4.preview.id, archive) == hp4.preview

    if ignored_inventory == b"E":
        from kotekomi_application.extraction_stage_trace import build_extraction_stage_trace
        from kotekomi_application.hybrid_document_orchestration import (
            HybridPolicyPin,
            validate_event_trigger_route_policy,
        )
        from kotekomi_application.hybrid_event_triggers import (
            HYBRID_EVENT_TRIGGER_POLICY_ID,
            TRIGGER_RECONCILIATION_POLICY_ID,
        )

        pins = tuple(
            HybridPolicyPin(
                kind="policy", identity=policy, sha256=hashlib.sha256(policy.encode()).hexdigest()
            )
            for policy in (HYBRID_EVENT_TRIGGER_POLICY_ID, TRIGGER_RECONCILIATION_POLICY_ID)
        )
        validate_event_trigger_route_policy(pins, hp4.preview, "Officials held discussions.")
        with pytest.raises(ValueError, match="policy is invalid"):
            validate_event_trigger_route_policy(
                pins[:1], hp4.preview, "Officials held discussions."
            )
        with pytest.raises(ValueError, match="differs from its Source"):
            validate_event_trigger_route_policy(pins, hp4.preview, "Others held discussions.")

        preview_values = {
            name: getattr(hp4.preview, name) for name in type(hp4.preview).model_fields
        }
        missing_reconciliation = build_hybrid_event_trigger_preview(
            **{
                **preview_values,
                "traces": tuple(
                    item for item in hp4.preview.traces if item.id != reconciliation.id
                ),
                "triggers": (),
            }
        )
        with pytest.raises(ValueError, match="reconciliation coverage"):
            hybrid_event_trigger_preview_from_bytes(
                canonical_hybrid_event_trigger_preview_bytes(missing_reconciliation)
            )

        legacy = build_hybrid_event_trigger_preview(
            **{
                **preview_values,
                "schema_version": "hybrid_event_trigger_preview_v14",
                "policy_id": "hybrid_event_trigger_v18",
                "traces": (),
                "triggers": (),
                "extraction_task_ids": (),
                "model_run_ids": (),
            }
        )
        validate_event_trigger_route_policy((), legacy, "Officials held discussions.")
        with pytest.raises(ValueError, match="policy is invalid"):
            validate_event_trigger_route_policy(pins, legacy, "Officials held discussions.")
        with pytest.raises(ValueError, match="policy is invalid"):
            validate_event_trigger_route_policy(
                (), missing_reconciliation, "Officials held discussions."
            )
        missing_segment = build_hybrid_event_trigger_preview(
            **{
                **preview_values,
                "traces": (),
                "triggers": (),
                "extraction_task_ids": (),
                "model_run_ids": (),
            }
        )
        with pytest.raises(ValueError, match="segment coverage"):
            validate_event_trigger_route_policy(
                pins, missing_segment, "Officials held discussions."
            )

        for field, value in (
            ("linguistic_trace_id", "xst_" + "a" * 24),
            ("source_proof_sha256", "0" * 64),
        ):
            forged_evidence = trigger.deterministic_evidence.model_copy(update={field: value})
            forged_decisions = [
                {**row, "deterministic_evidence": forged_evidence.model_dump(mode="json")}
                if row["occurrence_id"] == "o3"
                else row
                for row in decisions
            ]
            forged_trace = build_extraction_stage_trace(
                trace_run_id=reconciliation.trace_run_id,
                ordinal=reconciliation.ordinal,
                stage_id=reconciliation.stage_id,
                stage_version=reconciliation.stage_version,
                producer_id=reconciliation.producer_id,
                source_segment_id=reconciliation.source_segment_id,
                source_text_sha256=reconciliation.source_text_sha256,
                configuration=reconciliation.configuration,
                input_payload=reconciliation.input,
                output_payload={
                    **reconciliation.output,
                    "event_decisions": cast(JsonValue, forged_decisions),
                },
                status=reconciliation.status,
                parent_trace_ids=reconciliation.parent_trace_ids,
            )
            # Rebuild both identities, so this fails exact source proof rather than
            # merely a stale content hash or trace ID.
            fields = {
                name: getattr(trigger, name) for name in type(trigger).model_fields if name != "id"
            }
            fields.update(trace_id=forged_trace.id, deterministic_evidence=forged_evidence)
            forged_id = event_trigger_id(**fields)
            forged_trigger = trigger.model_copy(update={**fields, "id": forged_id})
            preview_values = {
                name: getattr(hp4.preview, name) for name in type(hp4.preview).model_fields
            }
            forged_preview = build_hybrid_event_trigger_preview(
                **{
                    **preview_values,
                    "traces": tuple(
                        forged_trace if item.id == reconciliation.id else item
                        for item in hp4.preview.traces
                    ),
                    "triggers": (forged_trigger,),
                }
            )
            with pytest.raises(ValueError, match="differs from its source decision"):
                hybrid_event_trigger_preview_from_bytes(
                    canonical_hybrid_event_trigger_preview_bytes(forged_preview)
                )


@pytest.mark.parametrize(
    ("verb", "lemma", "complement", "role", "similarity", "reason", "expected_trigger"),
    [
        ("mailed", "mail", "Felix flowers", b"E", b"Y", "explicit_recipient_action", "mailed"),
        ("mailed", "mail", "flowers to Felix", b"E", b"Y", "explicit_recipient_action", "mailed"),
        ("mailed", "mail", "Felix flowers", b"E", b"N", "model_event_role", "mailed"),
        ("mailed", "mail", "Felix flowers", b"S", b"Y", "model_non_event_role", None),
        ("mailed", "mail", "Felix flowers", b"E", b"?", None, None),
        ("gave", "give", "Felix flowers", b"E", b"Y", "standing_similarity", "flowers"),
        ("resembled", "resemble", "Felix", b"E", b"Y", "standing_similarity", None),
        ("mailed", "mail", "flowers", b"E", b"Y", "transitive_event_role", "mailed"),
        ("packed", "pack", "flowers", b"E", b"Y", "transitive_event_role", "packed"),
        ("packed", "pack", "flowers", b"S", b"Y", "model_non_event_role", None),
        ("packed", "pack", "flowers", b"E", b"?", None, None),
        ("mirrored", "mirror", "Felix", b"E", b"Y", "standing_similarity", None),
        ("matched", "match", "Felix", b"E", b"Y", "standing_similarity", None),
        ("matched", "match", "flowers with Felix", b"E", b"Y", "transitive_event_role", "matched"),
        ("matched", "match", "flowers with stems", b"E", b"Y", "standing_similarity", None),
        ("had", "have", "flowers", b"E", b"Y", "standing_similarity", None),
    ],
)
def test_similarity_conflict_preserves_supported_actions_and_comparisons(
    verb: str,
    lemma: str,
    complement: str,
    role: bytes,
    similarity: bytes,
    reason: str | None,
    expected_trigger: str | None,
) -> None:
    text = f"Events\nMaya {verb} {complement}."

    class Analyzer:
        def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
            analysis = _LinguisticAnalyzer().analyze(request)
            grammar = {
                "Maya": ("PROPN", "nsubj", "t2"),
                verb: ("VERB", "root", None),
                "Felix": (
                    "PROPN",
                    {"Felix": "obj", "Felix flowers": "iobj"}.get(complement, "obl"),
                    "t2",
                ),
                "flowers": ("NOUN", "obj", "t2"),
                "to": ("ADP", "case", "t5"),
                "with": ("ADP", "case", "t5"),
                "stems": ("NOUN", "nmod", "t3"),
            }

            def annotate(token: LinguisticToken) -> LinguisticToken:
                pos, relation, head = grammar[token.text]
                return replace(
                    token,
                    lemma=lemma if token.text == verb else token.lemma,
                    part_of_speech=UniversalPartOfSpeech(pos),
                    dependency_relation=relation,
                    head_token_id=head,
                )

            return replace(analysis, tokens=tuple(map(annotate, analysis.tokens)))

    runtime = _Runtime(
        mentions=(),
        trigger_output=f"event: o2 | {lemma}\n".encode(),
        semantic_output=b"",
        route_outputs={
            ("event_verb_role", verb): role,
            ("event_verb_similarity", verb): similarity,
        },
    )
    _, _, result = _run_to_triggers(text, (), runtime, linguistic_analyzer=Analyzer())
    assert [t.text for t in result.preview.triggers] == (
        [expected_trigger] if expected_trigger else []
    )
    trace = next(t for t in result.preview.traces if t.stage_id == "event_trigger_reconciliation")
    if reason is None:
        assert trace.output["unclassified_occurrence_ids"] == ["o2"]
        return
    decisions = cast(list[JsonObject], trace.output["event_decisions"])
    decision = next(d for d in decisions if d["occurrence_id"] == "o2")
    assert decision["reason_code"] == reason
    judgments = cast(list[JsonObject], trace.input["routing_judgments"])
    answers = [j for j in judgments if j["occurrence_id"] == "o2"]
    assert [j["answer"] for j in answers] == (
        [role.decode(), similarity.decode()] if role == b"E" else ["S"]
    )
    if expected_trigger == verb:
        assert decision["model_run_id"] == answers[0]["model_run_id"]


@pytest.mark.parametrize(
    ("ending", "relation", "expected"),
    [("Maya", "obl:agent", ["hired"]), ("noon", "obl", [])],
)
def test_passive_similarity_conflict_requires_an_agent(
    ending: str, relation: str, expected: list[str]
) -> None:
    class Analyzer:
        def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
            analysis = _LinguisticAnalyzer().analyze(request)
            grammar = (
                ("PROPN", "nsubj:pass", "t3"),
                ("AUX", "aux:pass", "t3"),
                ("VERB", "root", None),
                ("ADP", "case", "t5"),
                ("PROPN" if ending == "Maya" else "NOUN", relation, "t3"),
            )
            tokens = tuple(
                replace(
                    token,
                    part_of_speech=UniversalPartOfSpeech(pos),
                    lemma="hire" if token.text == "hired" else token.lemma,
                    dependency_relation=dep,
                    head_token_id=head,
                )
                for token, (pos, dep, head) in zip(analysis.tokens, grammar, strict=True)
            )
            return replace(analysis, tokens=tokens)

    runtime = _Runtime(
        mentions=(),
        trigger_output=b"event: o3 | hire\n",
        semantic_output=b"",
        route_outputs={("event_verb_similarity", "hired"): b"Y"},
    )
    _, _, result = _run_to_triggers(
        f"Events\nFelix was hired by {ending}.", (), runtime, linguistic_analyzer=Analyzer()
    )
    assert [t.text for t in result.preview.triggers] == expected


def test_uncorroborated_helper_answer_cannot_erase_a_source_bound_event() -> None:
    text = "Events\nStates are prevented from regulating artificial intelligence."
    runtime = _Runtime(
        mentions=(),
        trigger_output=b"event: o5 | regulate\n",
        semantic_output=b"",
        event_head_outputs={"regulating": b"H"},
    )

    _, _, hp4 = _run_to_triggers(
        text,
        (),
        runtime,
        linguistic_analyzer=_LinguisticAnalyzer({"regulating": UniversalPartOfSpeech.VERB}),
    )

    assert [item.text for item in hp4.preview.triggers] == ["regulating"]
    reconciliation = next(
        item for item in hp4.preview.traces if item.stage_id == "event_trigger_reconciliation"
    )
    disposition = next(
        item
        for item in cast(list[dict[str, JsonValue]], reconciliation.output["dispositions"])
        if item["occurrence_id"] == "o5"
    )
    assert disposition["reason_code"] == "uncorroborated_model_helper"


def test_bare_have_proform_is_not_promoted_to_an_event() -> None:
    text = "Events\nIf it had, the policy would fail."
    runtime = _Runtime(
        mentions=(),
        trigger_output=b"event: o3 | have\n",
        semantic_output=b"",
        event_head_outputs={"had": b"E"},
    )

    _, _, hp4 = _run_to_triggers(
        text,
        (),
        runtime,
        linguistic_analyzer=_LinguisticAnalyzer({"had": UniversalPartOfSpeech.VERB}),
    )

    assert all(item.text != "had" for item in hp4.preview.triggers)
    assert not any(
        request.task_type == "event_verb_role"
        and b'Marked verb as a JSON string:\n"had"' in request.rendered_input
        for request in runtime.requests
    )
    reconciliation = next(
        item for item in hp4.preview.traces if item.stage_id == "event_trigger_reconciliation"
    )
    disposition = next(
        item
        for item in cast(list[dict[str, JsonValue]], reconciliation.output["dispositions"])
        if item["occurrence_id"] == "o3"
    )
    assert disposition["reason_code"] == "bare_have_proform_or_state"


def test_unbounded_content_noun_does_not_displace_its_evaluation_event() -> None:
    text = "Events\nReviewers saw regulation."
    runtime = _Runtime(
        mentions=(),
        trigger_output=b"event: o2 | see\n",
        semantic_output=b"",
        route_outputs={
            ("event_noun_inventory", "regulation"): b"N",
            ("event_noun_dependent_kind", "regulation"): b"Y",
            ("event_verb_role", "saw"): b"H",
        },
    )

    _, _, hp4 = _run_to_triggers(
        text,
        (),
        runtime,
        linguistic_analyzer=_EvaluationDependencyLinguisticAnalyzer(),
    )

    assert [item.text for item in hp4.preview.triggers] == ["saw"]
    reconciliation = next(
        item for item in hp4.preview.traces if item.stage_id == "event_trigger_reconciliation"
    )
    dispositions = {
        cast(str, item["occurrence_id"]): cast(str, item["reason_code"])
        for item in cast(list[dict[str, JsonValue]], reconciliation.output["dispositions"])
    }
    assert dispositions["o2"] == "uncorroborated_model_helper"
    assert dispositions["o3"] == "inventory_non_event_without_bounded_reference"
    assert all(
        request.task_type
        not in {
            "event_noun_dependent_kind",
            "event_noun_governor_distinct",
            "event_noun_reaction",
        }
        for request in runtime.requests
    )


def test_bounded_event_nominal_can_be_rescued_after_inventory_rejection() -> None:
    text = "Events\nOfficials opposed the use."
    runtime = _Runtime(
        mentions=(),
        trigger_output=b"event: o2 | oppose\nevent: o4 | use\n",
        semantic_output=b"",
        route_outputs={
            ("event_noun_inventory", "use"): b"N",
            ("event_noun_dependent_kind", "use"): b"N",
            ("event_noun_governor_distinct", "use"): b"Y",
            ("event_noun_reaction", "use"): b"Y",
            ("event_verb_role", "opposed"): b"E",
            ("event_verb_similarity", "opposed"): b"N",
        },
    )

    _, _, hp4 = _run_to_triggers(
        text,
        (),
        runtime,
        linguistic_analyzer=_ParticularizedNominalLinguisticAnalyzer(),
    )

    assert [item.text for item in hp4.preview.triggers] == ["opposed", "use"]
    reconciliation = next(
        item for item in hp4.preview.traces if item.stage_id == "event_trigger_reconciliation"
    )
    dispositions = {
        cast(str, item["occurrence_id"]): cast(str, item["reason_code"])
        for item in cast(list[dict[str, JsonValue]], reconciliation.output["dispositions"])
    }
    assert dispositions["o4"] == "distinct_reaction_object_occurrence"


def test_malformed_candidate_answer_does_not_erase_valid_sibling_event() -> None:
    text = "Events\nOfficials criticized policy."
    runtime = _Runtime(
        mentions=(),
        trigger_output=b"fixture-enabled",
        semantic_output=b"",
        event_head_outputs={
            "Officials": b"N",
            "criticized": b"E",
            "policy": b"It might be an event.\n",
        },
    )

    _, _, hp4 = _run_to_triggers(text, (), runtime)

    assert [item.text for item in hp4.preview.triggers] == ["criticized"]
    assert hp4.preview.terminal_status is HybridEventTriggerStatus.PARTIAL
    reconciliation = next(
        item for item in hp4.preview.traces if item.stage_id == "event_trigger_reconciliation"
    )
    assert reconciliation.output["unclassified_occurrence_ids"] == ["o3"]
    failed = next(
        item
        for item in hp4.preview.traces
        if item.stage_id == "event_noun_inventory"
        and cast(
            dict[str, JsonValue],
            cast(dict[str, JsonValue], item.input["source_binding"])["candidate"],
        )["occurrence_id"]
        == "o3"
    )
    assert failed.status.value == "failed"
    assert failed.output["raw_output_text"] == "It might be an event.\n"


def test_malformed_nominal_answer_does_not_erase_valid_verb_sibling() -> None:
    text = "Events\nOfficials observed discussions."
    runtime = _Runtime(
        mentions=(),
        trigger_output=b"event: o2 | observed\nevent: o3 | discussions\n",
        semantic_output=b"",
        event_head_outputs={
            "observed": b"E",
            "discussions": b"E because it names the occurrence.\n",
        },
    )

    _, _, hp4 = _run_to_triggers(
        text,
        (),
        runtime,
        linguistic_analyzer=_LinguisticAnalyzer(
            {"Officials": UniversalPartOfSpeech.PROPER_NOUN, "observed": UniversalPartOfSpeech.VERB}
        ),
    )

    assert [item.text for item in hp4.preview.triggers] == ["observed"]
    assert hp4.preview.terminal_status is HybridEventTriggerStatus.PARTIAL
    reconciliation = next(
        item for item in hp4.preview.traces if item.stage_id == "event_trigger_reconciliation"
    )
    assert reconciliation.output["unclassified_occurrence_ids"] == ["o3"]
    failed_inventory = next(
        item
        for item in hp4.preview.traces
        if item.stage_id == "event_noun_inventory" and item.status.value == "failed"
    )
    assert failed_inventory.output["raw_output_text"] == ("E because it names the occurrence.\n")


def test_selected_nearby_frame_must_pass_an_independent_fit_challenge() -> None:
    text = "Events\nDario Amodei cut ties with Skadden."
    mentions = (("Dario Amodei", "person"), ("Skadden", "organization"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"event: o3 | relationship_termination\n",
        semantic_output=(
            b"frame: criticism\n"
            b"polarity: affirmed\n"
            b"modality: actual\n"
            b"attribution: source_narrator\n"
            b"argument: criticism.critic | c1\n"
            b"argument: criticism.target | c2\n"
            b"reason: Criticism is only the nearest available frame.\n"
        ),
        frame_fit_output=(
            b"fit: no\nreason: Ending a relationship is not a communicated negative judgment.\n"
        ),
    )

    ledger, archive, hp4 = _run_to_triggers(text, mentions, runtime)
    hp6 = _run_semantics(ledger, archive, hp4, runtime)

    assert hp6.preview.semantic_events == ()
    assert [item.code for item in hp6.preview.gaps] == [SemanticCoverageGapCode.UNMAPPED_FRAME]
    assert [
        request.task_type
        for request in runtime.requests
        if request.task_type
        in {
            "hybrid_event_frame_selection",
            "hybrid_event_frame_fit",
            "hybrid_event_role_selection",
            "hybrid_event_presentation",
        }
    ] == ["hybrid_event_frame_selection", "hybrid_event_frame_fit"]


def test_bounded_publication_roles_retain_an_optional_outlet() -> None:
    text = "Events\nDario Amodei wrote an op-ed in The New York Times about AI regulation."
    mentions = (("Dario Amodei", "person"), ("The New York Times", "organization"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"event: o3 | publication\n",
        semantic_output=(
            b"frame: publication\n"
            b"polarity: affirmed\n"
            b"modality: actual\n"
            b"attribution: source_narrator\n"
            b"argument: publication.publisher | c1\n"
            b"argument: publication.published_work | o4-o5\n"
            b"argument: publication.outlet | c2\n"
            b"argument: publication.topic | o12-o13\n"
            b"reason: The source explicitly states the publication.\n"
        ),
    )

    ledger, archive, hp4 = _run_to_triggers(text, mentions, runtime)
    hp6 = _run_semantics(ledger, archive, hp4, runtime)

    role_targets = {
        item.frame_role_id: next(
            target.text for target in hp6.preview.targets if target.id == item.target_id
        )
        for item in hp6.preview.assignments
    }
    assert role_targets == {
        "publication.outlet": "The New York Times",
        "publication.published_work": "an op-ed",
        "publication.publisher": "Dario Amodei",
        "publication.topic": "AI regulation",
    }


def test_characterization_role_keeps_the_complete_assessment_expression() -> None:
    text = "Events\nDario Amodei described Trump as a feudal warlord."
    mentions = (("Dario Amodei", "person"), ("Trump", "person"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"event: o3 | characterization\n",
        semantic_output=(
            b"frame: characterization\n"
            b"polarity: affirmed\n"
            b"modality: actual\n"
            b"attribution: source_narrator\n"
            b"argument: characterization.characterization | o6-o8\n"
            b"argument: characterization.evaluated_subject | c2\n"
            b"argument: characterization.evaluator | c1\n"
            b"reason: The source assigns the complete description to Trump.\n"
        ),
    )

    ledger, archive, hp4 = _run_to_triggers(text, mentions, runtime)
    hp6 = _run_semantics(ledger, archive, hp4, runtime)

    role_targets = {
        item.frame_role_id: next(
            target.text for target in hp6.preview.targets if target.id == item.target_id
        )
        for item in hp6.preview.assignments
    }
    assert role_targets["characterization.characterization"] == "a feudal warlord"


def test_meeting_roles_keep_coordinated_counterparties_and_purpose() -> None:
    text = (
        "Events\nDario Amodei met Trump officials and several senators "
        "to improve Anthropic relationship."
    )
    mentions = (("Dario Amodei", "person"), ("Anthropic", "organization"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"event: o3 | meeting\n",
        semantic_output=(
            b"frame: communication\n"
            b"polarity: affirmed\n"
            b"modality: actual\n"
            b"attribution: source_narrator\n"
            b"argument: communication.communicator | c1\n"
            b"argument: communication.counterparty | o4-o8\n"
            b"argument: communication.topic | o9-o12\n"
            b"reason: The meeting is communication with stated counterparties and purpose.\n"
        ),
    )

    ledger, archive, hp4 = _run_to_triggers(text, mentions, runtime)
    hp6 = _run_semantics(ledger, archive, hp4, runtime)

    role_targets = {
        item.frame_role_id: next(
            target.text for target in hp6.preview.targets if target.id == item.target_id
        )
        for item in hp6.preview.assignments
    }
    assert role_targets["communication.counterparty"] == ("Trump officials and several senators")
    assert role_targets["communication.topic"] == "to improve Anthropic relationship"


def test_trigger_discovery_retains_distinct_publication_and_characterization_events() -> None:
    text = "Events\nAmodei wrote an op-ed describing Trump as a feudal warlord."
    mentions = (("Amodei", "person"), ("Trump", "person"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=(b"event: o2 | publication\nevent: o5 | characterization\n"),
        semantic_output=b"",
    )

    _, _, hp4 = _run_to_triggers(text, mentions, runtime)

    assert [item.text for item in hp4.preview.triggers] == [
        "wrote",
        "describing",
    ]


def test_single_target_prompt_keeps_the_exact_repeated_verb_without_sentence_reprint() -> None:
    paragraph = "Míra spoke, then Tom spoke again."
    target = next(
        item for item in source_occurrences(paragraph) if item.start == paragraph.rindex("spoke")
    )
    runtime = _Runtime(
        mentions=(),
        trigger_output=f"event: {target.occurrence_id} | speak\n".encode(),
        semantic_output=b"",
    )
    _, _, hp4 = _run_to_triggers(
        f"Events\n{paragraph}",
        (),
        runtime,
        linguistic_analyzer=_LinguisticAnalyzer({"spoke": UniversalPartOfSpeech.VERB}),
    )

    assert [(item.head_start, item.head_end) for item in hp4.preview.triggers] == [
        (target.start, target.end)
    ]
    inputs = [
        request.rendered_input
        for request in runtime.requests
        if request.task_type == "event_verb_role"
    ]
    assert len(inputs) == 2
    assert all(payload.count(paragraph.encode()) == 1 for payload in inputs)
    assert all(b"Sentence as a JSON string:" not in payload for payload in inputs)
    before = json.dumps(paragraph[: target.start], ensure_ascii=False)
    after = json.dumps(paragraph[target.end :], ensure_ascii=False)
    assert any(
        f"Text before the marked verb as a JSON string:\n{before}\n"
        f"Text after the marked verb as a JSON string:\n{after}\n".encode()
        in payload
        for payload in inputs
    )


def test_internal_occurrence_ids_are_not_exposed_to_model_tasks() -> None:
    text = "Events\nDario Amodei criticized Stargate."
    mentions = (("Dario Amodei", "person"), ("Stargate", "organization"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=(b"event: o3 | criticism\nevent: o999 | criticism\n"),
        semantic_output=b"",
    )

    _, _, hp4 = _run_to_triggers(text, mentions, runtime)

    assert [item.text for item in hp4.preview.triggers] == ["criticized"]
    assert all(
        b"o999" not in request.rendered_input
        for request in runtime.requests
        if request.task_type.startswith("event_")
    )


def test_failed_trigger_task_returns_partial_evidence_instead_of_erasing_the_attempt() -> None:
    text = "Events\nDario Amodei criticized Stargate."
    mentions = (("Dario Amodei", "person"), ("Stargate", "organization"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"",
        semantic_output=b"",
    )

    _, archive, hp4 = _run_to_triggers(text, mentions, runtime)

    assert hp4.preview.terminal_status is HybridEventTriggerStatus.PARTIAL
    assert hp4.preview.triggers == ()
    candidates = next(
        item for item in hp4.preview.traces if item.stage_id == "event_head_candidate_selection"
    ).output["candidates"]
    assert isinstance(candidates, list)
    candidate_count = len(candidates)
    assert len(hp4.preview.extraction_task_ids) == candidate_count
    assert len(hp4.preview.model_run_ids) == candidate_count
    assert all(archive.model_outputs[item] == b"" for item in hp4.preview.model_run_ids)
    assert any(item.startswith("event_route_failed:") for item in hp4.preview.diagnostics)


def test_zero_candidate_segment_completes_without_a_trigger_model_execution() -> None:
    text = "Names\nDario Amodei and Anthropic."
    mentions = (("Dario Amodei", "person"), ("Anthropic", "organization"))
    runtime = _Runtime(mentions=mentions, trigger_output=b"", semantic_output=b"")

    _, _, hp4 = _run_to_triggers(
        text,
        mentions,
        runtime,
        linguistic_analyzer=_NoCandidateLinguisticAnalyzer(),
    )

    assert hp4.preview.triggers == ()
    assert hp4.preview.extraction_task_ids == ()
    assert hp4.preview.model_run_ids == ()
    assert not any(request.task_type.startswith("event_") for request in runtime.requests)
    selection = next(
        item for item in hp4.preview.traces if item.stage_id == "event_head_candidate_selection"
    )
    assert selection.output["candidates"] == []
    reconciliation = next(
        item for item in hp4.preview.traces if item.stage_id == "event_trigger_reconciliation"
    )
    assert reconciliation.output["dispositions"] == []


def test_identity_proposals_hold_an_appositive_title_and_keep_the_person_name() -> None:
    text = "Events\nJamie Gade, Social Determinants of Health Coordinator said the plan works."
    mentions = (
        ("Jamie Gade", "person"),
        ("Social Determinants of Health Coordinator", "person"),
    )
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"event: o8 | statement\n",
        semantic_output=(
            b"frame: unresolved\nreason: No governed frame represents this statement.\n"
        ),
        mention_interpretations={
            "Social Determinants of Health Coordinator": (
                "specific_entity",
                "person",
                "modifier",
            )
        },
    )

    ledger, archive, hp4 = _run_to_triggers(
        text,
        mentions,
        runtime,
        linguistic_analyzer=_LinguisticAnalyzer({"said": UniversalPartOfSpeech.VERB}),
    )
    hp6 = _run_semantics(ledger, archive, hp4, runtime)
    plan = build_hybrid_proposal_plan(hp6.preview.id, ledger, archive)

    actors = [
        cast(JsonObject, item.proposed_json["record"])
        for item in plan.proposed_changes
        if item.proposed_json.get("record_type") == "Actor"
    ]
    assert [item["name"] for item in actors] == ["Jamie Gade"]


def test_identity_proposal_cache_does_not_require_event_support_for_every_mention() -> None:
    text = "Events\nJamie Gade said the plan works. Pat Lee attended."
    mentions = (("Jamie Gade", "person"), ("Pat Lee", "person"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"event: o8 | statement\n",
        semantic_output=(
            b"frame: unresolved\nreason: No governed frame represents this statement.\n"
        ),
    )

    ledger, archive, hp4 = _run_to_triggers(
        text,
        mentions,
        runtime,
        linguistic_analyzer=_LinguisticAnalyzer({"said": UniversalPartOfSpeech.VERB}),
    )
    hp6 = _run_semantics(ledger, archive, hp4, runtime)
    plan = build_hybrid_proposal_plan(hp6.preview.id, ledger, archive)

    actor_names = [
        cast(JsonObject, item.proposed_json["record"])["name"]
        for item in plan.proposed_changes
        if item.proposed_json.get("record_type") == "Actor"
    ]
    assert "Pat Lee" not in actor_names


def test_unavailable_linguistic_resource_stops_trigger_work_before_qwen() -> None:
    text = "Events\nDario Amodei criticized Stargate."
    runtime = _Runtime(
        mentions=(("Dario Amodei", "person"), ("Stargate", "organization")),
        trigger_output=b"event: o3 | criticism\n",
        semantic_output=b"",
    )

    _, _, hp4 = _run_to_triggers(
        text,
        (("Dario Amodei", "person"), ("Stargate", "organization")),
        runtime,
        linguistic_analyzer=_UnavailableLinguisticAnalyzer(),
    )

    assert hp4.preview.terminal_status is HybridEventTriggerStatus.PARTIAL
    assert hp4.preview.triggers == ()
    assert any(
        item.startswith("event_candidate_analysis_failed:") for item in hp4.preview.diagnostics
    )
    assert not any(request.task_type.startswith("event_") for request in runtime.requests)


def test_composite_source_target_retains_contained_entity_reference() -> None:
    text = "Events\n1789 Capital abandoned an investment in Anthropic."
    mentions = (("1789 Capital", "organization"), ("Anthropic", "organization"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"event: o3 | investment_abandonment\n",
        semantic_output=(
            b"frame: investment_abandonment\n"
            b"polarity: affirmed\n"
            b"modality: actual\n"
            b"attribution: source_narrator\n"
            b"argument: investment_abandonment.disinvestor | c1\n"
            b"argument: investment_abandonment.abandoned_asset | o4-o7\n"
            b"argument: investment_abandonment.investee | c2\n"
            b"reason: The source explicitly states the abandoned investment.\n"
        ),
    )

    ledger, archive, hp4 = _run_to_triggers(text, mentions, runtime)
    hp6 = _run_semantics(ledger, archive, hp4, runtime)
    plan = build_hybrid_proposal_plan(hp6.preview.id, ledger, archive)

    composite = next(
        item for item in hp6.preview.targets if item.kind is SemanticArgumentTargetKind.SOURCE_SPAN
    )
    assert composite.text == "an investment in Anthropic"
    assert len(composite.embedded_candidate_ids) == 1
    organization = next(
        item
        for item in plan.proposed_changes
        if item.proposed_json.get("record_type") == "Organization"
        and cast(JsonObject, item.proposed_json["record"]).get("name") == "Anthropic"
    )
    organization_evidence = cast(JsonObject, organization.proposed_json["evidence"])
    assert organization_evidence["exact_text"] == "Anthropic"
    record_ids = [
        cast(JsonObject, item.proposed_json["record"])["id"] for item in plan.proposed_changes
    ]
    assert len(set(record_ids)) == len(record_ids)
    conflicting_json = cast(
        JsonObject,
        json.loads(json.dumps(organization.proposed_json)),
    )
    conflicting_evidence = cast(JsonObject, conflicting_json["evidence"])
    conflicting_evidence["prefix_text"] = "different source selector"
    canonical = json.dumps(
        conflicting_json,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    conflicting = PlannedProposedChange(
        id=(
            "pcg_"
            + hashlib.sha256(
                f"{organization.provenance_activity_id}\x1f{canonical}".encode()
            ).hexdigest()[:24]
        ),
        proposed_json=conflicting_json,
        source_id=organization.source_id,
        document_id=organization.document_id,
        provenance_activity_id=organization.provenance_activity_id,
    )
    with pytest.raises(ValueError, match="planned record identities must be distinct"):
        build_hybrid_proposal_plan_record(
            parent_preview_id=plan.parent_preview_id,
            parent_preview_sha256=plan.parent_preview_sha256,
            representation_id=plan.representation_id,
            paragraph_node_id=plan.paragraph_node_id,
            provenance_activity_id=plan.provenance_activity_id,
            decisions=plan.decisions,
            proposed_changes=tuple(
                sorted((*plan.proposed_changes, conflicting), key=lambda item: item.id)
            ),
            traces=plan.traces,
            diagnostics=plan.diagnostics,
        )
    assert all(
        item.proposed_json.get("record_type") != "Assertion" for item in plan.proposed_changes
    )
    event_record = next(
        cast(JsonObject, item.proposed_json["record"])
        for item in plan.proposed_changes
        if item.proposed_json.get("record_type") == "Event"
    )
    assert event_record["participant_actor_ids"] == []
    assert event_record["participant_organization_ids"] == []
    assert len(cast(list[object], event_record["mentions"])) == 1


def test_two_governed_events_in_one_source_segment_retain_distinct_semantics() -> None:
    text = (
        "Events\nThe dispute caused 1789 Capital, a venture capital firm associated with "
        "Donald Trump Jr., to abandon an investment in Anthropic worth hundreds of "
        "millions of dollars."
    )
    mentions = (
        ("The dispute", "event"),
        ("1789 Capital", "organization"),
        ("Donald Trump Jr.", "person"),
        ("Anthropic", "organization"),
    )
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=(b"event: o3 | caused_change\nevent: o16 | abandon_investment\n"),
        semantic_output={
            "caused": (
                b"frame: causation\n"
                b"polarity: affirmed\n"
                b"modality: actual\n"
                b"attribution: source_narrator\n"
                b"argument: causation.cause | o2\n"
                b"argument: causation.effect | o16-o26\n"
                b"reason: The dispute explicitly caused the abandoned investment.\n"
            ),
            "abandon": (
                b"frame: investment_abandonment\n"
                b"polarity: affirmed\n"
                b"modality: actual\n"
                b"attribution: source_narrator\n"
                b"argument: investment_abandonment.disinvestor | c2\n"
                b"argument: investment_abandonment.abandoned_asset | o18-o26\n"
                b"argument: investment_abandonment.investee | c4\n"
                b"reason: The source explicitly states the abandoned investment.\n"
            ),
        },
    )

    ledger, archive, hp4 = _run_to_triggers(text, mentions, runtime)
    hp6 = _run_semantics(ledger, archive, hp4, runtime)

    assert sorted(item.frame_id for item in hp6.preview.semantic_events) == [
        "causation",
        "investment_abandonment",
    ]
    assert len(hp6.preview.propositions) == 2
    assert len(hp6.preview.proposition_decisions) == 2
    assert len(hp6.preview.judgments) == 2
    assert len(hp6.preview.statements) > len(hp6.preview.judgments)
    judged_statement_ids = {item.statement_id for item in hp6.preview.judgments}
    assert judged_statement_ids == {
        item.id for item in hp6.preview.statements if item.kind.value == "complete_proposition"
    }

    target_text = {target.id: target.text for target in hp6.preview.targets}
    role_text = {
        assignment.frame_role_id: target_text[assignment.target_id]
        for assignment in hp6.preview.assignments
    }
    assert role_text["causation.cause"] == "dispute"
    assert role_text["investment_abandonment.disinvestor"] == "1789 Capital"
    assert role_text["investment_abandonment.investee"] == "Anthropic"

    plan = build_hybrid_proposal_plan(hp6.preview.id, ledger, archive)
    changes = {change.id: change for change in plan.proposed_changes}
    entity_ids = {
        change.id for change in changes.values() if change.proposed_json["record_type"] != "Event"
    }
    assert {"Donald Trump Jr.", "1789 Capital", "Anthropic"} <= {
        cast(str, cast(JsonObject, changes[change_id].proposed_json["record"])["name"])
        for change_id in entity_ids
    }
    assert len({trace.source_segment_id for trace in plan.traces}) == 1
    for source_event, decision, trace in zip(
        hp6.preview.source_grounded_events, plan.decisions, plan.traces, strict=True
    ):
        assert trace.input_record_ids == (decision.source_grounded_event_id,) == (source_event.id,)
        assert trace.output["decision"] == decision.model_dump(mode="json")
        trace_changes = cast(list[JsonObject], trace.output["proposed_changes"])
        assert {cast(str, item["id"]) for item in trace_changes} == set(
            decision.proposed_change_ids
        )
        (event_change_id,) = set(decision.proposed_change_ids) - entity_ids
        assert set(decision.proposed_change_ids) - {event_change_id} == entity_ids
        event = changes[event_change_id].proposed_json
        assert event["record_type"] == "Event"
        event_record = cast(JsonObject, event["record"])
        assert (
            event_record["participant_actor_ids"]
            == event_record["participant_organization_ids"]
            == []
        )
        mention = cast(JsonObject, event["event_mention_evidence"])
        expression = cast(JsonObject, mention["expression"])
        location = cast(JsonObject, expression["location"])
        assert expression["exact_text"] == source_event.expression_text
        assert location["start_char"] == text.index(source_event.expression_text)

    first_trace, second_trace = plan.traces
    second_output = second_trace.model_dump(mode="json")["output"]
    first_changes = cast(list[JsonObject], first_trace.output["proposed_changes"])
    first_payload = cast(JsonObject, first_changes[-1]["proposed_json"])
    first_payload.clear()
    assert second_trace.output == second_output
    assert all(change.proposed_json for change in plan.proposed_changes)
    assert not ledger.accepted_state_called


def test_composite_source_target_excludes_a_partially_contained_entity() -> None:
    text = "Events\n1789 Capital abandoned an Anthropic investment."
    mentions = (("1789 Capital", "organization"), ("Anthropic investment", "organization"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"event: o3 | investment_abandonment\n",
        semantic_output=(
            b"frame: investment_abandonment\n"
            b"polarity: affirmed\n"
            b"modality: actual\n"
            b"attribution: source_narrator\n"
            b"argument: investment_abandonment.disinvestor | c1\n"
            b"argument: investment_abandonment.abandoned_asset | o6\n"
            b"reason: The source explicitly states the abandoned investment.\n"
        ),
    )

    ledger, archive, hp4 = _run_to_triggers(text, mentions, runtime)
    hp6 = _run_semantics(ledger, archive, hp4, runtime)

    composite = next(item for item in hp6.preview.targets if item.text == "investment")
    assert composite.embedded_candidate_ids == ()


def test_invalid_optional_line_does_not_erase_a_valid_event() -> None:
    text = 'Events\nDario Amodei criticized Stargate as "chaotic".'
    mentions = (("Dario Amodei", "person"), ("Stargate", "organization"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"event: o3 | criticism\n",
        semantic_output=(
            b"frame: criticism\n"
            b"polarity: affirmed\n"
            b"modality: actual\n"
            b"attribution: source_narrator\n"
            b"argument: criticism.critic | c1\n"
            b"qualifier: time | eventually | o1-o2\n"
            b"argument: criticism.target | c2\n"
            b"reason: The source explicitly states the criticism.\n"
        ),
    )

    ledger, archive, hp4 = _run_to_triggers(text, mentions, runtime)
    hp6 = _run_semantics(ledger, archive, hp4, runtime)

    assert len(hp6.preview.semantic_events) == 1
    assert any(
        item.code is SemanticCoverageGapCode.INVALID_OPTIONAL_LINE for item in hp6.preview.gaps
    )


def test_invalid_required_envelope_produces_a_typed_event_gap() -> None:
    text = "Events\nDario Amodei criticized Stargate."
    mentions = (("Dario Amodei", "person"), ("Stargate", "organization"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"event: o3 | criticism\n",
        semantic_output=(
            b"frame: criticism\n"
            b"polarity: affirmed\n"
            b"modality: actual\n"
            b"argument: criticism.critic | c1\n"
            b"argument: criticism.target | c2\n"
            b"reason: The source explicitly states the criticism.\n"
        ),
    )

    ledger, archive, hp4 = _run_to_triggers(text, mentions, runtime)
    hp6 = _run_semantics(ledger, archive, hp4, runtime)

    assert hp6.preview.semantic_events == ()
    assert any(
        item.code is SemanticCoverageGapCode.INVALID_REQUIRED_ENVELOPE for item in hp6.preview.gaps
    )


def test_relationship_termination_outside_the_profile_remains_a_typed_ontology_gap() -> None:
    text = "Events\nDario Amodei cut ties with Skadden."
    mentions = (("Dario Amodei", "person"), ("Skadden", "organization"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"event: o3 | relationship_termination\n",
        semantic_output=(
            b"frame: unresolved\nreason: No governed frame represents relationship termination.\n"
        ),
    )

    ledger, archive, hp4 = _run_to_triggers(text, mentions, runtime)
    hp6 = _run_semantics(ledger, archive, hp4, runtime)
    classified_plan = build_hybrid_proposal_plan(hp6.preview.id, ledger, archive)
    request_count = len(runtime.requests)
    source_only = _run_source_grounding(ledger, archive, hp4, runtime)
    source_plan = build_hybrid_proposal_plan(source_only.preview.id, ledger, archive)

    assert hp6.preview.semantic_events == ()
    assert [item.code for item in hp6.preview.gaps] == [SemanticCoverageGapCode.UNMAPPED_FRAME]
    assert hp6.preview.event_type_assignments[0].status is (EventTypeAssignmentStatus.UNCLASSIFIED)
    assert hp6.preview.event_type_assignments[0].type_id is None
    assert len(source_only.preview.source_grounded_events) == 1
    assert source_only.preview.event_type_assignments == ()
    assert source_only.preview.semantic_events == ()
    assert source_only.preview.governed_enrichment_requested is False
    assert len(runtime.requests) == request_count
    assert [
        item.proposed_json
        for item in classified_plan.proposed_changes
        if item.proposed_json.get("record_type") == "Event"
    ] == [
        item.proposed_json
        for item in source_plan.proposed_changes
        if item.proposed_json.get("record_type") == "Event"
    ]
    assert [
        request.task_type
        for request in runtime.requests
        if request.task_type
        in {
            "hybrid_event_frame_selection",
            "hybrid_event_role_selection",
            "hybrid_event_presentation",
            "hybrid_semantic_source_support",
        }
    ] == ["hybrid_event_frame_selection"]


def test_blocked_trigger_parent_preserves_unrequested_enrichment_contract() -> None:
    text = "Events\nDario Amodei criticized Stargate."
    mentions = (("Dario Amodei", "person"), ("Stargate", "organization"))
    runtime = _Runtime(mentions=mentions, trigger_output=b"", semantic_output=b"")
    ledger, archive, hp4 = _run_to_triggers(text, mentions, runtime)
    blocked = build_hybrid_event_trigger_preview(
        parent_preview_id=hp4.preview.parent_preview_id,
        parent_preview_sha256=hp4.preview.parent_preview_sha256,
        reference_preview_id=hp4.preview.reference_preview_id,
        reference_preview_sha256=hp4.preview.reference_preview_sha256,
        mention_preview_id=hp4.preview.mention_preview_id,
        mention_preview_sha256=hp4.preview.mention_preview_sha256,
        representation_id=hp4.preview.representation_id,
        paragraph_node_id=hp4.preview.paragraph_node_id,
        terminal_status=HybridEventTriggerStatus.BLOCKED,
        diagnostics=("fixture_trigger_blocked",),
    )
    archive.trigger_previews[blocked.id] = canonical_hybrid_event_trigger_preview_bytes(blocked)

    result = run_hybrid_event_semantics_preview(
        command=HybridEventSemanticsCommand(
            blocked.id,
            ContextModelProfile("fixture-model", 4096, 256, 16),
            _generation(),
            governed_enrichment_requested=False,
        ),
        ledger=cast(HybridEventSemanticsLedger, ledger),
        archive=cast(HybridEventSemanticsArchive, archive),
        model_runtime=runtime,
        model_run_id_factory=_RunIds("source-grounded-blocked"),
        tokenizer=_Tokenizer(),
        frame_selection_prompt_bytes=b"Optional frame selection.",
        frame_fit_prompt_bytes=b"Optional frame fit.",
        role_selection_prompt_bytes=b"Optional role selection.",
        presentation_prompt_bytes=b"Optional presentation.",
        support_prompt_bytes=b"Optional support.",
        nli_runtime=_NliRuntime(),
    )

    assert result.preview.terminal_status is HybridEventSemanticsStatus.BLOCKED
    assert result.preview.governed_enrichment_requested is False
    assert result.preview.event_type_assignments == ()
    with pytest.raises(ValueError, match="HP-6 result digest changed before Archive publication"):
        publish_hybrid_event_semantics_preview(replace(result, sha256="0" * 64), archive)
    assert result.preview.id not in archive.semantic_previews
    path = publish_hybrid_event_semantics_preview(result, archive)
    assert path == f"fixture/event-semantic-previews/{result.preview.id}.json"
    assert hashlib.sha256(archive.semantic_previews[result.preview.id]).hexdigest() == result.sha256


def _preview_with_misbound_trigger(
    parent: HybridEventTriggerPreview, trigger: EventTriggerDraft, segment_digest: str
) -> tuple[HybridEventTriggerPreview, EventTriggerDraft]:
    """Build canonical HP-4 evidence whose only source mismatch is the digest."""
    fields = trigger.model_dump(exclude={"id"})
    fields["source_text_sha256"] = segment_digest
    misbound = EventTriggerDraft(id=event_trigger_id(**fields), **fields)
    preview = build_hybrid_event_trigger_preview(
        **parent.model_dump(exclude={"triggers", "traces"}),
        triggers=tuple(misbound if item.id == trigger.id else item for item in parent.triggers),
        traces=parent.traces,
    )
    return preview, misbound


def test_invalid_source_grounding_isolated_from_a_valid_sibling_event() -> None:
    text = "Events\nOfficials opposed the use."
    runtime = _Runtime(
        mentions=(),
        trigger_output=b"event: o2 | oppose\nevent: o4 | use\n",
        semantic_output=b"",
        route_outputs={
            ("event_noun_inventory", "use"): b"N",
            ("event_noun_dependent_kind", "use"): b"N",
            ("event_noun_governor_distinct", "use"): b"Y",
            ("event_noun_reaction", "use"): b"Y",
            ("event_verb_role", "opposed"): b"E",
            ("event_verb_similarity", "opposed"): b"N",
        },
    )
    ledger, archive, hp4 = _run_to_triggers(
        text,
        (),
        runtime,
        linguistic_analyzer=_ParticularizedNominalLinguisticAnalyzer(),
    )
    valid, invalid = hp4.preview.triggers
    mixed, invalid = _preview_with_misbound_trigger(hp4.preview, invalid, "f" * 64)
    mixed_payload = canonical_hybrid_event_trigger_preview_bytes(mixed)
    mixed_sha256 = hashlib.sha256(mixed_payload).hexdigest()
    stored = archive.put_hybrid_event_trigger_preview(mixed, mixed_payload, mixed_sha256)

    result = _run_source_grounding(
        ledger,
        archive,
        HybridEventTriggerResult(mixed, mixed_sha256, stored.object.relative_path),
        runtime,
    )

    assert [item.expression_text for item in result.preview.source_grounded_events] == [valid.text]
    assert result.preview.terminal_status is HybridEventSemanticsStatus.PARTIAL
    assert result.preview.diagnostics == (
        f"source_grounding_failed:{invalid.id}:source_text_digest_mismatch",
    )


def test_event_input_binding_refuses_a_sibling_occurrence_digest() -> None:
    paragraph = "Alice spoke. Clara spoke."
    runtime = _Runtime(mentions=(), trigger_output=b"event: o2 | spoke\n", semantic_output=b"")
    ledger, archive, hp4 = _run_to_triggers(
        f"Events\n{paragraph}",
        (),
        runtime,
        linguistic_analyzer=_LinguisticAnalyzer({"spoke": UniversalPartOfSpeech.VERB}),
    )
    hp6 = _run_source_grounding(ledger, archive, hp4, runtime)
    node = next(item for item in ledger.bundle.nodes if item.id == hp4.preview.paragraph_node_id)

    def bind(triggers: HybridEventTriggerPreview, semantics: HybridEventSemanticsPreview):
        return ingestion_event_inputs(
            source_text=paragraph,
            representation_id=hp4.preview.representation_id,
            paragraph_node_id=node.id,
            node_start_char=node.start_char,
            stage_outputs={"hp4_event_triggers": triggers, "hp6_event_semantics": semantics},
            bundle=ledger.bundle,
        )

    inputs = sorted(bind(hp4.preview, hp6.preview), key=lambda item: item.trigger_head.start)
    assert [
        (item.trigger_head.start, item.trigger_head.end, item.head_text) for item in inputs
    ] == [
        (6, 11, "spoke"),
        (19, 24, "spoke"),
    ]
    first, second = (
        next(
            item
            for item in hp4.preview.triggers
            if item.source_segment_id == event.source_segment_id
        )
        for event in inputs
    )
    assert first.source_text_sha256 != second.source_text_sha256
    trigger_preview, wrong_trigger = _preview_with_misbound_trigger(
        hp4.preview, second, first.source_text_sha256
    )
    first_event, second_event = (
        next(item for item in hp6.preview.source_grounded_events if item.trigger_id == trigger.id)
        for trigger in (first, second)
    )

    def rebound(event: SourceGroundedEventDraft, trigger: EventTriggerDraft):
        return build_source_grounded_event_draft(
            event_subject_id=event_subject_draft_id(trigger_preview.id, trigger.id),
            trigger_id=trigger.id,
            source_segment_id=trigger.source_segment_id,
            source_text_sha256=trigger.source_text_sha256,
            expression_text=trigger.text,
            head_text=trigger.head_text,
            head_evidence_target_id=event.mention.head_evidence_target_id,
            expression_evidence_target_id=event.mention.expression_evidence_target_id,
            support_evidence_target_id=event.mention.support_evidence_target_id,
        )

    semantics = build_hybrid_event_semantics_preview(
        **hp6.preview.model_dump(
            exclude={"parent_preview_id", "parent_preview_sha256", "source_grounded_events"}
        ),
        parent_preview_id=trigger_preview.id,
        parent_preview_sha256=hashlib.sha256(
            canonical_hybrid_event_trigger_preview_bytes(trigger_preview)
        ).hexdigest(),
        source_grounded_events=(rebound(first_event, first), rebound(second_event, wrong_trigger)),
    )
    with pytest.raises(ValueError, match="source_text_digest_mismatch"):
        bind(trigger_preview, semantics)


def test_governed_task_exposes_resolved_reference_metadata_without_transferring_identity() -> None:
    text = "Events\nThe New York Times (NYT) published an op-ed."
    mentions = (("The New York Times", "organization"), ("NYT", "organization"))
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"event: o6 | publication\n",
        semantic_output=(
            b"frame: publication\n"
            b"polarity: affirmed\n"
            b"modality: actual\n"
            b"attribution: source_narrator\n"
            b"argument: publication.publisher | c2\n"
            b"argument: publication.published_work | o7-o8\n"
            b"reason: The source explicitly states the publication.\n"
        ),
    )

    ledger, archive, hp4 = _run_to_triggers(text, mentions, runtime)
    hp6 = _run_semantics(ledger, archive, hp4, runtime)
    plan = build_hybrid_proposal_plan(hp6.preview.id, ledger, archive)

    role_selection = next(
        request
        for request in runtime.requests
        if request.task_type == "hybrid_event_role_selection"
        and b"target_role: publication.publisher" in request.rendered_input
    )
    assert b"c2 | resolved | New York Times" in role_selection.rendered_input
    proposed_organizations = (
        cast(JsonObject, item.proposed_json["record"])
        for item in plan.proposed_changes
        if item.proposed_json.get("record_type") == "Organization"
    )
    assert any(item.get("name") == "New York Times" for item in proposed_organizations)


def test_proposal_replay_keeps_the_exact_witness_for_repeated_document_aliases() -> None:
    for conflict, status, reference_offsets, proposed_offsets in (
        ("", ReferenceStatus.RESOLVED, (7, 36, 66), (7,)),
        (
            ", alongside New York Tribune (NYT)",
            ReferenceStatus.AMBIGUOUS,
            (7, 36, 66, 100),
            (7, 36, 66, 100),
        ),
    ):
        text = f"Events\nNYT published an article for NYT, formally New York Times (NYT){conflict}."
        mentions = (("NYT", "organization"), ("New York Times", "organization"))
        runtime = _Runtime(
            mentions=mentions, trigger_output=b"event: o2 | publication\n", semantic_output=b""
        )
        ledger, archive, hp4 = _run_to_triggers(
            text,
            mentions,
            runtime,
            linguistic_analyzer=_LinguisticAnalyzer({"published": UniversalPartOfSpeech.VERB}),
            source_key=f"hsq6-{status.value}",
        )
        hp6 = _run_source_grounding(ledger, archive, hp4, runtime)
        plan = build_hybrid_proposal_plan(hp6.preview.id, ledger, archive)
        publish_hybrid_proposal_plan(plan, archive)

        references = hybrid_reference_preview_from_bytes(
            archive.read_hybrid_reference_preview(hp4.preview.reference_preview_id)
        )
        alias_decisions = {
            item.reference_span.start_char: item
            for item in references.reference_decisions
            if item.reference_span.text == "NYT"
        }
        assert tuple(alias_decisions) == reference_offsets
        assert {item.status for item in alias_decisions.values()} == {status}
        observed_offsets: list[int] = []
        for change in plan.proposed_changes:
            if change.proposed_json["record_type"] != "Organization":
                continue
            evidence = cast(JsonObject, change.proposed_json["evidence"])
            if evidence["exact_text"] != "NYT":
                continue
            record = cast(JsonObject, change.proposed_json["record"])
            assert record["name"] == ("NYT" if conflict else "New York Times")
            location = cast(JsonObject, evidence["location"])
            start = cast(int, location["start_char"])
            witness = alias_decisions[start]
            assert location == {
                "representation_id": plan.representation_id,
                "text_view_id": witness.reference_span.text_view_id,
                "start_char": start,
                "end_char": start + len("NYT"),
                "node_ids": [plan.paragraph_node_id],
            }
            assert text[start : start + len("NYT")] == "NYT"
            lineage = cast(JsonObject, change.proposed_json["hybrid_lineage"])
            assert lineage["mention_candidate_id"] == witness.candidate_id
            assert lineage["reference_decision_ids"] == [witness.id]
            assert evidence["source_id"] == change.source_id == ledger.source.id
            assert evidence["document_id"] == change.document_id == ledger.document.id
            observed_offsets.append(start)
        assert tuple(sorted(observed_offsets)) == proposed_offsets
        assert len(plan.decisions) == 1
        assert load_hybrid_proposal_plan(plan.id, ledger, archive) == plan
        assert not ledger.accepted_state_called
        if status is ReferenceStatus.RESOLVED:
            # Exercise witness ranking when typing has assigned both spellings to one record.
            typed_lineage = _load_lineage(hp6.preview.id, ledger, archive)
            alias = next(item for item in typed_lineage.mentions.candidates if item.text == "NYT")
            literal = next(
                item for item in typed_lineage.mentions.candidates if item.text == "New York Times"
            )
            assert (
                alias.source_segment_id == literal.source_segment_id and alias.start < literal.start
            )
            target = _TypedTarget("Organization", "org_fixture", {"name": literal.text}, False)
            typed: dict[str, _TypedTarget | None] = {
                item.id: None for item in typed_lineage.mentions.candidates
            }
            typed[alias.id] = target
            typed[literal.id] = replace(target, matches_canonical_spelling=True)
            assert (
                _canonical_candidate_id(typed_lineage, target.record_id, typed_candidates=typed)
                == literal.id
            )


def _run_to_triggers(
    text: str,
    mentions: tuple[tuple[str, str], ...],
    runtime: _Runtime,
    *,
    short_answer_limit: int = 2,
    linguistic_analyzer: LinguisticAnalyzer | None = None,
    source_key: str = "hsq6-fixture",
    predicate_argument_proposer: PredicateArgumentProposer | None = None,
    source_bundle: DocumentRepresentationBundle | None = None,
) -> tuple[_Ledger, _Archive, HybridEventTriggerResult]:
    ledger = _Ledger(text, source_key)
    if source_bundle is not None:
        ledger.bundle = source_bundle
    archive = _Archive()
    mention = run_hybrid_mention_preview(
        command=HybridMentionPreviewCommand(
            representation_id=ledger.bundle.representation.id,
            paragraph_node_id="nod_hsq6_paragraph",
            model_profile=ContextModelProfile("fixture-model", 4096, 256, 16),
            generation_parameters=_generation(),
        ),
        ledger=cast(HybridMentionLedger, ledger),
        archive=cast(HybridMentionArchive, archive),
        proposer=_MentionProposer(mentions),
        model_runtime=runtime,
        model_run_id_factory=_RunIds("mention"),
        tokenizer=_Tokenizer(),
        proposal_prompt_bytes=b"Propose source-bound mentions only.",
        boundary_adjudication_prompt_bytes=b"Judge supplied boundaries only.",
        interpretation_prompt_bytes=b"Interpret one supplied mention only.",
        ontology_card_bytes=b"Classify people and organizations from exact source text.",
    )
    references = run_hybrid_reference_preview(
        command=HybridReferencePreviewCommand(mention.preview.id),
        ledger=cast(HybridReferenceLedger, ledger),
        archive=cast(HybridReferenceArchive, archive),
    )
    grounding = build_hybrid_entity_grounding_preview_record(
        parent_preview_id=references.preview.id,
        parent_preview_sha256=references.sha256,
        mention_preview_id=mention.preview.id,
        mention_preview_sha256=mention.sha256,
        representation_id=mention.preview.representation_id,
        eligibility=(),
        link_evidence=(),
        extraction_task_ids=(),
        model_run_ids=(),
        traces=(),
        terminal_status=HybridEntityGroundingStatus.BLOCKED,
        diagnostics=("fixture_grounding_unavailable",),
    )
    archive.grounding_previews[grounding.id] = canonical_hybrid_entity_grounding_preview_bytes(
        grounding
    )
    hp4 = run_hybrid_event_trigger_preview(
        command=HybridEventTriggerCommand(
            grounding.id,
            ContextModelProfile("fixture-model", 4096, 256, 16),
            _generation(),
            short_answer_limit=short_answer_limit,
        ),
        ledger=cast(HybridEventTriggerLedger, ledger),
        archive=cast(HybridEventTriggerArchive, archive),
        model_runtime=runtime,
        model_run_id_factory=_RunIds("trigger"),
        tokenizer=_Tokenizer(),
        prompts=HybridEventTriggerPrompts(
            verb_role=b"Classify one marked verb's semantic role.",
            verb_similarity=b"Judge whether one marked verb expresses a standing similarity.",
            noun_inventory=b"Classify one marked noun against an event inventory.",
            noun_dependent_kind=b"Judge whether one noun is an artifact, content, or plan.",
            noun_media_artifact=b"Judge whether one noun is a communication artifact.",
            noun_governor_distinct=b"Judge whether one noun is distinct from its governor.",
            noun_reaction=b"Judge whether one noun is a reaction to its governor.",
            noun_standing=b"Judge whether one noun expresses a standing state.",
        ),
        linguistic_analyzer=linguistic_analyzer or _LinguisticAnalyzer(),
        nominalization_analyzer=_NominalizationAnalyzer(),
        predicate_argument_proposer=predicate_argument_proposer,
    )
    return ledger, archive, hp4


def _run_semantics(
    ledger: _Ledger,
    archive: _Archive,
    hp4: HybridEventTriggerResult,
    runtime: _Runtime,
):
    result = run_hybrid_event_semantics_preview(
        command=HybridEventSemanticsCommand(
            hp4.preview.id,
            ContextModelProfile("fixture-model", 4096, 256, 16),
            _generation(),
        ),
        ledger=cast(HybridEventSemanticsLedger, ledger),
        archive=cast(HybridEventSemanticsArchive, archive),
        model_runtime=runtime,
        model_run_id_factory=_RunIds("semantic"),
        tokenizer=_Tokenizer(),
        frame_selection_prompt_bytes=b"Select one governed event frame.",
        frame_fit_prompt_bytes=b"Challenge one selected governed event frame.",
        role_selection_prompt_bytes=b"Select one target for one governed role.",
        presentation_prompt_bytes=b"Classify one event presentation.",
        support_prompt_bytes=b"Judge source support for one governed statement.",
        nli_runtime=_NliRuntime(),
    )
    payload = canonical_hybrid_event_semantics_preview_bytes(result.preview)
    archive.put_hybrid_event_semantics_preview(result.preview, payload, result.sha256)
    return result


def _run_source_grounding(
    ledger: _Ledger,
    archive: _Archive,
    hp4: HybridEventTriggerResult,
    runtime: _Runtime,
    *,
    receipts: tuple[PredicateArgumentReceipt, ...] = (),
    direct: bool = False,
    run_id_prefix: str = "source-grounded",
):
    result = run_hybrid_event_semantics_preview(
        command=HybridEventSemanticsCommand(
            hp4.preview.id,
            ContextModelProfile("fixture-model", 4096, 256, 16),
            _generation(),
            governed_enrichment_requested=False,
            predicate_argument_receipts=receipts,
            direct_source_assertions_requested=direct,
        ),
        ledger=cast(HybridEventSemanticsLedger, ledger),
        archive=cast(HybridEventSemanticsArchive, archive),
        model_runtime=runtime,
        model_run_id_factory=_RunIds(run_id_prefix),
        tokenizer=_Tokenizer(),
        frame_selection_prompt_bytes=b"Optional frame selection.",
        frame_fit_prompt_bytes=b"Optional frame fit.",
        role_selection_prompt_bytes=b"Optional role selection.",
        presentation_prompt_bytes=b"Optional presentation.",
        support_prompt_bytes=b"Optional support.",
        nli_runtime=_NliRuntime(),
    )
    payload = canonical_hybrid_event_semantics_preview_bytes(result.preview)
    archive.put_hybrid_event_semantics_preview(result.preview, payload, result.sha256)
    return result


def _generation() -> tuple[ExecutionSetting, ...]:
    return (
        ExecutionSetting("max_output_tokens", 256),
        ExecutionSetting("seed", 17),
        ExecutionSetting("temperature", 0),
    )


def _bundle(document_id: str, text: str) -> DocumentRepresentationBundle:
    representation_id = "rep_hsq6_fixture"
    text_view = TextView(
        id="tvw_hsq6_fixture",
        representation_id=representation_id,
        kind=TextViewKind.LOGICAL,
        content_digest=hashlib.sha256(text.encode()).hexdigest(),
        text=text,
        normalization_policy="utf8_identity_v1",
    )
    heading_end = text.index("\n")
    paragraph_start = heading_end + 1
    root = DocumentNode(
        id="nod_hsq6_root",
        representation_id=representation_id,
        node_type="document",
        order_index=0,
        text_view_id=text_view.id,
        start_char=0,
        end_char=len(text),
    )
    heading = DocumentNode(
        id="nod_hsq6_heading",
        representation_id=representation_id,
        parent_node_id=root.id,
        node_type="heading",
        order_index=1,
        text_view_id=text_view.id,
        start_char=0,
        end_char=heading_end,
    )
    paragraph = DocumentNode(
        id="nod_hsq6_paragraph",
        representation_id=representation_id,
        parent_node_id=heading.id,
        node_type="paragraph",
        order_index=2,
        text_view_id=text_view.id,
        start_char=paragraph_start,
        end_char=len(text),
    )
    quality = ParseQualityReport(
        id="pqr_hsq6_fixture",
        representation_id=representation_id,
        metric_values={"text_char_count": len(text)},
        analyzability=RepresentationAnalyzability.ACCEPTABLE,
    )
    template = DocumentRepresentation(
        id=representation_id,
        document_id=document_id,
        parser_name="fixture",
        parser_version="1",
        parser_config_digest="a" * 64,
        processing_task_fingerprint_id="ptf_hsq6_fixture",
        input_blob_digest=hashlib.sha256(text.encode()).hexdigest(),
        canonical_output_digest="0" * 64,
        created_at=NOW,
    )
    representation = template.model_copy(
        update={
            "canonical_output_digest": canonical_representation_digest(
                template,
                text_views=(text_view,),
                nodes=(root, heading, paragraph),
                edges=(),
                source_regions=(),
                quality_report=quality,
            )
        }
    )
    return DocumentRepresentationBundle(
        representation=representation,
        text_views=(text_view,),
        nodes=(root, heading, paragraph),
        quality_report=quality,
    )


def test_predicate_argument_receipt_replays_through_source_grounding_without_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kotekomi_application.event_entity_connections import (
        event_entity_linguistic_evidence_from_trace,
    )
    from kotekomi_application.hybrid_event_semantics_preview import (
        load_hybrid_event_semantics_preview,
    )
    from kotekomi_application.predicate_argument_receipt import (
        PredicateArgumentOutput,
        PredicateRoleInterval,
        build_predicate_argument_receipt,
    )
    from kotekomi_application.source_token_windows import source_token_windows

    source = "Alice praised the plan"
    mentions = (("Alice", "person"),)
    runtime = _Runtime(
        mentions=mentions, trigger_output=b"event: o2 | praised\n", semantic_output=b""
    )
    ledger, archive, hp4 = _run_to_triggers(
        "Events\n" + source,
        mentions,
        runtime,
        linguistic_analyzer=_LinguisticAnalyzer({"praised": UniversalPartOfSpeech.VERB}),
    )
    linguistic_trace = next(t for t in hp4.preview.traces if t.stage_id == "linguistic_analysis")
    tokens = event_entity_linguistic_evidence_from_trace(
        linguistic_trace, source_text=source
    ).tokens
    (window,) = source_token_windows(source, tokens)

    def role(label: str, start: int, end: int) -> PredicateRoleInterval:
        return PredicateRoleInterval(label=label, start=start, end=end)

    raw = PredicateArgumentOutput(
        token_echo=window.token_texts,
        frames=(
            (role("ARG0", 0, 1), role("PRED", 1, 2), role("ARG1", 2, 4)),
            (role("ARG1", 2, 4),),
        ),
    )
    receipt = build_predicate_argument_receipt(
        parent=hp4.preview,
        source_text=source,
        source_segment_id=linguistic_trace.source_segment_id,
        sentence_id=tokens[0].sentence_id,
        model_fingerprint="a" * 64,
        output=raw,
    )
    assert receipt.frames[0].status == "complete"
    assert receipt.frames[0].roles[-1].source_range.text == "the plan"
    assert receipt.frames[0].roles[-1].token_ids == ("t3", "t4")
    assert receipt.frames[1].status == "held"
    before = len(runtime.requests)
    result = _run_source_grounding(ledger, archive, hp4, runtime, receipts=(receipt,))
    assert len(runtime.requests) == before
    assert not result.preview.direct_assessments
    assert not ledger.accepted_state_called
    (retained,) = tuple(
        t for t in result.preview.traces if t.stage_id == "predicate_argument_candidates"
    )
    assert retained.output["receipt"] == receipt.model_dump(mode="json")
    loaded = load_hybrid_event_semantics_preview(result.preview.id, ledger, archive)
    assert loaded == result.preview

    # Native HP6 and HP7 need the exact same already-checked HP4 parent chain.
    plan = build_hybrid_proposal_plan(result.preview.id, ledger, archive)
    publish_hybrid_proposal_plan(plan, archive)
    reads: Counter[str] = Counter()

    def count_read(name: str, read: Callable[[str], object]) -> Callable[[str], object]:
        def counted(record_id: str) -> object:
            reads[name] += 1
            return read(record_id)

        return counted

    with monkeypatch.context() as counted:
        for name, read in (
            ("read_hybrid_extraction_preview", archive.read_hybrid_extraction_preview),
            ("read_hybrid_reference_preview", archive.read_hybrid_reference_preview),
            ("read_hybrid_entity_grounding_preview", archive.read_hybrid_entity_grounding_preview),
            ("read_hybrid_event_trigger_preview", archive.read_hybrid_event_trigger_preview),
        ):
            counted.setattr(archive, name, count_read(name, read))
        assert load_hybrid_proposal_plan(plan.id, ledger, archive) == plan
    assert reads == {
        "read_hybrid_extraction_preview": 1,
        "read_hybrid_reference_preview": 1,
        "read_hybrid_entity_grounding_preview": 1,
        "read_hybrid_event_trigger_preview": 1,
    }
    # The one-operation carry is not a cache: each independent replay must still
    # read and verify every original parent, including foreign and missing evidence.
    foreign_mentions = (("Mira", "person"),)
    foreign_runtime = _Runtime(
        mentions=foreign_mentions, trigger_output=b"event: o2 | praised\n", semantic_output=b""
    )
    _, foreign_archive, foreign_hp4 = _run_to_triggers(
        "Events\nMira praised a draft",
        foreign_mentions,
        foreign_runtime,
        linguistic_analyzer=_LinguisticAnalyzer({"praised": UniversalPartOfSpeech.VERB}),
        source_key="hp4-lineage-foreign",
    )

    def swap_after_read(
        read: Callable[[str], object], records: dict[str, bytes], record_id: str, raw: bytes
    ) -> Callable[[str], object]:
        def swapped(requested: str) -> object:
            value = read(requested)
            assert requested == record_id
            records[record_id] = raw
            return value

        return swapped

    for name, read, records, record_id, foreign in (
        (
            "read_hybrid_extraction_preview",
            archive.read_hybrid_extraction_preview,
            archive.mention_previews,
            hp4.preview.mention_preview_id,
            foreign_archive.mention_previews[foreign_hp4.preview.mention_preview_id],
        ),
        (
            "read_hybrid_reference_preview",
            archive.read_hybrid_reference_preview,
            archive.reference_previews,
            hp4.preview.reference_preview_id,
            foreign_archive.reference_previews[foreign_hp4.preview.reference_preview_id],
        ),
        (
            "read_hybrid_entity_grounding_preview",
            archive.read_hybrid_entity_grounding_preview,
            archive.grounding_previews,
            hp4.preview.parent_preview_id,
            foreign_archive.grounding_previews[foreign_hp4.preview.parent_preview_id],
        ),
        (
            "read_hybrid_event_trigger_preview",
            archive.read_hybrid_event_trigger_preview,
            archive.trigger_previews,
            hp4.preview.id,
            foreign_archive.trigger_previews[foreign_hp4.preview.id],
        ),
    ):
        original = records[record_id]
        assert original != foreign
        try:
            with monkeypatch.context() as swapped:
                swapped.setattr(
                    archive, name, swap_after_read(read, records, record_id, original + b" ")
                )
                assert load_hybrid_proposal_plan(plan.id, ledger, archive) == plan
            with pytest.raises(ValueError):
                load_hybrid_proposal_plan(plan.id, ledger, archive)
            records[record_id] = foreign
            with pytest.raises(ValueError):
                load_hybrid_proposal_plan(plan.id, ledger, archive)
            del records[record_id]
            with pytest.raises(KeyError):
                load_hybrid_proposal_plan(plan.id, ledger, archive)
        finally:
            records[record_id] = original
    assert load_hybrid_proposal_plan(plan.id, ledger, archive) == plan
    assert len(runtime.requests) == before

    # Earlier candidates cannot become authoritative under a different parent, raw digest,
    # source geometry or version, even when submitted as immutable model_copy objects.
    for change in (
        {"parent_preview_sha256": "b" * 64},
        {"raw_result_sha256": "c" * 64},
        {"source_text_sha256": "d" * 64},
        {"schema_version": "predicate_argument_receipt_v0"},
        {"linguistic_trace_id": "xst_" + "a" * 24},
    ):
        with pytest.raises(ValueError):
            _run_source_grounding(
                ledger, archive, hp4, runtime, receipts=(receipt.model_copy(update=change),)
            )
    assert len(runtime.requests) == before

    with pytest.raises(ValueError, match="repeat"):
        _run_source_grounding(ledger, archive, hp4, runtime, receipts=(receipt, receipt))
    with pytest.raises(ValueError, match="echo"):
        build_predicate_argument_receipt(
            parent=hp4.preview,
            source_text=source,
            source_segment_id=linguistic_trace.source_segment_id,
            sentence_id=tokens[0].sentence_id,
            model_fingerprint="a" * 64,
            output=raw.model_copy(update={"token_echo": ("foreign", *raw.token_echo[1:])}),
        )

    # Rehash a forged outer trace and Preview with stale projected roles: the
    # retained raw output remains unchanged, so cold replay must still reject.
    from kotekomi_application.extraction_stage_trace import build_extraction_stage_trace

    changed = receipt.model_copy(update={"frames": receipt.frames[1:]})
    forged_trace = build_extraction_stage_trace(
        trace_run_id=retained.trace_run_id,
        ordinal=retained.ordinal,
        stage_id=retained.stage_id,
        stage_version=retained.stage_version,
        producer_id=retained.producer_id,
        source_segment_id=retained.source_segment_id,
        source_text_sha256=retained.source_text_sha256,
        parent_trace_ids=retained.parent_trace_ids,
        input_record_ids=retained.input_record_ids,
        configuration=retained.configuration,
        input_payload=retained.input,
        output_payload={"receipt": cast(JsonValue, changed.model_dump(mode="json"))},
        status=retained.status,
    )
    # The fake archive's normal read path still verifies canonical content IDs.
    values = {name: getattr(result.preview, name) for name in type(result.preview).model_fields}
    forged = build_hybrid_event_semantics_preview(
        **{
            **values,
            "traces": (forged_trace,),
        }
    )
    payload = canonical_hybrid_event_semantics_preview_bytes(forged)
    archive.put_hybrid_event_semantics_preview(forged, payload, hashlib.sha256(payload).hexdigest())
    with pytest.raises(ValueError, match="differs from retained"):
        load_hybrid_event_semantics_preview(forged.id, ledger, archive)
    assert len(runtime.requests) == before


@pytest.mark.parametrize(
    ("modality", "polarity", "attribution", "complete", "publish"),
    [
        ("actual", "affirmed", "source_narrator", True, True),
        ("planned", "affirmed", "source_narrator", True, False),
        ("actual", "negated", "source_narrator", True, False),
        ("actual", "affirmed", "unresolved", True, False),
        ("actual", "affirmed", "source_narrator", False, False),
    ],
)
def test_complete_specialist_roles_use_ordinary_supported_proposition(
    modality: str, polarity: str, attribution: str, complete: bool, publish: bool
) -> None:
    from kotekomi_application.event_entity_connections import (
        event_entity_linguistic_evidence_from_trace,
    )
    from kotekomi_application.hybrid_event_semantics_preview import (
        load_hybrid_event_semantics_preview,
    )
    from kotekomi_application.predicate_argument_receipt import (
        PredicateArgumentOutput,
        PredicateRoleInterval,
        build_predicate_argument_receipt,
    )

    source = "Ramos saw regulation"
    mentions = (("Ramos", "person"),)
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"event: o2 | see\n",
        semantic_output=(
            f"polarity: {polarity}\nmodality: {modality}\nattribution: {attribution}\n"
        ).encode(),
    )
    ledger, archive, hp4 = _run_to_triggers(
        "Events\n" + source,
        mentions,
        runtime,
        linguistic_analyzer=_EvaluationDependencyLinguisticAnalyzer(),
    )
    trace = next(t for t in hp4.preview.traces if t.stage_id == "linguistic_analysis")
    tokens = event_entity_linguistic_evidence_from_trace(trace, source_text=source).tokens
    roles = (
        PredicateRoleInterval(label="ARG0", start=0, end=1),
        PredicateRoleInterval(label="PRED", start=1, end=2),
    )
    if complete:
        roles += (PredicateRoleInterval(label="ARG1", start=2, end=3),)
    receipt = build_predicate_argument_receipt(
        parent=hp4.preview,
        source_text=source,
        source_segment_id=trace.source_segment_id,
        sentence_id=tokens[0].sentence_id,
        model_fingerprint="a" * 64,
        output=PredicateArgumentOutput(token_echo=tuple(t.text for t in tokens), frames=(roles,)),
    )
    before = len(runtime.requests)
    result = _run_source_grounding(ledger, archive, hp4, runtime, receipts=(receipt,), direct=True)
    requests = runtime.requests[before:]
    assert sum(r.task_type == "hybrid_event_presentation" for r in requests) == int(complete)
    assert sum(r.task_type == "hybrid_semantic_source_support" for r in requests) == int(publish)
    assert len(result.preview.direct_assessments) == int(publish)
    assert load_hybrid_event_semantics_preview(result.preview.id, ledger, archive) == result.preview
    plan = build_hybrid_proposal_plan(result.preview.id, ledger, archive)
    assert sum(p.proposed_json["record_type"] == "Assertion" for p in plan.proposed_changes) == int(
        publish
    )
    assert not ledger.accepted_state_called
    if publish:
        (assessment,) = result.preview.direct_assessments

        def lineage(plan: HybridProposalPlan) -> dict[str, JsonValue]:
            (claim,) = [
                p for p in plan.proposed_changes if p.proposed_json["record_type"] == "Assertion"
            ]
            value = claim.proposed_json["hybrid_lineage"]
            assert isinstance(value, dict)
            return value

        # Same real Application task inputs and proof, fresh execution IDs.
        repeated = _run_source_grounding(
            ledger,
            archive,
            hp4,
            runtime,
            receipts=(receipt,),
            direct=True,
            run_id_prefix="source-grounded-repeat",
        )
        repeated_plan = build_hybrid_proposal_plan(repeated.preview.id, ledger, archive)
        before, after = lineage(plan), lineage(repeated_plan)
        assert before["presentation_trace_id"] != after["presentation_trace_id"]
        assert (
            before["specialist_semantic_proof_sha256"] == after["specialist_semantic_proof_sha256"]
        )
        changed_receipt = receipt.model_copy(update={"model_fingerprint": "b" * 64})
        changed = _run_source_grounding(
            ledger,
            archive,
            hp4,
            runtime,
            receipts=(changed_receipt,),
            direct=True,
            run_id_prefix="source-grounded-changed-provider-evidence",
        )
        changed_plan = build_hybrid_proposal_plan(changed.preview.id, ledger, archive)
        assert (
            lineage(changed_plan)["specialist_semantic_proof_sha256"]
            != before["specialist_semantic_proof_sha256"]
        )
        trace = next(t for t in result.preview.traces if t.id == assessment.presentation_trace_id)
        task_id, raw_id = trace.execution_record_ids
        fields = {name: getattr(result.preview, name) for name in type(result.preview).model_fields}
        forged = build_hybrid_event_semantics_preview(
            **{
                **fields,
                "extraction_task_ids": tuple(
                    x for x in result.preview.extraction_task_ids if x != task_id
                ),
                "model_run_ids": tuple(x for x in result.preview.model_run_ids if x != raw_id),
            }
        )
        payload = canonical_hybrid_event_semantics_preview_bytes(forged)
        archive.put_hybrid_event_semantics_preview(
            forged, payload, hashlib.sha256(payload).hexdigest()
        )
        with pytest.raises(ValueError, match="retained exact execution"):
            load_hybrid_event_semantics_preview(forged.id, ledger, archive)
        archive.model_outputs[raw_id] = (
            b"polarity: negated\nmodality: actual\nattribution: source_narrator\nreason: altered.\n"
        )
        with pytest.raises(ValueError, match="retained exact execution"):
            load_hybrid_event_semantics_preview(result.preview.id, ledger, archive)


@pytest.mark.parametrize(
    "mode", ("legacy", "prior_literal", "supported", "negated", "missing_object")
)
def test_ordinary_native_literal_subject_qualification_has_no_identity(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    from kotekomi_application import hybrid_event_semantics_preview as owner
    from kotekomi_application.hybrid_event_semantics import (
        SOURCE_LITERAL_SCOPE_POLICY_ID,
        SOURCE_LITERAL_SUBJECT_POLICY_ID,
    )
    from kotekomi_application.predicate_argument_receipt import (
        PredicateArgumentOutput,
        PredicateRoleInterval,
    )
    from kotekomi_application.semantic_proposition import (
        NATIVE_LITERAL_SCOPE_ROLE_POLICY_ID,
        NATIVE_LITERAL_SUBJECT_ROLE_POLICY_ID,
    )

    monkeypatch.setattr(
        owner,
        "HYBRID_EVENT_SEMANTICS_POLICY_ID",
        "hybrid_event_semantics_v23"
        if mode == "legacy"
        else (
            SOURCE_LITERAL_SUBJECT_POLICY_ID
            if mode == "prior_literal"
            else SOURCE_LITERAL_SCOPE_POLICY_ID
        ),
    )
    monkeypatch.setattr(
        owner,
        "NATIVE_LITERAL_ROLE_POLICY_ID",
        "native_literal_roles_v6"
        if mode == "legacy"
        else (
            NATIVE_LITERAL_SUBJECT_ROLE_POLICY_ID
            if mode == "prior_literal"
            else NATIVE_LITERAL_SCOPE_ROLE_POLICY_ID
        ),
    )
    source = "Delays ended negotiations"
    runtime = _Runtime(
        mentions=(),
        trigger_output=b"event: o2 | end\n",
        semantic_output=(
            b"polarity: negated\nmodality: actual\nattribution: source_narrator\n"
            if mode == "negated"
            else b"polarity: affirmed\nmodality: actual\nattribution: source_narrator\n"
        ),
    )

    class Provider:
        model_fingerprint = "a" * 64

        def propose(
            self, windows: tuple[tuple[str, ...], ...]
        ) -> tuple[PredicateArgumentOutput, ...]:
            (window,) = windows
            roles = (
                PredicateRoleInterval(label="ARG1", start=0, end=1),
                PredicateRoleInterval(label="PRED", start=1, end=2),
            )
            if mode != "missing_object":
                roles += (PredicateRoleInterval(label="ARG2", start=2, end=3),)
            return (PredicateArgumentOutput(token_echo=window, frames=(roles,)),)

    ledger, archive, hp4 = _run_to_triggers(
        "Events\n" + source,
        (),
        runtime,
        linguistic_analyzer=_EvaluationDependencyLinguisticAnalyzer(literal_nominal=True),
        predicate_argument_proposer=Provider(),
    )
    before = len(runtime.requests)
    result = _run_source_grounding(ledger, archive, hp4, runtime, direct=True)
    requests = runtime.requests[before:]
    assert sum(r.task_type == "hybrid_event_presentation" for r in requests) == int(
        mode in ("supported", "prior_literal", "negated")
    )
    assert sum(r.task_type == "hybrid_semantic_source_support" for r in requests) == int(
        mode in ("supported", "prior_literal")
    )
    assert len(result.preview.direct_assessments) == int(mode in ("supported", "prior_literal"))
    assert (
        owner.load_hybrid_event_semantics_preview(result.preview.id, ledger, archive)
        == result.preview
    )
    if mode in ("supported", "prior_literal"):
        (assessment,) = result.preview.direct_assessments
        assert assessment.subject_candidate_id is None
        assert assessment.bound.subject_name is None
        assert assessment.bound.subject.text == "Delays"
        assert assessment.bound.object.text == "negotiations"
        assert assessment.proposition.text == source
        (support_request,) = tuple(
            r for r in requests if r.task_type == "hybrid_semantic_source_support"
        )
        assert (b'"literal_source_scope"' in support_request.rendered_input) == (
            mode == "supported"
        )
        assert (b"independently intelligible" in support_request.rendered_input) == (
            mode == "supported"
        )


@pytest.mark.parametrize("mode", ("legacy_hold", "nested_literal", "essential_reference"))
def test_literal_support_requires_self_contained_meaning_not_all_identity_edges(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    from kotekomi_application import hybrid_event_semantics_preview as owner
    from kotekomi_application.hybrid_event_semantics import (
        SOURCE_LITERAL_SCOPE_POLICY_ID,
        SOURCE_LITERAL_SUBJECT_POLICY_ID,
    )
    from kotekomi_application.predicate_argument_receipt import (
        PredicateArgumentOutput,
        PredicateRoleInterval,
    )
    from kotekomi_application.semantic_proposition import (
        NATIVE_LITERAL_SCOPE_ROLE_POLICY_ID,
        NATIVE_LITERAL_SUBJECT_ROLE_POLICY_ID,
        PropositionDisposition,
    )
    from kotekomi_domain import ProposedAssertion

    essential = mode == "essential_reference"
    legacy = mode == "legacy_hold"
    source = "The exchange ended negotiations" if essential else "Delays ended ISO negotiations"
    mentions = (("The exchange", "event"),) if essential else (("ISO", "organization"),)
    interpretations = (
        {"The exchange": ("anaphoric", "event", "actor")}
        if essential
        else {"ISO": ("specific_entity", "other", "modifier")}
    )
    runtime = _Runtime(
        mentions=mentions,
        mention_interpretations=interpretations,
        trigger_output=b"event: o3 | end\n" if essential else b"event: o2 | end\n",
        semantic_output=b"polarity: affirmed\nmodality: actual\nattribution: source_narrator\n",
        support_output=(
            b"outcome: ambiguous\nreason: Essential subject referent is unspecified.\n"
            if essential
            else b"outcome: directly_supported\nreason: Exact literal source meaning.\n"
        ),
    )
    monkeypatch.setattr(
        owner,
        "HYBRID_EVENT_SEMANTICS_POLICY_ID",
        SOURCE_LITERAL_SUBJECT_POLICY_ID if legacy else SOURCE_LITERAL_SCOPE_POLICY_ID,
    )
    monkeypatch.setattr(
        owner,
        "NATIVE_LITERAL_ROLE_POLICY_ID",
        NATIVE_LITERAL_SUBJECT_ROLE_POLICY_ID if legacy else NATIVE_LITERAL_SCOPE_ROLE_POLICY_ID,
    )

    class Provider:
        model_fingerprint = "a" * 64

        def propose(
            self, windows: tuple[tuple[str, ...], ...]
        ) -> tuple[PredicateArgumentOutput, ...]:
            (window,) = windows
            predicate = window.index("ended")
            roles = (
                PredicateRoleInterval(label="ARG1", start=0, end=predicate),
                PredicateRoleInterval(label="PRED", start=predicate, end=predicate + 1),
                PredicateRoleInterval(label="ARG2", start=predicate + 1, end=len(window)),
            )
            return (PredicateArgumentOutput(token_echo=window, frames=(roles,)),)

    ledger, archive, hp4 = _run_to_triggers(
        "Events\n" + source,
        mentions,
        runtime,
        linguistic_analyzer=_EvaluationDependencyLinguisticAnalyzer(literal_nominal=True),
        predicate_argument_proposer=Provider(),
    )
    before = len(runtime.requests)
    result = _run_source_grounding(ledger, archive, hp4, runtime, direct=True)
    requests = runtime.requests[before:]
    support = tuple(r for r in requests if r.task_type == "hybrid_semantic_source_support")
    assert len(support) == int(not legacy)
    assert sum(r.task_type == "hybrid_event_presentation" for r in requests) == int(not legacy)
    assert not any(r.task_type == "hybrid_event_role_selection" for r in requests)
    if legacy:
        assert not result.preview.direct_assessments
        return
    (assessment,) = result.preview.direct_assessments
    assert assessment.subject_candidate_id is None
    assert assessment.decision.disposition == (
        PropositionDisposition.HELD if essential else PropositionDisposition.SUPPORTED
    )
    assert assessment.proposition.text == source
    assert len(assessment.role_reference_decision_ids) == 1
    (request,) = support
    packet = json.loads(request.rendered_input.decode().splitlines()[-1])
    scope = packet["literal_source_scope"]
    assert len(scope["roles"]) == 2
    (reference,) = scope["references"]
    assert reference["decision_id"] == assessment.role_reference_decision_ids[0]
    assert reference["status"] == "unresolved"
    assert reference["role"] == ("subject" if essential else "object")
    assert reference["text"] == source[reference["start"] : reference["end"]] == mentions[0][0]
    assert reference["kind"] == ("anaphoric" if essential else "explicit_alias")
    assert (
        owner.load_hybrid_event_semantics_preview(result.preview.id, ledger, archive)
        == result.preview
    )
    plan = build_hybrid_proposal_plan(result.preview.id, ledger, archive)
    assertions = tuple(
        c for c in plan.proposed_changes if c.proposed_json.get("record_type") == "Assertion"
    )
    assert len(assertions) == int(not essential)
    if not essential:
        (assertion,) = assertions
        claim = ProposedAssertion.model_validate_json(json.dumps(assertion.proposed_json["record"]))
        assert claim.subject_entity_id is None and claim.object_entity_id is None
        assert claim.subject_value == "Delays" and claim.object_value == "ISO negotiations"
        # Even with the same verdict and proposition ID, stripping the exact
        # literal scope packet from the retained task cannot authorize a cold claim.
        task = ledger.extraction_tasks[assessment.extraction_task_id]
        stripped = {key: value for key, value in packet.items() if key != "literal_source_scope"}
        ledger.extraction_tasks[task.id] = task.model_copy(
            update={
                "context_manifest_payload": {
                    **task.context_manifest_payload,
                    "task_local_input_digest": hashlib.sha256(
                        json.dumps(
                            stripped, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                        ).encode()
                    ).hexdigest(),
                }
            }
        )
        with pytest.raises(ValueError, match="retained exact execution"):
            owner.load_hybrid_event_semantics_preview(result.preview.id, ledger, archive)
        ledger.extraction_tasks[task.id] = task
        assert (
            owner.load_hybrid_event_semantics_preview(result.preview.id, ledger, archive)
            == result.preview
        )


@pytest.mark.parametrize(
    ("suffix", "native_words", "object_text", "selector", "expected"),
    [
        ("Acme Inc.", ("Acme", "Inc."), "Acme Inc.", "o3-o4", True),
        ("Acme Inc.", ("Acme", "Inc."), "Acme Inc.", "o3", False),
        ("Acme Inc.", ("Acme", "Inc", "."), "Acme Inc.", "o3-o4", False),
        ('Acme Inc."', ("Acme", 'Inc."'), 'Acme Inc."', "o3-o4", False),
        ("Acme Inc. today", ("Acme", "Inc.", "today"), "Acme Inc.", "o3-o5", False),
        ("Acme Inc.", ("Acme", "Inc."), "cme Inc.", "o3-o4", False),
        ("Acme Inc.", ("Acme", "Inc."), "Acme In", "o3-o4", False),
    ],
)
def test_literal_selector_correspondence_preserves_complete_native_scope(
    suffix: str, native_words: tuple[str, ...], object_text: str, selector: str, expected: bool
) -> None:
    from kotekomi_application.context_planning import derive_source_copy_view
    from kotekomi_application.hybrid_event_semantics import HYBRID_EVENT_SEMANTICS_POLICY_ID
    from kotekomi_application.hybrid_event_semantics_model_output import (
        EventSemanticRoleTargetProposal,
    )
    from kotekomi_application.hybrid_event_semantics_preview import (
        _literal_object_selected,  # pyright: ignore[reportPrivateUsage]
        _LocalInputs,  # pyright: ignore[reportPrivateUsage]
    )
    from kotekomi_application.hybrid_event_trigger_preview import (
        _linguistic_analysis_trace,  # pyright: ignore[reportPrivateUsage]
    )
    from kotekomi_application.semantic_proposition import DirectSourceEvent
    from kotekomi_application.source_ranges import SourceRange

    source = "Pia saw " + suffix
    tokens: list[LinguisticToken] = []
    cursor = 0
    for ordinal, word in enumerate(("Pia", "saw", *native_words), 1):
        start = source.index(word, cursor)
        cursor = start + len(word)
        tokens.append(
            LinguisticToken(
                token_id=f"t{ordinal}",
                sentence_id="s1",
                text=word,
                start=start,
                end=cursor,
                lemma=word.casefold(),
                part_of_speech=UniversalPartOfSpeech.VERB
                if ordinal == 2
                else UniversalPartOfSpeech.NOUN,
                dependency_relation="root" if ordinal == 2 else "nsubj" if ordinal == 1 else "obj",
                head_token_id=None if ordinal == 2 else "t2",
            )
        )
    copy = derive_source_copy_view(source)
    trace = _linguistic_analysis_trace(
        trace_run_id="scope-control",
        source_segment_id="scope",
        source_text=source,
        source_copy=copy,
        input_record_id="scope",
        analysis=LinguisticAnalysis(
            hashlib.sha256(source.encode()).hexdigest(),
            "fixture",
            "fixture",
            "1",
            "a" * 64,
            tuple(tokens),
        ),
    )
    subject = SourceRange(start=0, end=3, text="Pia")
    start = source.index(object_text)
    target = SourceRange(start=start, end=start + len(object_text), text=object_text)
    bound = DirectSourceEvent(
        subject=subject,
        subject_name=subject,
        predicate=SourceRange(start=4, end=7, text="saw"),
        predicate_label="see",
        object=target,
        statement=SourceRange(start=0, end=target.end, text=source[: target.end]),
    )
    local = _LocalInputs(
        {}, {}, source, copy, {item.occurrence_id: item for item in source_occurrences(copy.text)}
    )
    proposal = EventSemanticRoleTargetProposal(selector, "fixture")
    assert (
        _literal_object_selected(
            proposal, bound, local, (trace,), trace.id, policy_id=HYBRID_EVENT_SEMANTICS_POLICY_ID
        )
        is expected
    )
    assert not _literal_object_selected(proposal, bound, local, (trace,), trace.id, policy_id=None)
    assert not _literal_object_selected(
        proposal, bound, local, (), trace.id, policy_id=HYBRID_EVENT_SEMANTICS_POLICY_ID
    )


@pytest.mark.parametrize(
    ("missing_arguments", "manner", "gap_selection", "auxiliary", "time_mode", "native_suffix"),
    [
        (False, False, None, None, None, ""),
        (False, True, None, None, None, ""),
        (True, False, None, None, None, ""),
        (False, True, "o4", None, None, ""),
        (False, True, "o1", None, None, ""),
        (False, True, "absent", None, None, ""),
        (False, False, "known", None, None, ""),
        (False, False, "known_complete", None, None, ""),
        (False, True, None, "has", None, ""),
        (False, True, None, "would", None, ""),
        (False, True, None, "would_wrong_actual", None, ""),
        (False, True, None, None, "owned", ""),
        (False, True, None, None, "owned_subtype", ""),
        (False, True, None, None, "legacy_exact", ""),
        (False, True, None, None, "unconfirmed_owned", ""),
        (False, True, None, None, "nested", ""),
        (False, True, None, None, "conflicting", ""),
        (False, True, None, None, "malformed", ""),
        (False, True, None, "has", "owned", ""),
        (False, True, None, "has", "predicate_context", ""),
        (False, True, "o4", None, None, "."),
        (False, True, "o1", None, None, "."),
        (False, True, "absent", None, None, "."),
    ],
)
def test_native_observations_are_carried_once_and_never_invent_participants(
    missing_arguments: bool,
    manner: bool,
    gap_selection: str | None,
    auxiliary: str | None,
    time_mode: str | None,
    native_suffix: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kotekomi_application.hybrid_event_semantics_preview import (
        load_hybrid_event_semantics_preview,
    )
    from kotekomi_application.predicate_argument_receipt import (
        PREDICATE_ARGUMENT_OBSERVATION_STAGE,
        PREDICATE_ARGUMENT_STAGE,
        PredicateArgumentOutput,
        PredicateRoleInterval,
        predicate_argument_trace,
    )

    source = (
        "The council postponed the vote yesterday"
        if missing_arguments
        else "Ramos has publicly announced regulation"
        if auxiliary == "has"
        else "Ramos would publicly announce regulation"
        if auxiliary in ("would", "would_wrong_actual")
        else "Ramos publicly saw regulation"
        if manner
        else "Ramos announced regulation"
        if gap_selection in ("known", "known_complete")
        else "Ramos saw regulation"
    )
    if time_mode is not None:
        source = "In April 2026 " + source
    if time_mode == "predicate_context":
        source = source.replace("publicly", "already")
    source += native_suffix
    mentions = () if missing_arguments else (("Ramos", "person"),)
    runtime = _Runtime(
        mentions=mentions,
        trigger_output=b"event: o3 | postpone\n"
        if missing_arguments
        else (
            f"event: o{5 + int(manner) + int(auxiliary is not None)} | "
            f"{'announce' if auxiliary else 'see'}\n"
        ).encode()
        if time_mode is not None
        else b"event: o4 | announce\n"
        if auxiliary is not None
        else b"event: o3 | see\n"
        if manner
        else b"event: o2 | announce\n"
        if gap_selection in ("known", "known_complete")
        else b"event: o2 | see\n",
        semantic_output=(
            (
                b"polarity: affirmed\nmodality: prospective\nattribution: source_narrator\n"
                if gap_selection == "known_complete"
                else b"polarity: affirmed\nmodality: hypothetical\nattribution: source_narrator\n"
                if auxiliary == "would"
                else b"polarity: affirmed\nmodality: actual\nattribution: source_narrator\n"
            )
            + (f"argument: literal.object | {gap_selection}\n".encode() if gap_selection else b"")
            + (
                b"qualifier: time | at | o1-o3\n"
                if time_mode == "legacy_exact"
                else b"qualifier: time | at | o4\n"
                if time_mode == "conflicting"
                else b"qualifier: time | at | April 2026\n"
                if time_mode == "malformed"
                else b""
            )
        ),
    )

    class Provider:
        model_fingerprint = "a" * 64
        calls = 0

        def propose(
            self, windows: tuple[tuple[str, ...], ...]
        ) -> tuple[PredicateArgumentOutput, ...]:
            self.calls += 1
            assert len(windows) == 1
            (window,) = windows
            if missing_arguments:
                roles = (
                    PredicateRoleInterval(label="PRED", start=2, end=3),
                    PredicateRoleInterval(label="ARGM-TMP", start=5, end=6),
                )
            else:
                offset = int(manner) + int(auxiliary is not None)
                prefix = 3 if time_mode is not None else 0
                roles = (
                    *((PredicateRoleInterval(label="ARGM-TMP", start=0, end=3),) if prefix else ()),
                    PredicateRoleInterval(label="ARG1", start=prefix, end=prefix + 1),
                    PredicateRoleInterval(
                        label="PRED", start=prefix + 1 + offset, end=prefix + 2 + offset
                    ),
                    *(
                        (
                            PredicateRoleInterval(
                                label="ARG2", start=prefix + 2 + offset, end=prefix + 3 + offset
                            ),
                        )
                        if gap_selection in (None, "known_complete")
                        else ()
                    ),
                    *(
                        (
                            PredicateRoleInterval(
                                label="ARGM-TMP"
                                if time_mode == "predicate_context"
                                else "ARGM-MNR",
                                start=prefix + 1 + int(auxiliary is not None),
                                end=prefix + 2 + int(auxiliary is not None),
                            ),
                        )
                        if manner
                        else ()
                    ),
                )
            return (PredicateArgumentOutput(token_echo=window, frames=(roles,)),)

    metadata = auxiliary == "has" and time_mode in (None, "predicate_context")
    provider = Provider()
    ledger, archive, hp4 = _run_to_triggers(
        "Events\n" + source,
        mentions,
        runtime,
        linguistic_analyzer=_LinguisticAnalyzer({"postponed": UniversalPartOfSpeech.VERB})
        if missing_arguments
        else _EvaluationDependencyLinguisticAnalyzer(
            nested_time=time_mode == "nested",
            native_metadata=metadata,
            native_object_suffix=native_suffix,
            temporal_subtype=time_mode == "owned_subtype",
        ),
        predicate_argument_proposer=provider,
    )
    (observation,) = tuple(
        t for t in hp4.preview.traces if t.stage_id == PREDICATE_ARGUMENT_OBSERVATION_STAGE
    )
    assert provider.calls == 1
    (selection,) = tuple(
        t for t in hp4.preview.traces if t.stage_id == "event_head_candidate_selection"
    )
    assert observation.id in selection.parent_trace_ids
    before = len(runtime.requests)
    result = _run_source_grounding(ledger, archive, hp4, runtime, direct=True)
    assert provider.calls == 1
    (trace,) = tuple(t for t in result.preview.traces if t.stage_id == PREDICATE_ARGUMENT_STAGE)
    receipt = PredicateArgumentReceipt.model_validate_json(json.dumps(trace.output["receipt"]))
    assert receipt.frames[0].status == "complete"
    plan = build_hybrid_proposal_plan(result.preview.id, ledger, archive)
    assertions = tuple(
        p for p in plan.proposed_changes if p.proposed_json["record_type"] == "Assertion"
    )
    expected = metadata or (
        not missing_arguments
        and auxiliary is None
        and time_mode in (None, "owned", "owned_subtype", "unconfirmed_owned", "legacy_exact")
        and gap_selection in (None, "o4", "known", "known_complete")
    )
    assert sum(
        r.task_type == "hybrid_event_role_selection" for r in runtime.requests[before:]
    ) == int(gap_selection not in (None, "known", "known_complete"))
    assert len(assertions) == int(expected)
    assert len(result.preview.direct_assessments) == int(expected)
    if auxiliary is not None and not metadata:
        # Even a scripted erroneous affirmative/actual presentation must not
        # publish an unproved modal or perfect occurrence. Exact role and
        # parser candidates remain retained; no redundant model call.
        assert not any(
            r.task_type in {"hybrid_event_presentation", "hybrid_semantic_source_support"}
            for r in runtime.requests[before:]
        )
        assert any(
            reason.startswith("direct_auxiliary_actuality_held:")
            for reason in result.preview.diagnostics
        )
    if time_mode == "predicate_context":
        (assessment,) = result.preview.direct_assessments
        assert assessment.bound.time is not None
        assert assessment.bound.time.text == "In April 2026"
        assert assessment.bound.predicate_expression.text == "has already announced"
        (predicate_context,) = assessment.bound.predicate_context_roles
        assert predicate_context.source_range.text == "already"
        assert assessment.proposition.text == source
        assert (
            load_hybrid_event_semantics_preview(result.preview.id, ledger, archive)
            == result.preview
        )
        from kotekomi_application import hybrid_event_semantics_preview as hp6_owner
        from kotekomi_application.hybrid_event_semantics import (
            SOURCE_BOUND_TIME_PRESENTATION_POLICY_ID,
        )

        # Real prior policy holds this noncontiguous pair. Its exact held trace,
        # if any, cannot be claimed under a different current route.
        with monkeypatch.context() as old:
            old.setattr(
                hp6_owner,
                "HYBRID_EVENT_SEMANTICS_POLICY_ID",
                SOURCE_BOUND_TIME_PRESENTATION_POLICY_ID,
            )
            old.setattr(hp6_owner, "NATIVE_LITERAL_ROLE_POLICY_ID", "native_literal_roles_v4")
            legacy = _run_source_grounding(
                ledger, archive, hp4, runtime, direct=True, run_id_prefix="predicate-context-legacy"
            ).preview
        assert not legacy.direct_assessments
        assert load_hybrid_event_semantics_preview(legacy.id, ledger, archive) == legacy
        fields = {name: getattr(result.preview, name) for name in type(result.preview).model_fields}
        forged = build_hybrid_event_semantics_preview(
            **{**fields, "route_policy_id": SOURCE_BOUND_TIME_PRESENTATION_POLICY_ID}
        )
        payload = canonical_hybrid_event_semantics_preview_bytes(forged)
        archive.put_hybrid_event_semantics_preview(
            forged, payload, hashlib.sha256(payload).hexdigest()
        )
        with pytest.raises(ValueError, match="literal presentation route policy differs"):
            load_hybrid_event_semantics_preview(forged.id, ledger, archive)
    if time_mode is not None and auxiliary is None:
        (request,) = [
            r for r in runtime.requests[before:] if r.task_type == "hybrid_event_presentation"
        ]
        fixed = time_mode != "nested"
        assert (b"fixed outer-event time" in request.rendered_input) is fixed
        assert b"In April 2026" in request.rendered_input
        assert b"source_occurrence_catalog:" in request.rendered_input
        if time_mode in ("owned", "owned_subtype", "unconfirmed_owned", "legacy_exact"):
            (assessment,) = result.preview.direct_assessments
            assert (
                assessment.bound.time is not None and assessment.bound.time.text == "In April 2026"
            )
            assert assessment.bound.time_attachment_token_id == "t2"
            assert assessment.proposition.text == source
            claim = assertions[0].proposed_json["record"]
            assert isinstance(claim, dict)
            qualifiers = claim["qualifiers"]
            assert isinstance(qualifiers, dict) and qualifiers["time"] == "In April 2026"
            from kotekomi_application.ingestion_inspection import build_profile, inspection_records

            outputs = {"hp4_event_triggers": hp4.preview, "hp6_event_semantics": result.preview}
            profile = build_profile(
                text=source,
                representation_id=hp4.preview.representation_id,
                paragraph_node_id=hp4.preview.paragraph_node_id,
                node_start_char=len("Events\n"),
                stage_outputs=outputs,
                bundle=ledger.bundle,
            )
            rows = [
                r
                for r in inspection_records(outputs, profile)
                if r.record_type == "PredicateArgumentRoleCandidate"
                and r.data.get("source_bound_time")
            ]
            assert rows
            for row in rows:
                assert row.data["source_bound_time"] == [
                    {
                        "proposition_id": assessment.proposition.id,
                        "attachment_token_id": "t2",
                        "presentation_trace_id": assessment.presentation_trace_id,
                    }
                ]
                assert assessment.presentation_trace_id in row.trace_ids
        else:
            assert not any(
                r.task_type == "hybrid_semantic_source_support" for r in runtime.requests[before:]
            )
    assert load_hybrid_event_semantics_preview(result.preview.id, ledger, archive) == result.preview
    assert provider.calls == 1 and not ledger.accepted_state_called
    if metadata:
        from kotekomi_application.hybrid_document_orchestration import (
            HybridPolicyPin,
            validate_native_linguistic_metadata_policy,
        )
        from kotekomi_application.ingestion_inspection import build_profile
        from kotekomi_application.linguistic_analysis import NATIVE_TOKEN_METADATA_POLICY_ID

        pin = HybridPolicyPin(
            kind="policy",
            identity=NATIVE_TOKEN_METADATA_POLICY_ID,
            sha256=hashlib.sha256(NATIVE_TOKEN_METADATA_POLICY_ID.encode()).hexdigest(),
        )
        validate_native_linguistic_metadata_policy((pin,), hp4.preview)
        for invalid in ((), (pin.model_copy(update={"sha256": "a" * 64}),)):
            with pytest.raises(ValueError, match="linguistic native metadata"):
                validate_native_linguistic_metadata_policy(invalid, hp4.preview)
        profile = build_profile(
            text=source,
            representation_id=hp4.preview.representation_id,
            paragraph_node_id=hp4.preview.paragraph_node_id,
            node_start_char=len("Events\n"),
            stage_outputs={
                "hp4_event_triggers": hp4.preview,
                "hp6_event_semantics": result.preview,
            },
            bundle=ledger.bundle,
        )
        (pred,) = [
            r
            for r in profile.records
            if r.record_type == "PredicateArgumentRoleCandidate" and r.data["role_label"] == "PRED"
        ]
        assert pred.data["morphology_authority"] == "parser_annotation_only"
        native = pred.data["predicate_morphology"]
        assert isinstance(native, list) and isinstance(native[0], dict)
        assert native[0]["text"] == "announced" and native[0]["xpos"] == "VBN"
        context = pred.data["auxiliary_context"]
        assert isinstance(context, list) and isinstance(context[0], dict)
        assert context[0]["text"] == "has" and context[0]["xpos"] == "VBZ"
        assert context[0]["ud_features"] == "Mood=Ind|Tense=Pres|VerbForm=Fin"
        (claim,) = assertions
        record = claim.proposed_json["record"]
        assert isinstance(record, dict) and record["relation_label"] == "announce"
        qualifiers = record["qualifiers"]
        assert isinstance(qualifiers, dict)
        assert qualifiers["predicate_expression"] == (
            "has already announced"
            if time_mode == "predicate_context"
            else "has publicly announced"
        )
        assert qualifiers["modality"] == "actual" and qualifiers["polarity"] == "affirmed"
        (assessment,) = result.preview.direct_assessments
        (aux,) = assessment.bound.predicate_auxiliaries
        from kotekomi_application.source_ranges import SourceRange

        shortened = SourceRange(start=aux.start, end=aux.end - 1, text=aux.text[:-1])
        forged_bound = assessment.bound.model_copy(update={"predicate_auxiliaries": (shortened,)})
        altered = assessment.model_copy(update={"bound": forged_bound})
        fields = {name: getattr(result.preview, name) for name in type(result.preview).model_fields}
        forged = build_hybrid_event_semantics_preview(
            **{**fields, "direct_assessments": (altered,)}
        )
        payload = canonical_hybrid_event_semantics_preview_bytes(forged)
        archive.put_hybrid_event_semantics_preview(
            forged, payload, hashlib.sha256(payload).hexdigest()
        )
        with pytest.raises(
            ValueError, match="Specialist direct assessment differs from retained source roles"
        ):
            load_hybrid_event_semantics_preview(forged.id, ledger, archive)
    if time_mode == "owned" and auxiliary is None:
        (assessment,) = result.preview.direct_assessments
        changed = {"time_attachment_token_id": "t1"}
        altered = assessment.model_copy(
            update={"bound": assessment.bound.model_copy(update=changed)}
        )
        fields = {name: getattr(result.preview, name) for name in type(result.preview).model_fields}
        forged = build_hybrid_event_semantics_preview(
            **{**fields, "direct_assessments": (altered,)}
        )
        payload = canonical_hybrid_event_semantics_preview_bytes(forged)
        archive.put_hybrid_event_semantics_preview(
            forged, payload, hashlib.sha256(payload).hexdigest()
        )
        with pytest.raises(
            ValueError, match="Specialist direct assessment differs from retained source roles"
        ):
            load_hybrid_event_semantics_preview(forged.id, ledger, archive)
    if manner and expected and time_mode != "predicate_context":
        (assessment,) = result.preview.direct_assessments
        assert assessment.bound.manner is not None
        assert assessment.bound.manner.text == "publicly"
        assert "publicly" in str(assertions[0].proposed_json)
    if gap_selection in ("known", "known_complete"):
        assert not any(
            r.task_type in {"hybrid_event_role_selection", "hybrid_event_presentation"}
            for r in runtime.requests[before:]
        )
    if gap_selection in ("o1", "absent"):
        assert not any(
            r.task_type in {"hybrid_event_presentation", "hybrid_semantic_source_support"}
            for r in runtime.requests[before:]
        )
    if time_mode in ("legacy_exact", "conflicting"):
        from kotekomi_application import hybrid_event_semantics_preview as hp6_owner
        from kotekomi_application.hybrid_event_semantics import (
            HYBRID_EVENT_SEMANTICS_POLICY_ID,
            NATIVE_OBJECT_CORRESPONDENCE_POLICY_ID,
        )

        with monkeypatch.context() as old:
            old.setattr(
                hp6_owner,
                "HYBRID_EVENT_SEMANTICS_POLICY_ID",
                NATIVE_OBJECT_CORRESPONDENCE_POLICY_ID,
            )
            old.setattr(hp6_owner, "NATIVE_LITERAL_ROLE_POLICY_ID", "native_literal_roles_v4")
            historical = _run_source_grounding(
                ledger, archive, hp4, runtime, direct=True, run_id_prefix="time-v20-route"
            ).preview
        assert historical.route_policy_id == NATIVE_OBJECT_CORRESPONDENCE_POLICY_ID
        assert bool(historical.direct_assessments) == (time_mode == "legacy_exact")
        assert load_hybrid_event_semantics_preview(historical.id, ledger, archive) == historical
        # Rehash genuinely completed or held presentation with another policy.
        for held, route in (
            (historical, HYBRID_EVENT_SEMANTICS_POLICY_ID),
            (result.preview, NATIVE_OBJECT_CORRESPONDENCE_POLICY_ID),
        ):
            fields = {name: getattr(held, name) for name in type(held).model_fields}
            forged = build_hybrid_event_semantics_preview(**{**fields, "route_policy_id": route})
            payload = canonical_hybrid_event_semantics_preview_bytes(forged)
            archive.put_hybrid_event_semantics_preview(
                forged, payload, hashlib.sha256(payload).hexdigest()
            )
            with pytest.raises(
                ValueError,
                match="Specialist literal presentation route policy differs from retained trace",
            ):
                load_hybrid_event_semantics_preview(forged.id, ledger, archive)
    if gap_selection == "o1" and native_suffix:
        from kotekomi_application import hybrid_event_semantics_preview as hp6_owner
        from kotekomi_application.hybrid_event_semantics import HYBRID_EVENT_SEMANTICS_POLICY_ID

        # A genuine held old-route operation has no DirectEventAssessment.
        common = hp6_owner._preview_common  # pyright: ignore[reportPrivateUsage]
        with monkeypatch.context() as old:
            old.setattr(hp6_owner, "HYBRID_EVENT_SEMANTICS_POLICY_ID", "hybrid_event_semantics_v7")
            old.setattr(hp6_owner, "NATIVE_LITERAL_ROLE_POLICY_ID", "native_literal_roles_v4")

            def old_fields(*args: object, **kwargs: object) -> dict[str, object]:
                fields = common(*args, **kwargs)  # type: ignore[arg-type]
                fields.pop("route_policy_id")
                return fields

            old.setattr(hp6_owner, "_preview_common", old_fields)
            historical = _run_source_grounding(
                ledger, archive, hp4, runtime, direct=True, run_id_prefix="held-old-route"
            ).preview
        assert not historical.direct_assessments and historical.route_policy_id is None
        assert load_hybrid_event_semantics_preview(historical.id, ledger, archive) == historical
        for held, route in (
            (historical, HYBRID_EVENT_SEMANTICS_POLICY_ID),
            (result.preview, None),
        ):
            fields = {name: getattr(held, name) for name in type(held).model_fields}
            forged = build_hybrid_event_semantics_preview(**{**fields, "route_policy_id": route})
            payload = canonical_hybrid_event_semantics_preview_bytes(forged)
            archive.put_hybrid_event_semantics_preview(
                forged, payload, hashlib.sha256(payload).hexdigest()
            )
            with pytest.raises(
                ValueError,
                match="literal (object|presentation) route policy differs",
            ):
                load_hybrid_event_semantics_preview(forged.id, ledger, archive)
    if gap_selection == "o4":
        (assessment,) = result.preview.direct_assessments
        assert assessment.literal_object_selection_trace_id is not None
        assert assessment.bound.object.text == "regulation" + native_suffix
        if native_suffix:
            fields = {
                name: getattr(result.preview, name) for name in type(result.preview).model_fields
            }
            # The exact same new assessment cannot be claimed by an old policy.
            historical = build_hybrid_event_semantics_preview(**{**fields, "route_policy_id": None})
            payload = canonical_hybrid_event_semantics_preview_bytes(historical)
            archive.put_hybrid_event_semantics_preview(
                historical, payload, hashlib.sha256(payload).hexdigest()
            )
            with pytest.raises(
                ValueError,
                match="literal (object|presentation) route policy differs",
            ):
                load_hybrid_event_semantics_preview(historical.id, ledger, archive)
        gap_trace = next(
            t for t in result.preview.traces if t.id == assessment.literal_object_selection_trace_id
        )
        task_id, model_run_id = gap_trace.execution_record_ids
        assert task_id in result.preview.extraction_task_ids
        assert model_run_id in result.preview.model_run_ids
        assert model_run_id in str(assertions[0].proposed_json["hybrid_lineage"])
        (admission,) = [
            d
            for d in plan.decisions
            if d.source_grounded_event_id == assessment.source_grounded_event_id
        ]
        assert gap_trace.id in admission.source_trace_ids
        assert model_run_id in admission.model_run_ids
        from kotekomi_application.hybrid_proposed_changes import load_hybrid_proposal_plan

        # Rehash the forged admission and plan, rather than relying on a corrupt hash.
        body = plan.model_dump(mode="json")
        decision = next(d for d in body["decisions"] if d["id"] == admission.id)
        decision["source_trace_ids"].remove(gap_trace.id)
        decision["model_run_ids"].remove(model_run_id)
        decision["id"] = (
            "pad_"
            + hashlib.sha256(
                "\x1f".join(
                    (
                        decision["source_grounded_event_id"],
                        decision["disposition"],
                        *decision["advisory_gap_ids"],
                        *decision["model_run_ids"],
                        *decision["source_trace_ids"],
                        *decision["proposed_change_ids"],
                    )
                ).encode()
            ).hexdigest()[:24]
        )
        del body["id"]

        def canonical(value: object) -> str:
            return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

        forged_id = "hpp_" + hashlib.sha256(canonical(body).encode()).hexdigest()[:24]
        body["id"] = forged_id
        archive.proposal_plans[forged_id] = (canonical(body) + "\n").encode()
        with pytest.raises(ValueError, match="pinned parent evidence"):
            load_hybrid_proposal_plan(forged_id, ledger, archive)
        repeated = _run_source_grounding(
            ledger, archive, hp4, runtime, direct=True, run_id_prefix="native-repeat"
        )
        repeated_plan = build_hybrid_proposal_plan(repeated.preview.id, ledger, archive)
        (repeated_assertion,) = [
            p
            for p in repeated_plan.proposed_changes
            if p.proposed_json["record_type"] == "Assertion"
        ]
        original_lineage = assertions[0].proposed_json["hybrid_lineage"]
        repeated_lineage = repeated_assertion.proposed_json["hybrid_lineage"]
        assert isinstance(original_lineage, dict) and isinstance(repeated_lineage, dict)
        assert (
            original_lineage["specialist_semantic_proof_sha256"]
            == repeated_lineage["specialist_semantic_proof_sha256"]
        )
        values = {name: getattr(result.preview, name) for name in type(result.preview).model_fields}
        forged = build_hybrid_event_semantics_preview(
            **{
                **values,
                "extraction_task_ids": tuple(
                    t for t in result.preview.extraction_task_ids if t != task_id
                ),
                "model_run_ids": tuple(
                    r for r in result.preview.model_run_ids if r != model_run_id
                ),
            }
        )
        payload = canonical_hybrid_event_semantics_preview_bytes(forged)
        archive.put_hybrid_event_semantics_preview(
            forged, payload, hashlib.sha256(payload).hexdigest()
        )
        with pytest.raises(ValueError, match="retained exact selection"):
            load_hybrid_event_semantics_preview(forged.id, ledger, archive)
        archive.model_outputs[model_run_id] = b"target: absent\nreason: Changed.\n"
        with pytest.raises(ValueError, match="retained exact selection"):
            load_hybrid_event_semantics_preview(result.preview.id, ledger, archive)
    if missing_arguments:
        assert [r.label for r in receipt.frames[0].roles] == ["PRED", "ARGM-TMP"]
        assert receipt.frames[0].roles[-1].source_range.text == "yesterday"
        assert len(runtime.requests) == before
        # Even a correctly rehashed receipt cannot switch the earlier resource or input.
        changed = receipt.model_copy(update={"model_fingerprint": "b" * 64})
        forged_trace = predicate_argument_trace(changed, hp4.preview, source)
        values = {name: getattr(result.preview, name) for name in type(result.preview).model_fields}
        forged = build_hybrid_event_semantics_preview(
            **{
                **values,
                "traces": tuple(
                    forged_trace if t.id == trace.id else t for t in result.preview.traces
                ),
            }
        )
        payload = canonical_hybrid_event_semantics_preview_bytes(forged)
        archive.put_hybrid_event_semantics_preview(
            forged, payload, hashlib.sha256(payload).hexdigest()
        )
        with pytest.raises(ValueError, match="earlier native observations"):
            load_hybrid_event_semantics_preview(forged.id, ledger, archive)


def test_native_citation_cold_replay_rejects_removed_foreign_and_partial_marker() -> None:
    from kotekomi_application.hybrid_event_semantics_preview import (
        load_hybrid_event_semantics_preview,
    )
    from kotekomi_application.predicate_argument_receipt import (
        PredicateArgumentOutput,
        PredicateRoleInterval,
    )
    from kotekomi_application.source_ranges import SourceRange
    from kotekomi_domain import (
        DocumentReference,
        DocumentReferenceKind,
        PdfNamedReferenceEvidence,
        SourceCoordinateSystem,
        SourceRegion,
    )

    source = "Ramos saw regulation [1]"
    text = "Events\n" + source + "\nReferences\n1. Fixture bibliography witness."
    initial = _bundle("doc_hsq6_fixture", text)
    root, heading, paragraph = initial.nodes
    marker_start = text.index("[1]")
    ref_heading_start = text.index("References")
    target_start = text.index("1. Fixture")
    view = initial.text_views[0]
    rid = initial.representation.id
    marker_region = SourceRegion(
        id="srg_citation_marker",
        representation_id=rid,
        coordinate_system=SourceCoordinateSystem.PDF_POINTS_TOP_LEFT_V1,
        page_number=1,
        page_width=100.0,
        page_height=100.0,
        left=5.0,
        top=60.0,
        right=90.0,
        bottom=90.0,
        rotation_applied=0,
    )
    target_region = marker_region.model_copy(update={"id": "srg_citation_target", "page_number": 2})
    paragraph = paragraph.model_copy(
        update={
            "end_char": paragraph.start_char + len(source),
            "source_region_ids": (marker_region.id,),
            "source_page_numbers": (1,),
            "source_text_digest": hashlib.sha256(source.encode()).hexdigest(),
        }
    )
    ref_heading = DocumentNode(
        id="nod_citation_refs",
        representation_id=rid,
        parent_node_id=root.id,
        node_type="heading",
        order_index=3,
        text_view_id=view.id,
        start_char=ref_heading_start,
        end_char=ref_heading_start + len("References"),
        section_path=("References",),
    )
    target = DocumentNode(
        id="nod_citation_target",
        representation_id=rid,
        parent_node_id=ref_heading.id,
        node_type="list_item",
        order_index=4,
        text_view_id=view.id,
        start_char=target_start,
        end_char=len(text),
        section_path=("References",),
        source_region_ids=(target_region.id,),
        source_page_numbers=(2,),
        source_text_digest=hashlib.sha256(text[target_start:].encode()).hexdigest(),
    )
    citation = DocumentReference(
        id="drf_citation_fixture",
        representation_id=rid,
        kind=DocumentReferenceKind.CITATION,
        marker_node_id=paragraph.id,
        target_node_id=target.id,
        marker_start_char=marker_start,
        marker_end_char=marker_start + 3,
        marker_text="[1]",
        pdf_native_evidence=PdfNamedReferenceEvidence(
            source_sha256=initial.representation.input_blob_digest,
            annotation_object="9 0 R",
            source_page_object="3 0 R",
            source_page_number=1,
            native_rectangle=(10.0, 20.0, 20.0, 25.0),
            marker_region_id=marker_region.id,
            destination_name="/cite_note-1",
            destination_page_object="4 0 R",
            destination_page_number=2,
            destination_xyz=(10.0, 50.0, 0.0),
            target_label_start_char=target_start,
            target_label_end_char=target_start + 2,
            target_label_text="1.",
        ),
    )
    nodes = (root, heading, paragraph, ref_heading, target)
    regions = (marker_region, target_region)
    rep = initial.representation.model_copy(
        update={
            "canonical_output_digest": canonical_representation_digest(
                initial.representation,
                text_views=(view,),
                nodes=nodes,
                edges=(),
                source_regions=regions,
                quality_report=initial.quality_report,
                references=(citation,),
            )
        }
    )
    bundle = DocumentRepresentationBundle(
        representation=rep,
        text_views=(view,),
        nodes=nodes,
        source_regions=regions,
        quality_report=initial.quality_report,
        references=(citation,),
    )

    class Provider:
        model_fingerprint = "a" * 64

        def propose(
            self, windows: tuple[tuple[str, ...], ...]
        ) -> tuple[PredicateArgumentOutput, ...]:
            (window,) = windows
            return (
                PredicateArgumentOutput(
                    token_echo=window,
                    frames=(
                        (
                            PredicateRoleInterval(label="ARG1", start=0, end=1),
                            PredicateRoleInterval(label="PRED", start=1, end=2),
                            PredicateRoleInterval(label="ARG2", start=2, end=3),
                        ),
                    ),
                ),
            )

    class CitationAnalyzer(_EvaluationDependencyLinguisticAnalyzer):
        def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
            base = super().analyze(request)
            *prefix, number = base.tokens
            assert number.text == "1"
            opening = replace(
                number,
                token_id="t4",
                text="[",
                lemma="[",
                start=number.start - 1,
                end=number.start,
                part_of_speech=UniversalPartOfSpeech.PUNCTUATION,
                dependency_relation="punct",
            )
            closing = replace(
                number,
                token_id="t6",
                text="]",
                lemma="]",
                start=number.end,
                end=number.end + 1,
                part_of_speech=UniversalPartOfSpeech.PUNCTUATION,
                dependency_relation="punct",
            )
            return replace(base, tokens=(*prefix, opening, replace(number, token_id="t5"), closing))

    runtime = _Runtime(
        mentions=(("Ramos", "person"),),
        trigger_output=b"event: o2 | see\n",
        semantic_output=b"polarity: affirmed\nmodality: actual\nattribution: source_narrator\n",
    )
    ledger, archive, hp4 = _run_to_triggers(
        text,
        (("Ramos", "person"),),
        runtime,
        linguistic_analyzer=CitationAnalyzer(),
        predicate_argument_proposer=Provider(),
        source_bundle=bundle,
    )
    result = _run_source_grounding(ledger, archive, hp4, runtime, direct=True)
    (assessment,) = result.preview.direct_assessments
    (marker,) = assessment.bound.citation_markers
    assert marker.reference_id == citation.id and marker.source_range.text == "[1]"
    assert assessment.proposition.text == "Ramos saw regulation"
    plan = build_hybrid_proposal_plan(result.preview.id, ledger, archive)
    (claim,) = tuple(
        p for p in plan.proposed_changes if p.proposed_json["record_type"] == "Assertion"
    )
    lineage = claim.proposed_json["hybrid_lineage"]
    assert isinstance(lineage, dict) and lineage["source_citation_reference_ids"] == [citation.id]
    assert ledger.evidence_targets[assessment.proposition.evidence_target_id].exact_text == source
    assert load_hybrid_event_semantics_preview(result.preview.id, ledger, archive) == result.preview
    for markers in (
        (),
        (marker.model_copy(update={"reference_id": "drf_foreign"}),),
        (marker.model_copy(update={"reference_sha256": "f" * 64}),),
        (
            marker.model_copy(
                update={
                    "source_range": SourceRange(
                        start=marker.source_range.start + 1,
                        end=marker.source_range.end - 1,
                        text="1",
                    )
                }
            ),
        ),
    ):
        altered = assessment.model_copy(
            update={"bound": assessment.bound.model_copy(update={"citation_markers": markers})}
        )
        fields = {name: getattr(result.preview, name) for name in type(result.preview).model_fields}
        forged = build_hybrid_event_semantics_preview(
            **{**fields, "direct_assessments": (altered,)}
        )
        payload = canonical_hybrid_event_semantics_preview_bytes(forged)
        archive.put_hybrid_event_semantics_preview(
            forged, payload, hashlib.sha256(payload).hexdigest()
        )
        with pytest.raises(
            ValueError, match="Specialist direct assessment differs from retained source roles"
        ):
            load_hybrid_event_semantics_preview(forged.id, ledger, archive)
    assert not ledger.accepted_state_called
