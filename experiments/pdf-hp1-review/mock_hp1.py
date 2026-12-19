"""Run the reviewed occurrence task with one bounded transport."""

import asyncio
import json
import sqlite3
from hashlib import sha256

import httpx
from binding import DOCUMENT, PDF_SHA, SOURCE, START, WITNESS, source_witness
from controls import RELEASE
from export import control_evidence
from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction
from kotekomi_adapters import openai_model_runtime as provider
from kotekomi_adapters.openai_budget import OpenAIExperimentBudget, OpenAIProviderFailure
from kotekomi_application import ModelRuntimeResponseError
from kotekomi_application import hybrid_mention_preview as hp1
from kotekomi_application.context_planning import (
    HYBRID_MENTION_EVIDENCE_SELECTION_V1,
    PARAGRAPH_SEGMENT_V2,
    ContextManifestInput,
    ContextModelProfile,
    RetrievalSelectionAnalysisUnitInput,
    build_context_manifest,
    create_analysis_unit_from_retrieval_selection,
    paragraph_source_segments,
)
from kotekomi_application.hybrid_mention_interpretation import (
    HYBRID_MENTION_PREVIEW_POLICY_ID,
    HYBRID_MENTION_PROPOSAL_SCHEMA_ID,
    hybrid_source_segment_id,
    map_occurrence_selections_to_observations,
    parse_mention_proposal_output,
)
from kotekomi_application.staged_model_extraction import (
    BoundedExtractionInput,
    ExecutionSetting,
    HybridMentionProposalTaskSchemaRegistry,
    Uuid4ModelRunIdFactory,
    run_bounded_extraction,
)
from kotekomi_domain import ModelRunStatus

MODEL = "gpt-5.4-mini-2026-03-17"
ENDPOINT = "https://api.openai.com/v1"
CONTEXT, MARGIN = 16_384, 256
MAX_PROVIDER_INPUT, MAX_OUTPUT = 400_000, 2_048
PRIOR, CAP, HOLD = 250_000_000, 30_921_600, 200_000_000
MAX_COUNTS = 12


class Budget(OpenAIExperimentBudget):
    maximum_reported_input = None

    def reserve(self, inputs, maximum_outputs):
        if inputs != CONTEXT or maximum_outputs != MAX_OUTPUT:
            self.stopped = True
            raise ModelRuntimeResponseError("Unexpected task budget.")
        super().reserve(MAX_PROVIDER_INPUT, MAX_OUTPUT)

    def settle(self, inputs, outputs):
        if (
            self.maximum_reported_input is None
            or inputs > self.maximum_reported_input
            or outputs > MAX_OUTPUT
        ):
            self.stopped = True
            self.provider_failure = OpenAIProviderFailure(
                "generation", "reported_usage_outside_bound"
            )
            raise ModelRuntimeResponseError("Reported usage conflicts with the admitted task.")
        super().settle(inputs, outputs)


class Runtime(provider.OpenAIModelRuntime):
    counts_sent = 0
    generations_sent = 0
    exact_input_count = None

    def __init__(self, *, token, **kwargs):
        super().__init__(**kwargs)
        self._token = token

    async def _send(self, route, payload):
        if route == "/responses/input_tokens":
            if (
                self.generations_sent
                or self.counts_sent >= MAX_COUNTS
                or payload is None
                or set(payload) != {"model", "input"}
                or payload["model"] != MODEL
                or not isinstance(payload["input"], str)
            ):
                self._budget.stopped = True
                raise ModelRuntimeResponseError("Token counting is outside the approved operation.")
            self.counts_sent += 1
        elif route == "/responses":
            counted = None
            if payload is not None and isinstance(payload.get("input"), str):
                counted = self._counts.get(sha256(payload["input"].encode()).hexdigest())
            if (
                self.generations_sent
                or payload is None
                or set(payload) != {"model", "input", "store", "reasoning", "max_output_tokens"}
                or payload["model"] != MODEL
                or payload["store"] is not False
                or payload["reasoning"] != {"effort": "none"}
                or payload["max_output_tokens"] != MAX_OUTPUT
                or type(counted) is not int
                or not 0 < counted <= CONTEXT - MAX_OUTPUT - MARGIN
                or self._budget.reserved != CAP
            ):
                self._budget.stopped = True
                if not self.generations_sent:
                    self._budget.reserved = 0
                raise ModelRuntimeResponseError("The exact task could not be admitted.")
            self.exact_input_count = counted
            self._budget.maximum_reported_input = counted + MARGIN
            self.generations_sent = 1
            payload = {**payload, "service_tier": "default"}
        else:
            self._budget.stopped = True
            raise ModelRuntimeResponseError("Unexpected provider operation.")
        if isinstance(self._transport, httpx.MockTransport):
            transport = self._transport
        elif self._transport is None and valid_token(self._token):
            transport = httpx.AsyncHTTPTransport(retries=0)
        else:
            raise ModelRuntimeResponseError("No reviewed transport.")
        headers = {"Authorization": "Bearer " + self._token} if self._token else {}
        async with (
            asyncio.timeout(self._timeout),
            httpx.AsyncClient(
                transport=transport,
                timeout=None,
                trust_env=False,
                follow_redirects=False,
            ) as client,
        ):
            return await client.post(
                provider.OPENAI_ENDPOINT + route, headers=headers, json=payload
            )


