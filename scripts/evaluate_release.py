"""Evaluate quoted reporting arguments on the public release in disposable state."""

# pyright: reportPrivateUsage=false

import hashlib
import io
import json
import os
import re
import subprocess
from collections import Counter
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from kotekomi_adapters import (
    GlinerModelResourceAdapter,
    StanzaEnglishModelResourceAdapter,
    sqlite_ledger_transaction,
)
from kotekomi_adapters.openai_budget import ONE_DOLLAR, OpenAIExperimentBudget
from kotekomi_adapters.openai_model_runtime import OPENAI_MODEL, OpenAIModelRuntime
from kotekomi_adapters.sqlite_knowledge_graph_retrieval import SQLiteKnowledgeGraphRetrievalAdapter
from kotekomi_application import hybrid_mention_preview
from kotekomi_application import knowledge_graph_retrieval as graph
from kotekomi_application.hybrid_entity_grounding import (
    EntityLinkerEvidence,
    EntityLinkerIdentity,
    EntityLinkingBatch,
    EntityLinkingExecution,
    EntityLinkingInput,
    HybridEntityGroundingPreview,
)
from kotekomi_application.hybrid_mention_interpretation import (
    ContextualKind,
    DiscourseRole,
    HybridExtractionPreview,
    MentionCandidate,
    Referentiality,
)
from kotekomi_application.hybrid_standing_facts import StandingFactPlan
from kotekomi_pipelines import cli, model_runtime
from kotekomi_pipelines.cli import _RetrievalValidationTokenizer
from kotekomi_pipelines.event_review_workflow import build_event_review_packet
from kotekomi_pipelines.hybrid_document_ingestion import (
    _FixtureCoreference,
    _FixtureNli,
    _FixtureNominalizationAnalyzer,
    _RuntimeResources,
)
from kotekomi_pipelines.ingestion_workflow import IngestionWorkflowResult, run_ingestion_workflow
from kotekomi_pipelines.replay_reader.transport import load_paragraph_inputs

PDF = Path(
    "packages/adapters/tests/fixtures/pdf/2025-community-health-improvement-plan-press-release.pdf"
)
DIGEST = "510e8700c0afde7206599f9d0ebd8374b1034204f02e36066aec57d8054b43b7"
NAMES = ("Johnson County Public Health", "Danielle Pettit-Majewski", "Jamie Gade", "HealthyJoCo")


_original_input = hybrid_mention_preview._interpretation_task_input


def constrained_input(
    candidate: MentionCandidate,
    source_segment_label: str,
    ontology_card_bytes: bytes,
    card_digest: str,
) -> bytes:
    original = _original_input(candidate, source_segment_label, ontology_card_bytes, card_digest)
    return original + answer_instructions(source_segment_label)


def answer_instructions(source_segment_label: str) -> bytes:
    return (
        "\n\nReturn exactly five plain text lines in this order. "
        "Copy the first and last lines literally. Replace each bracketed list with "
        "one listed value, without brackets, pipes, quotes or explanation. "
        "Use unclear for an uncertain judgment. A label, date, or list of distinct names "
        "alone does not establish a single specific entity.\n"
        "candidate: c1\n"
        f"referentiality: [{'|'.join(Referentiality)}]\n"
        f"contextual_kind: [{'|'.join(ContextualKind)}]\n"
        f"discourse_role: [{'|'.join(DiscourseRole)}]\n"
        f"support: {source_segment_label}\n"
    ).encode()


class NoLinks:
    identity = EntityLinkerIdentity(
        producer_id="release-control",
        model_id="empty-linker",
        model_revision="1",
        entity_set="empty",
        package_revision="1",
        resource_manifest_sha256="c" * 64,
        runtime_identity="fixture",
        timeout_seconds=1.0,
    )

    def link(self, request: EntityLinkingInput) -> EntityLinkingExecution:
        batch = EntityLinkingBatch(
            identity=self.identity,
            load_elapsed_ms=0,
            inference_elapsed_ms=0,
            evidences=tuple(
                EntityLinkerEvidence(
                    candidate_id=item.candidate_id,
                    returned_text=item.text,
                    start=item.start,
                    end=item.end,
                    coarse_mention_type=None,
                    candidates=(),
                    linked_entity_classes=None,
                )
                for item in request.mentions
            ),
        )
        return EntityLinkingExecution(batch=batch, raw_output=batch.model_dump_json().encode())


def emit(**values: object) -> None:
    print(json.dumps(values, ensure_ascii=True), flush=True)


