"""HP-8 public document-wide composition of the HP-1 through HP-7 use cases."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol, cast

from kotekomi_adapters import (
    DebertaNliAdapter,
    FCorefAdapter,
    FCorefConfig,
    GlinerMentionProposer,
    LocalArchiveStore,
    QANomNominalizationAnalyzer,
    StanzaLinguisticAnalyzer,
)
from kotekomi_adapters.gliner_organization_mention_proposer import (
    GLINER_DEVICE,
    GLINER_MODEL_ID,
    GLINER_MODEL_REVISION,
    GLINER_PACKAGE_VERSION,
    GLINER_THRESHOLD,
)
from kotekomi_adapters.hanlp_predicate_arguments import HanlpPredicateArgumentAdapter
from kotekomi_adapters.model_resources import (
    fcoref_expected_resource_identity,
    fcoref_model_path,
    fcoref_python_path,
    gliner_expected_resource_identity,
    gliner_model_path,
    nli_expected_resource_identity,
    nli_model_path,
    qanom_expected_resource_identity,
    qanom_lexical_resource_path,
    qanom_model_path,
    refined_data_path,
    refined_python_path,
    stanza_expected_resource_identity,
    stanza_model_path,
)
from kotekomi_adapters.refined_entity_linking import (
    REFINED_ENTITY_SET,
    REFINED_MODEL_ID,
    REFINED_MODEL_REVISION,
    REFINED_PACKAGE_REVISION,
    REFINED_RESOURCE_MANIFEST_SHA256,
    REFINED_RUNTIME_IDENTITY,
    RefinedEntityLinkingAdapter,
    RefinedEntityLinkingConfig,
)
from kotekomi_adapters.sqlite_ledger import SQLiteLedgerRepository, sqlite_ledger_transaction
from kotekomi_application.committed_graph_delta import (
    bind_committed_graph_delta,
    open_committed_graph_fold,
)
from kotekomi_application.context_planning import ContextModelProfile
from kotekomi_application.hybrid_document_orchestration import (
    HYBRID_STAGE_ORDER,
    QUALIFIED_ROLE_IDENTITY_POLICY_ID,
    HybridDocumentClosureInput,
    HybridDocumentClosureResult,
    HybridDocumentPlan,
    HybridParagraphContextPacket,
    HybridParagraphReceipt,
    HybridParagraphStageRecord,
    HybridParagraphWork,
    HybridPolicyManifestInput,
    HybridPolicyPin,
    HybridStageDisposition,
    HybridStageId,
    IngestionParagraphCheckpoint,
    ValidatedHybridParagraphReceipt,
    authored_quote_attribution_enabled,
    authored_quote_context_enabled,
    authored_quote_context_for_work,
    bind_paragraph_context,
    bind_static_mention_receipt,
    build_hybrid_document_coverage_report,
    build_hybrid_paragraph_receipt,
    close_hybrid_document_ingestion,
    hybrid_stage_output_status,
    plan_hybrid_document,
    publish_hybrid_paragraph_receipt,
    read_static_mention_receipt,
    read_validated_hybrid_paragraph_receipt,
    verify_static_mention_execution,
)
from kotekomi_application.hybrid_document_references import (
    HYBRID_REFERENCE_POLICY_ID,
    LATE_NAMED_SOURCE_IDENTITY_POLICY_ID,
    NAMED_SOURCE_CONTEXT_POLICY_ID,
    NAMED_SOURCE_CONTEXT_PROMPT_ID,
    HybridReferencePreview,
    NamedSourceContextPacket,
)
from kotekomi_application.hybrid_entity_grounding import (
    HYBRID_ENTITY_GROUNDING_POLICY_ID,
    EntityLinkerIdentity,
    EntityLinkingExecution,
    EntityLinkingInput,
    EntityLinkingPort,
)
from kotekomi_application.hybrid_entity_grounding_preview import (
    HybridEntityGroundingCommand,
    HybridEntityGroundingResult,
    run_hybrid_entity_grounding_preview,
)
from kotekomi_application.hybrid_event_semantics import (
    HYBRID_EVENT_FRAME_SELECTION_SCHEMA_ID,
    HYBRID_EVENT_PRESENTATION_SCHEMA_ID,
    HYBRID_EVENT_ROLE_SELECTION_SCHEMA_ID,
    HYBRID_EVENT_SEMANTICS_POLICY_ID,
    HYBRID_SEMANTIC_SUPPORT_SCHEMA_ID,
    AuthoredQuoteContextPacket,
)
from kotekomi_application.hybrid_event_semantics_model_output import (
    event_frame_selection_schema_bytes,
    event_presentation_schema_bytes,
    event_semantic_role_target_schema_bytes,
    semantic_support_schema_bytes,
)
from kotekomi_application.hybrid_event_semantics_preview import (
    HybridEventSemanticsCommand,
    HybridEventSemanticsResult,
    publish_hybrid_event_semantics_preview,
    run_hybrid_event_semantics_preview,
)
from kotekomi_application.hybrid_event_trigger_model_output import (
    binary_semantic_answer_schema_bytes,
    event_head_answer_schema_bytes,
    event_verb_role_answer_schema_bytes,
)
from kotekomi_application.hybrid_event_trigger_preview import (
    EVENT_BINARY_SEMANTIC_SCHEMA_ID,
    EVENT_HEAD_JUDGMENT_SCHEMA_ID,
    EVENT_SINGLE_TARGET_CONTEXT_VERSION,
    EVENT_VERB_ROLE_SCHEMA_ID,
    HybridEventTriggerCommand,
    HybridEventTriggerPrompts,
    HybridEventTriggerResult,
    run_hybrid_event_trigger_preview,
)
from kotekomi_application.hybrid_event_triggers import (
    HYBRID_EVENT_TRIGGER_POLICY_ID,
    TRIGGER_RECONCILIATION_POLICY_ID,
)
from kotekomi_application.hybrid_mention_boundary_adjudication import (
    HYBRID_MENTION_BOUNDARY_ADJUDICATION_POLICY_ID,
)
from kotekomi_application.hybrid_mention_interpretation import (
    HYBRID_MENTION_INTERPRETATION_PROMPT_ID,
    HYBRID_MENTION_INTERPRETATION_SCHEMA_ID,
    HYBRID_MENTION_PREVIEW_POLICY_ID,
    PROPOSER_CONTEXTUAL_KINDS,
    HybridExtractionPreview,
    HybridPreviewStatus,
)
from kotekomi_application.hybrid_mention_preview import (
    MENTION_BOUNDARY_ADJUDICATION_CONTEXT_VERSION,
    HybridMentionPreviewCommand,
    HybridMentionPreviewResult,
    run_hybrid_mention_preview,
)
from kotekomi_application.hybrid_proposed_changes import (
    HYBRID_PROPOSAL_POLICY_ID,
    build_hybrid_proposal_plan,
    publish_hybrid_proposal_plan,
)
from kotekomi_application.hybrid_reference_preview import (
    SEMANTIC_REFERENCE_CHALLENGE_SCHEMA_ID,
    HybridReferencePreviewCommand,
    HybridReferencePreviewResult,
    run_hybrid_reference_preview,
    run_late_named_source_judgments,
)
from kotekomi_application.hybrid_standing_fact_model_output import standing_fact_schema_bytes
from kotekomi_application.hybrid_standing_fact_qualification_model_output import (
    standing_fact_qualification_schema_bytes,
)
from kotekomi_application.hybrid_standing_facts import (
    HYBRID_STANDING_FACT_POLICY_ID,
    HYBRID_STANDING_FACT_QUALIFICATION_SCHEMA_ID,
    HYBRID_STANDING_FACT_SCHEMA_ID,
    STANDING_FACT_EVENT_ALTERNATIVE_HOLD_REQUIRED,
    STANDING_FACT_PROPOSAL_CONTEXT_VERSION,
    HybridStandingFactCommand,
    HybridStandingFactResult,
    run_hybrid_standing_fact_plan,
)
from kotekomi_application.ingestion_inspection import (
    HybridParagraphProgress,
    HybridParagraphStageProgress,
)
from kotekomi_application.ingestion_runs import IngestionRunClock
from kotekomi_application.linguistic_analysis import (
    NATIVE_TOKEN_METADATA_POLICY_ID,
    LinguisticAnalysis,
    LinguisticAnalysisInput,
    LinguisticAnalyzer,
    LinguisticToken,
    UniversalPartOfSpeech,
)
from kotekomi_application.mention_proposer import (
    MentionProposal,
    MentionProposalBatch,
    MentionProposalInput,
    MentionProposer,
)
from kotekomi_application.nominalization_analysis import (
    NominalizationAnalysis,
    NominalizationAnalysisInput,
    NominalizationAnalyzer,
    NominalizationCandidate,
)
from kotekomi_application.predicate_argument_receipt import (
    PREDICATE_ARGUMENT_DISCOVERY_PIN,
    PREDICATE_ARGUMENT_RESOURCE_PIN,
    PredicateArgumentProposer,
    PredicateArgumentReceipt,
    PredicateArgumentUnavailable,
)
from kotekomi_application.semantic_proposition import (
    NATIVE_AUXILIARY_PRESENTATION_POLICY_ID,
    NATIVE_LITERAL_ROLE_POLICY_ID,
    NaturalLanguageInferenceExecution,
    NaturalLanguageInferenceInput,
    NaturalLanguageInferencePort,
)
from kotekomi_application.semantic_reference_challenge_model_output import (
    semantic_reference_challenge_schema_bytes,
)
from kotekomi_application.semantic_reference_validation_model_output import (
    SEMANTIC_REFERENCE_VALIDATION_SCHEMA_ID,
    semantic_reference_candidate_validation_schema_bytes,
)
from kotekomi_application.semantic_references import (
    CoreferenceExecution,
    CoreferenceInput,
    CoreferenceProposerPort,
    CoreferenceTokenizer,
)
from kotekomi_application.source_occurrences import source_occurrences
from kotekomi_application.staged_model_extraction import (
    ExecutionSetting,
    HybridMentionBoundaryAdjudicationTaskSchemaRegistry,
    HybridMentionInterpretationTaskSchemaRegistry,
    HybridMentionProposalTaskSchemaRegistry,
    ModelRunIdFactory,
    ModelTaskRuntime,
)
from kotekomi_domain import (
    IngestionChangeSetOrigin,
    hybrid_event_ontology_slice_sha256,
    hybrid_event_semantics_profile_sha256,
)
from kotekomi_domain.models import PDF_TAGGED_BLOCKQUOTE_EDGE, JsonValue
from pydantic import ValidationError

from kotekomi_pipelines.config import PipelineConfig
from kotekomi_pipelines.model_runtime import (
    build_model_task_runtime,
    generation_parameters,
    short_answer_limit,
)

_PROMPT_NAMES = (
    "hybrid_mention_occurrence_selection_v2.md",
    "hybrid_mention_boundary_adjudication_v2.md",
    f"{HYBRID_MENTION_INTERPRETATION_PROMPT_ID}.md",
    "hybrid_mention_ontology_card_v1.md",
    "semantic_reference_challenge_v4.md",
    "semantic_reference_candidate_validation_v1.md",
    "event_verb_role_v1.md",
    "event_verb_similarity_v1.md",
    "event_noun_inventory_v1.md",
    "event_noun_dependent_kind_v1.md",
    "event_noun_media_artifact_v1.md",
    "event_noun_governor_distinct_v1.md",
    "event_noun_reaction_v1.md",
    "event_noun_standing_v1.md",
    "hybrid_event_frame_selection_v1.md",
    "hybrid_event_frame_fit_v1.md",
    "hybrid_event_role_selection_v1.md",
    "hybrid_event_presentation_v1.md",
    "hybrid_semantic_support_v1.md",
    "hybrid_standing_fact_task_v3.md",
    "hybrid_standing_fact_qualification_v1.md",
)

type _StageResult = (
    HybridMentionPreviewResult
    | HybridReferencePreviewResult
    | HybridEntityGroundingResult
    | HybridEventTriggerResult
    | HybridEventSemanticsResult
)


@dataclass(frozen=True)
class HybridDocumentIngestionInput:
    ingestion_run_id: str
    source_id: str
    document_id: str
    representation_id: str
    capture_provenance_activity_id: str
    normalized_source_url: str


@dataclass(frozen=True)
class HybridDocumentIngestionResult:
    closure: HybridDocumentClosureResult
    reused_paragraph_count: int
    resource_cleanup_failure: str | None = None


@dataclass(frozen=True)
class _UnavailableEntityLinker:
    error: Exception
    identity: EntityLinkerIdentity

    def link(self, request: EntityLinkingInput) -> EntityLinkingExecution:
        del request
        raise self.error


@dataclass(frozen=True)
class _UnavailableMentionProposer:
    error: Exception

    def propose(self, proposal_input: MentionProposalInput) -> MentionProposalBatch:
        del proposal_input
        raise self.error


class _FixtureMentionProposer:
    """Deterministic empty proposer used only by the explicit fixture runtime."""

    producer_id = "fixture:1"
    model_id = "fixture-empty-mention-proposer"
    model_revision = "1"

    @classmethod
    def policy_identity(cls) -> dict[str, JsonValue]:
        return {
            "producer_id": cls.producer_id,
            "model_id": cls.model_id,
            "model_revision": cls.model_revision,
            "requested_kinds": cast(JsonValue, list(PROPOSER_CONTEXTUAL_KINDS)),
        }

    @classmethod
    def batch(cls, proposals: tuple[MentionProposal, ...] = ()) -> MentionProposalBatch:
        return MentionProposalBatch(
            proposer_id=cls.producer_id,
            model_id=cls.model_id,
            model_revision=cls.model_revision,
            configuration=(),
            load_elapsed_milliseconds=0,
            inference_elapsed_milliseconds=0,
            proposals=proposals,
        )

    def propose(self, proposal_input: MentionProposalInput) -> MentionProposalBatch:
        del proposal_input
        return self.batch()


@dataclass(frozen=True)
class _FixtureNli:
    def classify(self, request: NaturalLanguageInferenceInput) -> NaturalLanguageInferenceExecution:
        del request
        return NaturalLanguageInferenceExecution(
            model_id="fixture-nli",
            model_revision="1",
            resource_identity="fixture-nli-resource",
            contradiction_score=0.01,
            entailment_score=0.98,
            neutral_score=0.01,
            elapsed_milliseconds=0,
        )


@dataclass(frozen=True)
class _UnavailableNli:
    error: Exception

    def classify(self, request: NaturalLanguageInferenceInput) -> NaturalLanguageInferenceExecution:
        del request
        raise RuntimeError(f"The NLI Resource is unavailable: {self.error}") from self.error


@dataclass(frozen=True)
class _FixtureCoreference:
    tokenizer_id: str = "fixture-coreference-tokenizer"

    def count_tokens(self, rendered_input: bytes) -> int:
        return max(1, len(rendered_input.decode().split()))

    def propose(self, request: CoreferenceInput) -> CoreferenceExecution:
        del request
        return CoreferenceExecution(
            model_id="fixture-coreference",
            model_revision="1",
            resource_identity="fixture-coreference-resource",
            clusters=(),
            elapsed_milliseconds=0,
            raw_output=b'{"clusters":[]}',
        )


class _FixtureLinguisticAnalyzer:
    """Deterministic broad candidate annotations for fixture-only composition tests."""

    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        occurrences = source_occurrences(request.source_text)
        return LinguisticAnalysis(
            source_text_sha256=hashlib.sha256(request.source_text.encode()).hexdigest(),
            producer_id="fixture-linguistic-analyzer",
            model_id="fixture-linguistic-model",
            model_version="1",
            resource_identity="f" * 64,
            tokens=tuple(
                LinguisticToken(
                    token_id=f"t{ordinal}",
                    sentence_id="s1",
                    text=occurrence.text,
                    start=occurrence.start,
                    end=occurrence.end,
                    lemma=occurrence.text.casefold(),
                    part_of_speech=UniversalPartOfSpeech.NOUN,
                    dependency_relation="root" if ordinal == 1 else "dep",
                    head_token_id=None if ordinal == 1 else "t1",
                )
                for ordinal, occurrence in enumerate(occurrences, start=1)
            ),
        )


class _FixtureNominalizationAnalyzer:
    def analyze(self, request: NominalizationAnalysisInput) -> NominalizationAnalysis:
        return NominalizationAnalysis(
            source_text_sha256=hashlib.sha256(request.source_text.encode()).hexdigest(),
            producer_id="fixture-nominalization-analyzer",
            model_id="fixture-nominalization-model",
            model_revision="1",
            resource_identity="f" * 64,
            threshold=0.45,
            candidates=tuple(
                NominalizationCandidate(
                    linguistic_token_id=token.token_id,
                    text=token.text,
                    start=token.start,
                    end=token.end,
                    lexical_candidate=True,
                    positive_logit=1.0,
                    negative_logit=-1.0,
                    nominalization_probability=0.7310585786300049,
                )
                for token in request.linguistic_analysis.tokens
                if token.part_of_speech is UniversalPartOfSpeech.NOUN
            ),
        )


@dataclass(frozen=True)
class _UnavailableCoreference:
    error: Exception
    tokenizer_id: str = "unavailable-coreference-tokenizer"

    def count_tokens(self, rendered_input: bytes) -> int:
        del rendered_input
        raise RuntimeError(f"The F-Coref Resource is unavailable: {self.error}") from self.error

    def propose(self, request: CoreferenceInput) -> CoreferenceExecution:
        del request
        raise RuntimeError(f"The F-Coref Resource is unavailable: {self.error}") from self.error


class _CoreferenceRuntime(CoreferenceProposerPort, CoreferenceTokenizer, Protocol):
    pass


class _RuntimeResources:
    """Create expensive optional Adapters only after the first receipt cache miss."""

    def __init__(self, config: PipelineConfig, runtime: ModelTaskRuntime) -> None:
        self._config = config
        self.runtime = runtime
        self._proposer: MentionProposer | None = None
        self._linker: EntityLinkingPort | None = None
        self._nli: NaturalLanguageInferencePort | None = None
        self._coreference: _CoreferenceRuntime | None = None
        self._fcoref: FCorefAdapter | None = None
        self._refined: RefinedEntityLinkingAdapter | None = None
        self._linguistic_analyzer: LinguisticAnalyzer | None = None
        self._nominalization_analyzer: NominalizationAnalyzer | None = None
        self._predicate_arguments: HanlpPredicateArgumentAdapter | None = None

    @property
    def proposer(self) -> MentionProposer:
        if self._proposer is None:
            if self._config.model_execution.adapter == "fixture":
                self._proposer = _FixtureMentionProposer()
            else:
                try:
                    self._proposer = GlinerMentionProposer(
                        model_directory=gliner_model_path(self._config.model_resource_root)
                    )
                except Exception as error:
                    self._proposer = _UnavailableMentionProposer(error)
        return self._proposer

    @property
    def linker(self) -> EntityLinkingPort:
        if self._linker is None:
            self._linker = self._build_linker()
        return self._linker

    @property
    def nli(self) -> NaturalLanguageInferencePort:
        if self._nli is None:
            if self._config.model_execution.adapter == "fixture":
                self._nli = _FixtureNli()
            else:
                try:
                    self._nli = DebertaNliAdapter(
                        model_directory=nli_model_path(self._config.model_resource_root).resolve(),
                        resource_identity=nli_expected_resource_identity(),
                    )
                except (OSError, RuntimeError, ValueError) as error:
                    self._nli = _UnavailableNli(error)
        return self._nli

    @property
    def coreference(self) -> _CoreferenceRuntime:
        if self._coreference is None:
            if self._config.model_execution.adapter == "fixture":
                self._coreference = _FixtureCoreference()
            else:
                try:
                    root = self._config.model_resource_root
                    self._fcoref = FCorefAdapter(
                        FCorefConfig(
                            python_executable=fcoref_python_path(root),
                            worker_script=(
                                Path(__file__).resolve().parents[4] / "scripts" / "fcoref_worker.py"
                            ),
                            model_directory=fcoref_model_path(root).resolve(),
                            resource_identity=fcoref_expected_resource_identity(),
                        )
                    )
                    self._coreference = self._fcoref
                except (OSError, RuntimeError, ValueError) as error:
                    self._coreference = _UnavailableCoreference(error)
        assert self._coreference is not None
        return self._coreference

    @property
    def linguistic_analyzer(self) -> LinguisticAnalyzer:
        if self._linguistic_analyzer is None:
            self._linguistic_analyzer = build_linguistic_analyzer(self._config)
        return self._linguistic_analyzer

    @property
    def native_metadata_policy(self) -> str | None:
        # The selected local linguistic adapter owns its metadata policy, not
        # the unrelated generative transport. Its lazy constructor loads no model.
        policy = getattr(self.linguistic_analyzer, "native_metadata_policy", None)
        if policy not in (None, NATIVE_TOKEN_METADATA_POLICY_ID):
            raise ValueError("Configured linguistic adapter has an unsupported metadata policy.")
        return policy

    @property
    def nominalization_analyzer(self) -> NominalizationAnalyzer:
        if self._nominalization_analyzer is None:
            if self._config.model_execution.adapter == "fixture":
                self._nominalization_analyzer = _FixtureNominalizationAnalyzer()
            else:
                self._nominalization_analyzer = QANomNominalizationAnalyzer(
                    model_directory=qanom_model_path(self._config.model_resource_root).resolve(),
                    lexical_resource_directory=qanom_lexical_resource_path(
                        self._config.model_resource_root
                    ).resolve(),
                    resource_identity=qanom_expected_resource_identity(),
                )
        return self._nominalization_analyzer

    @property
    def predicate_arguments(self) -> PredicateArgumentProposer | None:
        if self._config.hanlp is not None and self._predicate_arguments is None:
            try:
                self._predicate_arguments = HanlpPredicateArgumentAdapter(self._config.hanlp)
            except (OSError, RuntimeError, ValueError) as error:
                raise PredicateArgumentUnavailable(
                    "Configured specialist is unavailable."
                ) from error
        return self._predicate_arguments

    def close(self) -> None:
        callbacks = [
            adapter.close
            for adapter in (self._predicate_arguments, self._refined, self._fcoref)
            if adapter is not None
        ]
        close_runtime = getattr(self.runtime, "close", None)
        if close_runtime is not None:
            callbacks.append(close_runtime)
        first_failure: Exception | None = None
        for close in callbacks:
            try:
                close()
            except Exception as error:
                if first_failure is None:
                    first_failure = error
                else:
                    first_failure.add_note(
                        f"Additional resource cleanup failed ({type(error).__name__})."
                    )
        if first_failure is not None:
            raise first_failure

    def _build_linker(self) -> EntityLinkingPort:
        identity = _entity_linker_identity(self._config)
        worker_script = (
            Path(__file__).resolve().parents[4] / "scripts" / "refined_entity_linking_worker.py"
        )
        try:
            self._refined = RefinedEntityLinkingAdapter(
                RefinedEntityLinkingConfig(
                    python_executable=refined_python_path(self._config.model_resource_root),
                    worker_script=worker_script,
                    data_dir=refined_data_path(self._config.model_resource_root),
                    timeout_seconds=self._config.entity_linking.timeout_seconds,
                )
            )
        except (OSError, RuntimeError, ValueError) as error:
            return _UnavailableEntityLinker(error, identity)
        return self._refined


def build_linguistic_analyzer(config: PipelineConfig) -> LinguisticAnalyzer:
    """Select the configured source analyzer without constructing a generative runtime."""
    if config.model_execution.adapter == "fixture":
        return _FixtureLinguisticAnalyzer()
    return StanzaLinguisticAnalyzer(
        model_directory=stanza_model_path(config.model_resource_root),
        resource_identity=stanza_expected_resource_identity(),
    )


def run_hybrid_document_ingestion(
    *,
    input: HybridDocumentIngestionInput,
    config: PipelineConfig,
    archive: LocalArchiveStore,
    clock: IngestionRunClock,
    progress: Callable[[HybridParagraphProgress], None] | None = None,
    stage_progress: Callable[[HybridParagraphStageProgress], None] | None = None,
    paragraph_context_packet: Callable[[HybridParagraphWork], HybridParagraphContextPacket | None]
    | None = None,
    model_run_id_factory: ModelRunIdFactory,
    named_source_context_requested: bool = False,
) -> HybridDocumentIngestionResult:
    """Run or replay every paragraph route before document reconciliation."""
    prompts = _prompt_bytes(named_source_context_requested=named_source_context_requested)
    runtime = build_model_task_runtime(config.model_execution)
    profile = ContextModelProfile(
        config.model_execution.profile_name or "lm-studio",
        config.model_execution.context_tokens,
        config.model_execution.max_output_tokens,
        256,
    )
    generation = generation_parameters(config.model_execution)
    resources = _RuntimeResources(config, runtime)
    primary_failure: BaseException | None = None
    cleanup_failure: str | None = None
    try:
        with sqlite_ledger_transaction(config.ledger_path) as ledger:
            graph_fold = open_committed_graph_fold(input.ingestion_run_id, ledger, archive)
            plan = plan_hybrid_document(
                _policy_input(
                    input.representation_id,
                    config,
                    runtime,
                    prompts,
                    profile=profile,
                    generation=generation,
                    native_metadata_policy=resources.native_metadata_policy,
                    named_source_context_requested=named_source_context_requested,
                ),
                ledger,
                archive,
            )
            named_bundle = None
            if named_source_context_requested:
                if paragraph_context_packet is not None:
                    raise ValueError("Named source context owns the paragraph packet selection.")
                graph_fold.enable_named_source_context()
                named_bundle = ledger.get_document_representation_bundle(
                    plan.manifest.representation_id
                )
                if named_bundle is None:
                    raise ValueError(
                        "Named source context requires the exact Source representation."
                    )
            quote_bundle = None
            if authored_quote_context_enabled(plan.manifest):
                quote_bundle = named_bundle or ledger.get_document_representation_bundle(
                    plan.manifest.representation_id
                )
                if quote_bundle is None:
                    raise ValueError(
                        "Authored quote context requires the exact Source representation."
                    )
        quote_nodes: set[str] = (
            {
                edge.to_node_id
                for edge in quote_bundle.edges
                if edge.edge_type == PDF_TAGGED_BLOCKQUOTE_EDGE
            }
            if quote_bundle is not None
            else set()
        )
        previous_checked: tuple[ValidatedHybridParagraphReceipt, str] | None = None
        reused_count = 0
        total = len(plan.manifest.work_items)
        for work in plan.manifest.work_items:
            static_mention_receipt = None
            prepared_mentions = None
            named_source_context = None
            context_packet = paragraph_context_packet(work) if paragraph_context_packet else None
            if named_bundle is not None:
                with sqlite_ledger_transaction(config.ledger_path) as ledger:
                    static_mention_receipt = read_static_mention_receipt(
                        manifest=plan.manifest,
                        work=work,
                        ledger=ledger,
                        archive=archive,
                    )
                if static_mention_receipt is None:
                    prepared_mentions = _prepare_paragraph_mentions(
                        config=config,
                        plan=plan,
                        work=work,
                        archive=archive,
                        resources=resources,
                        model_run_id_factory=model_run_id_factory,
                        prompts=prompts,
                        profile=profile,
                        generation=generation,
                    )
                    hp1, hp1_digest = prepared_mentions.preview, prepared_mentions.sha256
                else:
                    previous = static_mention_receipt[0]
                    hp1 = previous.stage_outputs[HybridStageId.HP1_MENTIONS]
                    hp1_digest = previous.receipt.stages[0].output_sha256
                    if not isinstance(hp1, HybridExtractionPreview) or hp1_digest is None:
                        raise ValueError(
                            "Named source context requires the exact HP1 preview and digest."
                        )
                if hp1.terminal_status is not HybridPreviewStatus.BLOCKED:
                    named_source_context = graph_fold.named_source_context_packet(
                        hp1, hp1_digest, named_bundle, work.ordinal, input.source_id
                    )
                if named_source_context is not None:
                    context_packet = bind_paragraph_context(
                        work.input_fingerprint, named_source_context.semantic_packet_sha256, None
                    )
            if work.paragraph_node_id in quote_nodes:
                assert quote_bundle is not None
                with sqlite_ledger_transaction(config.ledger_path) as ledger:
                    quote_context = authored_quote_context_for_work(
                        plan.manifest, work, quote_bundle, previous_checked, ledger
                    )
                if quote_context is not None:
                    if paragraph_context_packet is not None and context_packet is not None:
                        raise ValueError(
                            "Authored quote context owns its paragraph variant selection."
                        )
                    context_packet = bind_paragraph_context(
                        work.input_fingerprint,
                        named_source_context.semantic_packet_sha256
                        if named_source_context is not None
                        else None,
                        quote_context,
                    )
            if (
                static_mention_receipt is not None
                and static_mention_receipt[0].receipt.context_packet == context_packet
            ):
                checked = static_mention_receipt
            else:
                with sqlite_ledger_transaction(config.ledger_path) as ledger:
                    checked = read_validated_hybrid_paragraph_receipt(
                        manifest=plan.manifest,
                        work=work,
                        ledger=ledger,
                        archive=archive,
                        context_packet=context_packet,
                        verified_predecessor=previous_checked,
                    )
            reused = checked is not None
            published_digest = None
            if not reused:
                if named_bundle is None:
                    with sqlite_ledger_transaction(config.ledger_path) as ledger:
                        static_mention_receipt = read_static_mention_receipt(
                            manifest=plan.manifest,
                            work=work,
                            ledger=ledger,
                            archive=archive,
                            include_legacy=context_packet is not None,
                        )
                receipt = _run_paragraph(
                    config=config,
                    plan=plan,
                    work_ordinal=work.ordinal,
                    archive=archive,
                    resources=resources,
                    model_run_id_factory=model_run_id_factory,
                    prompts=prompts,
                    profile=profile,
                    generation=generation,
                    stage_progress=stage_progress,
                    total=total,
                    context_packet=context_packet,
                    prior_mentions=static_mention_receipt[0] if static_mention_receipt else None,
                    prepared_mentions=prepared_mentions,
                    named_source_context=named_source_context,
                    verified_quote_predecessor=previous_checked,
                )
                published_digest, _ = publish_hybrid_paragraph_receipt(receipt, archive)
            with sqlite_ledger_transaction(config.ledger_path) as ledger:
                if checked is None:
                    checked = read_validated_hybrid_paragraph_receipt(
                        manifest=plan.manifest,
                        work=work,
                        ledger=ledger,
                        archive=archive,
                        context_packet=context_packet,
                        verified_predecessor=previous_checked,
                    )
                    if checked is None or checked[1] != published_digest:
                        raise ValueError(
                            "Published paragraph receipt changed before its Run binding."
                        )
                validated, receipt_digest = checked
                receipt = validated.receipt
                if not reused and context_packet is not None:
                    if static_mention_receipt is None:
                        verify_static_mention_execution(plan.manifest, work, validated, ledger)
                    bind_static_mention_receipt(validated, receipt_digest, archive)
                checkpoint = IngestionParagraphCheckpoint(
                    input.ingestion_run_id,
                    work.ordinal,
                    work.paragraph_node_id,
                    receipt.id,
                    receipt_digest,
                )
                late_named_evidence = None
                if validated.late_named_identity_enabled:
                    late_packet = graph_fold.prepare_late_named_identity(
                        checkpoint, validated, input.source_id
                    )
                    if late_packet is not None:
                        hp1 = validated.stage_outputs.get(HybridStageId.HP1_MENTIONS)
                        hp2 = validated.stage_outputs.get(HybridStageId.HP2_REFERENCES)
                        if not isinstance(hp1, HybridExtractionPreview) or not isinstance(
                            hp2, HybridReferencePreview
                        ):
                            raise ValueError("Late named-source packet lacks verified HP1/HP2.")
                        late_named_evidence = run_late_named_source_judgments(
                            late_packet,
                            hp2,
                            validated.bundle,
                            hp1.context_manifest_id,
                            profile,
                            generation,
                            prompts[f"{NAMED_SOURCE_CONTEXT_PROMPT_ID}.md"],
                            ledger,
                            archive,
                            resources.runtime,
                            model_run_id_factory,
                        )
                checkpoint, delta = bind_committed_graph_delta(
                    fold=graph_fold,
                    checkpoint=checkpoint,
                    validated=validated,
                    source_id=input.source_id,
                    ledger=ledger,
                    archive=archive,
                    late_named_evidence=late_named_evidence,
                )
            # The immutable checkpoint and delta become visible together. No
            # in-memory prefix change until the SQLite transaction committed.
            if checkpoint.graph_delta_sha256 is None:
                raise ValueError("New committed paragraph requires its graph delta.")
            graph_fold.apply(delta, checkpoint.graph_delta_sha256)
            previous_checked = checked
            if reused:
                reused_count += 1
                _emit_stage_progress(
                    stage_progress,
                    ordinal=work.ordinal,
                    total=total,
                    representation_id=plan.manifest.representation_id,
                    paragraph_node_id=work.paragraph_node_id,
                )
                if stage_progress is not None:
                    for stage in receipt.stages:
                        if stage.output_id is None:
                            continue
                        _emit_stage_progress(
                            stage_progress,
                            ordinal=work.ordinal,
                            total=total,
                            representation_id=plan.manifest.representation_id,
                            paragraph_node_id=work.paragraph_node_id,
                            stage=stage,
                            stage_output=validated.stage_outputs[stage.stage_id],
                        )
            _emit_stage_progress(
                stage_progress,
                ordinal=work.ordinal,
                total=total,
                representation_id=plan.manifest.representation_id,
                paragraph_node_id=work.paragraph_node_id,
                finished=True,
            )
            if progress is not None:
                progress(
                    HybridParagraphProgress(
                        checkpoint=checkpoint,
                        total=total,
                        receipt=receipt,
                        receipt_reused=reused,
                    )
                )
    except BaseException as error:
        primary_failure = error
        raise
    finally:
        # No more model work after the last paragraph checkpoint. Release the
        # owned generation resources before deterministic document reconciliation.
        try:
            resources.close()
        except Exception as error:
            cleanup_failure = f"Generation resource cleanup failed ({type(error).__name__})."
            if primary_failure is not None:
                primary_failure.add_note(cleanup_failure)
    del resources, runtime
    try:
        with sqlite_ledger_transaction(config.ledger_path) as ledger:
            report = build_hybrid_document_coverage_report(
                ingestion_run_id=input.ingestion_run_id,
                manifest=plan.manifest,
                ledger=ledger,
                archive=archive,
            )
            closure = close_hybrid_document_ingestion(
                HybridDocumentClosureInput(
                    ingestion_run_id=input.ingestion_run_id,
                    source_id=input.source_id,
                    document_id=input.document_id,
                    representation_id=input.representation_id,
                    capture_provenance_activity_id=input.capture_provenance_activity_id,
                    normalized_source_url=input.normalized_source_url,
                    report_id=report.id,
                    analysis_origin=(
                        IngestionChangeSetOrigin.REUSED
                        if reused_count == total
                        else IngestionChangeSetOrigin.EXECUTED
                    ),
                    closed_at=clock.now(),
                ),
                ledger=ledger,
                archive=archive,
            )
    except BaseException as error:
        if cleanup_failure is not None:
            error.add_note(cleanup_failure)
        raise
    return HybridDocumentIngestionResult(closure, reused_count, cleanup_failure)


def _emit_stage_progress(
    stage_progress: Callable[[HybridParagraphStageProgress], None] | None,
    *,
    ordinal: int,
    total: int,
    representation_id: str,
    paragraph_node_id: str,
    stage: HybridParagraphStageRecord | None = None,
    stage_output: object | None = None,
    finished: bool = False,
) -> None:
    if stage_progress is None:
        return
    stage_progress(
        HybridParagraphStageProgress(
            ordinal=ordinal,
            total=total,
            representation_id=representation_id,
            paragraph_node_id=paragraph_node_id,
            stage_id=stage.stage_id if stage is not None else None,
            stage_output=stage_output,
            finished=finished,
            stage_output_sha256=stage.output_sha256 if stage is not None else None,
        )
    )


class HybridStageExecutionError(ValueError):
    """A known stage transaction failed without disclosing validation input."""

    def __init__(self, stage: HybridStageId, ordinal: int, invariant: str) -> None:
        self.safe_failure_message = (
            f"Automatic extraction could not complete at {stage.value} "
            f"(paragraph {ordinal + 1}): {invariant}; stage transaction did not commit."
        )
        super().__init__(self.safe_failure_message)


@contextmanager
def _hybrid_stage_transaction(
    ledger_path: Path, stage: HybridStageId, ordinal: int
) -> Generator[SQLiteLedgerRepository]:
    try:
        with sqlite_ledger_transaction(ledger_path) as ledger:
            yield ledger
    except ValidationError as error:
        # The transaction has already unwound. Do not serialize error input,
        # context, location, or messages (which may contain source/model text).
        known = STANDING_FACT_EVENT_ALTERNATIVE_HOLD_REQUIRED
        invariant = (
            known
            if stage is HybridStageId.HP10_STANDING_FACTS
            and any(
                item["type"] == known
                for item in error.errors(
                    include_url=False, include_context=False, include_input=False
                )
            )
            else "validation_error"
        )
        raise HybridStageExecutionError(stage, ordinal, invariant) from error


def _prepare_paragraph_mentions(
    *,
    config: PipelineConfig,
    plan: HybridDocumentPlan,
    work: HybridParagraphWork,
    archive: LocalArchiveStore,
    resources: _RuntimeResources,
    model_run_id_factory: ModelRunIdFactory,
    prompts: dict[str, bytes],
    profile: ContextModelProfile,
    generation: tuple[ExecutionSetting, ...],
) -> HybridMentionPreviewResult:
    manifest = plan.manifest
    with _hybrid_stage_transaction(
        config.ledger_path, HybridStageId.HP1_MENTIONS, work.ordinal
    ) as ledger:
        return run_hybrid_mention_preview(
            command=HybridMentionPreviewCommand(
                representation_id=manifest.representation_id,
                paragraph_node_id=work.paragraph_node_id,
                model_profile=profile,
                generation_parameters=generation,
            ),
            ledger=ledger,
            archive=archive,
            proposer=resources.proposer,
            model_runtime=resources.runtime,
            model_run_id_factory=model_run_id_factory,
            tokenizer=resources.runtime,
            proposal_prompt_bytes=prompts["hybrid_mention_occurrence_selection_v2.md"],
            boundary_adjudication_prompt_bytes=prompts[
                "hybrid_mention_boundary_adjudication_v2.md"
            ],
            interpretation_prompt_bytes=prompts[f"{HYBRID_MENTION_INTERPRETATION_PROMPT_ID}.md"],
            ontology_card_bytes=prompts["hybrid_mention_ontology_card_v1.md"],
        )


def _run_paragraph(
    *,
    config: PipelineConfig,
    plan: HybridDocumentPlan,
    work_ordinal: int,
    archive: LocalArchiveStore,
    resources: _RuntimeResources,
    model_run_id_factory: ModelRunIdFactory,
    prompts: dict[str, bytes],
    profile: ContextModelProfile,
    generation: tuple[ExecutionSetting, ...],
    stage_progress: Callable[[HybridParagraphStageProgress], None] | None = None,
    total: int = 1,
    context_packet: HybridParagraphContextPacket | None = None,
    prior_mentions: ValidatedHybridParagraphReceipt | None = None,
    prepared_mentions: HybridMentionPreviewResult | None = None,
    named_source_context: NamedSourceContextPacket | None = None,
    verified_quote_predecessor: tuple[ValidatedHybridParagraphReceipt, str] | None = None,
) -> HybridParagraphReceipt:
    manifest = plan.manifest
    work = manifest.work_items[work_ordinal]
    _emit_stage_progress(
        stage_progress,
        ordinal=work_ordinal,
        total=total,
        representation_id=manifest.representation_id,
        paragraph_node_id=work.paragraph_node_id,
    )
    stages: list[HybridParagraphStageRecord] = []
    if prior_mentions is None:
        hp1 = prepared_mentions or _prepare_paragraph_mentions(
            config=config,
            plan=plan,
            work=work,
            archive=archive,
            resources=resources,
            model_run_id_factory=model_run_id_factory,
            prompts=prompts,
            profile=profile,
            generation=generation,
        )
        hp1_preview = hp1.preview
        stages.append(_stage(HybridStageId.HP1_MENTIONS, hp1))
    else:
        hp1_output = prior_mentions.stage_outputs[HybridStageId.HP1_MENTIONS]
        if not isinstance(hp1_output, HybridExtractionPreview):
            raise ValueError("Static Work is missing its verified HP1 preview.")
        hp1_preview = hp1_output
        stages.append(
            prior_mentions.receipt.stages[0].model_copy(
                update={"disposition": HybridStageDisposition.REUSED}
            )
        )
    _emit_stage_progress(
        stage_progress,
        ordinal=work_ordinal,
        total=total,
        representation_id=manifest.representation_id,
        paragraph_node_id=work.paragraph_node_id,
        stage=stages[-1],
        stage_output=hp1_preview,
    )
    if hp1_preview.terminal_status is HybridPreviewStatus.BLOCKED:
        stages.extend(_not_run_stages(HybridStageId.HP1_MENTIONS, "blocked"))
        return build_hybrid_paragraph_receipt(
            plan=plan,
            work=work,
            context_manifest_id=hp1_preview.context_manifest_id,
            context_packet=context_packet,
            stages=tuple(stages),
        )

    with _hybrid_stage_transaction(
        config.ledger_path, HybridStageId.HP2_REFERENCES, work_ordinal
    ) as ledger:
        hp2 = run_hybrid_reference_preview(
            command=HybridReferencePreviewCommand(hp1_preview.id, profile, generation),
            ledger=ledger,
            archive=archive,
            coreference_proposer=resources.coreference,
            coreference_tokenizer=resources.coreference,
            model_runtime=resources.runtime,
            model_run_id_factory=model_run_id_factory,
            challenge_prompt_bytes=prompts["semantic_reference_challenge_v4.md"],
            validation_prompt_bytes=prompts["semantic_reference_candidate_validation_v1.md"],
            named_source_context=named_source_context,
            named_source_prompt_bytes=prompts.get(f"{NAMED_SOURCE_CONTEXT_PROMPT_ID}.md"),
        )
    stages.append(_stage(HybridStageId.HP2_REFERENCES, hp2))
    _emit_stage_progress(
        stage_progress,
        ordinal=work_ordinal,
        total=total,
        representation_id=manifest.representation_id,
        paragraph_node_id=work.paragraph_node_id,
        stage=stages[-1],
        stage_output=hp2.preview,
    )

    with _hybrid_stage_transaction(
        config.ledger_path, HybridStageId.HP3_GROUNDING, work_ordinal
    ) as ledger:
        hp3 = run_hybrid_entity_grounding_preview(
            command=HybridEntityGroundingCommand(hp2.preview.id),
            ledger=ledger,
            archive=archive,
            linker=resources.linker,
        )
    stages.append(_stage(HybridStageId.HP3_GROUNDING, hp3))
    _emit_stage_progress(
        stage_progress,
        ordinal=work_ordinal,
        total=total,
        representation_id=manifest.representation_id,
        paragraph_node_id=work.paragraph_node_id,
        stage=stages[-1],
        stage_output=hp3.preview,
    )

    with _hybrid_stage_transaction(
        config.ledger_path, HybridStageId.HP4_EVENT_TRIGGERS, work_ordinal
    ) as ledger:
        hp4 = run_hybrid_event_trigger_preview(
            command=HybridEventTriggerCommand(
                hp3.preview.id,
                profile,
                generation,
                short_answer_limit=short_answer_limit(config.model_execution),
            ),
            ledger=ledger,
            archive=archive,
            model_runtime=resources.runtime,
            model_run_id_factory=model_run_id_factory,
            tokenizer=resources.runtime,
            prompts=HybridEventTriggerPrompts(
                verb_role=prompts["event_verb_role_v1.md"],
                verb_similarity=prompts["event_verb_similarity_v1.md"],
                noun_inventory=prompts["event_noun_inventory_v1.md"],
                noun_dependent_kind=prompts["event_noun_dependent_kind_v1.md"],
                noun_media_artifact=prompts["event_noun_media_artifact_v1.md"],
                noun_governor_distinct=prompts["event_noun_governor_distinct_v1.md"],
                noun_reaction=prompts["event_noun_reaction_v1.md"],
                noun_standing=prompts["event_noun_standing_v1.md"],
            ),
            linguistic_analyzer=resources.linguistic_analyzer,
            nominalization_analyzer=resources.nominalization_analyzer,
            predicate_argument_proposer=resources.predicate_arguments,
        )
    stages.append(_stage(HybridStageId.HP4_EVENT_TRIGGERS, hp4))
    _emit_stage_progress(
        stage_progress,
        ordinal=work_ordinal,
        total=total,
        representation_id=manifest.representation_id,
        paragraph_node_id=work.paragraph_node_id,
        stage=stages[-1],
        stage_output=hp4.preview,
    )

    def record_stage(stage: HybridParagraphStageRecord, output: object) -> None:
        stages.append(stage)
        _emit_stage_progress(
            stage_progress,
            ordinal=work_ordinal,
            total=total,
            representation_id=manifest.representation_id,
            paragraph_node_id=work.paragraph_node_id,
            stage=stage,
            stage_output=output,
        )

    hp10 = run_hybrid_paragraph_composition(
        config=config,
        parent_preview_id=hp4.preview.id,
        work_ordinal=work_ordinal,
        archive=archive,
        resources=resources,
        model_run_id_factory=model_run_id_factory,
        prompts=prompts,
        profile=profile,
        generation=generation,
        stage_completed=record_stage,
        authored_quote_context=context_packet.authored_quote if context_packet else None,
        authored_quote_attribution_requested=(
            context_packet is not None
            and context_packet.authored_quote is not None
            and authored_quote_attribution_enabled(manifest)
        ),
        verified_quote_predecessor=verified_quote_predecessor,
    )
    return build_hybrid_paragraph_receipt(
        plan=plan,
        work=work,
        context_manifest_id=hp1_preview.context_manifest_id,
        context_packet=context_packet,
        stages=tuple(stages),
        proposed_change_ids=tuple(item.id for item in hp10.plan.proposed_changes),
    )


def run_hybrid_paragraph_composition(
    *,
    config: PipelineConfig,
    parent_preview_id: str,
    work_ordinal: int,
    archive: LocalArchiveStore,
    resources: _RuntimeResources,
    model_run_id_factory: ModelRunIdFactory,
    prompts: dict[str, bytes],
    profile: ContextModelProfile,
    generation: tuple[ExecutionSetting, ...],
    predicate_argument_receipts: tuple[PredicateArgumentReceipt, ...] = (),
    authored_quote_context: AuthoredQuoteContextPacket | None = None,
    authored_quote_attribution_requested: bool = False,
    verified_quote_predecessor: tuple[ValidatedHybridParagraphReceipt, str] | None = None,
    stage_completed: Callable[[HybridParagraphStageRecord, object], None] | None = None,
) -> HybridStandingFactResult:
    """Compose one complete HP7/HP10 Paragraph Plan from the retained HP4 parent.

    Candidate receipts participate in the same HP6 pass; they never submit a second
    paragraph plan. The ordinary Document reconciliation remains the only publisher.
    """

    def emit(stage: HybridParagraphStageRecord, output: object) -> None:
        if stage_completed is not None:
            stage_completed(stage, output)

    with _hybrid_stage_transaction(
        config.ledger_path, HybridStageId.HP6_EVENT_SEMANTICS, work_ordinal
    ) as ledger:
        hp6 = run_hybrid_event_semantics_preview(
            command=HybridEventSemanticsCommand(
                parent_preview_id,
                profile,
                generation,
                governed_enrichment_requested=False,
                direct_source_assertions_requested=True,
                predicate_argument_receipts=predicate_argument_receipts,
                authored_quote_context=authored_quote_context,
                authored_quote_attribution_requested=authored_quote_attribution_requested,
                verified_quote_predecessor=verified_quote_predecessor,
            ),
            ledger=ledger,
            archive=archive,
            model_runtime=resources.runtime,
            model_run_id_factory=model_run_id_factory,
            tokenizer=resources.runtime,
            frame_selection_prompt_bytes=prompts["hybrid_event_frame_selection_v1.md"],
            frame_fit_prompt_bytes=prompts["hybrid_event_frame_fit_v1.md"],
            role_selection_prompt_bytes=prompts["hybrid_event_role_selection_v1.md"],
            presentation_prompt_bytes=prompts["hybrid_event_presentation_v1.md"],
            support_prompt_bytes=prompts["hybrid_semantic_support_v1.md"],
            nli_runtime=resources.nli,
        )
    publish_hybrid_event_semantics_preview(hp6, archive)
    emit(_stage(HybridStageId.HP6_EVENT_SEMANTICS, hp6), hp6.preview)

    with _hybrid_stage_transaction(
        config.ledger_path, HybridStageId.HP7_PROPOSAL_PLAN, work_ordinal
    ) as ledger:
        hp7 = build_hybrid_proposal_plan(
            hp6.preview.id, ledger, archive, verified_quote_predecessor=verified_quote_predecessor
        )
    hp7_sha256, _ = publish_hybrid_proposal_plan(hp7, archive)
    emit(
        HybridParagraphStageRecord(
            stage_id=HybridStageId.HP7_PROPOSAL_PLAN,
            disposition=HybridStageDisposition.CREATED,
            output_id=hp7.id,
            output_sha256=hp7_sha256,
            terminal_status=hybrid_stage_output_status(hp7),
            diagnostics=hp7.diagnostics,
        ),
        hp7,
    )
    with _hybrid_stage_transaction(
        config.ledger_path, HybridStageId.HP10_STANDING_FACTS, work_ordinal
    ) as ledger:
        hp10 = run_hybrid_standing_fact_plan(
            command=HybridStandingFactCommand(
                hp7.id,
                profile,
                generation,
                datetime.now(UTC),
            ),
            ledger=ledger,
            archive=archive,
            model_runtime=resources.runtime,
            model_run_id_factory=model_run_id_factory,
            tokenizer=resources.runtime,
            prompt_bytes=prompts["hybrid_standing_fact_task_v3.md"],
            qualification_prompt_bytes=prompts["hybrid_standing_fact_qualification_v1.md"],
            nli_runtime=resources.nli,
        )
    held_fact_count = sum(item.disposition.value == "held" for item in hp10.plan.decisions)
    hp10_diagnostics = tuple(
        sorted(
            (
                *hp10.plan.diagnostics,
                *((f"held_standing_facts:{held_fact_count}",) if held_fact_count else ()),
            )
        )
    )
    emit(
        HybridParagraphStageRecord(
            stage_id=HybridStageId.HP10_STANDING_FACTS,
            disposition=HybridStageDisposition.CREATED,
            output_id=hp10.plan.id,
            output_sha256=hp10.sha256,
            terminal_status=hybrid_stage_output_status(hp10.plan),
            diagnostics=hp10_diagnostics,
        ),
        hp10.plan,
    )
    return hp10


def _stage(stage_id: HybridStageId, result: _StageResult) -> HybridParagraphStageRecord:
    preview = result.preview
    return HybridParagraphStageRecord(
        stage_id=stage_id,
        disposition=HybridStageDisposition.CREATED,
        output_id=preview.id,
        output_sha256=result.sha256,
        terminal_status=hybrid_stage_output_status(preview),
        diagnostics=tuple(cast(tuple[str, ...], getattr(preview, "diagnostics", ()))),
    )


def _not_run_stages(
    stopped_stage: HybridStageId,
    terminal_status: str,
) -> tuple[HybridParagraphStageRecord, ...]:
    start = HYBRID_STAGE_ORDER.index(stopped_stage) + 1
    diagnostic = f"stopped_after:{stopped_stage.value}:{terminal_status}"
    return tuple(
        HybridParagraphStageRecord(
            stage_id=stage,
            disposition=HybridStageDisposition.NOT_RUN,
            diagnostics=(diagnostic,),
        )
        for stage in HYBRID_STAGE_ORDER[start:]
    )


def _policy_input(
    representation_id: str,
    config: PipelineConfig,
    runtime: ModelTaskRuntime,
    prompts: dict[str, bytes],
    *,
    profile: ContextModelProfile,
    generation: tuple[ExecutionSetting, ...],
    native_metadata_policy: str | None,
    named_source_context_requested: bool = False,
) -> HybridPolicyManifestInput:
    identity = runtime.configured_identity
    pins = [
        HybridPolicyPin(kind="prompt", identity=name.removesuffix(".md"), sha256=_sha(payload))
        for name, payload in prompts.items()
    ]
    mention_proposal_schema = HybridMentionProposalTaskSchemaRegistry().resolve(
        "hybrid_mention_occurrence_selection_text_v1"
    )
    boundary_adjudication_schema = HybridMentionBoundaryAdjudicationTaskSchemaRegistry().resolve(
        "hybrid_mention_boundary_adjudication_text_v2"
    )
    mention_interpretation_schema = HybridMentionInterpretationTaskSchemaRegistry().resolve(
        HYBRID_MENTION_INTERPRETATION_SCHEMA_ID
    )
    schema_bytes = {
        mention_proposal_schema.schema_id: mention_proposal_schema.canonical_schema_bytes,
        boundary_adjudication_schema.schema_id: (
            boundary_adjudication_schema.canonical_schema_bytes
        ),
        mention_interpretation_schema.schema_id: (
            mention_interpretation_schema.canonical_schema_bytes
        ),
        SEMANTIC_REFERENCE_CHALLENGE_SCHEMA_ID: semantic_reference_challenge_schema_bytes(),
        SEMANTIC_REFERENCE_VALIDATION_SCHEMA_ID: (
            semantic_reference_candidate_validation_schema_bytes()
        ),
        EVENT_HEAD_JUDGMENT_SCHEMA_ID: event_head_answer_schema_bytes(),
        EVENT_VERB_ROLE_SCHEMA_ID: event_verb_role_answer_schema_bytes(),
        EVENT_BINARY_SEMANTIC_SCHEMA_ID: binary_semantic_answer_schema_bytes(),
        HYBRID_EVENT_FRAME_SELECTION_SCHEMA_ID: event_frame_selection_schema_bytes(),
        HYBRID_EVENT_ROLE_SELECTION_SCHEMA_ID: event_semantic_role_target_schema_bytes(),
        HYBRID_EVENT_PRESENTATION_SCHEMA_ID: event_presentation_schema_bytes(),
        HYBRID_SEMANTIC_SUPPORT_SCHEMA_ID: semantic_support_schema_bytes(),
        HYBRID_STANDING_FACT_SCHEMA_ID: standing_fact_schema_bytes(),
        HYBRID_STANDING_FACT_QUALIFICATION_SCHEMA_ID: (standing_fact_qualification_schema_bytes()),
    }
    pins.extend(
        HybridPolicyPin(kind="schema", identity=name, sha256=_sha(payload))
        for name, payload in schema_bytes.items()
    )
    pins.extend(
        (
            HybridPolicyPin(
                kind="ontology",
                identity="hybrid_event_core_v1",
                sha256=hybrid_event_ontology_slice_sha256(),
            ),
            HybridPolicyPin(
                kind="ontology",
                identity="hybrid_event_semantics_v4",
                sha256=hybrid_event_semantics_profile_sha256(),
            ),
            HybridPolicyPin(
                kind="model_resource",
                identity="nli_deberta_v3_base_v1",
                sha256=nli_expected_resource_identity(),
            ),
            HybridPolicyPin(
                kind="model_resource",
                identity="fcoref_v1",
                sha256=fcoref_expected_resource_identity(),
            ),
            HybridPolicyPin(
                kind="model_resource",
                identity="stanza_english_v1",
                sha256=stanza_expected_resource_identity(),
            ),
            HybridPolicyPin(
                kind="model_resource",
                identity="qanom_nominalization_v1",
                sha256=qanom_expected_resource_identity(),
            ),
        )
    )
    if named_source_context_requested:
        pins.append(
            HybridPolicyPin(
                kind="policy",
                identity=NAMED_SOURCE_CONTEXT_POLICY_ID,
                sha256=_sha(NAMED_SOURCE_CONTEXT_POLICY_ID.encode()),
            )
        )
        pins.append(
            HybridPolicyPin(
                kind="policy",
                identity=LATE_NAMED_SOURCE_IDENTITY_POLICY_ID,
                sha256=_sha(LATE_NAMED_SOURCE_IDENTITY_POLICY_ID.encode()),
            )
        )
    if native_metadata_policy is not None:
        pins.append(
            HybridPolicyPin(
                kind="policy",
                identity=native_metadata_policy,
                sha256=_sha(native_metadata_policy.encode()),
            )
        )
    if config.hanlp is not None:
        pins.append(
            HybridPolicyPin(
                kind="policy",
                identity=NATIVE_AUXILIARY_PRESENTATION_POLICY_ID,
                sha256=_sha(NATIVE_AUXILIARY_PRESENTATION_POLICY_ID.encode()),
            )
        )
        pins.append(
            HybridPolicyPin(
                kind="policy",
                identity=NATIVE_LITERAL_ROLE_POLICY_ID,
                sha256=_sha(NATIVE_LITERAL_ROLE_POLICY_ID.encode()),
            )
        )
        pins.append(
            HybridPolicyPin(
                kind="policy",
                identity=PREDICATE_ARGUMENT_DISCOVERY_PIN,
                sha256=_sha(PREDICATE_ARGUMENT_DISCOVERY_PIN.encode()),
            )
        )
        pins.append(
            HybridPolicyPin(
                kind="model_resource",
                identity=PREDICATE_ARGUMENT_RESOURCE_PIN,
                sha256=config.hanlp.model_fingerprint,
            )
        )
    for policy_id in (
        EVENT_SINGLE_TARGET_CONTEXT_VERSION,
        MENTION_BOUNDARY_ADJUDICATION_CONTEXT_VERSION,
        STANDING_FACT_PROPOSAL_CONTEXT_VERSION,
        HYBRID_MENTION_BOUNDARY_ADJUDICATION_POLICY_ID,
        HYBRID_MENTION_PREVIEW_POLICY_ID,
        HYBRID_REFERENCE_POLICY_ID,
        HYBRID_ENTITY_GROUNDING_POLICY_ID,
        HYBRID_EVENT_TRIGGER_POLICY_ID,
        TRIGGER_RECONCILIATION_POLICY_ID,
        HYBRID_EVENT_SEMANTICS_POLICY_ID,
        HYBRID_PROPOSAL_POLICY_ID,
        HYBRID_STANDING_FACT_POLICY_ID,
        QUALIFIED_ROLE_IDENTITY_POLICY_ID,
    ):
        pins.append(
            HybridPolicyPin(
                kind="policy",
                identity=policy_id,
                sha256=_sha(policy_id.encode()),
            )
        )
    model_identity: dict[str, JsonValue] = {
        "adapter": config.model_execution.adapter,
        "endpoint": config.model_execution.endpoint,
        "name": identity.name,
        "weights_digest": identity.weights_digest,
        "runtime": identity.runtime,
        "tokenizer_id": identity.tokenizer_id,
        "context_tokens": profile.model_context_limit,
        "reserved_output_tokens": profile.reserved_output_tokens,
        "safety_margin_tokens": profile.safety_margin_tokens,
        "timeout_seconds": config.model_execution.timeout_seconds,
    }
    proposer_identity: dict[str, JsonValue]
    if config.model_execution.adapter == "fixture":
        proposer_identity = _FixtureMentionProposer.policy_identity()
    else:
        proposer_identity = {
            "producer_id": f"gliner:{GLINER_PACKAGE_VERSION}",
            "model_id": GLINER_MODEL_ID,
            "model_revision": GLINER_MODEL_REVISION,
            "resource_identity": gliner_expected_resource_identity(),
            "device": GLINER_DEVICE,
            "threshold": GLINER_THRESHOLD,
            "requested_kinds": cast(JsonValue, list(PROPOSER_CONTEXTUAL_KINDS)),
        }
    linker_identity = cast(
        dict[str, JsonValue],
        _entity_linker_identity(config).model_dump(mode="json"),
    )
    linker_identity["configured"] = True
    return HybridPolicyManifestInput(
        representation_id=representation_id,
        model_identity=model_identity,
        generation_parameters=cast(
            dict[str, JsonValue],
            {item.key: item.value for item in generation},
        ),
        mention_proposer_identity=proposer_identity,
        entity_linker_identity=linker_identity,
        pins=tuple(sorted(pins, key=lambda item: (item.kind, item.identity))),
    )


def _entity_linker_identity(config: PipelineConfig) -> EntityLinkerIdentity:
    return EntityLinkerIdentity(
        producer_id="refined:1.0",
        model_id=REFINED_MODEL_ID,
        model_revision=REFINED_MODEL_REVISION,
        entity_set=REFINED_ENTITY_SET,
        package_revision=REFINED_PACKAGE_REVISION,
        resource_manifest_sha256=REFINED_RESOURCE_MANIFEST_SHA256,
        runtime_identity=REFINED_RUNTIME_IDENTITY,
        timeout_seconds=config.entity_linking.timeout_seconds,
    )


def _prompt_bytes(*, named_source_context_requested: bool = False) -> dict[str, bytes]:
    root = Path(__file__).resolve().parents[4] / "prompts"
    names = (
        (*_PROMPT_NAMES, f"{NAMED_SOURCE_CONTEXT_PROMPT_ID}.md")
        if named_source_context_requested
        else _PROMPT_NAMES
    )
    return {name: (root / name).read_bytes() for name in names}


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()