def proposal(checkout, ledger, archive, runtime, binding, paragraph):
    representation, node = binding["representation_id"], binding["node_id"]
    prompt = (checkout / "prompts/hybrid_mention_occurrence_selection_v2.md").read_bytes()
    schemas = HybridMentionProposalTaskSchemaRegistry()
    schema = schemas.resolve(HYBRID_MENTION_PROPOSAL_SCHEMA_ID)
    unit = create_analysis_unit_from_retrieval_selection(
        RetrievalSelectionAnalysisUnitInput(
            representation_id=representation,
            focus_node_ids=(node,),
            policy_id=HYBRID_MENTION_PREVIEW_POLICY_ID,
            task_type="hybrid_mention_preview",
        ),
        ledger,
    )
    manifest = build_context_manifest(
        ContextManifestInput(
            analysis_unit=unit,
            model_profile=ContextModelProfile("openai", CONTEXT, MAX_OUTPUT, MARGIN),
            prompt_id="hybrid_mention_occurrence_selection_v2",
            prompt_bytes=prompt,
            schema_id=schema.schema_id,
            schema_bytes=schema.canonical_schema_bytes,
            renderer_version="hybrid_mention_occurrence_selection_context_v2",
            evidence_selection_policy_id=HYBRID_MENTION_EVIDENCE_SELECTION_V1,
            source_segment_policy_id=PARAGRAPH_SEGMENT_V2,
        ),
        ledger,
        runtime,
    ).manifest
    segments = paragraph_source_segments(paragraph, PARAGRAPH_SEGMENT_V2)
    task_local = hp1._mention_selection_task_input(segments)
    settings = (
        ExecutionSetting("max_output_tokens", MAX_OUTPUT),
        ExecutionSetting("reasoning_effort", "none"),
    )
    result = run_bounded_extraction(
        BoundedExtractionInput(
            SOURCE,
            DOCUMENT,
            representation,
            manifest.id,
            prompt,
            hp1._execution_spec(manifest, runtime, settings, schema, task_local),
            "hybrid_mention_occurrence_selection_validator_v1",
            task_type="hybrid_mention_proposal",
            task_local_input=task_local,
        ),
        ledger,
        archive,
        runtime,
        Uuid4ModelRunIdFactory(),
        runtime,
        schemas,
    )
    run = result.model_run
    stored_run = ledger.get_model_run(run.id)
    if (
        stored_run != run
        or ledger.get_extraction_task(result.extraction_task.id) != result.extraction_task
        or ledger.list_proposed_changes()
        or ledger.list_assertions()
        or len(ledger.list_model_runs()) != 1
    ):
        raise ValueError("The single-task receipt was not independently recoverable.")
    selected = []
    rejected = 0
    if run.output_digest is not None:
        raw = archive.read_model_run_output(run.id)
        if sha256(raw).hexdigest() != run.output_digest:
            raise ValueError("Archived response digest changed.")
        if run.status in {ModelRunStatus.SUCCEEDED, ModelRunStatus.ABSTAINED}:
            parsed = parse_mention_proposal_output(raw)
            if run.status is ModelRunStatus.SUCCEEDED:
                ids = {s.label: hybrid_source_segment_id(representation, node, s) for s in segments}
                origins = {ids[s.label]: s.start_char for s in segments}
                rejected = len(parsed.rejections)
                for item in parsed.selections:
                    try:
                        (obs,) = map_occurrence_selections_to_observations(
                            selections=(item,),
                            source_segments=segments,
                            source_segment_ids=ids,
                            producer_id=MODEL,
                            execution_record_id=run.id,
                        )
                    except ValueError:
                        rejected += 1
                        continue
                    offset = START + origins[obs.source_segment_id]
                    selected.append([offset + obs.start, offset + obs.end])
    return {
        "status": run.status.value,
        "manifest_id": manifest.id,
        "task_id": result.extraction_task.id,
        "model_run_id": run.id,
        "prompt_sha256": run.prompt_digest,
        "schema_sha256": run.schema_digest,
        "rendered_input_sha256": run.input_admission.logical_input_digest
        if run.input_admission
        else None,
        "output_sha256": run.output_digest,
        "selected_ranges": selected,
        "rejected": rejected,
    }