def evidence_checkout_sha() -> str | None:
    # The workflow's event SHA may identify a carrier checkout. Read the checkout
    # that contains this script, without passing credentials to the Git child.
    try:
        result = subprocess.run(
            ("git", "rev-parse", "--verify", "HEAD"),
            cwd=Path(__file__).resolve().parents[1],
            env={},
            capture_output=True,
            check=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = result.stdout.strip()
    return sha.decode("ascii") if re.fullmatch(rb"[0-9a-f]{40}", sha) else None


def inspect_run(ledger: Path, archive: Path, result: IngestionWorkflowResult) -> None:
    run = result.ingestion_run_id
    if result.ingestion_code or not run or result.composition_error:
        raise RuntimeError("Ingestion or composition failed.")
    paragraphs = load_paragraph_inputs(ledger, archive, ingestion_run_id=run)
    with sqlite_ledger_transaction(ledger) as repository:
        runs = {r.id: r for r in repository.list_model_runs()}
    for paragraph in paragraphs:
        mentions = paragraph.stage_outputs.get("hp1_mentions")
        if not isinstance(mentions, HybridExtractionPreview):
            raise RuntimeError("Missing mention evidence.")
        labels = {c.id: c.text for c in mentions.candidates}
        for trace in mentions.traces:
            if trace.stage_id != "mention_interpretation":
                continue
            execution = next(runs[key] for key in trace.execution_record_ids if key in runs)
            name = trace.input["candidate_text"]
            emit(
                mention=name,
                node=paragraph.paragraph_node_id,
                segment=trace.input["candidate_source_label"],
                run=execution.id,
                parse=execution.status.value,
                error=execution.error_message,
                mapping=trace.diagnostics,
                outcome=trace.output,
            )
            if name in ("Jamie Gade", "HealthyJoCo"):
                emit(public_input=trace.input["model_visible_input"], run=execution.id)
        grounding = paragraph.stage_outputs.get("hp3_grounding")
        standing = paragraph.stage_outputs.get("hp10_standing_facts")
        emit(
            grounding=[
                (labels.get(i.candidate_id), i.status.value, i.reason.value)
                for i in grounding.eligibility
            ]
            if isinstance(grounding, HybridEntityGroundingPreview)
            else None,
            standing=[(d.disposition.value, d.reason_codes) for d in standing.decisions]
            if isinstance(standing, StandingFactPlan)
            else None,
            kinds=[
                (labels[i.candidate_id], i.contextual_kind.value, i.referentiality.value)
                for i in mentions.interpretations
            ],
            node=paragraph.paragraph_node_id,
            status=paragraph.status,
            gaps=paragraph.gap_reasons,
            candidates=len(mentions.candidates),
            interpretations=len(mentions.interpretations),
            boundaries=len(mentions.boundary_adjudications),
        )
    for record in result.composition_records:
        packet = build_event_review_packet(
            ledger_path=ledger, archive_path=archive, ingestion_run_id=run, event_id=record.event_id
        )
        emit(
            node=packet.paragraph_node_id,
            trigger=packet.source_text[packet.trigger_start : packet.trigger_end],
            start=packet.trigger_start,
            subject=packet.subject_text,
            object=packet.object_text,
            hold=packet.hold_reason,
            eligible=[c.exact_text for c in packet.candidates if c.subject_role],
        )
    projection = SQLiteKnowledgeGraphRetrievalAdapter(ledger.with_suffix(".graph.sqlite"))
    try:
        with sqlite_ledger_transaction(ledger) as repository:
            tasks = {task.id: task.schema_id for task in repository.list_extraction_tasks()}
            emit(
                runs=Counter(
                    f"{tasks[r.extraction_task_id]} {r.status.value}"
                    for r in repository.list_model_runs()
                )
            )
            changes = Counter(
                str(x.proposed_json["record_type"]) for x in repository.list_proposed_changes()
            )
            emit(proposals=changes, assertions=len(repository.list_assertions()))
            for change in repository.list_proposed_changes():
                if change.proposed_json["record_type"] != "Event":
                    emit(proposal=change.proposed_json)
            for name in NAMES:
                answer = graph.query_knowledge_graph(
                    graph.QueryKnowledgeGraphCommand(seed_text=name),
                    ledger_repository=repository,
                    projection=projection,
                    tokenizer=_RetrievalValidationTokenizer(),
                )
                emit(
                    seed=name,
                    status=answer.status,
                    failure=str(answer.failure),
                    hits=len(answer.hits),
                    evidence=[hit.terminal_evidence_target_ids for hit in answer.hits],
                )
    finally:
        projection.close()
    if len(paragraphs) != 15:
        raise RuntimeError("Release routing changed.")


def evaluate(root: Path, models: Path, budget: OpenAIExperimentBudget) -> None:
    if hashlib.sha256(PDF.read_bytes()).hexdigest() != DIGEST:
        raise RuntimeError("Unrecognized public release.")
    config, ledger, archive = root / "run.toml", root / "ledger.db", root / "archive"
    config.write_text(
        f'ledger_path = "{ledger}"\narchive_path = "{archive}"\n'
        'runtime_profile = "openai"\n[runtime_profiles.openai]\ntimeout_seconds = 45\n'
        f'[model_resources]\nroot = "{models}"\n'
        '[processing]\nrepresentation_policy_version = "deposited-source-v1"\n'
    )
    # Hold the four non-LLM substitutes from the local development comparison fixed.
    for adapter in (GlinerModelResourceAdapter(), StanzaEnglishModelResourceAdapter()):
        if not adapter.inspect(models).ready:
            raise RuntimeError("Specialist installation differs from the lock.")
    resources = _RuntimeResources
    with (
        patch.object(
            cli, "inspect_configured_model_resources", return_value=SimpleNamespace(ready=True)
        ),
        patch.object(
            model_runtime, "OpenAIModelRuntime", partial(OpenAIModelRuntime, budget=budget)
        ),
        patch.object(resources, "linker", NoLinks()),
        patch.object(resources, "coreference", _FixtureCoreference()),
        patch.object(resources, "nli", _FixtureNli()),
        patch.object(resources, "nominalization_analyzer", _FixtureNominalizationAnalyzer()),
    ):
        result = run_ingestion_workflow(
            config_path=config,
            source_file_path=PDF.resolve(),
            source_url="https://example.test/pdf",
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
    inspect_run(ledger, archive, result)
    if not budget.completed or budget.stopped or budget.reserved:
        raise RuntimeError("Incomplete OpenAI experiment.")


def main() -> None:
    prior = 0
    prior_bound: float | None = None
    budget: OpenAIExperimentBudget | None = None
    admission_reason = "invalid_prior_bound"
    outcome = "admission_denied"
    try:
        raw_prior = os.environ.get("PRIOR_COST_UNITS", "")
        try:
            if not (raw_prior.isascii() and raw_prior.isdecimal()):
                raise ValueError
            prior = int(raw_prior)
            prior_bound = prior / ONE_DOLLAR
        except (ValueError, OverflowError):
            raise SystemExit("Invalid prior experiment cost bound.") from None
        admission_reason = "exhausted_budget"
        try:
            budget = OpenAIExperimentBudget(limit=ONE_DOLLAR - prior)
        except ValueError:
            raise SystemExit("Prior cost bound exhausts the experiment budget.") from None
        admission_reason = "missing_key"
        if not os.environ.get("OPENAI_API_KEY"):
            raise SystemExit("Missing repository key.")
        # The historical one-shot approval capped this experiment at $0.19.
        budget.limit = min(budget.limit, 19_000_000)
        outcome = "evaluation_failed"
        models = Path(os.environ["RELEASE_MODELS"]).resolve()
        # Keep the accepted #50 parser instructions and exercise the production
        # quoted-reporting boundary in one disposable Ledger.
        with (
            TemporaryDirectory() as temp,
            patch.object(hybrid_mention_preview, "_interpretation_task_input", constrained_input),
        ):
            emit(arm="quoted_reporting_arguments")
            evaluate(Path(temp), models, budget)
            if budget.completed:
                outcome = "complete"
    finally:
        failure = None if budget is None else budget.provider_failure
        committed = 0 if budget is None else budget.committed
        if failure is not None:
            outcome = "provider_failed"
        elif budget is not None and budget.stopped:
            outcome = "budget_stopped"
        emit(
            record="paid_smoke_evidence",
            status=outcome,
            admission_reason=admission_reason if outcome == "admission_denied" else None,
            tested_sha=evidence_checkout_sha(),
            model=OPENAI_MODEL,
            document=DIGEST,
            arm="quoted_reporting_arguments",
            provider_phase=None if failure is None else failure.phase,
            provider_category=None if failure is None else failure.category,
            completed=0 if budget is None else budget.completed,
            inputs=0 if budget is None else budget.input_tokens,
            outputs=0 if budget is None else budget.output_tokens,
            stopped=outcome == "admission_denied" or (budget is not None and budget.stopped),
            outstanding=0 if budget is None else budget.reserved / ONE_DOLLAR,
            usd_bound=committed / ONE_DOLLAR,
            prior_usd_bound=prior_bound,
            total_usd_bound=None if prior_bound is None else (prior + committed) / ONE_DOLLAR,
            actual_billed_usd=None,
        )


if __name__ == "__main__":
    main()