def valid_token(token):
    return bool(
        token and token.isascii() and token.isprintable() and not any(c.isspace() for c in token)
    )


def run(checkout, root, *, transport, token=None, prior=PRIOR, cap=CAP):
    status, evidence, runtime, budget = "admission_denied", None, None, None
    binding = None
    if not root.is_dir():
        return 1
    try:
        with (root / "attempt.started").open("x", encoding="ascii") as latch:
            latch.write("This receipt scope may be attempted only once.\n")
    except FileExistsError:
        return 1
    try:
        if (
            (prior, cap) != (PRIOR, CAP)
            or CAP != MAX_PROVIDER_INPUT * 75 + MAX_OUTPUT * 450
            or prior + cap + HOLD > 500_000_000
            or (provider.OPENAI_MODEL, provider._CONTEXT_LIMIT, provider.OPENAI_ENDPOINT)
            != (MODEL, MAX_PROVIDER_INPUT, ENDPOINT)
            or (transport is not None and not isinstance(transport, httpx.MockTransport))
            or (transport is None and not valid_token(token))
            or (token is not None and not valid_token(token))
            or not (root / "ledger.db").is_file()
            or sha256((checkout / RELEASE).read_bytes()).hexdigest() != PDF_SHA
        ):
            return 1
        controls = control_evidence(root.parent)
        if any(record["status"] != "passed" for record in controls.values()):
            return 1
        status = "source_refused"
        budget = Budget(limit=cap)
        runtime = Runtime(
            endpoint=provider.OPENAI_ENDPOINT,
            model=MODEL,
            timeout_seconds=45,
            context_tokens=CONTEXT,
            max_output_tokens=MAX_OUTPUT,
            budget=budget,
            transport=transport,
            token=token,
        )
        archive = LocalArchiveStore(root / "archive")
        with sqlite_ledger_transaction(root / "ledger.db", create=False) as ledger:
            candidate, paragraph = source_witness(ledger, archive)
            if candidate != controls["capture"]["result"]:
                raise ValueError("Capture witness differs from the checked control.")
            binding = candidate
            status = "task_preflight_refused"
            if (
                ledger.list_model_runs()
                or ledger.list_proposed_changes()
                or ledger.list_assertions()
            ):
                raise ValueError("Task does not own a fresh ledger.")
            evidence = proposal(checkout, ledger, archive, runtime, binding, paragraph)
            status = evidence["status"]
            if status == "succeeded":
                ranges = evidence["selected_ranges"]
                if [START, START + len(WITNESS)] in ranges:
                    status = "occurrence_selected"
                elif ranges:
                    status = "valid_omission"
                else:
                    status = "occurrence_refused"
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        pass
    finally:
        failure = None if budget is None else budget.provider_failure
        if failure is not None:
            status = "provider_failed"
        elif budget is not None and budget.stopped:
            status = "budget_stopped"
        data = {
            "status": status,
            "source_witness": binding,
            "task": evidence,
            "count_requests": 0 if runtime is None else runtime.counts_sent,
            "first_provider_phase": "token counting" if runtime and runtime.counts_sent else None,
            "generation_requests": 0 if runtime is None else runtime.generations_sent,
            "exact_input_count": None if runtime is None else runtime.exact_input_count,
            "phase": None if failure is None else failure.phase,
            "category": None if failure is None else failure.category,
            "completed": 0 if budget is None else budget.completed,
            "inputs": 0 if budget is None else budget.input_tokens,
            "outputs": 0 if budget is None else budget.output_tokens,
            "outstanding_units": 0 if budget is None else budget.reserved,
        }
        path = root / "measurement.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, sort_keys=True) + "\n", encoding="utf-8")
        temporary.replace(path)
    return 0 if status in {"occurrence_selected", "valid_omission", "abstained"} else 1
